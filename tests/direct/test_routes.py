"""The deterministic routes: peaceful, lapse and the two default routes."""

import pytest

from scripts import fulcrum_tools as tools
from tests.direct import support as s
from tests.direct.support import (
    BOND, CASE_ID, NOW_TS, POT, REVEAL_BY, RULE_BY, SEAL_BY, addr, at, case_of, credit, deploy,
    open_case, position_of,
)


def _everyone(actors, parties):
    return [actors[0]] + [party.who for party in parties]


# ------------------------------------------------------------------ peaceful route


def test_near_agreement_pays_the_average_without_calling_the_model(direct_vm, direct_deploy, actors):
    contract = deploy(direct_vm, direct_deploy)
    sponsor = actors[0]
    parties = s.make_parties(actors, [(5000, 5000), (5400, 4600)])
    s.run_to_resolution(contract, direct_vm, sponsor, parties)
    s.resolve(contract, direct_vm, actors[9], sponsor)  # a stranger may trigger it
    case = case_of(contract, sponsor)
    assert case["status"] == "settled" and case["route"] == "peaceful_agreement"
    assert case["final_shares"] == [5200, 4800]
    assert case["ruling_calls"] == 0 and case["prompt_sha256"] == ""
    assert credit(contract, parties[0].who) == POT * 5200 // 10000 + BOND
    assert credit(contract, parties[1].who) == POT * 4800 // 10000 + BOND
    assert case["refunded_wei"] == 2 * BOND and case["forfeited_wei"] == 0
    s.check_books(contract, _everyone(actors, parties), [(sponsor, CASE_ID)])
    for party in parties:
        record = contract.get_record(party.hex)
        assert record["settled_peacefully"] == 1 and record["settled_by_umpire"] == 0
    assert contract.get_record(addr(sponsor))["cases_settled"] == 1


@pytest.mark.parametrize("proposals,route", [
    (((5000, 5000), (5500, 4500)), "peaceful_agreement"),    # L1 = 1000: inclusive
    (((5000, 5000), (5501, 4499)), "needs_umpire"),          # L1 = 1002
])
def test_peaceful_threshold_is_inclusive(direct_vm, direct_deploy, actors, proposals, route):
    contract = deploy(direct_vm, direct_deploy)
    sponsor = actors[0]
    parties = s.make_parties(actors, proposals)
    s.run_to_resolution(contract, direct_vm, sponsor, parties)
    if route == "peaceful_agreement":
        s.resolve(contract, direct_vm, sponsor, sponsor)
        assert case_of(contract, sponsor)["route"] == route
    else:
        # Not peaceful: the umpire is needed. With no model mock the call is a recorded failure.
        s.resolve(contract, direct_vm, sponsor, sponsor)
        case = case_of(contract, sponsor)
        assert case["status"] == "open" and case["ruling_calls"] == 1


def test_a_single_far_pair_blocks_the_peaceful_route(direct_vm, direct_deploy, actors):
    contract = deploy(direct_vm, direct_deploy)
    sponsor = actors[0]
    parties = s.make_parties(actors, [(5000, 3000, 2000), (5100, 2900, 2000), (2000, 3000, 5000)])
    s.run_to_resolution(contract, direct_vm, sponsor, parties)
    s.resolve(contract, direct_vm, sponsor, sponsor)
    assert case_of(contract, sponsor)["status"] == "open"


def test_average_rounding_keeps_the_split_whole(direct_vm, direct_deploy, actors):
    contract = deploy(direct_vm, direct_deploy)
    sponsor = actors[0]
    proposals = [(3334, 3333, 3333), (3333, 3334, 3333), (3333, 3333, 3334)]
    parties = s.make_parties(actors, proposals)
    s.run_to_resolution(contract, direct_vm, sponsor, parties, pot=3 * 10**15 + 1)
    s.resolve(contract, direct_vm, sponsor, sponsor)
    case = case_of(contract, sponsor)
    assert case["final_shares"] == [3334, 3333, 3333]
    payouts = [position_of(contract, sponsor, party)["payout_wei"] for party in parties]
    assert sum(payouts) == 3 * 10**15 + 1
    # The wei remainder goes to the largest share (first claimant).
    assert payouts == tools.split_pot(3 * 10**15 + 1, [3334, 3333, 3333])
    assert payouts[0] == (3 * 10**15 + 1) * 3334 // 10000 + 1
    s.check_books(contract, _everyone(actors, parties), [(sponsor, CASE_ID)])


def test_resolution_is_available_early_once_everyone_revealed(direct_vm, direct_deploy, actors):
    contract = deploy(direct_vm, direct_deploy)
    sponsor = actors[0]
    parties = s.make_parties(actors, [(5000, 5000), (5000, 5000)])
    s.run_to_resolution(contract, direct_vm, sponsor, parties)
    s.resolve(contract, direct_vm, sponsor, sponsor)
    assert case_of(contract, sponsor)["settled_at"] == SEAL_BY < REVEAL_BY


