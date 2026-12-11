"""Shared scenario helpers for the Fulcrum Direct Mode tests."""

import hashlib
import json
import sys
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from scripts import fulcrum_tools as tools  # noqa: E402

CONTRACT = "contracts/fulcrum.py"
RUNNER = "v0.6.0-rc16"
NOW = "2026-10-01T12:00:00Z"
NOW_TS = int(datetime(2026, 10, 1, 12, 0, tzinfo=timezone.utc).timestamp())
HOUR = 3600
DAY = 24 * HOUR

POT = 4 * 10**15
BOND = 2 * 10**14
MIN_POT = 10**15
MIN_BOND = 10**14
SEAL_BY = NOW_TS + HOUR
REVEAL_BY = SEAL_BY + HOUR
RULE_BY = REVEAL_BY + 3 * DAY
CASE_ID = "C-001"
TITLE = "Studio launch revenue"
CHARTER = (
    "Share the launch revenue by documented, concrete contribution: shipped work and "
    "verifiable hours count, effort claims without evidence do not. Default: equal split."
)

FORWARD = r"listed in forward order of claimant number"
REVERSE = r"listed in reverse order of claimant number"
CONFIDENT = 90

STATEMENT = (
    "I delivered the production build, reviewed every merge request for six weeks and "
    "documented the release process end to end."
)


def at(ts):
    return datetime.fromtimestamp(ts, timezone.utc).isoformat().replace("+00:00", "Z")


def addr(value):
    return "0x" + value.hex().lower().removeprefix("0x")


@dataclass
class Party:
    """One claimant: who they are, what they say and what split they propose."""

    name: str
    who: bytes
    shares: tuple
    statement: str = ""
    salt: str = ""
    extra: dict = field(default_factory=dict)

    def __post_init__(self):
        if not self.statement:
            self.statement = f"{self.name}: {STATEMENT}"
        if not self.salt:
            self.salt = hashlib.sha256(f"salt-{self.name}".encode()).hexdigest()[:40]

    @property
    def hex(self):
        return addr(self.who)


def seal_of(sponsor, case_id, party, *, shares=None, statement=None, salt=None):
    return tools.commitment(
        tools.case_key(addr(sponsor), case_id), party.hex,
        party.statement if statement is None else statement,
        party.shares if shares is None else shares,
        party.salt if salt is None else salt,
    )


def umpire_answer(shares, tamper=None, confidence=CONFIDENT, rationale="Evidence-weighted."):
    count = len(shares)
    return json.dumps({
        "shares": list(shares),
        "tampering": list(tamper) if tamper is not None else ["no"] * count,
        "confidence": confidence,
        "rationale": rationale,
    })


def serve_umpire(direct_vm, forward, reverse=None):
    """Mock the two umpire passes. ``forward``/``reverse`` are JSON strings (see umpire_answer)."""
    direct_vm.mock_llm(FORWARD, forward)
    direct_vm.mock_llm(REVERSE, forward if reverse is None else reverse)


def deploy(direct_vm, direct_deploy):
    direct_vm.warp(NOW)
    return direct_deploy(CONTRACT, sdk_version=RUNNER)


def _contract_key(direct_vm):
    address = direct_vm._contract_address
    return bytes(address) if hasattr(address, "__bytes__") else address


def vm_balance(direct_vm):
    return direct_vm._balances.get(_contract_key(direct_vm), 0)


def deposit(contract, direct_vm, who, amount):
    """Deposit GEN. Direct Mode does not move native value, so the contract balance is mirrored."""
    direct_vm.sender = who
    direct_vm.value = amount
    assert contract.deposit_credit() == amount
    direct_vm.value = 0
    direct_vm._balances[_contract_key(direct_vm)] = vm_balance(direct_vm) + amount


def withdraw(contract, direct_vm, who):
    """Withdraw all credit and mirror the transfer out of the contract balance."""
    owed = credit(contract, who)
    direct_vm.sender = who
    contract.withdraw_credit()
    direct_vm._balances[_contract_key(direct_vm)] = vm_balance(direct_vm) - owed
    return owed


def open_case(contract, direct_vm, sponsor, parties, case_id=CASE_ID, *, pot=POT, bond=BOND,
              seal_by=SEAL_BY, reveal_by=REVEAL_BY, title=TITLE, charter=CHARTER,
              default=None, fund=True):
    count = len(parties)
    if fund:
        deposit(contract, direct_vm, sponsor, pot)
    direct_vm.sender = sponsor
    default_shares = default if default is not None else equal_split(count)
    return contract.open_case(
        case_id, title, charter,
        ",".join(party.hex for party in parties),
        ",".join(str(value) for value in default_shares),
        pot, bond, seal_by, reveal_by,
    )


