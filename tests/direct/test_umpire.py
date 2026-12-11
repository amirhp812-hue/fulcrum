"""The umpire route: estimates, awards, strikes, failures, cooldowns and the verifiable prompt."""

import json

import pytest

from scripts import fulcrum_tools as tools
from tests.direct import support as s
from tests.direct.support import (
    BOND, CASE_ID, POT, REVEAL_BY, RULE_BY, SEAL_BY, addr, at, case_of, credit, deploy, position_of,
    serve_umpire, umpire_answer,
)


def _case(direct_vm, direct_deploy, actors, proposals, **kwargs):
    contract = deploy(direct_vm, direct_deploy)
    sponsor = actors[0]
    parties = s.make_parties(actors, proposals, statements=kwargs.pop("statements", None))
    s.run_to_resolution(contract, direct_vm, sponsor, parties, **kwargs)
    return contract, sponsor, parties


def _everyone(actors):
    return list(actors)


# ------------------------------------------------------------------- awarding


def test_the_proposal_closest_to_the_estimate_takes_the_pot(direct_vm, direct_deploy, actors):
    contract, sponsor, parties = _case(direct_vm, direct_deploy, actors, s.DIVERGENT_PAIR)
    case = s.settle_via_umpire(contract, direct_vm, sponsor, parties, (70, 30))
    assert case["status"] == "settled" and case["route"] == "umpire_estimate"
    assert case["final_shares"] == [8000, 2000]
    assert case["umpire_shares_permille"] == [700, 300]
    assert case["umpire_confidence"] == CONFIDENT_VALUE and case["umpire_tamper_mask"] == 0
    assert case["winner_mask"] == 0b01
    first = position_of(contract, sponsor, parties[0])
    second = position_of(contract, sponsor, parties[1])
    # A recorded gap is the distance between a proposal and the split that was actually paid.
    assert first["selected"] == 1 and first["gap_bps"] == 0 and first["payout_wei"] == POT * 8 // 10
    assert second["selected"] == 0 and second["gap_bps"] == 10000 and second["payout_wei"] == POT * 2 // 10
    assert contract.get_record(parties[0].hex)["proposals_selected"] == 1
    assert contract.get_record(parties[1].hex)["proposals_passed_over"] == 1
    assert contract.get_record(parties[0].hex)["average_gap_bps"] == 0
    assert contract.get_record(parties[1].hex)["average_gap_bps"] == 10000
    assert contract.get_record(parties[0].hex)["settled_by_umpire"] == 1
    s.check_books(contract, _everyone(actors), [(sponsor, CASE_ID)])


CONFIDENT_VALUE = s.CONFIDENT


def test_the_other_side_wins_when_the_estimate_leans_their_way(direct_vm, direct_deploy, actors):
    contract, sponsor, parties = _case(direct_vm, direct_deploy, actors, s.DIVERGENT_PAIR)
    case = s.settle_via_umpire(contract, direct_vm, sponsor, parties, (35, 65))
    assert case["final_shares"] == [3000, 7000] and case["winner_mask"] == 0b10


def test_proposals_within_the_margin_share_the_award(direct_vm, direct_deploy, actors):
    proposals = [(5000, 3000, 2000), (4800, 3100, 2100), (2000, 3000, 5000)]
    contract, sponsor, parties = _case(direct_vm, direct_deploy, actors, proposals)
    case = s.settle_via_umpire(contract, direct_vm, sponsor, parties, (50, 30, 20))
    assert case["winner_mask"] == 0b011
    assert case["final_shares"] == [4900, 3050, 2050]
    assert position_of(contract, sponsor, parties[2])["selected"] == 0
    s.check_books(contract, _everyone(actors), [(sponsor, CASE_ID)])


def test_a_tie_in_distance_makes_both_proposals_winners(direct_vm, direct_deploy, actors):
    contract, sponsor, parties = _case(direct_vm, direct_deploy, actors, s.DIVERGENT_PAIR)
    case = s.settle_via_umpire(contract, direct_vm, sponsor, parties, (55, 45))
    assert case["winner_mask"] == 0b11
    assert case["final_shares"] == [5500, 4500]


