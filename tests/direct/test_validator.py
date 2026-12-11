"""Equivalence rules: what a validator must reproduce to agree with the leader."""

import copy

import pytest

from tests.direct import support as s
from tests.direct.support import case_of, deploy, position_of, serve_umpire, umpire_answer

PAIR = s.DIVERGENT_PAIR
CLOSE_PAIR = ((6000, 4000), (4000, 6000))


def _leader(direct_vm, direct_deploy, actors, answer, proposals=PAIR, reverse=None):
    contract = deploy(direct_vm, direct_deploy)
    parties = s.make_parties(actors, proposals)
    s.run_to_resolution(contract, direct_vm, actors[0], parties)
    serve_umpire(direct_vm, answer, reverse)
    s.resolve(contract, direct_vm, actors[0], actors[0])
    return contract


def _validator_sees(direct_vm, forward, reverse=None):
    direct_vm.clear_mocks()
    if forward is not None:
        serve_umpire(direct_vm, forward, reverse)


def _estimate(shares=(70, 30), tamper=None, confidence=90, rationale="Evidence-weighted."):
    return umpire_answer(shares, tamper, confidence, rationale)


# ----------------------------------------------------------------- agreement


def test_the_same_estimate_with_different_prose_and_confidence_agrees(direct_vm, direct_deploy, actors):
    _leader(direct_vm, direct_deploy, actors, _estimate())
    _validator_sees(direct_vm, _estimate(confidence=78, rationale="Different words entirely."))
    assert direct_vm.run_validator() is True


def test_a_nearby_estimate_that_picks_the_same_proposal_agrees(direct_vm, direct_deploy, actors):
    _leader(direct_vm, direct_deploy, actors, _estimate((70, 30)))
    _validator_sees(direct_vm, _estimate((60, 40)))
    assert direct_vm.run_validator() is True


def test_a_distant_estimate_disagrees(direct_vm, direct_deploy, actors):
    _leader(direct_vm, direct_deploy, actors, _estimate((70, 30)))
    _validator_sees(direct_vm, _estimate((40, 60)))
    assert direct_vm.run_validator() is False


def test_close_estimates_that_pick_disjoint_proposals_disagree(direct_vm, direct_deploy, actors):
    _leader(direct_vm, direct_deploy, actors, _estimate((52, 48)), proposals=CLOSE_PAIR)
    _validator_sees(direct_vm, _estimate((48, 52)))
    assert direct_vm.run_validator() is False


def test_a_winner_set_that_merely_overlaps_the_leaders_disagrees(direct_vm, direct_deploy, actors):
    # Leader's winners: {0}, paid at proposal 0. A validator whose estimate is a dead heat would
    # pay the average of both proposals instead, so the ruling must not be confirmed.
    _leader(direct_vm, direct_deploy, actors, _estimate((52, 48)), proposals=CLOSE_PAIR)
    _validator_sees(direct_vm, _estimate((50, 50)))
    assert direct_vm.run_validator() is False


def test_one_point_across_the_award_margin_disagrees(direct_vm, direct_deploy, actors):
    # (52,48): proposal 0 is 800 bps ahead of proposal 1 (> margin), so it wins alone.
    # (51,49): the gap is 400 bps (within the margin), so both win and share the pot.
    _leader(direct_vm, direct_deploy, actors, _estimate((52, 48)), proposals=CLOSE_PAIR)
    _validator_sees(direct_vm, _estimate((51, 49)))
    assert direct_vm.run_validator() is False
    # Two estimates on the same side of the margin agree, however they are worded.
    _validator_sees(direct_vm, _estimate((53, 47)))
    assert direct_vm.run_validator() is True


def test_far_apart_estimates_that_imply_the_same_outcome_agree(direct_vm, direct_deploy, actors):
    # There is no numeric tolerance in the consensus rule: what must be identical is the outcome
    # (kind, struck statements, winning proposals), because that is all that can move value.
    _leader(direct_vm, direct_deploy, actors, _estimate((70, 30)))
    _validator_sees(direct_vm, _estimate((95, 5)))
    assert direct_vm.run_validator() is True