def equal_split(count):
    base = tools.BPS // count
    shares = [base] * count
    shares[0] += tools.BPS - base * count
    return shares


def seal(contract, direct_vm, sponsor, party, case_id=CASE_ID, bond=BOND, topup=True, **overrides):
    if topup:
        deposit(contract, direct_vm, party.who, bond)
    direct_vm.sender = party.who
    return contract.seal_position(addr(sponsor), case_id, seal_of(sponsor, case_id, party, **overrides))


def reveal(contract, direct_vm, sponsor, party, case_id=CASE_ID, **overrides):
    direct_vm.sender = party.who
    contract.reveal_position(
        addr(sponsor), case_id,
        overrides.get("statement", party.statement),
        overrides.get("shares_text", ",".join(str(v) for v in party.shares)),
        overrides.get("salt", party.salt),
    )


def resolve(contract, direct_vm, caller, sponsor, case_id=CASE_ID):
    direct_vm.sender = caller
    contract.resolve_case(addr(sponsor), case_id)


def credit(contract, who):
    return contract.get_available_credit(addr(who))


def case_of(contract, sponsor, case_id=CASE_ID):
    return contract.get_case(addr(sponsor), case_id)


def position_of(contract, sponsor, party, case_id=CASE_ID):
    return contract.get_position(addr(sponsor), case_id, party.hex)


def run_to_reveal(contract, direct_vm, sponsor, parties, case_id=CASE_ID, **case_kwargs):
    """Open the case, seal every party, then move into the reveal window."""
    open_case(contract, direct_vm, sponsor, parties, case_id, **case_kwargs)
    direct_vm.warp(at(NOW_TS + 60))
    for party in parties:
        seal(contract, direct_vm, sponsor, party, case_id, bond=case_kwargs.get("bond", BOND))
    direct_vm.warp(at(case_kwargs.get("seal_by", SEAL_BY)))


def reveal_all(contract, direct_vm, sponsor, parties, case_id=CASE_ID):
    for party in parties:
        reveal(contract, direct_vm, sponsor, party, case_id)


def run_to_resolution(contract, direct_vm, sponsor, parties, case_id=CASE_ID, **case_kwargs):
    """Open, seal, reveal everyone, and stop right before resolution."""
    run_to_reveal(contract, direct_vm, sponsor, parties, case_id, **case_kwargs)
    reveal_all(contract, direct_vm, sponsor, parties, case_id)


def check_books(contract, addresses, cases=()):
    """Assert the whole ledger is internally consistent.

    addresses: every account that may hold credit. cases: (sponsor, case_id) pairs that may
    still hold a locked pot or bonds.
    """
    accounting = contract.get_accounting()
    held = sum(credit(contract, who) for who in addresses)
    assert held == accounting["total_credits"], "per-account credits must sum to the aggregate"
    pots = 0
    bonds = 0
    for sponsor, case_id in cases:
        case = case_of(contract, sponsor, case_id)
        if case["status"] == "open":
            pots += case["pot_wei"]
        bundle = contract.get_case_bundle(addr(sponsor), case_id)
        for position in bundle["positions"]:
            if position is not None:
                bonds += position["bond_wei"]
    assert pots == accounting["total_locked_pots"], "locked pots must match open cases"
    assert bonds == accounting["total_locked_bonds"], "locked bonds must match unreleased positions"
    assert accounting["accounted_liabilities"] == (
        accounting["total_credits"] + accounting["total_locked_pots"]
        + accounting["total_locked_bonds"]
    )
    assert accounting["solvent"] is True
    return accounting


NAMES = ("ada", "bo", "cy", "di", "eve")


def make_parties(actors, proposals, *, statements=None):
    """One Party per proposal; claimants are actors[1..5], the sponsor is actors[0]."""
    parties = []
    for index, shares in enumerate(proposals):
        statement = statements[index] if statements and index < len(statements) else ""
        parties.append(Party(NAMES[index], actors[1 + index], tuple(shares), statement=statement))
    return parties


def settle_via_umpire(contract, direct_vm, sponsor, parties, estimate, *, tamper=None,
                      confidence=CONFIDENT, case_id=CASE_ID, caller=None):
    """Mock a confident umpire answer and resolve the case."""
    serve_umpire(direct_vm, umpire_answer(estimate, tamper, confidence))
    resolve(contract, direct_vm, caller if caller is not None else parties[0].who, sponsor, case_id)
    return case_of(contract, sponsor, case_id)


DIVERGENT_PAIR = ((8000, 2000), (3000, 7000))
DIVERGENT_TRIO = ((6000, 3000, 1000), (2000, 5000, 3000), (3000, 2000, 5000))
