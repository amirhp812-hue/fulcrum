"""GenLayerChain against a fake genlayer-py client: Consensus v0.6 fees and error handling.

Studio v0.123 rejects deploys and writes that carry no ``fees``. Nothing here touches a network:
the client is a recorder, so the wrapper logic of scripts/live_chain.py (fee estimation and its
fallback, failed-deploy detection, retries, receipt interpretation) is pinned without a live run.
"""

import pytest

import scripts.live_chain as chain_module
from scripts.live_chain import ChainError, GenLayerChain, find_address

CONTRACT_ADDRESS = "0x" + "ab" * 20
DEPLOYED_ADDRESS = "0x" + "cd" * 20
WRITE_FEES = {"distribution": {"marker": "write"}, "feeValue": 111}
GENERIC_FEES = {"distribution": {"marker": "generic"}, "feeValue": 222}


class _Account:
    address = "0x" + "11" * 20


def _receipt(result="SUCCESS", **extra):
    receipt = {
        "status_name": "FINALIZED",
        "consensus_data": {"leader_receipt": [{"execution_result": result}]},
    }
    receipt.update(extra)
    return receipt


class FakeClient:
    def __init__(self, write_estimate_error=None, receipt=None, write_errors=None):
        self.write_estimate_error = write_estimate_error
        self.receipt = receipt if receipt is not None else _receipt()
        self.write_errors = list(write_errors or [])
        self.calls = []

    def estimate_transaction_fees_for_write(self, **kwargs):
        self.calls.append(("estimate_for_write", kwargs))
        if self.write_estimate_error:
            raise self.write_estimate_error
        return WRITE_FEES

    def estimate_transaction_fees(self, *args, **kwargs):
        self.calls.append(("estimate", kwargs))
        return GENERIC_FEES

    def write_contract(self, **kwargs):
        self.calls.append(("write_contract", kwargs))
        if self.write_errors:
            raise self.write_errors.pop(0)
        return "0xwrite"

    def deploy_contract(self, **kwargs):
        self.calls.append(("deploy_contract", kwargs))
        return "0xdeploy"

    def wait_for_transaction_receipt(self, **kwargs):
        self.calls.append(("wait", kwargs))
        return self.receipt

    def read_contract(self, **kwargs):
        self.calls.append(("read", kwargs))
        if self.write_errors:
            raise self.write_errors.pop(0)
        return {"ok": True}

    def names(self):
        return [name for name, _ in self.calls]

    def kwargs_of(self, name):
        return next(kwargs for call, kwargs in self.calls if call == name)


@pytest.fixture
def make_chain(monkeypatch, tmp_path):
    monkeypatch.setattr(chain_module, "MIN_RPC_GAP_SECONDS", 0)
    monkeypatch.setattr(chain_module, "STATE_DIR", tmp_path / ".live")
    monkeypatch.setattr(chain_module.time, "sleep", lambda seconds: None)

    def build(client):
        chain = GenLayerChain.__new__(GenLayerChain)
        chain.contract = CONTRACT_ADDRESS
        chain.state = {"keys": {}}
        chain.rpc_url = chain_module.DEFAULT_RPC
        chain.wait_seconds = 60
        chain.wait_until = "finalized"
        chain._last_rpc = 0.0
        chain.accounts = {"sponsor": _Account(), "ada": _Account()}
        chain.client = client
        return chain

    return build


# ---------------------------------------------------------------------------- writes


def test_a_write_carries_fees_estimated_for_that_exact_write(make_chain):
    client = FakeClient()
    chain = make_chain(client)
    record = chain.write("ada", "withdraw_credit", [], label="withdraw")
    assert client.names() == ["estimate_for_write", "write_contract", "wait"]
    assert client.kwargs_of("write_contract")["fees"] == WRITE_FEES
    estimate = client.kwargs_of("estimate_for_write")
    assert estimate["function_name"] == "withdraw_credit" and estimate["address"] == CONTRACT_ADDRESS
    assert record.result == "FINISHED_WITH_RETURN" and record.tx_hash == "0xwrite"
    assert record.status == "FINALIZED"


