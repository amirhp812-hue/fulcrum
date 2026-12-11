"""Release gate: source rules, lint, ABI schema (runner v0.6.0-rc16) and every Direct Mode test.

    python scripts/preflight.py                 # full gate
    python scripts/preflight.py --write-schema  # also refresh artifacts/fulcrum.abi.json
    python scripts/preflight.py --quick         # source rules, lint and schema only (no tests)
"""

from __future__ import annotations

import ast
import hashlib
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CONTRACTS = ROOT / "contracts"
CONTRACT = CONTRACTS / "fulcrum.py"
SCHEMA = ROOT / "artifacts" / "fulcrum.abi.json"
ABI_SCHEMA_TOOL = ROOT / "scripts" / "abi_schema.py"
# GenVM v0.4 runner served by Studio v0.123 (Consensus v0.6).
GENVM_VERSION = "v0.6.0-rc16"
# Line 1 / line 2 of every GenVM v0.4 contract. The dependency hash pins the py-genlayer SDK.
EXPECTED_HEADER = "# v0.4.0"
EXPECTED_DEPENDS = '# { "Depends": "py-genlayer:kzybg95x1gn21dw72m7hyg0maaap04n4nx55j9yt6fkdqxtz6bz0" }'
REQUIRED_PINS = {"genlayer-py": "0.19.0", "genlayer-test": "0.30.0", "genvm-linter": "0.11.0"}
WRITE_SCHEMA = "--write-schema" in sys.argv
QUICK = "--quick" in sys.argv


def fail(message: str) -> None:
    raise SystemExit(f"preflight FAILED: {message}")


def check_source() -> tuple[bytes, str]:
    sources = sorted(CONTRACTS.glob("*.py"))
    if sources != [CONTRACT]:
        fail(f"exactly one deployable contract is expected (contracts/fulcrum.py); found "
             f"{[p.name for p in sources]}")
    raw = CONTRACT.read_bytes()
    if b"\r" in raw:
        fail("contracts/fulcrum.py must use LF line endings")
    source = raw.decode("utf-8")
    lines = source.splitlines()
    if len(lines) < 2 or lines[0] != EXPECTED_HEADER:
        fail(f"line 1 of the contract must be exactly {EXPECTED_HEADER!r}")
    if lines[1] != EXPECTED_DEPENDS:
        fail("line 2 of the contract must pin the py-genlayer dependency exactly")
    version = re.search(r'^VERSION\s*=\s*"(\d+\.\d+\.\d+)"\s*$', source, re.MULTILINE)
    if not version:
        fail("contract must define VERSION = \"x.y.z\"")
    # datetime.now() is fine: inside GenVM it returns the transaction timestamp, not the host clock.
    if re.search(r"(?m)^\s*(import random|import time|from random |from time )", source):
        fail("the contract must not import random or time (use the transaction timestamp)")
    ast.parse(source, filename=str(CONTRACT))
    if re.search(r"[^\x00-\x7f]", source):
        fail("contract source must be pure ASCII (no stray non-ASCII characters)")
    return raw, version.group(1)


def check_requirements() -> None:
    pins: dict[str, str] = {}
    for line in (ROOT / "requirements.txt").read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        pin = re.fullmatch(r"([A-Za-z0-9_.-]+)(==|>=)(\d+(?:\.\d+)*)", line)
        if not pin or (pin.group(2) == ">=" and pin.group(1) not in {"pytest", "cloudpickle"}):
            fail(f"release dependency must be pinned to an exact version: {line}")
        pins[pin.group(1)] = pin.group(3)
    for package, version in REQUIRED_PINS.items():
        if pins.get(package) != version:
            fail(f"requirements.txt must pin {package}=={version} (found {pins.get(package)})")
    if "pytest" not in pins:
        fail("requirements.txt must list pytest")


def find_linter() -> str:
    lint = shutil.which("genvm-lint") or shutil.which("genvm-lint.exe")
    if not lint:
        candidate = Path(sys.executable).with_name("genvm-lint.exe" if os.name == "nt" else "genvm-lint")
        if candidate.exists():
            lint = str(candidate)
    if not lint:
        fail("genvm-lint is required; install requirements.txt")
    return lint


def check_schema(env: dict) -> str:
    with tempfile.TemporaryDirectory() as temp_dir:
        generated = Path(temp_dir) / "fulcrum.abi.json"
        subprocess.run([sys.executable, str(ABI_SCHEMA_TOOL), str(CONTRACT), "--runner", GENVM_VERSION,
                        "--output", str(generated)], cwd=ROOT, check=True, env=env)
        if WRITE_SCHEMA:
            SCHEMA.parent.mkdir(exist_ok=True)
            SCHEMA.write_bytes(generated.read_bytes())
            print(f"wrote {SCHEMA.relative_to(ROOT)}")
        elif SCHEMA.exists() and generated.read_bytes() != SCHEMA.read_bytes():
            fail("generated ABI differs from the tracked artifacts/fulcrum.abi.json "
                 "(run: python scripts/preflight.py --write-schema)")
    return "matches tracked file" if SCHEMA.exists() else "generated OK (no tracked copy yet)"


def run_tests(env: dict) -> tuple[int, int]:
    test = subprocess.run([sys.executable, "-m", "pytest", "tests/direct", "-q"], cwd=ROOT,
                          capture_output=True, text=True, env=env)
    print(test.stdout, end="")
    print(test.stderr, end="", file=sys.stderr)
    if test.returncode:
        raise SystemExit(test.returncode)
    summary = test.stdout + "\n" + test.stderr
    # "12 passed, 3 warnings in 4.2s" is a clean run; warnings are tolerated, skips and failures are not.
    tail = re.search(r"(?m)^=*\s*((?:\d+ \w+(?:, )?)+)\s+in\s[\d.]+s", summary)
    if not tail:
        fail("pytest summary count could not be verified")
    counts = {word: int(number) for number, word in re.findall(r"(\d+) (\w+)", tail.group(1))}
    passed, skipped = counts.get("passed", 0), counts.get("skipped", 0)
    bad = counts.get("failed", 0) + counts.get("error", 0) + counts.get("errors", 0)
    if not passed or skipped or bad:
        fail(f"tests must pass with zero skips: passed={passed} skipped={skipped} failed/errors={bad}")
    return passed, skipped


def main() -> None:
    raw, version = check_source()
    check_requirements()
    subprocess.run([sys.executable, "-m", "compileall", "-q", "contracts", "tests", "scripts"],
                   cwd=ROOT, check=True)

    env = os.environ.copy()
    env["GENVM_VERSION"] = GENVM_VERSION
    # Static safety rules. genvm-linter 0.11.0 cannot unpack the .zip runners of GenVM v0.4, so its
    # ``validate`` / ``schema`` commands are replaced by scripts/abi_schema.py, which loads the SDK of
    # the pinned runner exactly like genlayer-test does.
    subprocess.run([find_linter(), "lint", str(CONTRACT)], cwd=ROOT, check=True, env=env)
    schema_state = check_schema(env)

    passed = skipped = 0
    if not QUICK:
        passed, skipped = run_tests(env)

    print(f"genvm_runner={GENVM_VERSION}")
    print(f"contract_version={version}")
    print(f"contract_sha256={hashlib.sha256(raw).hexdigest()}")
    print(f"contract_source_bytes={len(raw)}")
    print(f"direct_mode_tests={passed if not QUICK else 'skipped (--quick)'}")
    print(f"tests_skipped={skipped}")
    print("deployable_contract_sources=1")
    print("lint=PASS")
    print(f"schema={schema_state}")
    print("preflight=PASS")


if __name__ == "__main__":
    main()
