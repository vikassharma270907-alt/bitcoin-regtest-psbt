"""Shared pytest fixtures for unit and live Bitcoin Core 32.1 regtest tests."""

from __future__ import annotations

import pytest

from regtest_psbt.rpc import BitcoinRPCError, RegtestRPC


@pytest.fixture(scope="session")
def regtest_rpc() -> RegtestRPC:
    """Return a connected RegtestRPC client, skipping cleanly if no node is reachable."""
    client = RegtestRPC()
    try:
        info = client.call("getblockchaininfo")
    except BitcoinRPCError as exc:
        pytest.skip(f"regtest node not available: {exc}")
    if info.get("chain") != "regtest":
        pytest.skip(f"connected node is on chain {info.get('chain')!r}, expected 'regtest'")
    return client
