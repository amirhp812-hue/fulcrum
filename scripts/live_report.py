"""Checks, the run report, and its Markdown / JSON rendering for the live end-to-end run."""

from __future__ import annotations

import datetime as dt
import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from scripts.live_chain import EXPLORER_ADDRESS, TxRecord, log, utc_now


@dataclass
class Check:
    name: str
    passed: bool
    expected: str
    observed: str
    section: str = ""


@dataclass
class Report:
    started: str = field(default_factory=utc_now)
    finished: str = ""
    environment: dict = field(default_factory=dict)
    checks: list = field(default_factory=list)
    txs: list = field(default_factory=list)
    sections: dict = field(default_factory=dict)
    fatal: str = ""

    def check(self, section: str, name: str, passed: bool, expected: Any, observed: Any) -> bool:
        record = Check(name, bool(passed), str(expected), str(observed), section)
        self.checks.append(record)
        log(("PASS " if passed else "FAIL ") + f"{section}: {name} (expected {expected}, saw {observed})")
        return bool(passed)

    @property
    def all_passed(self) -> bool:
        return not self.fatal and bool(self.checks) and all(c.passed for c in self.checks)


def _row(values: list) -> str:
    cells = [str(value).replace("|", "\\|").replace("\n", " ") for value in values]
    return "| " + " | ".join(cells) + " |"


def write_report(report: Report, directory: Path, contract: str) -> tuple[Path, Path]:
    directory.mkdir(parents=True, exist_ok=True)
    stamp = dt.datetime.now(dt.timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    json_path = directory / f"live-e2e-{stamp}.json"
    md_path = directory / f"live-e2e-{stamp}.md"
    passed = sum(1 for c in report.checks if c.passed)
    failed = len(report.checks) - passed
    payload = {
        "started": report.started, "finished": report.finished, "contract": contract,
        "environment": report.environment, "passed": passed, "failed": failed,
        "fatal": report.fatal, "checks": [c.__dict__ for c in report.checks],
        "transactions": [dict(t.__dict__, link=t.link) for t in report.txs],
        "sections": report.sections,
    }
    json_path.write_text(json.dumps(payload, indent=2, default=str))

    verdict = "PASS" if report.all_passed else "FAIL"
    lines = [
        f"# Fulcrum live end-to-end report - {verdict}", "",
        "- Network: GenLayer Studionet",
        f"- Contract: [{contract}]({EXPLORER_ADDRESS}{contract})",
        f"- Started / finished (UTC): {report.started} / {report.finished}",
        f"- Checks: **{passed} passed, {failed} failed**",
    ]
    for key, value in report.environment.items():
        lines.append(f"- {key}: `{value}`")
    if report.fatal:
        lines += ["", "## Run aborted", "", "```", report.fatal, "```"]

    umpire = report.sections.get("umpire", {})
    if umpire:
        lines += ["", "## What the umpire decided", "",
                  "| Case | Route | Estimate (permille) | Confidence | Struck mask | Final split (bps) "
                  "| Prompt SHA-256 | Rationale |",
                  "| --- | --- | --- | --- | --- | --- | --- | --- |"]
        for label, item in umpire.items():
            lines.append(_row([label, item["route"], item["estimate"], item["confidence"],
                               f"{item['tamper_mask']:#05b}", item["final_shares"],
                               (item["prompt_sha256"] or "-")[:14], item["rationale"] or "-"]))

    lines += ["", "## Checks", "", "| Result | Section | Check | Expected | Observed |",
              "| --- | --- | --- | --- | --- |"]
    for check in report.checks:
        lines.append(_row(["PASS" if check.passed else "**FAIL**", check.section, check.name,
                           check.expected, check.observed]))

    lines += ["", "## Transactions", "",
              "| # | Step | Account | Function | Result | Status | Seconds | Tx |",
              "| --- | --- | --- | --- | --- | --- | --- | --- |"]
    for number, tx in enumerate(report.txs, 1):
        link = f"[{tx.tx_hash[:12]}...]({tx.link})" if tx.tx_hash else (tx.note or "-")
        expected = " (expected revert)" if tx.expected == "revert" else ""
        lines.append(f"| {number} | {tx.label}{expected} | `{tx.account[:10]}...` | `{tx.function}` | "
                     f"{tx.result or '-'} | {tx.status or '-'} | {tx.seconds} | {link} |")

    lines += ["", "## Notes", "",
              "- Pass/fail is decided from state read back from the contract, not from receipts.",
              "- `FINISHED_WITH_ERROR` on a step marked *expected revert* is the desired outcome.",
              "- Every settled case is re-derived offline from the public proposals, the stored umpire "
              "estimate and the stored tamper mask; the split must match the contract's exactly.",
              "- Checks named *(model-dependent)* depend on what the real LLM answered. If one fails, "
              "read the rationale above before suspecting the contract: the deterministic rules around "
              "the model are covered by the checks that do not carry that label."]
    md_path.write_text("\n".join(lines) + "\n")
    return md_path, json_path


def tx_summary(records: list[TxRecord]) -> dict:
    return {"total": len(records), "failed": sum(1 for r in records if r.succeeded is False)}