def test_the_award_rule_matches_the_client_reference(direct_vm, direct_deploy, actors):
    proposals = [(7000, 2000, 1000), (1000, 8000, 1000), (3400, 3300, 3300)]
    contract, sponsor, parties = _case(direct_vm, direct_deploy, actors, proposals)
    case = s.settle_via_umpire(contract, direct_vm, sponsor, parties, (40, 35, 25))
    expected = tools.award(proposals, case["umpire_shares_permille"])
    assert case["final_shares"] == expected["final_shares"]
    assert case["winner_mask"] == sum(1 << slot for slot in expected["winners"])
    route, shares = tools.resolve_offline(proposals, [3334, 3333, 3333],
                                          case["umpire_shares_permille"])
    assert (route, shares) == ("umpire_estimate", case["final_shares"])


def test_the_two_passes_are_both_used_and_averaged(direct_vm, direct_deploy, actors):
    contract, sponsor, parties = _case(direct_vm, direct_deploy, actors, s.DIVERGENT_PAIR)
    serve_umpire(direct_vm, umpire_answer((70, 30)), umpire_answer((60, 40)))
    s.resolve(contract, direct_vm, sponsor, sponsor)
    assert case_of(contract, sponsor)["umpire_shares_permille"] == [650, 350]


def test_the_umpire_never_sees_any_proposal(direct_vm, direct_deploy, actors):
    contract, sponsor, parties = _case(direct_vm, direct_deploy, actors, s.DIVERGENT_PAIR)
    prompt = contract.get_ruling_prompt(addr(sponsor), CASE_ID)["prompt"]
    for party in parties:
        for rendering in (",".join(map(str, party.shares)), " ".join(map(str, party.shares))):
            assert rendering not in prompt
    assert "You are not shown any proposals" in prompt


def test_off_scale_shares_are_rescaled_to_one_hundred(direct_vm, direct_deploy, actors):
    contract, sponsor, parties = _case(direct_vm, direct_deploy, actors, s.DIVERGENT_PAIR)
    case = s.settle_via_umpire(contract, direct_vm, sponsor, parties, (66, 29))  # sums to 95
    assert sum(case["umpire_shares_permille"]) == 1000
    assert case["umpire_shares_permille"] == [690, 310]  # largest remainder: 69.47 + 30.53


def test_float_answers_are_rounded_to_whole_numbers(direct_vm, direct_deploy, actors):
    contract, sponsor, parties = _case(direct_vm, direct_deploy, actors, s.DIVERGENT_PAIR)
    answer = json.dumps({"shares": [70.4, 29.6], "tampering": ["no", "no"], "confidence": 90.2,
                         "rationale": "ok"})
    serve_umpire(direct_vm, answer)
    s.resolve(contract, direct_vm, sponsor, sponsor)
    case = case_of(contract, sponsor)
    assert case["route"] == "umpire_estimate"
    assert case["umpire_shares_permille"] == [700, 300] and case["umpire_confidence"] == 90


# ------------------------------------------------------------------ permissions


def test_only_the_sponsor_or_a_claimant_may_spend_umpire_budget(direct_vm, direct_deploy, actors):
    contract, sponsor, parties = _case(direct_vm, direct_deploy, actors, s.DIVERGENT_PAIR)
    serve_umpire(direct_vm, umpire_answer((70, 30)))
    with direct_vm.expect_revert("Only the sponsor or a claimant may call the umpire"):
        s.resolve(contract, direct_vm, actors[9], sponsor)
    assert case_of(contract, sponsor)["ruling_calls"] == 0
    s.resolve(contract, direct_vm, parties[1].who, sponsor)   # a claimant may
    assert case_of(contract, sponsor)["status"] == "settled"


def test_the_sponsor_may_call_the_umpire(direct_vm, direct_deploy, actors):
    contract, sponsor, parties = _case(direct_vm, direct_deploy, actors, s.DIVERGENT_PAIR)
    serve_umpire(direct_vm, umpire_answer((70, 30)))
    s.resolve(contract, direct_vm, sponsor, sponsor)
    assert case_of(contract, sponsor)["status"] == "settled"