def test_the_value_of_a_payable_write_is_estimated_and_sent(make_chain):
    client = FakeClient()
    chain = make_chain(client)
    chain.write("sponsor", "deposit_credit", [], value=7)
    assert client.kwargs_of("estimate_for_write")["value"] == 7
    assert client.kwargs_of("write_contract")["value"] == 7


def test_a_failed_simulation_falls_back_to_the_generic_estimate(make_chain):
    client = FakeClient(write_estimate_error=RuntimeError("execution reverted"))
    chain = make_chain(client)
    record = chain.write("ada", "resolve_case", ["0x1", "case"], expect="revert")
    assert client.names() == ["estimate_for_write", "estimate", "write_contract", "wait"]
    assert client.kwargs_of("write_contract")["fees"] == GENERIC_FEES
    assert record.expected == "revert"


def test_the_wait_status_is_configurable(make_chain):
    client = FakeClient()
    chain = make_chain(client)
    chain.wait_until = "decided"
    chain.write("ada", "withdraw_credit", [])
    assert client.kwargs_of("wait")["wait_until"] == "decided"


def test_a_reverted_call_is_reported_from_the_leader_receipt_only(make_chain):
    client = FakeClient(receipt=_receipt("ERROR", result_name="MAJORITY_AGREE"))
    chain = make_chain(client)
    record = chain.write("ada", "reveal_position", [])
    assert record.result == "FINISHED_WITH_ERROR" and record.succeeded is False
    assert "MAJORITY_AGREE" in record.note


def test_the_top_level_result_is_used_when_the_leader_receipt_is_missing(make_chain):
    client = FakeClient(receipt={"status_name": "FINALIZED",
                                 "tx_execution_result_name": "FINISHED_WITH_RETURN"})
    chain = make_chain(client)
    assert chain.write("ada", "withdraw_credit", []).result == "FINISHED_WITH_RETURN"


def test_an_unreadable_receipt_is_neither_success_nor_failure(make_chain):
    client = FakeClient(receipt={"status_name": "PENDING"})
    chain = make_chain(client)
    record = chain.write("ada", "withdraw_credit", [])
    assert record.result == "" and record.succeeded is None


def test_transient_submission_errors_are_retried(make_chain):
    client = FakeClient(write_errors=[RuntimeError("HTTP 429 Too Many Requests"),
                                      RuntimeError("502 Bad gateway")])
    chain = make_chain(client)
    record = chain.write("ada", "withdraw_credit", [])
    assert client.names().count("write_contract") == 3
    assert record.result == "FINISHED_WITH_RETURN"


def test_a_call_that_carries_value_is_retried_only_when_the_node_refused_it(make_chain):
    # A rate limit is a refusal: nothing was accepted, so sending again cannot duplicate the deposit.
    client = FakeClient(write_errors=[RuntimeError("HTTP 429 Too Many Requests")])
    record = make_chain(client).write("ada", "deposit_credit", [], value=10**15)
    assert client.names().count("write_contract") == 2
    assert record.result == "FINISHED_WITH_RETURN"
    # A gateway error can arrive after the node accepted the transaction: never send it twice.
    for text in ("502 Bad gateway", "504 Gateway Timeout", "request timed out", "Connection reset"):
        client = FakeClient(write_errors=[RuntimeError(text)])
        record = make_chain(client).write("ada", "deposit_credit", [], value=10**15)
        assert client.names().count("write_contract") == 1, text
        assert record.result == "SUBMISSION_ERROR", text


def test_a_permanent_submission_error_is_not_retried(make_chain):
    client = FakeClient(write_errors=[RuntimeError("insufficient funds for fees")])
    chain = make_chain(client)
    record = chain.write("ada", "withdraw_credit", [])
    assert client.names().count("write_contract") == 1
    assert record.result == "SUBMISSION_ERROR" and "insufficient funds" in record.note


