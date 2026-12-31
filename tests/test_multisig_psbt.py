"""Unit and live regtest tests for 2-of-3 wsh(sortedmulti(2,...)) multisig PSBTs."""

from __future__ import annotations

from decimal import Decimal

import pytest

from regtest_psbt.multisig import (
    ensure_multisig_wallet,
    extract_bip84_key_expression,
    run_multisig_psbt_flow,
)
from regtest_psbt.rpc import RegtestRPC

SAMPLE_XPUB = (
    "[5c7cc055/84h/1h/0h]"
    "tpubDDhtCq7vJLe4RpTVtzfF8DBckS6vs3mYfY6S6CaeoanuK1oyaJvLgbUxdeN92y7LtMVkGVC7"
    "pgGWGBshJGs3tpkXqMreFH3Hy5h2YBhHkGa"
)


def test_extract_bip84_key_expression_from_standard_descriptors() -> None:
    response = {
        "descriptors": [
            {"desc": f"pkh({SAMPLE_XPUB}/0/*)#00000000", "internal": False},
            {"desc": f"wpkh({SAMPLE_XPUB}/1/*)#11111111", "internal": True},
            {"desc": f"wpkh({SAMPLE_XPUB}/0/*)#22222222", "internal": False},
        ]
    }
    assert extract_bip84_key_expression(response) == SAMPLE_XPUB


def test_extract_bip84_key_expression_supports_multipath() -> None:
    response = {
        "descriptors": [
            {"desc": f"wpkh({SAMPLE_XPUB}/<0;1>/*)#abcdefgh", "internal": False},
        ]
    }
    assert extract_bip84_key_expression(response) == SAMPLE_XPUB


def test_extract_bip84_key_expression_skips_inactive() -> None:
    inactive_xpub = (
        "[11111111/84h/1h/0h]"
        "tpubDDhtCq7vJLe4RpTVtzfF8DBckS6vs3mYfY6S6CaeoanuK1oyaJvLgbUxdeN92y7LtMVkGVC7"
        "pgGWGBshJGs3tpkXqMreFH3Hy5h2YBhHkGa"
    )
    response = {
        "descriptors": [
            {"desc": f"wpkh({inactive_xpub}/0/*)#00000000", "active": False},
            {"desc": f"wpkh({SAMPLE_XPUB}/0/*)#22222222", "active": True, "internal": False},
        ]
    }
    assert extract_bip84_key_expression(response) == SAMPLE_XPUB


def test_extract_bip84_key_expression_raises_when_missing() -> None:
    with pytest.raises(ValueError, match="No active external wpkh"):
        extract_bip84_key_expression({"descriptors": []})


def test_multisig_validates_positive_inputs() -> None:
    with pytest.raises(ValueError, match="finite positive Decimal"):
        run_multisig_psbt_flow(spend_amount_btc=Decimal("-1"))
    with pytest.raises(ValueError, match="finite positive Decimal"):
        run_multisig_psbt_flow(spend_amount_btc=Decimal("NaN"))
    with pytest.raises(ValueError, match="finite positive Decimal"):
        run_multisig_psbt_flow(spend_amount_btc=Decimal("Infinity"))
    with pytest.raises(ValueError, match="fee_rate_sat_vb must be positive"):
        run_multisig_psbt_flow(fee_rate_sat_vb=0)


@pytest.mark.regtest
def test_multisig_psbt_flow_idempotent_live(regtest_rpc: RegtestRPC) -> None:
    cosigners = ("pytest_ms_1", "pytest_ms_2", "pytest_ms_3")
    watch = "pytest_ms_watch"
    recipient = "pytest_ms_recipient"

    first_setup = ensure_multisig_wallet(
        regtest_rpc,
        cosigner_wallets=cosigners,
        watch_wallet=watch,
    )
    second_setup = ensure_multisig_wallet(
        regtest_rpc,
        cosigner_wallets=cosigners,
        watch_wallet=watch,
    )
    assert first_setup.receive_descriptor == second_setup.receive_descriptor
    assert first_setup.change_descriptor == second_setup.change_descriptor
    assert first_setup.receive_descriptor.startswith("wsh(sortedmulti(2,")
    assert "#" in first_setup.receive_descriptor
    assert second_setup.imported is False

    first_run = run_multisig_psbt_flow(
        regtest_rpc,
        cosigner_wallets=cosigners,
        watch_wallet=watch,
        recipient_wallet=recipient,
        spend_amount_btc=Decimal("0.25"),
        fee_rate_sat_vb=2,
    )
    second_run = run_multisig_psbt_flow(
        regtest_rpc,
        cosigner_wallets=cosigners,
        watch_wallet=watch,
        recipient_wallet=recipient,
        spend_amount_btc=Decimal("0.15"),
        fee_rate_sat_vb=2,
    )

    assert first_run.single_sig_complete is False
    assert first_run.combined_complete is True
    assert first_run.confirmations >= 1
    assert first_run.funding_address.startswith("bcrt1q")
    assert first_run.recipient_address.startswith("bcrt1q")

    assert second_run.single_sig_complete is False
    assert second_run.combined_complete is True
    assert second_run.txid != first_run.txid
    assert second_run.confirmations >= 1