def test_resolution_waits_for_the_reveal_window_when_someone_is_missing(direct_vm, direct_deploy, actors):
    contract = deploy(direct_vm, direct_deploy)
    sponsor = actors[0]
    parties = s.make_parties(actors, [(5000, 5000), (5000, 5000)])
    s.run_to_reveal(contract, direct_vm, sponsor, parties)
    s.reveal(contract, direct_vm, sponsor, parties[0])
    with direct_vm.expect_revert("Reveal window has not closed"):
        s.resolve(contract, direct_vm, sponsor, sponsor)
    direct_vm.warp(at(REVEAL_BY))
    s.resolve(contract, direct_vm, sponsor, sponsor)
    assert case_of(contract, sponsor)["route"] == "default_insufficient_proposals"


def test_resolution_cannot_start_before_the_sealing_deadline(direct_vm, direct_deploy, actors):
    contract = deploy(direct_vm, direct_deploy)
    sponsor = actors[0]
    parties = s.make_parties(actors, s.DIVERGENT_PAIR)
    open_case(contract, direct_vm, sponsor, parties)
    direct_vm.warp(at(SEAL_BY - 1))
    with direct_vm.expect_revert("Sealing window has not closed"):
        s.resolve(contract, direct_vm, sponsor, sponsor)


def test_a_settled_case_cannot_be_resolved_again(direct_vm, direct_deploy, actors):
    contract = deploy(direct_vm, direct_deploy)
    sponsor = actors[0]
    parties = s.make_parties(actors, [(5000, 5000), (5000, 5000)])
    s.run_to_resolution(contract, direct_vm, sponsor, parties)
    s.resolve(contract, direct_vm, sponsor, sponsor)
    with direct_vm.expect_revert("Case is not open"):
        s.resolve(contract, direct_vm, sponsor, sponsor)


# ------------------------------------------------------------------------- lapse


def test_incomplete_sealing_lapses_and_returns_everything(direct_vm, direct_deploy, actors):
    contract = deploy(direct_vm, direct_deploy)
    sponsor = actors[0]
    parties = s.make_parties(actors, [(5000, 3000, 2000)] * 3)
    open_case(contract, direct_vm, sponsor, parties)
    direct_vm.warp(at(NOW_TS + 60))
    s.seal(contract, direct_vm, sponsor, parties[0])
    s.seal(contract, direct_vm, sponsor, parties[2])
    direct_vm.warp(at(SEAL_BY))
    s.resolve(contract, direct_vm, actors[9], sponsor)
    case = case_of(contract, sponsor)
    assert case["status"] == "lapsed" and case["route"] == "lapsed_incomplete_sealing"
    assert case["refunded_wei"] == POT + 2 * BOND
    assert credit(contract, sponsor) == POT
    assert credit(contract, parties[0].who) == BOND and credit(contract, parties[2].who) == BOND
    assert credit(contract, parties[1].who) == 0
    assert position_of(contract, sponsor, parties[0])["outcome"] == "lapsed_bond_refunded"
    assert contract.get_record(parties[1].hex)["no_shows"] == 1
    assert contract.get_record(parties[0].hex)["no_shows"] == 0
    assert contract.get_record(addr(sponsor))["cases_lapsed"] == 1
    s.check_books(contract, _everyone(actors, parties), [(sponsor, CASE_ID)])
    with direct_vm.expect_revert("Case is not open"):
        s.resolve(contract, direct_vm, sponsor, sponsor)


def test_a_case_nobody_sealed_lapses_and_returns_the_pot(direct_vm, direct_deploy, actors):
    contract = deploy(direct_vm, direct_deploy)
    sponsor = actors[0]
    parties = s.make_parties(actors, s.DIVERGENT_PAIR)
    open_case(contract, direct_vm, sponsor, parties)
    direct_vm.warp(at(SEAL_BY))
    s.resolve(contract, direct_vm, sponsor, sponsor)
    assert credit(contract, sponsor) == POT
    assert contract.get_record(parties[0].hex)["no_shows"] == 1
    assert contract.get_record(parties[1].hex)["no_shows"] == 1
    s.check_books(contract, _everyone(actors, parties), [(sponsor, CASE_ID)])


# -------------------------------------------------------------- default routes


