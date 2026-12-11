"""Read-only views: pagination, records, bundles and the info document."""

import pytest

from tests.direct import support as s
from tests.direct.support import (
    CASE_ID, NOW_TS, addr, at, case_of, deploy, open_case, position_of,
)


def test_info_describes_the_deployed_rules(direct_vm, direct_deploy):
    contract = deploy(direct_vm, direct_deploy)
    info = contract.get_info()
    assert info["name"] == "Fulcrum" and info["version"] == "1.0.0"
    assert info["min_claimants"] == 2 and info["max_claimants"] == 5
    assert info["near_agreement_bps"] == 1000 and info["award_margin_bps"] == 500
    assert info["minimum_confidence"] == 70 and info["max_pass_gap_percent"] == 30
    assert "estimate_tolerance_permille" not in info
    assert "exact outcome" in info["consensus_rule"] and "no numeric tolerance" in info["consensus_rule"]
    assert "exact_outcome_consensus" in info["features"]
    assert "peaceful_agreement" in info["routes"] and "umpire_estimate" in info["routes"]
    assert info["settlement_model"].startswith("internal pull-payment")


def test_records_are_zero_for_unknown_addresses(direct_vm, direct_deploy, actors):
    contract = deploy(direct_vm, direct_deploy)
    record = contract.get_record(addr(actors[5]))
    assert record["owner"] == addr(actors[5])
    assert all(value == 0 for key, value in record.items() if key != "owner")
    with direct_vm.expect_revert("Invalid owner"):
        contract.get_record("0x12")


def test_list_cases_is_newest_first_and_paged(direct_vm, direct_deploy, actors):
    contract = deploy(direct_vm, direct_deploy)
    parties = s.make_parties(actors, s.DIVERGENT_PAIR)
    for index in range(25):
        open_case(contract, direct_vm, actors[0], parties, f"case-{index:02d}")
    assert contract.get_case_count() == 25
    page = contract.list_cases(0, 10)
    assert [entry["case_id"] for entry in page["entries"]] == [f"case-{i:02d}" for i in range(24, 14, -1)]
    assert page["has_more"] is True and page["total"] == 25 and page["offset"] == 0
    last = contract.list_cases(20, 10)
    assert [entry["case_id"] for entry in last["entries"]] == [f"case-{i:02d}" for i in range(4, -1, -1)]
    assert last["has_more"] is False
    assert len(contract.list_cases(0, 1000)["entries"]) == 20       # the page size is capped
    assert contract.list_cases(100, 5)["entries"] == []
    assert contract.list_cases(0, 0)["entries"] == []
    entry = page["entries"][0]
    assert entry["status"] == "open" and entry["claimant_count"] == 2
    assert entry["sponsor"] == addr(actors[0]) and entry["pot_wei"] == s.POT


def test_the_bundle_shows_every_slot_in_claimant_order(direct_vm, direct_deploy, actors):
    contract = deploy(direct_vm, direct_deploy)
    parties = s.make_parties(actors, s.DIVERGENT_TRIO)
    open_case(contract, direct_vm, actors[0], parties)
    direct_vm.warp(at(NOW_TS + 60))
    s.seal(contract, direct_vm, actors[0], parties[1])
    bundle = contract.get_case_bundle(addr(actors[0]), CASE_ID)
    assert [None if p is None else p["slot"] for p in bundle["positions"]] == [None, 1, None]
    assert bundle["case"]["sealed_count"] == 1 and bundle["case"]["claimants"][1] == parties[1].hex


def test_a_missing_position_is_reported(direct_vm, direct_deploy, actors):
    contract = deploy(direct_vm, direct_deploy)
    parties = s.make_parties(actors, s.DIVERGENT_PAIR)
    open_case(contract, direct_vm, actors[0], parties)
    with direct_vm.expect_revert("Position not found"):
        contract.get_position(addr(actors[0]), CASE_ID, parties[0].hex)
    with direct_vm.expect_revert("Invalid claimant"):
        contract.get_position(addr(actors[0]), CASE_ID, "nobody")


def test_a_settled_case_exposes_its_whole_audit_trail(direct_vm, direct_deploy, actors):
    contract = deploy(direct_vm, direct_deploy)
    parties = s.make_parties(actors, s.DIVERGENT_PAIR)
    s.run_to_resolution(contract, direct_vm, actors[0], parties)
    case = s.settle_via_umpire(contract, direct_vm, actors[0], parties, (70, 30),
                               tamper=("no", "no"))
    assert case["umpire_rationale"] == "Evidence-weighted."
    assert case["prompt_sha256"].startswith("0x") and len(case["prompt_sha256"]) == 66
    for party in parties:
        position = position_of(contract, actors[0], party)
        assert position["statement"] == party.statement and position["shares"] == list(party.shares)
        assert position["revealed_at"] == SEAL_BY_TS
    assert case["settled_at"] == SEAL_BY_TS


SEAL_BY_TS = s.SEAL_BY
