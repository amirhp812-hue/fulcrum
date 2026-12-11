#!/usr/bin/env python3
"""End-to-end live test of Fulcrum on GenLayer Studionet, with a written report.

Run it from a GitHub Codespace (or any machine with internet access)::

    python scripts/live_e2e.py --deploy              # deploy contracts/fulcrum.py and run everything
    python scripts/live_e2e.py --address 0xYourFulcrum   # or run against a deployed contract

It drives six cases through the real network with real validators and a real LLM:

* A  two close proposals settle peacefully, without a model call;
* B  three far-apart proposals are decided by the blind two-pass umpire;
* C  one statement tries to instruct the umpire and is struck (bond forfeited, proposal dropped);
* D  one claimant never reveals: forfeited bond, default split;
* E  one claimant never seals: the case lapses and everything is returned;
* F  the sponsor cancels before anyone seals.

Along the way it fires the calls that must be rejected (a stranger sealing, a double seal, an early
resolve, a wrong-salt reveal, a stranger spending the umpire budget, a repeated resolve, ...) and
asserts that the ledger is untouched by each. Everything it asserts is read back from the contract,
and every settled split is re-derived offline from the public proposals, the stored umpire estimate
and the stored tamper mask. A Markdown and a JSON report are written to ./reports/.

Studio v0.123 (Consensus v0.6) charges every deploy and write a transaction fee, so each one carries
an explicit ``fees`` object, and every test account holds a 1 GEN fee buffer on top of what it
deposits. A withdrawing caller pays that fee from its own native balance, so the withdrawal check is
``gained == credit - net_fee``.

The whole run shares one sealing window and one reveal window (defaults: 35 and 20 minutes), so it
takes roughly 45-70 minutes. Use ``--only A,B`` for a shorter run of a subset.
"""

from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import os
import platform
import subprocess
import sys
import traceback
from pathlib import Path
from typing import Callable

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from scripts import fulcrum_tools as tools  # noqa: E402,F401  (re-exported for the rehearsal)
from scripts import live_chain  # noqa: E402
from scripts.live_chain import ChainError, FEE_BUFFER, GenLayerChain, log, utc_now  # noqa: E402
from scripts.live_report import Report, write_report  # noqa: E402
from scripts.live_scenarios import (  # noqa: E402
    ACCOUNTS, CASES, REQUIRED_FEATURES, Scenario,
)

CONTRACT_PATH = ROOT / "contracts" / "fulcrum.py"
REPORT_DIR = ROOT / "reports"
MIN_SEAL_SECONDS = 600
MIN_REVEAL_SECONDS = 300


def git_output(*args: str) -> str:
    try:
        return subprocess.check_output(["git", *args], cwd=ROOT, text=True,
                                       stderr=subprocess.DEVNULL).strip()
    except Exception:  # noqa: BLE001
        return ""


def environment_info(chain_name: str) -> dict:
    info = {"python": platform.python_version(), "platform": platform.platform(),
            "network": chain_name, "git_commit": git_output("rev-parse", "HEAD") or "unknown",
            "contract_sha256": hashlib.sha256(CONTRACT_PATH.read_bytes()).hexdigest()}
    for package in ("genlayer-py", "genlayer-test"):
        try:
            from importlib.metadata import version
            info[package] = version(package)
        except Exception:  # noqa: BLE001
            info[package] = "not installed"
    return info


def load_state(resume: str | None) -> tuple[dict, Path]:
    state_dir = live_chain.STATE_DIR
    if resume:
        candidate = state_dir / f"run-{resume}.json"
        if not candidate.exists():
            raise ChainError(f"No saved run {resume} in {state_dir}")
        return json.loads(candidate.read_text()), candidate
    run_id = dt.datetime.now(dt.timezone.utc).strftime("%Y%m%d%H%M%S")
    state = {"run_id": run_id, "keys": {}}
    keys_file = state_dir / "accounts.json"
    if keys_file.exists():
        state["keys"] = json.loads(keys_file.read_text())
    return state, state_dir / f"run-{run_id}.json"


def parse_only(text: str | None) -> set | None:
    if not text:
        return None
    letters = {part.strip().upper() for part in text.split(",") if part.strip()}
    known = {spec.key for spec in CASES}
    unknown = letters - known
    if unknown or not letters:
        raise ChainError(f"--only takes a comma-separated subset of {','.join(sorted(known))}")
    return letters


def preflight_contract(chain, report: Report) -> dict:
    info = chain.read("get_info", [])
    report.check("0. Preflight", "contract answers get_info as Fulcrum", info.get("name") == "Fulcrum",
                 "Fulcrum", info.get("name"))
    report.environment["contract_version"] = info.get("version")
    features = list(info.get("features") or [])
    report.check("0. Preflight", "contract is v1.x with every feature this run exercises",
                 str(info.get("version", "")).startswith("1.")
                 and all(f in features for f in REQUIRED_FEATURES),
                 f"1.x with {REQUIRED_FEATURES}", f"{info.get('version')} with {features}")
    return info


