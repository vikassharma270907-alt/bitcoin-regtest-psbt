"""Zero-runtime-dependency Bitcoin Core 32.1 regtest PSBT helpers."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from regtest_psbt.multisig import (
        MultisigPSBTResult,
        MultisigSetup,
        derive_multisig_descriptor,
        ensure_multisig_wallet,
        run_multisig_psbt_flow,
    )
    from regtest_psbt.raw_tx import RawTxResult, run_raw_tx_flow
    from regtest_psbt.rpc import BitcoinRPCError, RegtestRPC, RPCConfig

_EXPORTS: dict[str, tuple[str, str]] = {
    "BitcoinRPCError": ("regtest_psbt.rpc", "BitcoinRPCError"),
    "RPCConfig": ("regtest_psbt.rpc", "RPCConfig"),
    "RegtestRPC": ("regtest_psbt.rpc", "RegtestRPC"),
    "RawTxResult": ("regtest_psbt.raw_tx", "RawTxResult"),
    "run_raw_tx_flow": ("regtest_psbt.raw_tx", "run_raw_tx_flow"),
    "MultisigSetup": ("regtest_psbt.multisig", "MultisigSetup"),
    "MultisigPSBTResult": ("regtest_psbt.multisig", "MultisigPSBTResult"),
    "derive_multisig_descriptor": ("regtest_psbt.multisig", "derive_multisig_descriptor"),
    "ensure_multisig_wallet": ("regtest_psbt.multisig", "ensure_multisig_wallet"),
    "run_multisig_psbt_flow": ("regtest_psbt.multisig", "run_multisig_psbt_flow"),
}

__all__ = [
    "BitcoinRPCError",
    "MultisigPSBTResult",
    "MultisigSetup",
    "RPCConfig",
    "RawTxResult",
    "RegtestRPC",
    "derive_multisig_descriptor",
    "ensure_multisig_wallet",
    "run_multisig_psbt_flow",
    "run_raw_tx_flow",
]


def __getattr__(name: str) -> Any:
    """Lazy-load public symbols so `python -m regtest_psbt.<module>` emits no runpy warning."""
    target = _EXPORTS.get(name)
    if target is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    module_name, attr_name = target
    module = __import__(module_name, fromlist=[attr_name])
    value = getattr(module, attr_name)
    globals()[name] = value
    return value
