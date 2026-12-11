"""Randomised end-to-end properties and parity between the contract and the client helpers."""

import random
import sys

import pytest

from scripts import fulcrum_tools as tools
from tests.direct import support as s
from tests.direct.support import (
    BOND, CASE_ID, NOW_TS, REVEAL_BY, SEAL_BY, addr, at, case_of, credit, deploy, position_of,
    serve_umpire, umpire_answer,
)


def _module(direct_vm, direct_deploy):
    deploy(direct_vm, direct_deploy)
    return sys.modules["_contract_fulcrum"]


def _random_split(rng, count):
    cuts = sorted(rng.randint(0, 10000) for _ in range(count - 1))
    points = [0] + cuts + [10000]
    return tuple(points[i + 1] - points[i] for i in range(count))


# ------------------------------------------------------------------ pure parity


def test_commitment_parity_with_the_client_helper(direct_vm, direct_deploy):
    module = _module(direct_vm, direct_deploy)
    rng = random.Random(7)
    alphabet = ["a", "Z", " ", "é", "漢", "🚀", ",", ":", "#", "\n", "\t", "0"]
    for _ in range(200):
        statement = "".join(rng.choice(alphabet) for _ in range(rng.randint(0, 60)))
        shares = _random_split(rng, rng.randint(2, 5))
        claimant = "0x" + "".join(rng.choice("0123456789abcdef") for _ in range(40))
        key = "0x" + "ab" * 20 + ":case-" + str(rng.randint(0, 99))
        salt = "".join(rng.choice("abcdef0123456789") for _ in range(rng.randint(16, 64)))
        cleaned = module._clean(statement)
        assert cleaned == tools.clean_text(statement)
        assert (module._commitment(key, claimant, cleaned, module._join(shares), salt)
                == tools.commitment(key, claimant, statement, shares, salt))


def test_commitments_do_not_depend_on_field_boundaries(direct_vm, direct_deploy):
    module = _module(direct_vm, direct_deploy)
    base = module._commitment("k", "0x" + "1" * 40, "ab", "5000,5000", "s" * 16)
    assert base != module._commitment("k", "0x" + "1" * 40, "a", "b5000,5000", "s" * 16)
    assert base != module._commitment("k", "0x" + "1" * 40, "ab5000,5000", "", "s" * 16)


def test_average_and_split_parity(direct_vm, direct_deploy):
    module = _module(direct_vm, direct_deploy)
    rng = random.Random(11)
    for _ in range(300):
        count = rng.randint(2, 5)
        vectors = [list(_random_split(rng, count)) for _ in range(rng.randint(1, 5))]
        average = module._average(vectors)
        assert average == tools.average(vectors) and sum(average) == 10000
        pot = rng.randint(10**15, 10**21)
        payouts = module._split_pot(pot, average)
        assert payouts == tools.split_pot(pot, average) and sum(payouts) == pot


