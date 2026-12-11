"""Opening and cancelling cases: every validation and the exact boundaries."""

import pytest

from tests.direct import support as s
from tests.direct.support import (
    BOND, CASE_ID, MIN_BOND, MIN_POT, NOW_TS, POT, REVEAL_BY, SEAL_BY, addr, at, case_of, credit,
    deploy, deposit, open_case,
)


@pytest.fixture
def env(direct_vm, direct_deploy, actors):
    contract = deploy(direct_vm, direct_deploy)
    parties = s.make_parties(actors, s.DIVERGENT_PAIR)
    return contract, actors[0], parties, direct_vm


def _open(env, **overrides):
    contract, sponsor, parties, vm = env
    return open_case(contract, vm, sponsor, overrides.pop("parties", parties), **overrides)


def test_open_locks_the_pot_and_publishes_the_rules(env):
    contract, sponsor, parties, vm = env
    key = _open(env)
    assert key == addr(sponsor) + ":" + CASE_ID
    case = case_of(contract, sponsor)
    assert case["status"] == "open"
    assert case["pot_wei"] == POT and case["bond_wei"] == BOND
    assert case["claimants"] == [party.hex for party in parties]
    assert case["default_shares"] == [5000, 5000]
    assert case["rule_by"] == REVEAL_BY + 3 * 24 * 3600
    assert credit(contract, sponsor) == 0
    accounting = s.check_books(contract, [sponsor], [(sponsor, CASE_ID)])
    assert accounting["total_locked_pots"] == POT
    assert contract.get_record(addr(sponsor))["cases_opened"] == 1
    assert contract.get_record(addr(sponsor))["pot_escrowed_wei"] == POT


def test_open_needs_enough_available_credit(env):
    contract, sponsor, parties, vm = env
    s.deposit(contract, vm, sponsor, POT - 1)
    vm.sender = sponsor
    with vm.expect_revert("Insufficient available credit"):
        _open(env, fund=False)
    assert credit(contract, sponsor) == POT - 1


@pytest.mark.parametrize("pot", [0, MIN_POT - 1])
def test_pot_below_the_minimum_is_rejected(env, pot):
    contract, sponsor, _, vm = env
    deposit(contract, vm, sponsor, POT)
    with vm.expect_revert("Pot below minimum"):
        _open(env, pot=pot, fund=False)


def test_minimum_pot_and_bond_are_accepted(env):
    _open(env, pot=MIN_POT, bond=MIN_BOND)


@pytest.mark.parametrize("bond", [0, MIN_BOND - 1, POT + 1])
def test_bond_outside_the_range_is_rejected(env, bond):
    with env[3].expect_revert("Invalid bond"):
        _open(env, bond=bond)


def test_bond_may_equal_the_pot(env):
    _open(env, bond=POT)


def test_sealing_deadline_boundaries(env):
    vm = env[3]
    with vm.expect_revert("Invalid sealing deadline"):
        _open(env, seal_by=NOW_TS + 119, reveal_by=NOW_TS + 119 + 3600)
    _open(env, case_id="ok-min", seal_by=NOW_TS + 120, reveal_by=NOW_TS + 240, fund=True)
    horizon = NOW_TS + 30 * 24 * 3600
    with vm.expect_revert("Invalid sealing deadline"):
        _open(env, case_id="too-far", seal_by=horizon + 1, reveal_by=horizon + 3600)
    _open(env, case_id="ok-max", seal_by=horizon, reveal_by=horizon + 3600)


def test_reveal_deadline_boundaries(env):
    vm = env[3]
    with vm.expect_revert("Invalid reveal deadline"):
        _open(env, reveal_by=SEAL_BY + 119)
    with vm.expect_revert("Invalid reveal deadline"):
        _open(env, reveal_by=SEAL_BY + 7 * 24 * 3600 + 1)
    _open(env, case_id="a", reveal_by=SEAL_BY + 120)
    _open(env, case_id="b", reveal_by=SEAL_BY + 7 * 24 * 3600)


@pytest.mark.parametrize("case_id", ["", " ", "a b", "-x", ".x", "x" * 65, "é", "a/b", "a:b"])
def test_case_ids_are_restricted(env, case_id):
    with env[3].expect_revert("Invalid case id"):
        _open(env, case_id=case_id)


def test_case_ids_may_use_the_allowed_alphabet(env):
    for index, case_id in enumerate(["A", "a-b_c.d", "x" * 64, "9lives"]):
        _open(env, case_id=case_id, fund=True)
    assert env[0].get_case_count() == 4


def test_duplicate_case_id_per_sponsor_is_rejected_but_other_sponsors_may_reuse_it(env, actors):
    contract, sponsor, parties, vm = env
    _open(env)
    with vm.expect_revert("Duplicate case id"):
        _open(env)
    open_case(contract, vm, actors[7], parties)
    assert contract.get_case_count() == 2


@pytest.mark.parametrize("title", ["", "   ", "x" * 101])
def test_title_bounds(env, title):
    with env[3].expect_revert("Invalid title"):
        _open(env, title=title)


@pytest.mark.parametrize("charter", ["", "too short", "x" * 1501])
def test_charter_bounds(env, charter):
    with env[3].expect_revert("Invalid charter"):
        _open(env, charter=charter)


