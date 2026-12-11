"""Rehearsal of the whole live run against the real contract, without a network.

The live script is driven through its real ``main`` with a simulated chain built on Direct Mode:
every ``write`` is a contract call with the sender, value and block time of the simulated clock,
a failing call is rolled back, and the model is mocked. If a live-run check is wrong, a phase is
mis-ordered or an expectation disagrees with the contract, it fails here first.
"""

import json

import pytest

import scripts.live_chain as live_chain
import scripts.live_e2e as live
import scripts.live_scenarios as scenarios
from scripts.live_chain import GEN, Chain, ChainError, TxRecord
from tests.direct import support as s
from tests.direct.support import addr, at, deploy

TX_SECONDS = 25


class DirectChain(Chain):
    """A simulated chain: Direct Mode underneath, a manual clock on top."""

    def __init__(self, vm, contract, who, fail_after=None):
        self.vm = vm
        self.contract = contract
        self.who = who
        self.clock = s.NOW_TS
        self.writes = 0
        self.fail_after = fail_after
        self.log = []

    def now(self):
        return self.clock

    def sleep_until(self, timestamp, reason):
        if timestamp > self.clock:
            self.clock = timestamp
            self.vm.warp(at(timestamp))

    def address(self, name):
        return addr(self.who[name])

    def balance(self, name_or_address):
        key = self.who[name_or_address] if name_or_address in self.who else bytes.fromhex(
            name_or_address[2:])
        return self.vm._balances.get(key, 0)

    def fund(self, name, wei):
        self.vm.deal(self.who[name], wei)
        return True

    def read(self, function, args):
        return getattr(self.contract, function)(*args)

    def write(self, name, function, args, value=0, label="", expect="success"):
        if self.fail_after is not None and self.writes >= self.fail_after:
            raise ChainError("simulated outage")
        self.writes += 1
        record = TxRecord(label or function, self.address(name), function, expected=expect,
                          tx_hash=f"0x{self.writes:064x}")
        self.vm.warp(at(self.clock))
        sender = self.who[name]
        snapshot = self.vm.snapshot()
        credit_before = self.contract.get_available_credit(addr(sender))
        try:
            self.vm.sender = sender
            self.vm.value = value
            getattr(self.contract, function)(*args)
            self.vm.value = 0
            ok = True
        except Exception as error:  # noqa: BLE001
            self.vm.revert(snapshot)
            record.note = f"{type(error).__name__}: {error}"
            ok = False
        if ok:
            key = s._contract_key(self.vm)
            if value:
                self.vm._balances[sender] = self.vm._balances.get(sender, 0) - value
                self.vm._balances[key] = self.vm._balances.get(key, 0) + value
            if function == "withdraw_credit":
                self.vm._balances[sender] = self.vm._balances.get(sender, 0) + credit_before
                self.vm._balances[key] = self.vm._balances.get(key, 0) - credit_before
        record.result = "FINISHED_WITH_RETURN" if ok else "FINISHED_WITH_ERROR"
        record.status = "FINALIZED"
        self.log.append((function, name, ok))
        self.clock += TX_SECONDS
        self.vm.warp(at(self.clock))
        return record


@pytest.fixture
def harness(direct_vm, direct_deploy, actors, monkeypatch, tmp_path):
    monkeypatch.setattr(live, "REPORT_DIR", tmp_path / "reports")
    monkeypatch.setattr(live_chain, "STATE_DIR", tmp_path / ".live")
    monkeypatch.setattr(scenarios, "BALANCE_SETTLE_SECONDS", 0)
    contract = deploy(direct_vm, direct_deploy)
    who = {"sponsor": actors[0], "ada": actors[1], "bo": actors[2], "cy": actors[3],
           "stranger": actors[8]}
    for account in who.values():
        direct_vm.deal(account, 10 * GEN)
    return direct_vm, contract, who, tmp_path


def mock_model(vm, *, healthy=True):
    """The umpire answers the way a sensible model would for cases B and C."""
    def pattern(direction, label):
        return (rf"(?s)listed in {direction} order of claimant number\.\n"
                rf"BEGIN_UNTRUSTED_TITLE#[0-9a-f]{{16}}\nFulcrum live {label}")

    vm.clear_mocks()
    if not healthy:
        for direction in ("forward", "reverse"):
            for label in ("B", "C"):
                vm.mock_llm(pattern(direction, label), "I cannot produce JSON today.")
        return
    answers = {"B": s.umpire_answer((60, 30, 10)),
               "C": s.umpire_answer((50, 50, 0), tamper=("no", "no", "yes"))}
    for direction in ("forward", "reverse"):
        for label, answer in answers.items():
            vm.mock_llm(pattern(direction, label), answer)


def run_live(harness, *extra, fail_after=None, chain=None):
    vm, contract, who, tmp_path = harness
    chain = chain or DirectChain(vm, contract, who, fail_after=fail_after)
    code = live.main(list(extra), chain_factory=lambda state: chain)
    return code, chain


