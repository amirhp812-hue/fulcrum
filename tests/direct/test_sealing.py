"""Sealing, resealing and withdrawing a position."""

import pytest

from tests.direct import support as s
from tests.direct.support import (
    BOND, CASE_ID, NOW_TS, SEAL_BY, addr, at, case_of, credit, deploy, deposit, open_case,
    position_of,
)


@pytest.fixture
def env(direct_vm, direct_deploy, actors):
    contract = deploy(direct_vm, direct_deploy)
    parties = s.make_parties(actors, s.DIVERGENT_TRIO)
    open_case(contract, direct_vm, actors[0], parties)
    direct_vm.warp(at(NOW_TS + 60))
    return contract, actors[0], parties, direct_vm


def test_seal_locks_the_bond_and_records_the_commitment(env):
    contract, sponsor, parties, vm = env
    slot = s.seal(contract, vm, sponsor, parties[1])
    assert slot == 1
    position = position_of(contract, sponsor, parties[1])
    assert position["status"] == "sealed" and position["bond_wei"] == BOND
    assert position["commitment"] == s.seal_of(sponsor, CASE_ID, parties[1])
    assert position["statement"] == "" and position["shares"] == []
    assert case_of(contract, sponsor)["sealed_count"] == 1
    assert credit(contract, parties[1].who) == 0
    assert contract.get_accounting()["total_locked_bonds"] == BOND
    assert contract.get_record(parties[1].hex)["positions_sealed"] == 1


def test_a_sealed_position_reveals_nothing_in_any_view(env):
    contract, sponsor, parties, vm = env
    s.seal(contract, vm, sponsor, parties[0])
    bundle = contract.get_case_bundle(addr(sponsor), CASE_ID)
    assert bundle["positions"][0]["statement"] == "" and bundle["positions"][0]["shares"] == []
    assert bundle["positions"][1] is None
    with vm.expect_revert("Prompt is available once every claimant has sealed"):
        contract.get_ruling_prompt(addr(sponsor), CASE_ID)


def test_seal_needs_a_full_bond_of_available_credit(env):
    contract, sponsor, parties, vm = env
    deposit(contract, vm, parties[0].who, BOND - 1)
    vm.sender = parties[0].who
    with vm.expect_revert("Insufficient available credit"):
        contract.seal_position(addr(sponsor), CASE_ID, s.seal_of(sponsor, CASE_ID, parties[0]))
    assert credit(contract, parties[0].who) == BOND - 1


def test_only_listed_claimants_can_seal(env, actors):
    contract, sponsor, parties, vm = env
    stranger = s.Party("zed", actors[8], (5000, 5000, 0))
    deposit(contract, vm, stranger.who, BOND)
    vm.sender = stranger.who
    with vm.expect_revert("Not a claimant of this case"):
        contract.seal_position(addr(sponsor), CASE_ID, s.seal_of(sponsor, CASE_ID, parties[0]))
    vm.sender = sponsor
    with vm.expect_revert("Not a claimant of this case"):
        contract.seal_position(addr(sponsor), CASE_ID, s.seal_of(sponsor, CASE_ID, parties[0]))


def test_a_claimant_can_only_seal_once(env):
    contract, sponsor, parties, vm = env
    s.seal(contract, vm, sponsor, parties[0])
    with vm.expect_revert("already sealed"):
        s.seal(contract, vm, sponsor, parties[0])


@pytest.mark.parametrize("bad", ["", "0x12", "12" * 32, "0x" + "g" * 64, "0x" + "a" * 65])
def test_commitment_must_be_a_sha256_hex(env, bad):
    contract, sponsor, parties, vm = env
    deposit(contract, vm, parties[0].who, BOND)
    vm.sender = parties[0].who
    with vm.expect_revert("Invalid SHA-256"):
        contract.seal_position(addr(sponsor), CASE_ID, bad)


def test_uppercase_commitment_is_normalised(env):
    contract, sponsor, parties, vm = env
    commitment = s.seal_of(sponsor, CASE_ID, parties[0])
    deposit(contract, vm, parties[0].who, BOND)
    vm.sender = parties[0].who
    contract.seal_position(addr(sponsor), CASE_ID, "0x" + commitment[2:].upper())
    assert position_of(contract, sponsor, parties[0])["commitment"] == commitment


def test_sealing_closes_exactly_at_the_deadline(env):
    contract, sponsor, parties, vm = env
    vm.warp(at(SEAL_BY - 1))
    s.seal(contract, vm, sponsor, parties[0])
    vm.warp(at(SEAL_BY))
    with vm.expect_revert("Sealing is closed"):
        s.seal(contract, vm, sponsor, parties[1])


def test_sealing_is_closed_for_cancelled_cases(env):
    contract, sponsor, parties, vm = env
    vm.sender = sponsor
    contract.cancel_case(CASE_ID)
    with vm.expect_revert("Sealing is closed"):
        s.seal(contract, vm, sponsor, parties[0])


