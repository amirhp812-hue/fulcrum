"""Network access for the live end-to-end run: Studionet through genlayer-py.

Studio v0.123 (Consensus v0.6) charges every deploy and write a transaction fee, so each one
carries an explicit ``fees`` object. Fees are paid from the sender's native balance, which is
why every test account holds a GEN buffer on top of what it deposits. A withdrawing caller pays
that fee from its own balance, so a withdrawal check has to be ``gained == credit - net_fee``.

Only thin, defensive wrappers live here. The wrapper is exercised without a network by the
fake-client tests in ``tests/direct/test_live_chain.py``.
"""

from __future__ import annotations

import datetime as dt
import json
import time
import urllib.error
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
STATE_DIR = ROOT / ".live"
EXPLORER_TX = "https://explorer-studio.genlayer.com/tx/"
EXPLORER_ADDRESS = "https://explorer-studio.genlayer.com/address/"
DEFAULT_RPC = "https://studio.genlayer.com/api"
GEN = 10**18

MIN_RPC_GAP_SECONDS = 1.5   # Studionet allows 60 requests per minute per IP; stay well below it
FEE_BUFFER = GEN            # every test account keeps 1 GEN of native balance for fees
MAX_NET_FEE = 10**16        # a settled call may cost at most 0.01 GEN net of the unused-fee refund
MAX_ATTEMPTS = 4            # transient RPC failures (rate limit, bad gateway, timeout) are retried
RECEIPT_INTERVAL_MS = 4000


def utc_now() -> str:
    return dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def log(message: str) -> None:
    print(f"[{dt.datetime.now().strftime('%H:%M:%S')}] {message}", flush=True)


class ChainError(RuntimeError):
    pass


@dataclass
class TxRecord:
    label: str
    account: str
    function: str
    tx_hash: str = ""
    status: str = ""
    result: str = ""
    seconds: float = 0.0
    expected: str = "success"
    note: str = ""

    @property
    def link(self) -> str:
        return EXPLORER_TX + self.tx_hash if self.tx_hash else ""

    @property
    def succeeded(self) -> bool | None:
        text = self.result.upper()
        if "FINISHED_WITH_RETURN" in text:
            return True
        if "FINISHED_WITH_ERROR" in text or "ERROR" in text:
            return False
        return None


class Chain:
    """What a scenario needs from a network. The real and the simulated chains implement it."""

    def now(self) -> int: ...
    def sleep_until(self, timestamp: int, reason: str) -> None: ...
    def address(self, name: str) -> str: ...
    def write(self, name: str, function: str, args: list, value: int = 0,
              label: str = "", expect: str = "success") -> TxRecord: ...
    def read(self, function: str, args: list) -> Any: ...
    def balance(self, name_or_address: str) -> int: ...
    def fund(self, name: str, wei: int) -> bool: ...


def find_address(node: Any, depth: int = 0) -> str:
    """The deployed contract address inside a deployment receipt (field names vary by node)."""
    if depth > 6:
        return ""
    keys = ("contract_address", "contractAddress", "created_address", "recipient", "to_address")
    if isinstance(node, dict):
        for key in keys:
            value = node.get(key)
            if isinstance(value, str) and value.startswith("0x") and len(value) == 42 \
                    and int(value, 16) != 0:
                return value
        for value in node.values():
            found = find_address(value, depth + 1)
            if found:
                return found
    elif isinstance(node, list):
        for value in node:
            found = find_address(value, depth + 1)
            if found:
                return found
    return ""