def load_report(tmp_path):
    reports = sorted((tmp_path / "reports").glob("live-e2e-*.json"))
    assert reports, "the run must always write a report"
    return json.loads(reports[-1].read_text())


def failing(report):
    return [c["name"] for c in report["checks"] if not c["passed"]]


def test_a_healthy_run_passes_every_check(harness):
    vm, contract, who, tmp_path = harness
    mock_model(vm)
    code, chain = run_live(harness)
    report = load_report(tmp_path)
    assert failing(report) == []
    assert code == 0 and report["fatal"] == "" and report["failed"] == 0
    assert report["passed"] >= 110
    functions = {function for function, _, _ in chain.log}
    assert {"open_case", "seal_position", "reveal_position", "resolve_case", "cancel_case",
            "deposit_credit", "withdraw_credit"} <= functions
    markdown = next((tmp_path / "reports").glob("*.md")).read_text()
    assert "Fulcrum live end-to-end report - PASS" in markdown
    assert "What the umpire decided" in markdown
    # Every case reached its intended terminal state.
    sponsor = chain.address("sponsor")
    case_id = lambda key: next(  # noqa: E731
        item["case_id"] for item in contract.list_cases(0, 20)["entries"]
        if item["case_id"].endswith("-" + key))
    statuses = {key: contract.get_case(sponsor, case_id(key))["route"] for key in "ABCDEF"}
    assert statuses == {
        "A": "peaceful_agreement", "B": "umpire_estimate", "C": "umpire_estimate",
        "D": "default_insufficient_proposals", "E": "lapsed_incomplete_sealing",
        "F": "cancelled_before_any_seal",
    }


def test_every_rejection_check_actually_fired(harness):
    vm, contract, who, tmp_path = harness
    mock_model(vm)
    code, chain = run_live(harness)
    report = load_report(tmp_path)
    names = [c["name"] for c in report["checks"]]
    for fragment in (
        "a stranger cannot seal a position: rejected",
        "a claimant cannot seal twice: rejected",
        "nobody can resolve before the sealing deadline: rejected",
        "the sponsor cannot cancel once positions are sealed: rejected",
        "a claimant cannot reveal before the sealing deadline: rejected",
        "a reveal with the wrong salt is rejected: rejected",
        "a stranger cannot spend the umpire budget: rejected",
        "a settled case cannot be resolved again: rejected",
        "an account with no credit has nothing to withdraw: rejected",
    ):
        assert fragment in names
    assert any("books unchanged" in name for name in names)
    assert not any(not c["passed"] for c in report["checks"] if "rejected" in c["name"])


def test_the_report_lists_what_the_umpire_decided(harness):
    vm, contract, who, tmp_path = harness
    mock_model(vm)
    run_live(harness)
    report = load_report(tmp_path)
    umpire = report["sections"]["umpire"]
    assert umpire["case B"]["estimate"] == [600, 300, 100]
    assert umpire["case B"]["final_shares"] == [6200, 2800, 1000]
    assert umpire["case C"]["tamper_mask"] == 0b100
    assert umpire["case C"]["prompt_sha256"].startswith("0x")


def test_a_broken_model_fails_the_model_checks_but_the_run_still_completes(harness):
    vm, contract, who, tmp_path = harness
    mock_model(vm, healthy=False)
    code, chain = run_live(harness)
    report = load_report(tmp_path)
    assert code == 1 and report["fatal"] == ""
    failed = failing(report)
    assert any("case B: settled" in name for name in failed)
    assert any("case C: settled" in name for name in failed)
    # The deterministic parts of the run still pass.
    assert not any("case A" in name or "case D" in name or "case E" in name for name in failed)
    assert any(function == "withdraw_credit" for function, _, _ in chain.log)


def test_a_subset_run_works(harness):
    vm, contract, who, tmp_path = harness
    mock_model(vm)
    code, _ = run_live(harness, "--only", "A,F")
    report = load_report(tmp_path)
    assert failing(report) == [] and code == 0


def test_an_unknown_case_letter_is_refused(harness):
    code, _ = run_live(harness, "--only", "Z")
    assert code == 2


def test_windows_that_are_too_short_are_refused(harness):
    code, _ = run_live(harness, "--seal-seconds", "100")
    assert code == 2


def test_an_interrupted_run_resumes_without_repeating_transactions(harness):
    vm, contract, who, tmp_path = harness
    mock_model(vm)
    chain = DirectChain(vm, contract, who, fail_after=22)
    code, _ = run_live(harness, chain=chain)
    assert code == 2
    assert "simulated outage" in load_report(tmp_path)["fatal"]
    state_file = next((tmp_path / ".live").glob("run-*.json"))
    run_id = state_file.stem.removeprefix("run-")
    done_before = list(chain.log)
    chain.fail_after = None
    code, _ = run_live(harness, "--resume", run_id, chain=chain)
    report = load_report(tmp_path)
    assert code == 0 and failing(report) == [], failing(report)
    # No successful write was repeated: every (function, account) success happens at most as often
    # as the scenario intends, and opens happen exactly once per case.
    opens = [entry for entry in chain.log if entry[0] == "open_case" and entry[2]]
    assert len(opens) == 6
    assert len(chain.log) > len(done_before)