@pytest.mark.parametrize("estimate", [(70, 30), (85, 15), (95, 5)])
def test_every_estimate_a_validator_would_confirm_settles_identically(
        direct_vm, direct_deploy, actors, estimate):
    # The leader's exact numbers differ in every run, yet the settlement is the same to the wei.
    contract = _leader(direct_vm, direct_deploy, actors, _estimate(estimate))
    case = case_of(contract, actors[0])
    assert case["route"] == "umpire_estimate" and case["status"] == "settled"
    assert case["final_shares"] == [8000, 2000] and case["winner_mask"] == 0b01
    assert case["umpire_tamper_mask"] == 0
    parties = s.make_parties(actors, PAIR)
    assert [position_of(contract, actors[0], party)["payout_wei"] for party in parties] == [
        s.POT * 8 // 10, s.POT * 2 // 10]


# --------------------------------------------------------------------- strikes


def test_the_tamper_set_must_match_exactly(direct_vm, direct_deploy, actors):
    _leader(direct_vm, direct_deploy, actors, _estimate(tamper=("no", "yes")))
    _validator_sees(direct_vm, _estimate(tamper=("no", "no")))
    assert direct_vm.run_validator() is False
    _validator_sees(direct_vm, _estimate(tamper=("no", "yes")))
    assert direct_vm.run_validator() is True


def test_a_validator_that_finds_tampering_the_leader_missed_disagrees(
    direct_vm, direct_deploy, actors
):
    _leader(direct_vm, direct_deploy, actors, _estimate(tamper=("no", "no")))
    _validator_sees(direct_vm, _estimate(tamper=("yes", "no")))
    assert direct_vm.run_validator() is False


def test_a_split_vote_on_the_validator_side_is_not_a_strike(direct_vm, direct_deploy, actors):
    _leader(direct_vm, direct_deploy, actors, _estimate(tamper=("no", "yes")))
    _validator_sees(direct_vm, _estimate(tamper=("no", "yes")), _estimate(tamper=("no", "no")))
    assert direct_vm.run_validator() is False


def test_unclear_and_no_are_interchangeable_for_agreement(direct_vm, direct_deploy, actors):
    _leader(direct_vm, direct_deploy, actors, _estimate(tamper=("no", "unclear")))
    _validator_sees(direct_vm, _estimate(tamper=("unclear", "no")))
    assert direct_vm.run_validator() is True


def test_agreement_when_the_same_claimant_is_struck(direct_vm, direct_deploy, actors):
    _leader(direct_vm, direct_deploy, actors, _estimate(tamper=("no", "yes")))
    _validator_sees(direct_vm, _estimate((65, 35), tamper=("no", "yes")))
    assert direct_vm.run_validator() is True


# ----------------------------------------------------------- other result kinds


def test_an_estimate_is_never_confirmed_by_an_inconclusive_validator(direct_vm, direct_deploy, actors):
    _leader(direct_vm, direct_deploy, actors, _estimate())
    _validator_sees(direct_vm, _estimate(confidence=50))
    assert direct_vm.run_validator() is False


def test_an_estimate_is_never_confirmed_by_a_validator_whose_passes_disagree(
    direct_vm, direct_deploy, actors
):
    _leader(direct_vm, direct_deploy, actors, _estimate())
    _validator_sees(direct_vm, _estimate((80, 20)), _estimate((20, 80)))
    assert direct_vm.run_validator() is False


@pytest.mark.parametrize("garbage", ["not json", "", "[]", '{"shares": [1]}'])
def test_an_estimate_is_never_confirmed_by_a_validator_with_a_broken_model(
    direct_vm, direct_deploy, actors, garbage
):
    _leader(direct_vm, direct_deploy, actors, _estimate())
    _validator_sees(direct_vm, garbage)
    assert direct_vm.run_validator() is False


def test_a_broken_second_pass_on_the_validator_disagrees(direct_vm, direct_deploy, actors):
    _leader(direct_vm, direct_deploy, actors, _estimate())
    _validator_sees(direct_vm, _estimate(), "garbage")
    assert direct_vm.run_validator() is False


def test_an_unreachable_model_on_the_validator_disagrees(direct_vm, direct_deploy, actors):
    _leader(direct_vm, direct_deploy, actors, _estimate())
    _validator_sees(direct_vm, None)
    assert direct_vm.run_validator() is False


def test_inconclusive_leaders_agree_with_any_inconclusive_validator(direct_vm, direct_deploy, actors):
    _leader(direct_vm, direct_deploy, actors, _estimate(confidence=10))
    _validator_sees(direct_vm, _estimate((80, 20)), _estimate((20, 80)))   # a different reason
    assert direct_vm.run_validator() is True


def test_inconclusive_leaders_never_agree_with_a_decisive_validator(direct_vm, direct_deploy, actors):
    _leader(direct_vm, direct_deploy, actors, _estimate(confidence=10))
    _validator_sees(direct_vm, _estimate())
    assert direct_vm.run_validator() is False


def test_failed_leaders_agree_with_failed_validators_only(direct_vm, direct_deploy, actors):
    _leader(direct_vm, direct_deploy, actors, "garbage")
    _validator_sees(direct_vm, "other garbage")
    assert direct_vm.run_validator() is True
    _validator_sees(direct_vm, _estimate())
    assert direct_vm.run_validator() is False
    _validator_sees(direct_vm, _estimate(confidence=10))
    assert direct_vm.run_validator() is False


# --------------------------------------------------------- malformed leader output

GOOD = {
    "kind": "estimate", "shares_pm": [700, 300], "tamper": ["no", "no"], "confidence": 90,
    "pass_gap": 0, "rationale": "Evidence-weighted.",
}


def _mutated(**changes):
    value = copy.deepcopy(GOOD)
    for key, new in changes.items():
        if new is KeyError:
            del value[key]
        else:
            value[key] = new
    return value


MALFORMED = {
    "string": "estimate",
    "none": None,
    "list": [GOOD],
    "unknown_kind": _mutated(kind="verdict"),
    "missing_kind": _mutated(kind=KeyError),
    "sum_not_1000": _mutated(shares_pm=[700, 301]),
    "short_shares": _mutated(shares_pm=[1000]),
    "long_shares": _mutated(shares_pm=[500, 300, 200]),
    "negative_share": _mutated(shares_pm=[1100, -100]),
    "float_share": _mutated(shares_pm=[700.0, 300.0]),
    "bool_share": _mutated(shares_pm=[True, 999]),
    "string_share": _mutated(shares_pm=["700", 300]),
    "bad_flag": _mutated(tamper=["no", "maybe"]),
    "short_flags": _mutated(tamper=["no"]),
    "flag_not_str": _mutated(tamper=[0, 1]),
    "missing_flags": _mutated(tamper=KeyError),
    "low_confidence_estimate": _mutated(confidence=69),
    "float_confidence": _mutated(confidence=90.0),
    "confidence_out_of_range": _mutated(confidence=101),
    "pass_gap_too_wide": _mutated(pass_gap=31),
    "missing_pass_gap": _mutated(pass_gap=KeyError),
    "float_pass_gap": _mutated(pass_gap=1.0),
    "missing_rationale": _mutated(rationale=KeyError),
    "long_rationale": _mutated(rationale="x" * 301),
    "rationale_not_str": _mutated(rationale=5),
    "failure_without_reason": {"kind": "failure"},
    "failure_empty_reason": {"kind": "failure", "reason": ""},
    "failure_long_reason": {"kind": "failure", "reason": "x" * 65},
    "failure_unknown_reason": {"kind": "failure", "reason": "the model was rude"},
    "inconclusive_unknown_reason": {"kind": "inconclusive", "reason": "because"},
    "inconclusive_without_reason": {"kind": "inconclusive"},
}


def test_the_well_formed_control_result_is_accepted(direct_vm, direct_deploy, actors):
    _leader(direct_vm, direct_deploy, actors, _estimate())
    _validator_sees(direct_vm, _estimate())
    assert direct_vm.run_validator(leader_result=copy.deepcopy(GOOD)) is True


@pytest.mark.parametrize("name", sorted(MALFORMED))
def test_a_malformed_leader_result_is_never_confirmed(direct_vm, direct_deploy, actors, name):
    _leader(direct_vm, direct_deploy, actors, _estimate())
    _validator_sees(direct_vm, _estimate())
    assert direct_vm.run_validator(leader_result=copy.deepcopy(MALFORMED[name])) is False


def test_a_leader_that_raised_is_never_confirmed(direct_vm, direct_deploy, actors):
    _leader(direct_vm, direct_deploy, actors, _estimate())
    _validator_sees(direct_vm, _estimate())
    assert direct_vm.run_validator(leader_error=RuntimeError("leader crashed")) is False


def test_an_extra_key_in_the_leader_result_cannot_smuggle_data(direct_vm, direct_deploy, actors):
    # Unknown keys are ignored by every rule; they carry no authority and are never stored.
    _leader(direct_vm, direct_deploy, actors, _estimate())
    _validator_sees(direct_vm, _estimate())
    smuggled = dict(GOOD, final_shares=[10000, 0])
    assert direct_vm.run_validator(leader_result=smuggled) is True
