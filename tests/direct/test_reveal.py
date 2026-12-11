"""Revealing a position: windows, commitment matching and input canonicalisation."""

import pytest

from tests.direct import support as s
from tests.direct.support import (
    CASE_ID, NOW_TS, REVEAL_BY, SEAL_BY, addr, at, case_of, deploy, open_case, position_of,
)


@pytest.fixture
def env(direct_vm, direct_deploy, actors):
    contract = deploy(direct_vm, direct_deploy)
    parties = s.make_parties(actors, s.DIVERGENT_PAIR)
    s.run_to_reveal(contract, direct_vm, actors[0], parties)
    return contract, actors[0], parties, direct_vm


def test_reveal_publishes_the_statement_and_split(env):
    contract, sponsor, parties, vm = env
    s.reveal(contract, vm, sponsor, parties[0])
    position = position_of(contract, sponsor, parties[0])
    assert position["status"] == "revealed"
    assert position["statement"] == parties[0].statement
    assert position["shares"] == [8000, 2000]
    assert position["revealed_at"] == SEAL_BY
    assert case_of(contract, sponsor)["revealed_count"] == 1
    assert contract.get_record(parties[0].hex)["positions_revealed"] == 1


def test_the_other_claimants_stay_hidden_until_they_reveal(env):
    contract, sponsor, parties, vm = env
    s.reveal(contract, vm, sponsor, parties[0])
    other = position_of(contract, sponsor, parties[1])
    assert other["statement"] == "" and other["shares"] == []


def test_reveal_window_boundaries(direct_vm, direct_deploy, actors):
    contract = deploy(direct_vm, direct_deploy)
    parties = s.make_parties(actors, s.DIVERGENT_PAIR)
    open_case(contract, direct_vm, actors[0], parties)
    direct_vm.warp(at(NOW_TS + 60))
    for party in parties:
        s.seal(contract, direct_vm, actors[0], party)
    direct_vm.warp(at(SEAL_BY - 1))
    with direct_vm.expect_revert("Reveal window is not open"):
        s.reveal(contract, direct_vm, actors[0], parties[0])
    direct_vm.warp(at(REVEAL_BY - 1))
    s.reveal(contract, direct_vm, actors[0], parties[0])
    direct_vm.warp(at(REVEAL_BY))
    with direct_vm.expect_revert("Reveal window is not open"):
        s.reveal(contract, direct_vm, actors[0], parties[1])


def test_reveal_needs_every_claimant_to_have_sealed(direct_vm, direct_deploy, actors):
    contract = deploy(direct_vm, direct_deploy)
    parties = s.make_parties(actors, s.DIVERGENT_PAIR)
    open_case(contract, direct_vm, actors[0], parties)
    direct_vm.warp(at(NOW_TS + 60))
    s.seal(contract, direct_vm, actors[0], parties[0])
    direct_vm.warp(at(SEAL_BY))
    with direct_vm.expect_revert("Case is incomplete and will lapse"):
        s.reveal(contract, direct_vm, actors[0], parties[0])


def test_reveal_must_match_the_commitment_in_every_field(env):
    contract, sponsor, parties, vm = env
    party = parties[0]
    bad = [
        {"statement": party.statement + " extra"},
        {"shares_text": "8001,1999"},
        {"shares_text": "2000,8000"},
        {"salt": "z" * 20},
    ]
    for overrides in bad:
        with vm.expect_revert("does not match the sealed commitment"):
            s.reveal(contract, vm, sponsor, party, **overrides)
    assert position_of(contract, sponsor, party)["status"] == "sealed"


def test_a_commitment_replayed_in_another_case_cannot_be_opened(direct_vm, direct_deploy, actors):
    contract = deploy(direct_vm, direct_deploy)
    parties = s.make_parties(actors, s.DIVERGENT_PAIR)
    for case_id in ("alpha", "beta"):
        s.open_case(contract, direct_vm, actors[0], parties, case_id)
    direct_vm.warp(at(NOW_TS + 60))
    for party in parties:
        s.seal(contract, direct_vm, actors[0], party, "alpha")
    for party in parties:
        # The very same hash, replayed into the second case.
        replay = s.seal_of(actors[0], "alpha", party)
        s.deposit(contract, direct_vm, party.who, s.BOND)
        direct_vm.sender = party.who
        contract.seal_position(addr(actors[0]), "beta", replay)
    direct_vm.warp(at(SEAL_BY))
    direct_vm.sender = parties[0].who
    contract.reveal_position(addr(actors[0]), "alpha", parties[0].statement, "8000,2000",
                             parties[0].salt)
    with direct_vm.expect_revert("does not match the sealed commitment"):
        contract.reveal_position(addr(actors[0]), "beta", parties[0].statement, "8000,2000",
                                 parties[0].salt)