def test_a_refused_expected_revert_does_not_look_like_a_success(make_chain):
    client = FakeClient(write_errors=[RuntimeError("execution reverted")])
    chain = make_chain(client)
    record = chain.write("ada", "withdraw_credit", [], expect="revert")
    assert record.result == "" and record.succeeded is None and "execution reverted" in record.note


# --------------------------------------------------------------------------- deploy


def test_deploy_uses_the_generic_fee_estimate_and_returns_the_address(make_chain):
    client = FakeClient(receipt=_receipt(contract_address=DEPLOYED_ADDRESS))
    chain = make_chain(client)
    assert chain.deploy("code", "sponsor") == DEPLOYED_ADDRESS
    assert client.names() == ["estimate", "deploy_contract", "wait"]
    assert client.kwargs_of("deploy_contract")["fees"] == GENERIC_FEES
    assert client.kwargs_of("deploy_contract")["code"] == "code"


def test_a_deploy_that_errored_is_fatal_and_says_how_to_inspect_it(make_chain):
    client = FakeClient(receipt=_receipt("ERROR"))
    chain = make_chain(client)
    with pytest.raises(ChainError, match="finished with an error"):
        chain.deploy("code", "sponsor")


def test_a_deploy_without_a_readable_address_is_fatal(make_chain):
    chain = make_chain(FakeClient(receipt=_receipt()))
    with pytest.raises(ChainError, match="--address"):
        chain.deploy("code", "sponsor")


def test_the_address_is_found_in_nested_receipts():
    nested = {"a": [{"b": {"contractAddress": DEPLOYED_ADDRESS}}]}
    assert find_address(nested) == DEPLOYED_ADDRESS
    assert find_address({"contract_address": "0x" + "0" * 40}) == ""
    assert find_address({"x": "0x12"}) == ""


# ----------------------------------------------------------------------- reads, rpc


def test_reads_retry_transient_errors_only(make_chain):
    client = FakeClient(write_errors=[RuntimeError("Connection reset")])
    chain = make_chain(client)
    assert chain.read("get_info", []) == {"ok": True}
    assert client.names().count("read") == 2
    client = FakeClient(write_errors=[ValueError("no such function")])
    with pytest.raises(ValueError):
        make_chain(client).read("nope", [])


def test_funding_tries_both_parameter_encodings(make_chain, monkeypatch):
    chain = make_chain(FakeClient())
    calls = []

    def rpc(method, params):
        calls.append((method, params))
        if isinstance(params[1], int):
            raise ChainError("bad params")
        return True

    monkeypatch.setattr(chain, "_rpc", rpc)
    assert chain.fund("ada", 5) is True
    assert calls[0][1][1] == 5 and calls[1][1][1] == "0x5"


def test_funding_reports_failure_when_the_node_refuses(make_chain, monkeypatch):
    chain = make_chain(FakeClient())
    monkeypatch.setattr(chain, "_rpc", lambda method, params: (_ for _ in ()).throw(ChainError("no")))
    assert chain.fund("ada", 5) is False


def test_balance_reads_hex_from_the_node(make_chain, monkeypatch):
    chain = make_chain(FakeClient())
    monkeypatch.setattr(chain, "_rpc", lambda method, params: hex(12345))
    assert chain.balance("ada") == 12345
    assert chain.balance("0x" + "22" * 20) == 12345


@pytest.mark.parametrize("text,transient", [
    ("HTTP 429 from rpc", True), ("502 Bad gateway", True), ("Rate limit exceeded", True),
    ("cannot reach https://x", True), ("timed out", True), ("execution reverted", False),
    ("insufficient funds", False),
])
def test_transient_error_classification(text, transient):
    assert GenLayerChain._transient(RuntimeError(text)) is transient