def test_a_single_revealed_proposal_falls_back_to_the_default_split(direct_vm, direct_deploy, actors):
    contract = deploy(direct_vm, direct_deploy)
    sponsor = actors[0]
    parties = s.make_parties(actors, [(9000, 500, 500), (1000, 8000, 1000), (1000, 1000, 8000)])
    s.run_to_reveal(contract, direct_vm, sponsor, parties)
    s.reveal(contract, direct_vm, sponsor, parties[0])
    direct_vm.warp(at(REVEAL_BY))
    s.resolve(contract, direct_vm, actors[9], sponsor)
    case = case_of(contract, sponsor)
    assert case["route"] == "default_insufficient_proposals"
    assert case["final_shares"] == [3334, 3333, 3333]
    # The only claimant who revealed collects both forfeited bonds on top of the refund.
    assert case["forfeited_wei"] == 2 * BOND and case["refunded_wei"] == BOND
    assert credit(contract, parties[0].who) == POT * 3334 // 10000 + BOND + 2 * BOND
    assert credit(contract, parties[1].who) == POT * 3333 // 10000
    assert credit(contract, parties[2].who) == POT * 3333 // 10000
    assert position_of(contract, sponsor, parties[1])["status"] == "unrevealed"
    assert position_of(contract, sponsor, parties[1])["outcome"] == "bond_forfeited_unrevealed"
    assert contract.get_record(parties[1].hex)["unrevealed"] == 1
    assert contract.get_record(parties[1].hex)["bonds_forfeited_wei"] == BOND
    assert contract.get_record(parties[0].hex)["forfeits_collected_wei"] == 2 * BOND
    s.check_books(contract, _everyone(actors, parties), [(sponsor, CASE_ID)])


def test_when_nobody_reveals_the_sponsor_collects_the_forfeits(direct_vm, direct_deploy, actors):
    contract = deploy(direct_vm, direct_deploy)
    sponsor = actors[0]
    parties = s.make_parties(actors, s.DIVERGENT_PAIR)
    s.run_to_reveal(contract, direct_vm, sponsor, parties)
    direct_vm.warp(at(REVEAL_BY))
    s.resolve(contract, direct_vm, sponsor, sponsor)
    case = case_of(contract, sponsor)
    assert case["route"] == "default_insufficient_proposals"
    assert credit(contract, sponsor) == 2 * BOND
    assert contract.get_record(addr(sponsor))["forfeits_collected_wei"] == 2 * BOND
    for party in parties:
        assert credit(contract, party.who) == POT // 2
    s.check_books(contract, _everyone(actors, parties), [(sponsor, CASE_ID)])


def test_two_agreeing_reveals_settle_peacefully_and_the_missing_one_forfeits(
    direct_vm, direct_deploy, actors
):
    contract = deploy(direct_vm, direct_deploy)
    sponsor = actors[0]
    parties = s.make_parties(actors, [(4000, 4000, 2000), (4200, 3800, 2000), (9000, 500, 500)])
    s.run_to_reveal(contract, direct_vm, sponsor, parties)
    s.reveal(contract, direct_vm, sponsor, parties[0])
    s.reveal(contract, direct_vm, sponsor, parties[1])
    direct_vm.warp(at(REVEAL_BY))
    s.resolve(contract, direct_vm, sponsor, sponsor)
    case = case_of(contract, sponsor)
    assert case["route"] == "peaceful_agreement"
    assert case["final_shares"] == [4100, 3900, 2000]
    # The absent claimant still receives the share the others' average gives them.
    assert credit(contract, parties[2].who) == POT * 2000 // 10000
    assert case["forfeited_wei"] == BOND
    # Both honest revealers split the forfeited bond.
    assert contract.get_record(parties[0].hex)["forfeits_collected_wei"] == BOND // 2
    s.check_books(contract, _everyone(actors, parties), [(sponsor, CASE_ID)])


def test_an_unresolved_dispute_falls_back_to_the_default_after_the_ruling_window(
    direct_vm, direct_deploy, actors
):
    contract = deploy(direct_vm, direct_deploy)
    sponsor = actors[0]
    parties = s.make_parties(actors, s.DIVERGENT_PAIR)
    s.run_to_resolution(contract, direct_vm, sponsor, parties)
    direct_vm.warp(at(RULE_BY - 1))
    s.serve_umpire(direct_vm, "not json at all")
    s.resolve(contract, direct_vm, sponsor, sponsor)   # failure: stays open
    assert case_of(contract, sponsor)["status"] == "open"
    direct_vm.warp(at(RULE_BY))
    s.resolve(contract, direct_vm, actors[9], sponsor)  # anybody can close it now
    case = case_of(contract, sponsor)
    assert case["route"] == "default_umpire_unavailable"
    assert case["final_shares"] == [5000, 5000]
    assert case["ruling_calls"] == 1
    assert contract.get_record(parties[0].hex)["settled_by_default"] == 1
    s.check_books(contract, _everyone(actors, parties), [(sponsor, CASE_ID)])
