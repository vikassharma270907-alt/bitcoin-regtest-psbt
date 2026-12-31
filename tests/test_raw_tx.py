"""Unit and live regtest tests for cookie-first RPC config and raw tx PSBT workflow."""

from __future__ import annotations

import base64
from decimal import Decimal
from pathlib import Path

import pytest

from regtest_psbt.raw_tx import run_raw_tx_flow
from regtest_psbt.rpc import BitcoinRPCError, RegtestRPC, RPCConfig


def test_rpc_config_cookie_auth(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    cookie = tmp_path / ".cookie"
    cookie.write_text("__cookie__:secret123\n", encoding="utf-8")
    monkeypatch.delenv("BITCOIN_RPC_USER", raising=False)
    monkeypatch.delenv("BITCOIN_RPC_PASS", raising=False)
    monkeypatch.setenv("BITCOIN_RPC_COOKIE", str(cookie))

    cfg = RPCConfig.from_env(wallet="alice/test")
    expected = base64.b64encode(b"__cookie__:secret123").decode("ascii")
    assert cfg.resolve_auth_header() == f"Basic {expected}"
    assert cfg.url == "http://127.0.0.1:18443/wallet/alice%2Ftest"


def test_rpc_config_env_overrides(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("BITCOIN_RPC_HOST", "::1")
    monkeypatch.setenv("BITCOIN_RPC_PORT", "19443")
    monkeypatch.setenv("BITCOIN_RPC_USER", "rpcuser")
    monkeypatch.setenv("BITCOIN_RPC_PASS", "rpcpass")

    cfg = RPCConfig.from_env()
    expected = base64.b64encode(b"rpcuser:rpcpass").decode("ascii")
    assert cfg.url == "http://[::1]:19443/"
    assert cfg.resolve_auth_header() == f"Basic {expected}"


def test_rpc_config_rejects_partial_credentials(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("BITCOIN_RPC_USER", "onlyuser")
    monkeypatch.delenv("BITCOIN_RPC_PASS", raising=False)
    with pytest.raises(ValueError, match="both BITCOIN_RPC_USER and BITCOIN_RPC_PASS"):
        RPCConfig.from_env()
    with pytest.raises(ValueError, match="both BITCOIN_RPC_USER and BITCOIN_RPC_PASS"):
        RPCConfig(user="onlyuser")
    with pytest.raises(ValueError, match="both BITCOIN_RPC_USER and BITCOIN_RPC_PASS"):
        RPCConfig(password="onlypass")


def test_public_exports_match_and_resolve() -> None:
    import regtest_psbt

    assert set(regtest_psbt.__all__) == set(regtest_psbt._EXPORTS)
    for symbol in regtest_psbt.__all__:
        assert getattr(regtest_psbt, symbol) is not None


def test_rpc_config_rejects_invalid_port(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("BITCOIN_RPC_PORT", "70000")
    with pytest.raises(ValueError, match="out of range"):
        RPCConfig.from_env()


def test_missing_cookie_raises_clear_error(tmp_path: Path) -> None:
    cfg = RPCConfig(cookie_path=tmp_path / "missing.cookie")
    with pytest.raises(BitcoinRPCError, match="Auth cookie not found"):
        cfg.resolve_auth_header()


def test_raw_tx_validates_positive_inputs() -> None:
    with pytest.raises(ValueError, match="finite positive Decimal"):
        run_raw_tx_flow(amount_btc=Decimal("0"))
    with pytest.raises(ValueError, match="finite positive Decimal"):
        run_raw_tx_flow(amount_btc=Decimal("NaN"))
    with pytest.raises(ValueError, match="finite positive Decimal"):
        run_raw_tx_flow(amount_btc=Decimal("Infinity"))
    with pytest.raises(ValueError, match="fee_rate_sat_vb must be positive"):
        run_raw_tx_flow(fee_rate_sat_vb=0)


def test_missing_cookie_and_directory_error(tmp_path: Path) -> None:
    cfg = RPCConfig(cookie_path=tmp_path)
    with pytest.raises(BitcoinRPCError, match="Failed to read auth cookie"):
        cfg.resolve_auth_header()


def test_rpc_config_rejects_unsafe_hosts(monkeypatch: pytest.MonkeyPatch) -> None:
    for bad_host in ("127.0.0.1@attacker.example", "192.0.2.1", "example.com", "::1%lo"):
        monkeypatch.setenv("BITCOIN_RPC_HOST", bad_host)
        with pytest.raises(ValueError):
            RPCConfig.from_env()


def test_rpc_config_hides_password_in_repr() -> None:
    cfg = RPCConfig(user="rpcuser", password="super-secret-value")
    assert "super-secret-value" not in repr(cfg)


def test_assert_regtest_rejects_non_regtest(monkeypatch: pytest.MonkeyPatch) -> None:
    rpc = RegtestRPC(RPCConfig(user="u", password="p"))
    monkeypatch.setattr(rpc, "call", lambda *args, **kwargs: {"chain": "main"})
    with pytest.raises(RuntimeError, match="non-regtest chain"):
        rpc.assert_regtest()


def test_non_dict_json_rpc_error_raises_bitcoin_rpc_error(monkeypatch: pytest.MonkeyPatch) -> None:
    import io

    from regtest_psbt import rpc as rpc_mod

    class _FakeResp(io.BytesIO):
        def __enter__(self) -> _FakeResp:
            return self

        def __exit__(self, *args: object) -> None:
            return None

    def _fake_open(*args: object, **kwargs: object) -> _FakeResp:
        return _FakeResp(b'{"result": null, "error": "plain string error"}')

    monkeypatch.setattr(rpc_mod._LOCAL_OPENER, "open", _fake_open)
    cfg = RPCConfig(user="u", password="p")
    rpc = RegtestRPC(cfg)
    with pytest.raises(BitcoinRPCError, match="plain string error"):
        rpc.call("getblockchaininfo")


def test_non_dict_json_response_raises_bitcoin_rpc_error(monkeypatch: pytest.MonkeyPatch) -> None:
    import io

    from regtest_psbt import rpc as rpc_mod

    class _FakeResp(io.BytesIO):
        def __enter__(self) -> _FakeResp:
            return self

        def __exit__(self, *args: object) -> None:
            return None

    for raw_body in (b"[]", b'"ok"', b"null"):
        monkeypatch.setattr(
            rpc_mod._LOCAL_OPENER,
            "open",
            lambda *args, _body=raw_body, **kwargs: _FakeResp(_body),
        )
        rpc = RegtestRPC(RPCConfig(user="u", password="p"))
        with pytest.raises(BitcoinRPCError, match="Expected JSON object response"):
            rpc.call("getblockchaininfo")


@pytest.mark.regtest
def test_raw_tx_flow_idempotent_live(regtest_rpc: RegtestRPC) -> None:
    first = run_raw_tx_flow(
        regtest_rpc,
        sender_wallet="pytest_raw_sender",
        receiver_wallet="pytest_raw_receiver",
        amount_btc=Decimal("0.4"),
        fee_rate_sat_vb=2,
    )
    second = run_raw_tx_flow(
        regtest_rpc,
        sender_wallet="pytest_raw_sender",
        receiver_wallet="pytest_raw_receiver",
        amount_btc=Decimal("0.1"),
        fee_rate_sat_vb=2,
    )

    assert len(first.txid) == 64
    assert first.confirmations >= 1
    assert first.vsize > 0
    assert first.psbt_version == 2
    assert first.recipient_address.startswith("bcrt1q")
    assert first.change_address.startswith("bcrt1q")

    assert len(second.txid) == 64
    assert second.txid != first.txid
    assert second.confirmations >= 1
    assert Decimal(second.fee_btc) > Decimal("0")
