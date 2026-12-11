"""The pull-payment ledger: deposits, withdrawals and the accounting identity."""

import pytest

from tests.direct import support as s
from tests.direct.support import addr, credit, deploy, deposit, withdraw


def test_deposit_credits_the_sender_only(direct_vm, direct_deploy, actors):
    contract = deploy(direct_vm, direct_deploy)
    deposit(contract, direct_vm, actors[0], 5 * 10**15)
    assert credit(contract, actors[0]) == 5 * 10**15
    assert credit(contract, actors[1]) == 0
    assert contract.get_accounting()["total_credits"] == 5 * 10**15


def test_deposits_accumulate_per_account(direct_vm, direct_deploy, actors):
    contract = deploy(direct_vm, direct_deploy)
    deposit(contract, direct_vm, actors[0], 10**15)
    deposit(contract, direct_vm, actors[0], 2 * 10**15)
    deposit(contract, direct_vm, actors[1], 7)
    assert credit(contract, actors[0]) == 3 * 10**15
    assert credit(contract, actors[1]) == 7
    s.check_books(contract, actors)


def test_zero_deposit_is_rejected(direct_vm, direct_deploy, actors):
    contract = deploy(direct_vm, direct_deploy)
    direct_vm.sender = actors[0]
    direct_vm.value = 0
    with direct_vm.expect_revert("Deposit must be positive"):
        contract.deposit_credit()


def test_withdrawal_pays_the_whole_balance_and_clears_it_first(direct_vm, direct_deploy, actors):
    contract = deploy(direct_vm, direct_deploy)
    deposit(contract, direct_vm, actors[0], 5 * 10**14)
    assert withdraw(contract, direct_vm, actors[0]) == 5 * 10**14
    assert credit(contract, actors[0]) == 0
    assert contract.get_accounting()["total_credits"] == 0
    direct_vm.sender = actors[0]
    with direct_vm.expect_revert("No available credit"):
        contract.withdraw_credit()


def test_a_stranger_cannot_withdraw_someone_elses_credit(direct_vm, direct_deploy, actors):
    contract = deploy(direct_vm, direct_deploy)
    deposit(contract, direct_vm, actors[0], 10**15)
    direct_vm.sender = actors[1]
    with direct_vm.expect_revert("No available credit"):
        contract.withdraw_credit()
    assert credit(contract, actors[0]) == 10**15


def test_credit_locked_in_a_pot_cannot_also_be_withdrawn(direct_vm, direct_deploy, actors):
    contract = deploy(direct_vm, direct_deploy)
    parties = s.make_parties(actors, s.DIVERGENT_PAIR)
    s.open_case(contract, direct_vm, actors[0], parties)
    assert credit(contract, actors[0]) == 0
    direct_vm.sender = actors[0]
    with direct_vm.expect_revert("No available credit"):
        contract.withdraw_credit()
    s.check_books(contract, actors, [(actors[0], s.CASE_ID)])


def test_accounting_reports_solvency_and_unallocated_balance(direct_vm, direct_deploy, actors):
    contract = deploy(direct_vm, direct_deploy)
    deposit(contract, direct_vm, actors[0], 10**15)
    accounting = contract.get_accounting()
    assert accounting["solvent"] is True
    assert accounting["unallocated_balance"] == 0
    # A plain native transfer to the contract is surplus, never a liability.
    direct_vm._balances[s._contract_key(direct_vm)] += 123
    accounting = contract.get_accounting()
    assert accounting["unallocated_balance"] == 123
    assert accounting["balance_shortfall"] == 0


def test_accounting_flags_a_shortfall(direct_vm, direct_deploy, actors):
    contract = deploy(direct_vm, direct_deploy)
    deposit(contract, direct_vm, actors[0], 10**15)
    direct_vm._balances[s._contract_key(direct_vm)] -= 5
    accounting = contract.get_accounting()
    assert accounting["solvent"] is False
    assert accounting["balance_shortfall"] == 5


def test_credit_view_validates_the_address(direct_vm, direct_deploy, actors):
    contract = deploy(direct_vm, direct_deploy)
    with direct_vm.expect_revert("Invalid credit owner"):
        contract.get_available_credit("not-an-address")
    with direct_vm.expect_revert("Zero credit owner"):
        contract.get_available_credit("0x" + "0" * 40)
    assert contract.get_available_credit(addr(actors[3])) == 0
