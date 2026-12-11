# Deploying and testing Fulcrum on Studionet

Target: GenLayer Studionet (Studio v0.123, Consensus v0.6), GenVM v0.4, chain id 61999,
RPC `https://studio.genlayer.com/api`, explorer `https://explorer-studio.genlayer.com`.

## 1. Offline gate (no network)

```bash
python -m pip install -r requirements.txt
export GENVM_VERSION=v0.6.0-rc16
python scripts/preflight.py
```

The gate checks, in order: the contract header (`# v0.4.0` and the pinned `py-genlayer` dependency line),
pinned tooling versions, byte-compilation, `genvm-lint lint`, the ABI generated with the runner's own SDK
against `artifacts/fulcrum.abi.json`, and every test in `tests/direct` with zero skips.
`python scripts/preflight.py --write-schema` refreshes the ABI after a contract change.

## 2. Deploy

The contract has no constructor arguments and no owner.

* **Studio UI:** paste `contracts/fulcrum.py`, choose Studionet, deploy. Make sure the deploying account holds
  GEN: Consensus v0.6 charges a fee for deploys and writes.
* **Script:** `python scripts/live_e2e.py --deploy` creates throw-away accounts in `.live/accounts.json`,
  funds them through `sim_fundAccount`, deploys the contract, and then runs the whole live test.
  The contract address is printed and stored in the run file (`.live/run-<id>.json`).

Confirm the deployment with the read-only check:

```bash
python scripts/live_e2e.py --address 0xYourFulcrum --check-only
```

It reads `get_info`, `list_cases`, `get_case_count` and `get_record` and prints the funding plan.

## 3. Live end-to-end run

```bash
scripts/run_live_e2e.sh --deploy            # in a GitHub Codespace (devcontainer included)
# or
python scripts/live_e2e.py --address 0xYourFulcrum
```

Timeline of a default run (all six cases share the windows):

| Phase | What happens | Wall time |
| --- | --- | --- |
| Funding | fund five accounts, 1 GEN fee buffer each plus deposits | ~1 min |
| Open | one deposit, six cases opened (A to F), F cancelled right away | ~5 min |
| Seal | claimants seal; rejected calls (stranger, double seal) fire here | inside the 35 min window |
| Lapse | case E resolves as lapsed after the sealing deadline | right after the window |
| Reveal | claimants reveal; wrong-salt reveal must fail | inside the 20 min window |
| Resolve | A peaceful, B and C through the umpire, D default | 5 to 20 min depending on validators |
| Views and withdrawals | read APIs, offline re-derivation, credit withdrawals | ~5 min |

The run is **resumable**: every completed step is recorded in `.live/run-<id>.json`. If the process or the
Codespace stops, continue with `python scripts/live_e2e.py --resume <id>`; the run id is printed at the start
and shown in the report.

Flags worth knowing:

* `--seal-seconds` / `--reveal-seconds`: lengthen the windows if the network is slow (a seal or reveal
  that arrives after the deadline is rejected, so the runner refuses windows shorter than 10 and 5 minutes).
* `--wait-until decided` is faster than `finalized` but returns before the appeal window closes.
* `--only A,B`: a quick subset; the funding plan and checks adapt to it.

### Reading the report

`reports/live-e2e-<UTC timestamp>.md` lists every check with expected and observed values, the umpire's
decisions (route, estimate in permille, confidence, struck mask, final split, prompt hash, rationale), and every
transaction with an explorer link. The JSON twin has the same data.

* A failing check without the *(model-dependent)* label points at the contract or the tooling.
* A failing *(model-dependent)* check (for example, "the estimate of case B lands near the 60/30/10 split of the documented
  hours") says the real model answered differently from what the charter implies;
  read the rationale before suspecting code. The money rules are still verified by the other checks.

### Fees (Consensus v0.6)

Every write carries a `fees` object from `estimate_transaction_fees_for_write` (fallback
`estimate_transaction_fees`). The caller pays the fee from native balance, so each account keeps a 1 GEN
buffer, and a withdrawal check is `balance gained == credit - net_fee` with `0 <= net_fee <= 0.01 GEN`.
Requests are spaced 1.5 s apart and retried on 429 / 502 / 503 / 504 and timeouts.

## 4. Troubleshooting

| Symptom | Likely cause | What to do |
| --- | --- | --- |
| `HTTP 429` or `cannot reach` at the start | rate limit or network | the client retries; rerun with `--resume` if it aborted |
| `insufficient funds` on a write | fee buffer drained | run again; the funding phase tops accounts up |
| `Sealing is closed` / `Reveal window is not open` | the step ran after its deadline | rerun with longer `--seal-seconds` / `--reveal-seconds` |
| `Umpire cooldown is active` | resolving again too soon after a failed call | wait; the runner already waits for the cooldown |
| umpire results stay `inconclusive` | the model is not confident or its two passes disagree | the case falls back to the default split after 3 such results; this is the designed safe path |
| `genvm-lint` cannot find the runner | old linter command used | use `scripts/abi_schema.py` for schema, `genvm-lint lint` for lint |

## 5. Calling the contract yourself

Compute a commitment with the client helpers:

```python
from scripts import fulcrum_tools as t

sponsor = "0xSponsorAddressLowercase..."
claimant = "0xClaimantAddressLowercase..."
key = t.case_key(sponsor, "grant-2026")
salt = t.new_salt()
statement = "I wrote the compiler backend and 140 documented hours of review."
shares = [6000, 4000]                      # basis points, one per claimant in case order
commitment = t.commitment(key, claimant, statement, shares, salt)
# seal_position(sponsor, "grant-2026", commitment)
# later: reveal_position(sponsor, "grant-2026", statement, "6000,4000", salt)
```

Keep the salt and the exact statement: the reveal must reproduce them byte for byte after whitespace
normalisation.