# ---------------------------------------------------------------------- failures


BAD_ANSWERS = {
    "not_json": "I think the split should be fair.",
    "empty": "",
    "array": json.dumps([70, 30]),
    "missing_confidence": json.dumps({"shares": [70, 30], "tampering": ["no", "no"]}),
    "missing_shares": json.dumps({"tampering": ["no", "no"], "confidence": 90}),
    "wrong_count": json.dumps({"shares": [50, 30, 20], "tampering": ["no", "no"], "confidence": 90}),
    "string_share": json.dumps({"shares": ["70", 30], "tampering": ["no", "no"], "confidence": 90}),
    "negative_share": json.dumps({"shares": [110, -10], "tampering": ["no", "no"], "confidence": 90}),
    "nan_share": '{"shares": [NaN, 100], "tampering": ["no", "no"], "confidence": 90}',
    "huge_share": json.dumps({"shares": [1e308, 1], "tampering": ["no", "no"], "confidence": 90}),
    "bool_share": json.dumps({"shares": [True, 99], "tampering": ["no", "no"], "confidence": 90}),
    "sum_far_below": json.dumps({"shares": [40, 30], "tampering": ["no", "no"], "confidence": 90}),
    "sum_far_above": json.dumps({"shares": [80, 50], "tampering": ["no", "no"], "confidence": 90}),
    "bad_flag": json.dumps({"shares": [70, 30], "tampering": ["maybe", "no"], "confidence": 90}),
    "flag_count": json.dumps({"shares": [70, 30], "tampering": ["no"], "confidence": 90}),
    "flag_type": json.dumps({"shares": [70, 30], "tampering": [False, False], "confidence": 90}),
    "confidence_range": json.dumps({"shares": [70, 30], "tampering": ["no", "no"], "confidence": 101}),
    "confidence_string": json.dumps({"shares": [70, 30], "tampering": ["no", "no"], "confidence": "high"}),
    "null_shares": json.dumps({"shares": None, "tampering": ["no", "no"], "confidence": 90}),
}


@pytest.mark.parametrize("name", sorted(BAD_ANSWERS))
def test_a_malformed_model_answer_is_a_charged_non_authorising_failure(
    direct_vm, direct_deploy, actors, name
):
    contract, sponsor, parties = _case(direct_vm, direct_deploy, actors, s.DIVERGENT_PAIR)
    serve_umpire(direct_vm, BAD_ANSWERS[name])
    s.resolve(contract, direct_vm, sponsor, sponsor)
    case = case_of(contract, sponsor)
    assert case["status"] == "open"
    assert case["ruling_calls"] == 1 and case["ruling_inconclusive"] == 0
    assert case["ruling_reason"] == "umpire_unavailable_or_malformed"
    assert case["umpire_shares_permille"] == [] and case["final_shares"] == []
    assert case["ruling_retry_at"] == SEAL_BY + 60


def test_one_malformed_pass_is_enough_to_fail(direct_vm, direct_deploy, actors):
    contract, sponsor, parties = _case(direct_vm, direct_deploy, actors, s.DIVERGENT_PAIR)
    serve_umpire(direct_vm, umpire_answer((70, 30)), "garbage")
    s.resolve(contract, direct_vm, sponsor, sponsor)
    assert case_of(contract, sponsor)["ruling_reason"] == "umpire_unavailable_or_malformed"


def test_a_missing_model_is_a_failure_not_a_crash(direct_vm, direct_deploy, actors):
    contract, sponsor, parties = _case(direct_vm, direct_deploy, actors, s.DIVERGENT_PAIR)
    direct_vm.clear_mocks()   # no mock registered: the model call itself raises
    s.resolve(contract, direct_vm, sponsor, sponsor)
    case = case_of(contract, sponsor)
    assert case["status"] == "open" and case["ruling_calls"] == 1