def main(argv: list[str] | None = None, chain_factory: Callable | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawTextHelpFormatter)
    parser.add_argument("--address", default=os.environ.get("FULCRUM_ADDRESS"),
                        help="deployed Fulcrum contract (or env FULCRUM_ADDRESS)")
    parser.add_argument("--deploy", action="store_true", help="deploy contracts/fulcrum.py first")
    parser.add_argument("--seal-seconds", type=int, default=2100,
                        help=f"sealing window of every case (min {MIN_SEAL_SECONDS})")
    parser.add_argument("--reveal-seconds", type=int, default=1200,
                        help=f"reveal window of every case (min {MIN_REVEAL_SECONDS})")
    parser.add_argument("--wait-seconds", type=int, default=900, help="per-transaction wait budget")
    parser.add_argument("--wait-until", choices=["finalized", "decided"], default="finalized",
                        help="receipt status to wait for (decided is faster, finalized is safer)")
    parser.add_argument("--rpc-url", default=os.environ.get("GENLAYER_RPC_URL"))
    parser.add_argument("--resume", help="run id from a previous (interrupted) run")
    parser.add_argument("--only", help="run only these cases, for example A,B")
    parser.add_argument("--check-only", action="store_true",
                        help="verify tooling and RPC reachability, then stop")
    args = parser.parse_args(argv)

    report = Report()
    report.environment = environment_info("studionet")
    contract = args.address or ""
    exit_code = 1
    state: dict = {}
    try:
        if args.seal_seconds < MIN_SEAL_SECONDS or args.reveal_seconds < MIN_REVEAL_SECONDS:
            raise ChainError(f"--seal-seconds must be >= {MIN_SEAL_SECONDS} and --reveal-seconds "
                             f">= {MIN_REVEAL_SECONDS}: the transactions of a run need that long")
        only = parse_only(args.only)
        if args.deploy and args.resume:
            raise ChainError("--deploy and --resume cannot be combined: a resumed run continues on "
                             "the contract saved in its run file. Drop --deploy.")
        state, state_path = load_state(args.resume)
        if not contract and not args.deploy and not chain_factory:
            raise ChainError("Pass --address of your deployed Fulcrum contract, or use --deploy.")
        chain = (chain_factory(state) if chain_factory
                 else GenLayerChain(contract or "0x" + "0" * 40, state, args.rpc_url,
                                    args.wait_seconds, ACCOUNTS, args.wait_until))
        live_chain.STATE_DIR.mkdir(parents=True, exist_ok=True)
        (live_chain.STATE_DIR / "accounts.json").write_text(json.dumps(state["keys"], indent=2))
        if args.deploy and not chain_factory:
            if chain.balance("sponsor") < FEE_BUFFER:
                chain.fund("sponsor", 2 * FEE_BUFFER)
            log("deploying contracts/fulcrum.py")
            contract = chain.deploy(CONTRACT_PATH.read_text(), "sponsor")
            chain.contract = contract
            state["contract"] = contract
            log(f"deployed at {contract}")
        elif args.resume and state.get("contract") and not contract:
            contract = state["contract"]
            chain.contract = contract
        state["contract"] = contract or state.get("contract", "")
        preflight_contract(chain, report)
        scenario = Scenario(chain, report, state, args.seal_seconds, args.reveal_seconds, state_path,
                            only)
        if args.check_only:
            scenario.print_funding_plan()
            try:
                page = chain.read("list_cases", [0, 1])
                count = chain.read("get_case_count", [])
                record = chain.read("get_record", [chain.address("sponsor")])
                report.check("0. Preflight", "read API answers (index, count, record)",
                             "entries" in page and int(count) >= 0 and "cases_opened" in record,
                             "list_cases / get_case_count / get_record", "answered")
            except Exception as error:  # noqa: BLE001
                report.check("0. Preflight", "read API answers (index, count, record)", False,
                             "answered", f"{type(error).__name__}: {error}")
            log("check-only run finished: tooling and contract are reachable")
            return 0 if report.all_passed else 1
        scenario.run()
        exit_code = 0 if report.all_passed else 1
    except ChainError as error:
        report.fatal = str(error)
        exit_code = 2
    except KeyboardInterrupt:
        report.fatal = "Interrupted. Resume with --resume " + str(state.get("run_id", ""))
        exit_code = 130
    except Exception:  # noqa: BLE001
        report.fatal = traceback.format_exc()
        exit_code = 2
    finally:
        report.finished = utc_now()
        if report.checks or report.fatal:
            md_path, json_path = write_report(report, REPORT_DIR, contract or "(none)")
            log(f"report written: {os.path.relpath(md_path)} and {json_path.name}")
        if report.fatal:
            log("ABORTED: " + report.fatal.strip().splitlines()[-1])
        passed = sum(1 for c in report.checks if c.passed)
        log(f"{passed}/{len(report.checks)} checks passed")
    return exit_code


if __name__ == "__main__":
    sys.exit(main())