def test_reseal_replaces_the_commitment_and_keeps_the_bond_and_slot(env):
    contract, sponsor, parties, vm = env
    s.seal(contract, vm, sponsor, parties[2])
    new = s.seal_of(sponsor, CASE_ID, parties[2], shares=(1000, 1000, 8000))
    vm.sender = parties[2].who
    contract.reseal_position(addr(sponsor), CASE_ID, new)
    position = position_of(contract, sponsor, parties[2])
    assert position["commitment"] == new and position["reseals"] == 1
    assert position["slot"] == 2 and position["bond_wei"] == BOND
    assert contract.get_accounting()["total_locked_bonds"] == BOND
    assert case_of(contract, sponsor)["sealed_count"] == 1


def test_reseal_rules(env):
    contract, sponsor, parties, vm = env
    vm.sender = parties[0].who
    with vm.expect_revert("No sealed position to replace"):
        contract.reseal_position(addr(sponsor), CASE_ID, s.seal_of(sponsor, CASE_ID, parties[0]))
    s.seal(contract, vm, sponsor, parties[0])
    vm.sender = parties[0].who
    with vm.expect_revert("Commitment unchanged"):
        contract.reseal_position(addr(sponsor), CASE_ID, s.seal_of(sponsor, CASE_ID, parties[0]))
    for index in range(3):
        contract.reseal_position(addr(sponsor), CASE_ID,
                                 s.seal_of(sponsor, CASE_ID, parties[0], salt=f"{index}" * 20))
    with vm.expect_revert("Reseal limit reached"):
        contract.reseal_position(addr(sponsor), CASE_ID,
                                 s.seal_of(sponsor, CASE_ID, parties[0], salt="9" * 20))
    assert position_of(contract, sponsor, parties[0])["reseals"] == 3


def test_reseal_is_closed_at_the_deadline_and_to_other_claimants(env):
    contract, sponsor, parties, vm = env
    s.seal(contract, vm, sponsor, parties[0])
    vm.sender = parties[1].who
    with vm.expect_revert("No sealed position to replace"):
        contract.reseal_position(addr(sponsor), CASE_ID, s.seal_of(sponsor, CASE_ID, parties[1]))
    vm.warp(at(SEAL_BY))
    vm.sender = parties[0].who
    with vm.expect_revert("Sealing is closed"):
        contract.reseal_position(addr(sponsor), CASE_ID,
                                 s.seal_of(sponsor, CASE_ID, parties[0], salt="x" * 20))


def test_withdraw_refunds_the_bond_and_is_final(env):
    contract, sponsor, parties, vm = env
    s.seal(contract, vm, sponsor, parties[0])
    vm.sender = parties[0].who
    contract.withdraw_position(addr(sponsor), CASE_ID)
    position = position_of(contract, sponsor, parties[0])
    assert position["status"] == "withdrawn" and position["bond_wei"] == 0
    assert credit(contract, parties[0].who) == BOND
    assert case_of(contract, sponsor)["sealed_count"] == 0
    assert contract.get_accounting()["total_locked_bonds"] == 0
    assert contract.get_record(parties[0].hex)["positions_withdrawn"] == 1
    with vm.expect_revert("No sealed position to withdraw"):
        contract.withdraw_position(addr(sponsor), CASE_ID)
    with vm.expect_revert("already sealed"):
        s.seal(contract, vm, sponsor, parties[0], topup=False)
    with vm.expect_revert("No sealed position to replace"):
        contract.reseal_position(addr(sponsor), CASE_ID, s.seal_of(sponsor, CASE_ID, parties[0]))
    s.check_books(contract, actors_of(parties, sponsor), [(sponsor, CASE_ID)])


def actors_of(parties, sponsor):
    return [sponsor] + [party.who for party in parties]


def test_withdraw_is_closed_at_the_deadline_and_for_non_sealed_accounts(env):
    contract, sponsor, parties, vm = env
    vm.sender = parties[0].who
    with vm.expect_revert("No sealed position to withdraw"):
        contract.withdraw_position(addr(sponsor), CASE_ID)
    s.seal(contract, vm, sponsor, parties[0])
    vm.warp(at(SEAL_BY))
    vm.sender = parties[0].who
    with vm.expect_revert("Sealing is closed"):
        contract.withdraw_position(addr(sponsor), CASE_ID)


def test_a_withdrawal_makes_the_case_lapse_instead_of_settle(env):
    contract, sponsor, parties, vm = env
    for party in parties:
        s.seal(contract, vm, sponsor, party)
    vm.sender = parties[1].who
    contract.withdraw_position(addr(sponsor), CASE_ID)
    vm.warp(at(SEAL_BY))
    s.resolve(contract, vm, sponsor, sponsor)
    case = case_of(contract, sponsor)
    assert case["status"] == "lapsed" and case["route"] == "lapsed_incomplete_sealing"
    # Everyone gets everything back; the claimant who withdrew is not a no-show.
    assert credit(contract, sponsor) == s.POT
    for party in parties:
        assert credit(contract, party.who) == BOND
    assert contract.get_record(parties[1].hex)["no_shows"] == 0
    s.check_books(contract, actors_of(parties, sponsor), [(sponsor, CASE_ID)])