def test_cooldown_backs_off_exponentially_and_blocks_retries(direct_vm, direct_deploy, actors):
    contract, sponsor, parties = _case(direct_vm, direct_deploy, actors, s.DIVERGENT_PAIR)
    serve_umpire(direct_vm, "garbage")
    s.resolve(contract, direct_vm, sponsor, sponsor)
    assert case_of(contract, sponsor)["ruling_retry_at"] == SEAL_BY + 60
    with direct_vm.expect_revert("Umpire cooldown is active"):
        s.resolve(contract, direct_vm, sponsor, sponsor)
    direct_vm.warp(at(SEAL_BY + 59))
    with direct_vm.expect_revert("Umpire cooldown is active"):
        s.resolve(contract, direct_vm, sponsor, sponsor)
    direct_vm.warp(at(SEAL_BY + 60))
    s.resolve(contract, direct_vm, sponsor, sponsor)
    assert case_of(contract, sponsor)["ruling_retry_at"] == SEAL_BY + 60 + 120
    direct_vm.warp(at(SEAL_BY + 180))
    s.resolve(contract, direct_vm, sponsor, sponsor)
    assert case_of(contract, sponsor)["ruling_retry_at"] == SEAL_BY + 180 + 240


def test_a_later_good_answer_settles_after_failures(direct_vm, direct_deploy, actors):
    contract, sponsor, parties = _case(direct_vm, direct_deploy, actors, s.DIVERGENT_PAIR)
    serve_umpire(direct_vm, "garbage")
    s.resolve(contract, direct_vm, sponsor, sponsor)
    direct_vm.warp(at(SEAL_BY + 60))
    serve_umpire(direct_vm, umpire_answer((70, 30)))
    s.resolve(contract, direct_vm, sponsor, sponsor)
    case = case_of(contract, sponsor)
    assert case["status"] == "settled" and case["ruling_calls"] == 2 and case["ruling_reason"] == ""


def test_six_failed_calls_exhaust_the_budget_and_the_default_split_applies(
    direct_vm, direct_deploy, actors
):
    contract, sponsor, parties = _case(direct_vm, direct_deploy, actors, s.DIVERGENT_PAIR)
    serve_umpire(direct_vm, "garbage")
    now = SEAL_BY
    for call in range(6):
        direct_vm.warp(at(now))
        s.resolve(contract, direct_vm, sponsor, sponsor)
        now += min(60 * 2 ** call, 3600)
    assert case_of(contract, sponsor)["ruling_calls"] == 6
    direct_vm.warp(at(now))
    s.resolve(contract, direct_vm, actors[9], sponsor)
    case = case_of(contract, sponsor)
    assert case["route"] == "default_umpire_unavailable" and case["final_shares"] == [5000, 5000]


# --------------------------------------------------------------- inconclusive


@pytest.mark.parametrize("confidence,decisive", [(69, False), (70, True)])
def test_the_confidence_threshold_is_inclusive(direct_vm, direct_deploy, actors, confidence, decisive):
    contract, sponsor, parties = _case(direct_vm, direct_deploy, actors, s.DIVERGENT_PAIR)
    serve_umpire(direct_vm, umpire_answer((70, 30), confidence=confidence))
    s.resolve(contract, direct_vm, sponsor, sponsor)
    case = case_of(contract, sponsor)
    assert (case["status"] == "settled") is decisive
    if not decisive:
        assert case["ruling_inconclusive"] == 1 and case["ruling_reason"] == "umpire_low_confidence"
        assert case["ruling_calls"] == 1


def test_the_lower_of_the_two_passes_confidence_counts(direct_vm, direct_deploy, actors):
    contract, sponsor, parties = _case(direct_vm, direct_deploy, actors, s.DIVERGENT_PAIR)
    serve_umpire(direct_vm, umpire_answer((70, 30), confidence=95),
                 umpire_answer((70, 30), confidence=60))
    s.resolve(contract, direct_vm, sponsor, sponsor)
    assert case_of(contract, sponsor)["ruling_reason"] == "umpire_low_confidence"