class GenLayerChain(Chain):
    """Studionet through genlayer-py."""

    def __init__(self, contract_address: str, state: dict, rpc_url: str | None,
                 wait_seconds: int, account_names: list[str], wait_until: str = "finalized"):
        try:
            from eth_account import Account
            from genlayer_py import create_account, create_client
            from genlayer_py.chains import studionet
        except ImportError as error:  # pragma: no cover - environment dependent
            raise ChainError(
                "genlayer-py is not installed. Run: python -m pip install -r requirements.txt"
            ) from error
        self._Account = Account
        self.contract = contract_address
        self.state = state
        self.rpc_url = rpc_url or self._chain_rpc(studionet)
        self.wait_seconds = wait_seconds
        self.wait_until = wait_until
        self._last_rpc = 0.0
        self.accounts: dict[str, Any] = {}
        for name in account_names:
            key = state["keys"].get(name)
            if key is None:
                account = create_account()
                state["keys"][name] = self._key_hex(account)
            else:
                account = Account.from_key(key)
            self.accounts[name] = account
        self.client = create_client(chain=studionet, account=self.accounts[account_names[0]])

    @staticmethod
    def _chain_rpc(chain) -> str:
        try:
            return chain.rpc_urls["default"]["http"][0]
        except Exception:  # noqa: BLE001
            return DEFAULT_RPC

    @staticmethod
    def _key_hex(account) -> str:
        key = getattr(account, "key", None) or getattr(account, "_private_key")
        text = key.hex() if hasattr(key, "hex") else str(key)
        return text if text.startswith("0x") else "0x" + text

    # ---- pacing and JSON-RPC
    def _throttle(self) -> None:
        gap = time.monotonic() - self._last_rpc
        if gap < MIN_RPC_GAP_SECONDS:
            time.sleep(MIN_RPC_GAP_SECONDS - gap)
        self._last_rpc = time.monotonic()

    def _rpc(self, method: str, params: list) -> Any:
        """JSON-RPC call that waits out rate limits and transient gateway errors."""
        for attempt in range(MAX_ATTEMPTS):
            self._throttle()
            try:
                return self._rpc_once(method, params)
            except ChainError as error:
                if attempt == MAX_ATTEMPTS - 1 or not self._transient(error):
                    raise
                time.sleep(5 * (attempt + 1))
        raise ChainError(f"{method}: unreachable")  # pragma: no cover

    def _rpc_once(self, method: str, params: list) -> Any:
        body = json.dumps({"jsonrpc": "2.0", "id": 1, "method": method, "params": params}).encode()
        request = urllib.request.Request(
            self.rpc_url, data=body,
            headers={"content-type": "application/json", "accept": "application/json",
                     "user-agent": "fulcrum-live-e2e/1.0 (+python-urllib)"},
        )
        try:
            with urllib.request.urlopen(request, timeout=60) as response:
                payload = json.loads(response.read().decode())
        except urllib.error.HTTPError as error:
            detail = error.read().decode(errors="replace")[:300]
            raise ChainError(f"{method}: HTTP {error.code} from {self.rpc_url}: {detail}") from error
        except (urllib.error.URLError, TimeoutError, ValueError) as error:
            raise ChainError(f"{method}: cannot reach {self.rpc_url}: {error}") from error
        if "error" in payload:
            raise ChainError(f"{method}: {payload['error']}")
        return payload.get("result")

    @staticmethod
    def _refused(error: Exception) -> bool:
        """The node rejected the request before doing anything with it."""
        text = str(error)
        return any(marker in text for marker in ("429", "Too Many Requests", "rate limit",
                                                 "Rate limit"))

    @staticmethod
    def _transient(error: Exception) -> bool:
        text = str(error)
        return any(marker in text for marker in (
            "429", "502", "503", "504", "Bad gateway", "Too Many Requests", "rate limit",
            "Rate limit", "invalid JSON", "timed out", "Connection", "cannot reach"))

    # ---- clock, accounts, balances
    def now(self) -> int:
        return int(time.time())

    def sleep_until(self, timestamp: int, reason: str) -> None:
        remaining = timestamp - self.now()
        if remaining > 0:
            log(f"waiting {remaining}s for {reason}")
        while True:
            remaining = timestamp - self.now()
            if remaining <= 0:
                return
            time.sleep(min(remaining, 30))

    def address(self, name: str) -> str:
        return self.accounts[name].address

    def balance(self, name_or_address: str) -> int:
        address = self.address(name_or_address) if name_or_address in self.accounts \
            else name_or_address
        return int(self._rpc("eth_getBalance", [address, "latest"]), 16)

    def fund(self, name: str, wei: int) -> bool:
        address = self.address(name)
        for params in ([address, wei], [address, hex(wei)]):
            try:
                self._rpc("sim_fundAccount", params)
                return True
            except Exception:  # noqa: BLE001
                continue
        return False

    # ---- receipts
    def _wait(self, tx_hash: str):
        retries = max(10, int(self.wait_seconds * 1000 / RECEIPT_INTERVAL_MS))
        return self.client.wait_for_transaction_receipt(
            transaction_hash=tx_hash, wait_until=self.wait_until,
            interval=RECEIPT_INTERVAL_MS, retries=retries,
        )

    @staticmethod
    def _get(node: Any, key: str) -> Any:
        return node.get(key) if isinstance(node, dict) else getattr(node, key, None)

    @classmethod
    def execution_outcome(cls, receipt: Any) -> tuple[str, str]:
        """(FINISHED_WITH_RETURN | FINISHED_WITH_ERROR | "", raw evidence).

        Only the final leader receipt and the top-level execution result are consulted.
        Validator receipts and nested history can contain errors that consensus overruled,
        and the consensus vote (for example MAJORITY_AGREE) never says whether a call reverted.
        """
        leader_text = ""
        consensus = cls._get(receipt, "consensus_data")
        leaders = cls._get(consensus, "leader_receipt") if consensus is not None else None
        if isinstance(leaders, (list, tuple)) and leaders:
            leader_text = str(cls._get(leaders[0], "execution_result") or "").upper()
        top = cls._get(receipt, "tx_execution_result_name")
        top_text = str(getattr(top, "name", top) or "").upper()
        evidence = f"leader={leader_text or '-'}, top={top_text or '-'}"
        if leader_text in ("SUCCESS", "ERROR"):
            outcome = "FINISHED_WITH_RETURN" if leader_text == "SUCCESS" else "FINISHED_WITH_ERROR"
            return outcome, evidence
        if top_text in ("FINISHED_WITH_RETURN", "FINISHED_WITH_ERROR"):
            return top_text, evidence
        return "", evidence

    def _dump_receipt(self, tx_hash: str, receipt: Any) -> None:
        try:
            folder = STATE_DIR / "receipts"
            folder.mkdir(parents=True, exist_ok=True)
            (folder / f"{tx_hash}.json").write_text(json.dumps(receipt, indent=2, default=str)[:60000])
        except Exception:  # noqa: BLE001
            pass

    @staticmethod
    def _field(receipt: Any, *names: str) -> str:
        for name in names:
            value = receipt.get(name) if isinstance(receipt, dict) else getattr(receipt, name, None)
            if value not in (None, ""):
                return str(getattr(value, "name", value))
        return ""

    # ---- contract calls
    def _write_fees(self, name: str, function: str, args: list, value: int) -> Any:
        """Consensus v0.6 fees for one write.

        The write is first simulated so that message allocations (for example the native transfer
        of ``withdraw_credit``) are priced. When the simulation fails or reverts (an expected-revert
        call, or a node that cannot simulate), the generic estimate is used instead.
        """
        self._throttle()
        try:
            return self.client.estimate_transaction_fees_for_write(
                address=self.contract, function_name=function, account=self.accounts[name],
                args=args, value=value,
            )
        except Exception:  # noqa: BLE001
            self._throttle()
            return self.client.estimate_transaction_fees()

    def write(self, name: str, function: str, args: list, value: int = 0,
              label: str = "", expect: str = "success") -> TxRecord:
        record = TxRecord(label or function, self.address(name), function, expected=expect)
        started = time.monotonic()
        try:
            tx_hash = ""
            fees = self._write_fees(name, function, args, value)
            for attempt in range(MAX_ATTEMPTS):
                self._throttle()
                try:
                    tx_hash = self.client.write_contract(
                        address=self.contract, function_name=function, account=self.accounts[name],
                        args=args, value=value, fees=fees,
                    )
                    break
                except Exception as error:  # noqa: BLE001
                    # A gateway error or timeout can arrive after the node accepted the transaction.
                    # A call that carries value is therefore retried only when the node refused it
                    # outright (rate limit); anything else is left to the caller to verify.
                    retryable = self._transient(error) and (value == 0 or self._refused(error))
                    if attempt == MAX_ATTEMPTS - 1 or not retryable:
                        raise
                    time.sleep(5 * (attempt + 1))
            record.tx_hash = str(tx_hash)
            receipt = self._wait(record.tx_hash)
            self._dump_receipt(record.tx_hash, receipt)
            record.status = self._field(receipt, "status_name", "statusName", "status")
            record.result, evidence = self.execution_outcome(receipt)
            vote = self._field(receipt, "result_name", "resultName")
            record.note = f"consensus={vote or '?'}; {evidence}"
        except Exception as error:  # noqa: BLE001
            record.note = f"{type(error).__name__}: {error}"
            if expect == "success":
                record.result = record.result or "SUBMISSION_ERROR"
        record.seconds = round(time.monotonic() - started, 1)
        return record

    def read(self, function: str, args: list) -> Any:
        for attempt in range(MAX_ATTEMPTS):
            self._throttle()
            try:
                return self.client.read_contract(address=self.contract, function_name=function,
                                                 args=args)
            except Exception as error:  # noqa: BLE001
                if attempt == MAX_ATTEMPTS - 1 or not self._transient(error):
                    raise
                time.sleep(5 * (attempt + 1))

    def deploy(self, code: str, deployer: str) -> str:
        """Deploy with explicit Consensus v0.6 fees; a deployment that errored is fatal."""
        self._throttle()
        fees = self.client.estimate_transaction_fees()
        tx_hash = ""
        for attempt in range(MAX_ATTEMPTS):
            self._throttle()
            try:
                tx_hash = str(self.client.deploy_contract(
                    code=code, args=[], account=self.accounts[deployer], fees=fees,
                ))
                break
            except Exception as error:  # noqa: BLE001
                if attempt == MAX_ATTEMPTS - 1 or not self._transient(error):
                    raise
                time.sleep(5 * (attempt + 1))
        receipt = self._wait(tx_hash)
        self._dump_receipt(tx_hash, receipt)
        outcome, evidence = self.execution_outcome(receipt)
        if outcome == "FINISHED_WITH_ERROR":
            raise ChainError(
                f"Deployment {tx_hash} finished with an error ({evidence}). Studio v0.123 / GenVM v0.4 "
                "rejects a contract whose header or runner hash is not the pinned v0.6.0-rc16 one; "
                "run python scripts/preflight.py and inspect the receipt in .live/receipts/."
            )
        found = find_address(receipt)
        if not found:
            raise ChainError(
                f"Deployment {tx_hash} finalized but the contract address could not be read "
                "from the receipt. Copy it from the Studionet explorer and pass --address."
            )
        return found