def test_text_is_whitespace_normalised(env):
    contract, sponsor, _, _ = env
    _open(env, title="  A   spaced\n\ttitle  ")
    assert case_of(contract, sponsor)["title"] == "A spaced title"


def test_claimant_list_validation(env, actors):
    contract, sponsor, parties, vm = env
    vm.sender = sponsor
    deposit(contract, vm, sponsor, POT)
    good = [party.hex for party in parties]

    def attempt(claimants, default, message):
        with vm.expect_revert(message):
            contract.open_case(CASE_ID, s.TITLE, s.CHARTER, claimants, default, POT, BOND,
                               SEAL_BY, REVEAL_BY)

    attempt(good[0], "10000", "Invalid claimant count")
    attempt(",".join([good[0]] * 2), "5000,5000", "Duplicate claimant")
    attempt(",".join(good + [good[0].upper().replace("0X", "0x")]), "3000,3000,4000",
            "Duplicate claimant")
    attempt(good[0] + ",0x1234", "5000,5000", "Invalid claimant")
    attempt(good[0] + ",0x" + "0" * 40, "5000,5000", "Zero claimant")
    attempt(good[0] + "," + good[1] + ",", "5000,5000", "Invalid claimant")
    six = [addr(actors[i]) for i in range(1, 7)]
    attempt(",".join(six), "2000,2000,2000,2000,1000,1000", "Invalid claimant count")


def test_mixed_case_addresses_are_stored_lowercase(env):
    contract, sponsor, parties, vm = env
    mixed = ",".join(party.hex[:2] + party.hex[2:].upper() for party in parties)
    deposit(contract, vm, sponsor, POT)
    vm.sender = sponsor
    contract.open_case(CASE_ID, s.TITLE, s.CHARTER, mixed, "5000,5000", POT, BOND, SEAL_BY,
                       REVEAL_BY)
    assert case_of(contract, sponsor)["claimants"] == [party.hex for party in parties]


@pytest.mark.parametrize("default", [
    "5000", "5000,5000,0", "5000,4999", "5000,5001", "10001,-1", "a,b", "5000, 5000x", "",
    "5000,5000,", "0x10,0x10",
])
def test_default_split_must_be_a_complete_basis_point_split(env, default):
    contract, sponsor, parties, vm = env
    deposit(contract, vm, sponsor, POT)
    vm.sender = sponsor
    with vm.expect_revert("Invalid default split"):
        contract.open_case(CASE_ID, s.TITLE, s.CHARTER, ",".join(p.hex for p in parties),
                           default, POT, BOND, SEAL_BY, REVEAL_BY)


def test_leading_zeros_in_a_default_split_are_canonicalised(env):
    _open(env, default=["05000", "05000"])
    assert case_of(env[0], env[1])["default_shares"] == [5000, 5000]


def test_default_split_may_give_one_claimant_everything(env):
    _open(env, default=[0, 10000])
    assert case_of(env[0], env[1])["default_shares"] == [0, 10000]


def test_five_claimants_are_supported(direct_vm, direct_deploy, actors):
    contract = deploy(direct_vm, direct_deploy)
    parties = s.make_parties(actors, [(2000,) * 5] * 5)
    open_case(contract, direct_vm, actors[0], parties)
    assert case_of(contract, actors[0])["claimant_count"] == 5


def test_cancel_returns_the_pot_before_anyone_seals(env):
    contract, sponsor, parties, vm = env
    _open(env)
    vm.sender = sponsor
    contract.cancel_case(CASE_ID)
    case = case_of(contract, sponsor)
    assert case["status"] == "cancelled" and case["route"] == "cancelled_before_any_seal"
    assert credit(contract, sponsor) == POT
    assert contract.get_record(addr(sponsor))["cases_cancelled"] == 1
    s.check_books(contract, [sponsor], [(sponsor, CASE_ID)])
    with vm.expect_revert("Case cannot be cancelled"):
        contract.cancel_case(CASE_ID)


def test_cancel_is_sponsor_only_and_blocked_once_anyone_sealed(env):
    contract, sponsor, parties, vm = env
    _open(env)
    vm.sender = parties[0].who
    with vm.expect_revert("Case not found"):
        contract.cancel_case(CASE_ID)
    vm.warp(at(NOW_TS + 60))
    s.seal(contract, vm, sponsor, parties[0])
    vm.sender = sponsor
    with vm.expect_revert("Case cannot be cancelled"):
        contract.cancel_case(CASE_ID)


def test_cancel_is_possible_again_after_the_only_sealed_claimant_withdrew(env):
    contract, sponsor, parties, vm = env
    _open(env)
    vm.warp(at(NOW_TS + 60))
    s.seal(contract, vm, sponsor, parties[0])
    vm.sender = parties[0].who
    contract.withdraw_position(addr(sponsor), CASE_ID)
    vm.sender = sponsor
    contract.cancel_case(CASE_ID)
    assert case_of(contract, sponsor)["status"] == "cancelled"


def test_unknown_case_is_reported(env):
    contract, sponsor, parties, vm = env
    with vm.expect_revert("Case not found"):
        contract.get_case(addr(sponsor), "nope")
    with vm.expect_revert("Invalid sponsor"):
        contract.get_case("sponsor", CASE_ID)
