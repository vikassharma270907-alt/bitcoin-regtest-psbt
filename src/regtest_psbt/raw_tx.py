"""Descriptor-wallet raw transaction flow via PSBT RPCs on Bitcoin Core 32.1."""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass
from decimal import Decimal
from typing import Any

from regtest_psbt.rpc import RegtestRPC

DEFAULT_SENDER_WALLET = "raw_sender"
DEFAULT_RECEIVER_WALLET = "raw_receiver"
DEFAULT_AMOUNT_BTC = Decimal("0.5")
DEFAULT_FEE_RATE_SAT_VB = 2


@dataclass(frozen=True)
class RawTxResult:
    """Summary of a completed regtest raw transaction broadcast via PSBT."""

    txid: str
    sender_wallet: str
    receiver_wallet: str
    recipient_address: str
    change_address: str
    amount_btc: str
    fee_btc: str
    fee_rate_sat_vb: int
    vsize: int
    psbt_version: int
    psbt_base64: str
    signed_hex: str
    block_hash: str
    confirmations: int

    def to_dict(self) -> dict[str, Any]:
        """Return a JSON-serializable dictionary representation."""
        return asdict(self)


def run_raw_tx_flow(
    rpc: RegtestRPC | None = None,
    *,
    sender_wallet: str = DEFAULT_SENDER_WALLET,
    receiver_wallet: str = DEFAULT_RECEIVER_WALLET,
    amount_btc: Decimal = DEFAULT_AMOUNT_BTC,
    fee_rate_sat_vb: int = DEFAULT_FEE_RATE_SAT_VB,
) -> RawTxResult:
    """Fund, sign, finalize, verify, broadcast, and confirm a bech32 spend via PSBT RPCs.

    Uses only modern descriptor-wallet RPCs (`walletcreatefundedpsbt`, `walletprocesspsbt`,
    `finalizepsbt`, `testmempoolaccept`, `sendrawtransaction`, `getrawtransaction`).
    Safe to run repeatedly against the same regtest node.
    """
    if not amount_btc.is_finite() or amount_btc <= Decimal("0"):
        raise ValueError(f"amount_btc must be a finite positive Decimal, got {amount_btc}")
    if fee_rate_sat_vb <= 0:
        raise ValueError(f"fee_rate_sat_vb must be positive, got {fee_rate_sat_vb}")

    client = rpc if rpc is not None else RegtestRPC()
    client.assert_regtest()
    sender = client.ensure_wallet(sender_wallet)
    receiver = client.ensure_wallet(receiver_wallet)

    required_balance = amount_btc + Decimal("0.01")
    client.ensure_funded(sender, required_balance)

    recipient_address: str = receiver.call("getnewaddress", "raw_tx_recipient", "bech32")
    change_address: str = sender.call("getrawchangeaddress", "bech32")

    funded = sender.call(
        "walletcreatefundedpsbt",
        [],
        [{recipient_address: format(amount_btc, "f")}],
        0,
        {
            "changeAddress": change_address,
            "fee_rate": fee_rate_sat_vb,
        },
        True,
    )
    unsigned_psbt: str = funded["psbt"]
    fee_btc = Decimal(str(funded["fee"]))
    psbt_version = int(client.call("decodepsbt", unsigned_psbt).get("psbt_version", 0))

    processed = sender.call("walletprocesspsbt", unsigned_psbt, True, "ALL", True, False)
    finalized = client.call("finalizepsbt", processed["psbt"])
    if not finalized.get("complete") or "hex" not in finalized:
        raise RuntimeError(f"Expected complete finalized transaction, got: {finalized!r}")
    signed_hex: str = finalized["hex"]

    decoded = client.call("decoderawtransaction", signed_hex)
    mempool_check = client.call("testmempoolaccept", [signed_hex])
    if not mempool_check or not mempool_check[0].get("allowed"):
        raise RuntimeError(f"Transaction rejected by mempool policy: {mempool_check!r}")

    txid: str = client.call("sendrawtransaction", signed_hex)
    mined_blocks = sender.mine_blocks(1)
    block_hash = mined_blocks[0]

    confirmed = client.call("getrawtransaction", txid, True, block_hash)
    confirmations = int(confirmed.get("confirmations", 0))
    if confirmations < 1:
        raise RuntimeError(f"Expected >= 1 confirmation for {txid}, got {confirmations}")

    return RawTxResult(
        txid=txid,
        sender_wallet=sender_wallet,
        receiver_wallet=receiver_wallet,
        recipient_address=recipient_address,
        change_address=change_address,
        amount_btc=format(amount_btc, "f"),
        fee_btc=format(fee_btc, "f"),
        fee_rate_sat_vb=fee_rate_sat_vb,
        vsize=int(decoded["vsize"]),
        psbt_version=psbt_version,
        psbt_base64=unsigned_psbt,
        signed_hex=signed_hex,
        block_hash=block_hash,
        confirmations=confirmations,
    )


def main() -> None:
    """CLI entrypoint printing the raw transaction result as formatted JSON."""
    result = run_raw_tx_flow()
    print(json.dumps(result.to_dict(), indent=2))


if __name__ == "__main__":
    main()