def test_selection_parity(direct_vm, direct_deploy):
    module = _module(direct_vm, direct_deploy)
    rng = random.Random(13)
    for _ in range(300):
        count = rng.randint(2, 5)
        offers = [list(_random_split(rng, count)) if rng.random() > 0.2 else None
                  for _ in range(count)]
        estimate = [10 * v for v in _random_split(rng, count)]
        estimate_pm = [v // 10 for v in estimate]
        struck = {i for i in range(count) if rng.random() < 0.2}
        got = module._select(offers, struck, estimate_pm)
        want = tools.award(offers, estimate_pm, struck)
        if want is None:
            assert got is None
        else:
            assert got[1] == want["winners"] and got[2] == want["distances"]
            assert got[0] == want["valid"]


def _ruling(rng, count, struck_flags=None):
    cuts = sorted(rng.randint(0, 1000) for _ in range(count - 1))
    points = [0] + cuts + [1000]
    shares = [points[i + 1] - points[i] for i in range(count)]          # permille, sums to 1000
    tamper = ["yes" if (struck_flags and i in struck_flags) else rng.choice(["no", "unclear"])
              for i in range(count)]
    return {"kind": "estimate", "shares_pm": shares, "tamper": tamper, "confidence": 90,
            "pass_gap": 0, "rationale": "x"}


def _settlement(module, ruling, offers):
    """What a ruling would pay: (struck slots, final split or None for the default split)."""
    struck = module._struck_slots(ruling)
    selection = module._select(offers, struck, ruling["shares_pm"])
    if selection is None:
        return tuple(sorted(struck)), None
    return tuple(sorted(struck)), tuple(module._average([offers[i] for i in selection[1]]))


def test_a_confirmed_ruling_never_changes_the_settlement(direct_vm, direct_deploy):
    """The consensus rule is exact on outcomes: equivalent rulings pay identically, and rulings
    that would pay differently are never equivalent. Checked on random cases and rulings."""
    module = _module(direct_vm, direct_deploy)
    rng = random.Random(23)
    accepted = rejected = far_apart_accepted = 0
    for _ in range(4000):
        count = rng.randint(2, 5)
        offers = [list(_random_split(rng, count)) if rng.random() > 0.15 else None
                  for _ in range(count)]
        flags = {i for i in range(count) if rng.random() < 0.15}
        left = _ruling(rng, count, flags)
        right = _ruling(rng, count, flags if rng.random() < 0.8 else {0})
        snapshot = {"count": count, "offers": offers}
        same = module._equivalent(left, right, snapshot)
        assert same == module._equivalent(right, left, snapshot)          # symmetric
        pays_same = _settlement(module, left, offers) == _settlement(module, right, offers)
        if same:
            accepted += 1
            assert pays_same, (left, right, offers)
            if module._l1(left["shares_pm"], right["shares_pm"]) > 250:
                far_apart_accepted += 1
        else:
            rejected += 1
        if not pays_same:
            assert not same
    assert accepted > 300 and rejected > 300
    assert far_apart_accepted > 0     # no numeric tolerance: only the outcome has to agree


def test_near_agreement_parity(direct_vm, direct_deploy):
    module = _module(direct_vm, direct_deploy)
    rng = random.Random(17)
    for _ in range(300):
        count = rng.randint(2, 5)
        vectors = [list(_random_split(rng, count)) for _ in range(rng.randint(2, 5))]
        assert module._near_agreement(vectors) == tools.near_agreement(vectors)
    close = [[5000, 5000], [5000, 5000]]
    assert module._near_agreement(close) is True


def test_scaling_keeps_whole_hundreds(direct_vm, direct_deploy):
    module = _module(direct_vm, direct_deploy)
    rng = random.Random(19)
    for _ in range(300):
        count = rng.randint(2, 5)
        values = [rng.randint(0, 40) for _ in range(count)]
        total = sum(values)
        if not 90 <= total <= 110:
            continue
        scaled = module._scale_to_hundred(values)
        assert sum(scaled) == 100 and all(0 <= v <= 100 for v in scaled)


# ----------------------------------------------------------- random full cases


def _random_case(seed, direct_vm, direct_deploy, actors):
    rng = random.Random(seed)
    contract = deploy(direct_vm, direct_deploy)
    count = rng.randint(2, 5)
    sponsor = actors[0]
    pot = rng.choice([10**15, 3 * 10**15 + 7, 10**18 + 12345, 7 * 10**17])
    bond = rng.choice([10**14, 2 * 10**14 + 1, pot // 3])
    parties = []
    for index in range(count):
        near = rng.random() < 0.3 and parties
        shares = (tuple(parties[0].shares) if near else _random_split(rng, count))
        parties.append(s.Party(s.NAMES[index], actors[1 + index], shares,
                               statement=f"{s.NAMES[index]} contribution {rng.randint(0, 10**9)}: "
                                         f"I delivered part {index} of the launch and its documents."))
    s.open_case(contract, direct_vm, sponsor, parties, pot=pot, bond=bond)
    direct_vm.warp(at(NOW_TS + 60))
    sealers = [p for p in parties if rng.random() > 0.04]
    for party in sealers:
        s.seal(contract, direct_vm, sponsor, party, bond=bond)
    direct_vm.warp(at(SEAL_BY))
    revealers = []
    if len(sealers) == count:
        revealers = [p for p in parties if rng.random() > 0.2]
        for party in revealers:
            s.reveal(contract, direct_vm, sponsor, party)
    direct_vm.warp(at(REVEAL_BY))
    return contract, sponsor, parties, sealers, revealers, pot, bond, rng


@pytest.mark.parametrize("seed", range(60))
def test_random_cases_conserve_value_and_follow_the_rules(direct_vm, direct_deploy, actors, seed):
    contract, sponsor, parties, sealers, revealers, pot, bond, rng = _random_case(
        seed, direct_vm, direct_deploy, actors)
    count = len(parties)
    deposited = pot + bond * len(sealers)
    everyone = [party.who for party in parties] + [sponsor]

    estimate = _random_split(rng, count)
    estimate_percent = [value // 100 for value in estimate]
    estimate_percent[0] += 100 - sum(estimate_percent)
    tamper = [rng.choice(["no", "no", "no", "yes", "unclear"]) for _ in range(count)]
    mode = rng.choice(["good", "good", "good", "garbage", "low"])
    answer = {"good": umpire_answer(estimate_percent, tamper),
              "garbage": "nonsense",
              "low": umpire_answer(estimate_percent, tamper, confidence=20)}[mode]
    serve_umpire(direct_vm, answer)

    calls = 0
    now = REVEAL_BY
    while case_of(contract, sponsor)["status"] == "open" and calls < 9:
        direct_vm.warp(at(now))
        s.resolve(contract, direct_vm, sponsor, sponsor)
        calls += 1
        now += 4000
        if now > REVEAL_BY + 3 * 24 * 3600:
            now = REVEAL_BY + 3 * 24 * 3600
    case = case_of(contract, sponsor)
    assert case["status"] in ("settled", "lapsed")

    accounting = s.check_books(contract, actors, [(sponsor, CASE_ID)])
    # Value conservation: everything deposited is now credit, nothing is locked.
    assert accounting["total_locked_pots"] == 0 and accounting["total_locked_bonds"] == 0
    assert accounting["total_credits"] == deposited

    if case["status"] == "lapsed":
        assert len(sealers) < count
        assert credit(contract, sponsor) == pot
        for party in sealers:
            assert credit(contract, party.who) == bond
        return

    assert sum(case["final_shares"]) == 10000
    payouts = [position_of(contract, sponsor, party)["payout_wei"] for party in parties]
    assert sum(payouts) == pot
    assert case["refunded_wei"] + case["forfeited_wei"] == bond * count

    offers = []
    for party in parties:
        position = position_of(contract, sponsor, party)
        offers.append(list(party.shares) if position["shares"] else None)
    struck = tools.mask_slots(case["umpire_tamper_mask"])
    estimate_pm = case["umpire_shares_permille"] or None
    route, shares = tools.resolve_offline(offers, tools.parse_shares(
        ",".join(map(str, s.equal_split(count)))), estimate_pm, struck)
    if case["route"] == "umpire_estimate":
        assert (route, shares) == ("umpire_estimate", case["final_shares"])
    elif case["route"] == "peaceful_agreement":
        assert (route, shares) == ("peaceful_agreement", case["final_shares"])
    else:
        assert case["route"] in ("default_insufficient_proposals", "default_umpire_unavailable",
                                 "default_after_strikes")
        assert case["final_shares"] == s.equal_split(count)

    # Everyone can take their credit out, and the contract ends empty.
    for who in everyone:
        if credit(contract, who):
            s.withdraw(contract, direct_vm, who)
    accounting = contract.get_accounting()
    assert accounting["total_credits"] == 0 and s.vm_balance(direct_vm) == 0