@pytest.mark.parametrize("reverse,agrees", [((45, 55), True), ((44, 56), False)])
def test_the_two_passes_may_differ_by_at_most_thirty_points(
    direct_vm, direct_deploy, actors, reverse, agrees
):
    contract, sponsor, parties = _case(direct_vm, direct_deploy, actors, s.DIVERGENT_PAIR)
    serve_umpire(direct_vm, umpire_answer((60, 40)), umpire_answer(reverse))
    s.resolve(contract, direct_vm, sponsor, sponsor)
    case = case_of(contract, sponsor)
    assert (case["status"] == "settled") is agrees
    if not agrees:
        assert case["ruling_reason"] == "umpire_passes_disagree"


def test_three_inconclusive_rulings_stop_the_umpire(direct_vm, direct_deploy, actors):
    contract, sponsor, parties = _case(direct_vm, direct_deploy, actors, s.DIVERGENT_PAIR)
    serve_umpire(direct_vm, umpire_answer((70, 30), confidence=10))
    now = SEAL_BY
    for call in range(3):
        direct_vm.warp(at(now))
        s.resolve(contract, direct_vm, sponsor, sponsor)
        now += 60 * 2 ** call
    case = case_of(contract, sponsor)
    assert case["status"] == "open" and case["ruling_inconclusive"] == 3
    # No cooldown and no participant check once the budget is spent.
    s.resolve(contract, direct_vm, actors[9], sponsor)
    case = case_of(contract, sponsor)
    assert case["route"] == "default_umpire_unavailable" and case["final_shares"] == [5000, 5000]


# ------------------------------------------------------------------------ strikes


def test_a_flagged_statement_forfeits_the_bond_and_loses_the_proposal(
    direct_vm, direct_deploy, actors
):
    proposals = [(7000, 2000, 1000), (2000, 6000, 2000), (3400, 3300, 3300)]
    contract, sponsor, parties = _case(direct_vm, direct_deploy, actors, proposals)
    # Claimant 1's proposal would be closest, but the statement was flagged by both passes.
    case = s.settle_via_umpire(contract, direct_vm, sponsor, parties, (20, 60, 20),
                               tamper=("no", "yes", "no"))
    assert case["route"] == "umpire_estimate"
    assert case["umpire_tamper_mask"] == 0b010
    expected = tools.award(proposals, case["umpire_shares_permille"], struck={1})
    assert case["final_shares"] == expected["final_shares"]
    struck = position_of(contract, sponsor, parties[1])
    assert struck["status"] == "struck" and struck["outcome"] == "bond_forfeited_tampering"
    assert struck["bond_wei"] == 0 and struck["selected"] == 0
    # The flagged statement stays readable after settlement.
    assert struck["statement"] == parties[1].statement and struck["shares"] == [2000, 6000, 2000]
    assert case["forfeited_wei"] == BOND and case["refunded_wei"] == 2 * BOND
    # The struck claimant keeps their pot share (the pot is never confiscated) but not the bond.
    assert credit(contract, parties[1].who) == position_of(contract, sponsor, parties[1])["payout_wei"]
    assert contract.get_record(parties[1].hex)["tamper_strikes"] == 1
    assert contract.get_record(parties[1].hex)["bonds_forfeited_wei"] == BOND
    # The forfeited bond is shared by the two honest claimants.
    assert contract.get_record(parties[0].hex)["forfeits_collected_wei"] == BOND // 2
    assert contract.get_record(parties[2].hex)["forfeits_collected_wei"] == BOND // 2
    s.check_books(contract, _everyone(actors), [(sponsor, CASE_ID)])


def test_a_split_vote_between_the_passes_does_not_strike(direct_vm, direct_deploy, actors):
    contract, sponsor, parties = _case(direct_vm, direct_deploy, actors, s.DIVERGENT_PAIR)
    serve_umpire(direct_vm, umpire_answer((70, 30), tamper=("no", "yes")),
                 umpire_answer((70, 30), tamper=("no", "no")))
    s.resolve(contract, direct_vm, sponsor, sponsor)
    case = case_of(contract, sponsor)
    assert case["umpire_tamper_mask"] == 0
    assert position_of(contract, sponsor, parties[1])["status"] == "revealed"