def test_a_late_start_is_refused_instead_of_racing_a_deadline(harness):
    vm, contract, who, tmp_path = harness
    mock_model(vm)
    chain = DirectChain(vm, contract, who)
    original = chain.write

    def slow_write(*args, **kwargs):
        chain.clock += 600     # every transaction takes ten minutes: the sealing window cannot hold
        return original(*args, **kwargs)

    chain.write = slow_write
    code, _ = run_live(harness, "--seal-seconds", "600", "--reveal-seconds", "300", chain=chain)
    report = load_report(tmp_path)
    assert code == 2 and "deadline" in report["fatal"]


def test_a_deposit_whose_receipt_was_lost_is_not_sent_again_on_resume(harness):
    vm, contract, who, tmp_path = harness
    mock_model(vm)
    chain = DirectChain(vm, contract, who)
    original = chain.write
    lost = {"done": False}

    def write(name, function, args, value=0, label="", expect="success"):
        record = original(name, function, args, value=value, label=label, expect=expect)
        if function == "deposit_credit" and name == "sponsor" and not lost["done"]:
            lost["done"] = True
            raise ChainError("receipt lost after the deposit landed")
        return record

    chain.write = write
    code, _ = run_live(harness, chain=chain)
    assert code == 2 and "receipt lost" in load_report(tmp_path)["fatal"]
    state_file = next((tmp_path / ".live").glob("run-*.json"))
    run_id = state_file.stem.removeprefix("run-")
    code, _ = run_live(harness, "--resume", run_id, chain=chain)
    report = load_report(tmp_path)
    assert code == 0 and failing(report) == [], failing(report)
    sponsor_deposits = [entry for entry in chain.log
                        if entry[0] == "deposit_credit" and entry[1] == "sponsor" and entry[2]]
    assert len(sponsor_deposits) == 1


def test_each_sealing_window_rejection_checks_the_clock_before_it_fires(harness):
    vm, contract, who, tmp_path = harness
    mock_model(vm)
    chain = DirectChain(vm, contract, who)
    original = chain.write
    landed = []

    def write(name, function, args, value=0, label="", expect="success"):
        in_window = expect == "revert" and function in (
            "seal_position", "resolve_case", "cancel_case", "reveal_position") and (
            "sealing deadline" in label or "seal" in label or "cancel once" in label)
        if in_window:
            chain.clock += 240      # each of these checks takes four minutes to settle
            landed.append((label, chain.clock))
        return original(name, function, args, value=value, label=label, expect=expect)

    chain.write = write
    run_live(harness, "--seal-seconds", "900", "--reveal-seconds", "600", chain=chain)
    report = load_report(tmp_path)
    state_file = next((tmp_path / ".live").glob("run-*.json"))
    seal_by = json.loads(state_file.read_text())["seal_by"]
    # No rejection check may land after the deadline: it would no longer be refused.
    assert landed, "at least the first check fires while the window is wide open"
    assert all(moment < seal_by for _, moment in landed), landed
    skipped = report["sections"].get("skipped", [])
    assert skipped and all(entry.startswith("sealing-window rejection:") for entry in skipped)
    assert "a claimant cannot reveal before the sealing deadline" in " ".join(skipped)
    assert all(c["passed"] for c in report["checks"] if "rejected" in c["name"]), failing(report)


def test_deploy_cannot_be_combined_with_resume(harness):
    vm, contract, who, tmp_path = harness
    chain = DirectChain(vm, contract, who)
    code, _ = run_live(harness, "--deploy", "--resume", "20260101000000", chain=chain)
    assert code == 2
    assert "--deploy and --resume cannot be combined" in load_report(tmp_path)["fatal"]
    assert chain.log == []


def test_a_run_interrupted_between_withdrawals_resumes_without_false_failures(harness):
    vm, contract, who, tmp_path = harness
    mock_model(vm)
    chain = DirectChain(vm, contract, who)
    original = chain.write
    state = {"withdrawals": 0, "armed": True}

    def write(name, function, args, value=0, label="", expect="success"):
        if function == "withdraw_credit" and expect == "success" and state["armed"]:
            state["withdrawals"] += 1
            if state["withdrawals"] == 2:
                raise ChainError("connection dropped during the withdrawals")
        return original(name, function, args, value=value, label=label, expect=expect)

    chain.write = write
    code, _ = run_live(harness, chain=chain)
    assert code == 2 and "connection dropped" in load_report(tmp_path)["fatal"]
    state["armed"] = False
    run_id = next((tmp_path / ".live").glob("run-*.json")).stem.removeprefix("run-")
    code, _ = run_live(harness, "--resume", run_id, chain=chain)
    report = load_report(tmp_path)
    assert code == 0 and failing(report) == [], failing(report)
    withdrawals = [entry for entry in chain.log if entry[0] == "withdraw_credit" and entry[2]]
    assert len(withdrawals) == len({entry[1] for entry in withdrawals}), "no account withdrew twice"