def test_a_copied_commitment_cannot_be_revealed_by_the_copier(env, actors):
    contract, sponsor, parties, vm = env
    # The second claimant seals a byte-for-byte copy of the first claimant's commitment...
    copied = s.seal_of(sponsor, CASE_ID, parties[0])
    stolen = s.Party("bo", parties[1].who, parties[0].shares, statement=parties[0].statement,
                     salt=parties[0].salt)
    # ...but a commitment includes the claimant address, so the copier cannot open it.
    with vm.expect_revert("does not match the sealed commitment"):
        s.reveal(contract, vm, sponsor, stolen)
    assert copied != s.seal_of(sponsor, CASE_ID, stolen)


def test_a_claimant_cannot_reveal_twice(env):
    contract, sponsor, parties, vm = env
    s.reveal(contract, vm, sponsor, parties[0])
    with vm.expect_revert("No sealed position to reveal"):
        s.reveal(contract, vm, sponsor, parties[0])


def test_a_stranger_has_nothing_to_reveal(env, actors):
    contract, sponsor, parties, vm = env
    stranger = s.Party("zed", actors[8], (5000, 5000))
    with vm.expect_revert("No sealed position to reveal"):
        s.reveal(contract, vm, sponsor, stranger)
    with vm.expect_revert("No sealed position to reveal"):
        s.reveal(contract, vm, sponsor, s.Party("sp", sponsor, (5000, 5000)))


@pytest.mark.parametrize("statement", ["", "short", "x" * 901])
def test_statement_bounds(env, statement):
    contract, sponsor, parties, vm = env
    with vm.expect_revert("Invalid statement"):
        s.reveal(contract, vm, sponsor, parties[0], statement=statement)


@pytest.mark.parametrize("shares_text", [
    "10000", "5000,5000,0", "4999,5000", "5000,5001", "5000,-0", "a,b", "5000,5000x", " ", "",
])
def test_proposed_split_must_be_complete(env, shares_text):
    contract, sponsor, parties, vm = env
    with vm.expect_revert("Invalid proposed split"):
        s.reveal(contract, vm, sponsor, parties[0], shares_text=shares_text)


@pytest.mark.parametrize("salt", ["", "short", "x" * 65, "has space inside!!", "ünïcode" * 4])
def test_salt_format(env, salt):
    contract, sponsor, parties, vm = env
    with vm.expect_revert("Invalid salt"):
        s.reveal(contract, vm, sponsor, parties[0], salt=salt)


def test_statement_whitespace_is_canonicalised_before_hashing(direct_vm, direct_deploy, actors):
    contract = deploy(direct_vm, direct_deploy)
    party = s.Party("ada", actors[1], (6000, 4000), statement=s.STATEMENT)
    other = s.Party("bo", actors[2], (4000, 6000))
    s.run_to_reveal(contract, direct_vm, actors[0], [party, other])
    messy = "  " + s.STATEMENT.replace(" ", " \n\t ") + "  "
    s.reveal(contract, direct_vm, actors[0], party, statement=messy)
    assert position_of(contract, actors[0], party)["statement"] == s.STATEMENT


def test_leading_zero_and_padded_splits_canonicalise(direct_vm, direct_deploy, actors):
    contract = deploy(direct_vm, direct_deploy)
    parties = s.make_parties(actors, s.DIVERGENT_PAIR)
    s.run_to_reveal(contract, direct_vm, actors[0], parties)
    s.reveal(contract, direct_vm, actors[0], parties[0], shares_text=" 08000 , 02000 ")
    assert position_of(contract, actors[0], parties[0])["shares"] == [8000, 2000]


def test_unicode_statements_round_trip(direct_vm, direct_deploy, actors):
    contract = deploy(direct_vm, direct_deploy)
    text = "Ich habe die gesamte Veröffentlichung betreut — 完成了发布流程的所有文档 ✔ 🚀"
    parties = [s.Party("ada", actors[1], (6000, 4000), statement=text),
               s.Party("bo", actors[2], (4000, 6000))]
    s.run_to_reveal(contract, direct_vm, actors[0], parties)
    s.reveal(contract, direct_vm, actors[0], parties[0])
    assert position_of(contract, actors[0], parties[0])["statement"] == text