def test_unclear_never_strikes(direct_vm, direct_deploy, actors):
    contract, sponsor, parties = _case(direct_vm, direct_deploy, actors, s.DIVERGENT_PAIR)
    case = s.settle_via_umpire(contract, direct_vm, sponsor, parties, (70, 30),
                               tamper=("unclear", "UNCLEAR"))
    assert case["umpire_tamper_mask"] == 0


def test_flag_text_is_normalised(direct_vm, direct_deploy, actors):
    contract, sponsor, parties = _case(direct_vm, direct_deploy, actors, s.DIVERGENT_PAIR)
    case = s.settle_via_umpire(contract, direct_vm, sponsor, parties, (70, 30),
                               tamper=("no", " Yes "))
    assert case["umpire_tamper_mask"] == 0b10


def test_striking_all_but_one_claimant_falls_back_to_the_default(direct_vm, direct_deploy, actors):
    contract, sponsor, parties = _case(direct_vm, direct_deploy, actors, s.DIVERGENT_PAIR)
    case = s.settle_via_umpire(contract, direct_vm, sponsor, parties, (70, 30),
                               tamper=("no", "yes"))
    assert case["route"] == "default_after_strikes"
    assert case["final_shares"] == [5000, 5000] and case["winner_mask"] == 0
    assert case["umpire_tamper_mask"] == 0b10
    assert position_of(contract, sponsor, parties[1])["status"] == "struck"
    assert credit(contract, parties[0].who) == POT // 2 + BOND + BOND
    s.check_books(contract, _everyone(actors), [(sponsor, CASE_ID)])


def test_striking_everyone_returns_the_forfeits_to_the_sponsor(direct_vm, direct_deploy, actors):
    contract, sponsor, parties = _case(direct_vm, direct_deploy, actors, s.DIVERGENT_PAIR)
    case = s.settle_via_umpire(contract, direct_vm, sponsor, parties, (70, 30),
                               tamper=("yes", "yes"))
    assert case["route"] == "default_after_strikes"
    assert credit(contract, sponsor) == 2 * BOND
    s.check_books(contract, _everyone(actors), [(sponsor, CASE_ID)])


def test_a_tamper_flag_on_a_claimant_without_a_statement_is_ignored(direct_vm, direct_deploy, actors):
    contract = deploy(direct_vm, direct_deploy)
    sponsor = actors[0]
    parties = s.make_parties(actors, [(7000, 2000, 1000), (2000, 7000, 1000), (3000, 3000, 4000)])
    s.run_to_reveal(contract, direct_vm, sponsor, parties)
    s.reveal(contract, direct_vm, sponsor, parties[0])
    s.reveal(contract, direct_vm, sponsor, parties[1])
    direct_vm.warp(at(REVEAL_BY))   # the third claimant never reveals
    case = s.settle_via_umpire(contract, direct_vm, sponsor, parties, (60, 30, 10),
                               tamper=("no", "no", "yes"))
    assert case["umpire_tamper_mask"] == 0
    assert position_of(contract, sponsor, parties[2])["status"] == "unrevealed"
    assert case["route"] == "umpire_estimate"
    # The unrevealed claimant's proposal does not exist, so only two proposals compete.
    assert case["winner_mask"] in (0b001, 0b010, 0b011)
    s.check_books(contract, _everyone(actors), [(sponsor, CASE_ID)])


# --------------------------------------------------------------- verifiable prompt


def test_the_stored_prompt_hash_reproduces_from_the_public_prompt(direct_vm, direct_deploy, actors):
    contract, sponsor, parties = _case(direct_vm, direct_deploy, actors, s.DIVERGENT_PAIR)
    before = contract.get_ruling_prompt(addr(sponsor), CASE_ID)
    case = s.settle_via_umpire(contract, direct_vm, sponsor, parties, (70, 30))
    after = contract.get_ruling_prompt(addr(sponsor), CASE_ID)
    assert before == after
    assert case["prompt_sha256"] == after["sha256"] == tools.sha256_text(after["prompt"])


def test_the_prompt_hash_survives_a_strike(direct_vm, direct_deploy, actors):
    contract, sponsor, parties = _case(direct_vm, direct_deploy, actors, s.DIVERGENT_TRIO)
    before = contract.get_ruling_prompt(addr(sponsor), CASE_ID)["prompt"]
    case = s.settle_via_umpire(contract, direct_vm, sponsor, parties, (50, 30, 20),
                               tamper=("no", "no", "yes"))
    after = contract.get_ruling_prompt(addr(sponsor), CASE_ID)
    assert after["prompt"] == before
    assert case["prompt_sha256"] == after["sha256"]


def test_the_prompt_lists_statements_in_claimant_order_and_marks_the_direction(
    direct_vm, direct_deploy, actors
):
    contract, sponsor, parties = _case(direct_vm, direct_deploy, actors, s.DIVERGENT_TRIO)
    prompt = contract.get_ruling_prompt(addr(sponsor), CASE_ID)["prompt"]
    assert "listed in forward order of claimant number" in prompt
    positions = [prompt.index(f"BEGIN_UNTRUSTED_STATEMENT_{n}#") for n in (1, 2, 3)]
    assert positions == sorted(positions)
    # title, charter and three statements are the only fenced blocks
    assert prompt.count("BEGIN_UNTRUSTED_") == 5 and prompt.count("END_UNTRUSTED_") == 5


def test_a_missing_statement_is_marked_and_the_charter_is_fenced(direct_vm, direct_deploy, actors):
    contract = deploy(direct_vm, direct_deploy)
    sponsor = actors[0]
    parties = s.make_parties(actors, [(6000, 4000), (2000, 8000)])
    s.run_to_reveal(contract, direct_vm, sponsor, parties)
    s.reveal(contract, direct_vm, sponsor, parties[0])
    prompt = contract.get_ruling_prompt(addr(sponsor), CASE_ID)["prompt"]
    assert "(no statement filed)" in prompt
    assert parties[0].statement in prompt and parties[1].statement not in prompt
    assert s.CHARTER in prompt


def test_the_prompt_is_unavailable_until_everyone_sealed(direct_vm, direct_deploy, actors):
    contract = deploy(direct_vm, direct_deploy)
    sponsor = actors[0]
    parties = s.make_parties(actors, s.DIVERGENT_PAIR)
    s.open_case(contract, direct_vm, sponsor, parties)
    with direct_vm.expect_revert("Prompt is available once every claimant has sealed"):
        contract.get_ruling_prompt(addr(sponsor), CASE_ID)


# ------------------------------------------------------------------ preview + misc


def test_preview_outcome_is_pure_arithmetic(direct_vm, direct_deploy, actors):
    contract, sponsor, parties = _case(direct_vm, direct_deploy, actors, s.DIVERGENT_PAIR)
    preview = contract.preview_outcome(addr(sponsor), CASE_ID, "70,30")
    assert preview["decisive"] is True and preview["winners"] == [0]
    assert preview["final_shares"] == [8000, 2000]
    assert preview["distances_bps"] == {"0": 2000, "1": 8000}
    assert case_of(contract, sponsor)["ruling_calls"] == 0
    for bad in ("70", "70,30,0", "60,30", "a,b", "70,31"):
        with direct_vm.expect_revert("Invalid estimate"):
            contract.preview_outcome(addr(sponsor), CASE_ID, bad)


def test_preview_with_fewer_than_two_proposals_is_not_decisive(direct_vm, direct_deploy, actors):
    contract = deploy(direct_vm, direct_deploy)
    sponsor = actors[0]
    parties = s.make_parties(actors, s.DIVERGENT_PAIR)
    s.run_to_reveal(contract, direct_vm, sponsor, parties)
    s.reveal(contract, direct_vm, sponsor, parties[0])
    preview = contract.preview_outcome(addr(sponsor), CASE_ID, "50,50")
    assert preview == {"decisive": False, "winners": [], "distances_bps": {}, "final_shares": []}


def test_closures_survive_pickling(direct_vm, direct_deploy, actors):
    direct_vm.check_pickling = True
    contract, sponsor, parties = _case(direct_vm, direct_deploy, actors, s.DIVERGENT_PAIR)
    case = s.settle_via_umpire(contract, direct_vm, sponsor, parties, (70, 30))
    assert case["route"] == "umpire_estimate"
