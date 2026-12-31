"""2-of-3 native SegWit P2WSH `wsh(sortedmulti(2, ...))` multisig PSBT workflow."""

from __future__ import annotations

import json
import re
from dataclasses import asdict, dataclass
from decimal import Decimal
from typing import Any

from regtest_psbt.rpc import RegtestRPC

DEFAULT_COSIGNER_WALLETS = ("cosigner_1", "cosigner_2", "cosigner_3")
DEFAULT_WATCH_WALLET = "multisig_watch"
DEFAULT_RECIPIENT_WALLET = "multisig_recipient"
DEFAULT_SPEND_AMOUNT_BTC = Decimal("0.25")
DEFAULT_FEE_RATE_SAT_VB = 2

# Matches a Bitcoin Core wpkh public descriptor with BIP32 origin info and /0/* or <0;1>/* path.
_WPKH_KEY_RE = re.compile(
    r"^wpkh\((\[[0-9a-fA-F]{8}/[^\]]+\][tx]pub[1-9A-HJ-NP-Za-km-z]+)"
    r"(?:/0/\*|/<0;1>/\*)\)(?:#[a-z0-9]{8})?$"
)


@dataclass(frozen=True)
class MultisigSetup:
    """Canonical checksummed 2-of-3 P2WSH multisig descriptors and watch-only wallet info."""

    watch_wallet: str
    cosigner_wallets: tuple[str, str, str]
    xpub_expressions: tuple[str, str, str]
    receive_descriptor: str
    change_descriptor: str
    imported: bool

    def to_dict(self) -> dict[str, Any]:
        """Return a JSON-serializable dictionary representation."""
        return asdict(self)


@dataclass(frozen=True)
class MultisigPSBTResult:
    """Full audit record of an idempotent 2-of-3 P2WSH multisig PSBT spend."""

    setup: MultisigSetup
    funding_address: str | None
    funding_txid: str | None
    recipient_address: str
    spend_amount_btc: str
    fee_btc: str
    fee_rate_sat_vb: int
    single_sig_complete: bool
    combined_complete: bool
    txid: str
    vsize: int
    psbt_version: int
    block_hash: str
    confirmations: int
    unsigned_psbt: str
    combined_psbt: str

    def to_dict(self) -> dict[str, Any]:
        """Return a JSON-serializable dictionary representation."""
        return asdict(self)


def extract_bip84_key_expression(descriptors_response: dict[str, Any]) -> str:
    """Extract the external BIP84 key expression (`[fpr/path]tpub...`) from `listdescriptors`."""
    entries = descriptors_response.get("descriptors", [])
    for entry in entries:
        desc = entry.get("desc", "")
        if entry.get("active") is False:
            continue
        if entry.get("internal") is True:
            continue
        match = _WPKH_KEY_RE.match(desc)
        if match:
            return match.group(1)
    raise ValueError(
        "No active external wpkh([fingerprint/path]xpub/tpub.../0/*) descriptor "
        "found in listdescriptors output."
    )


def derive_multisig_descriptor(
    rpc: RegtestRPC,
    key_expressions: tuple[str, str, str],
    *,
    threshold: int = 2,
) -> tuple[str, str]:
    """Build checksummed external (`0/*`) and internal (`1/*`) `wsh(sortedmulti(...))`."""
    if threshold < 1 or threshold > len(key_expressions):
        raise ValueError(
            f"threshold must be between 1 and {len(key_expressions)}, got {threshold}"
        )

    ext_keys = ",".join(f"{expr}/0/*" for expr in key_expressions)
    int_keys = ",".join(f"{expr}/1/*" for expr in key_expressions)

    ext_raw = f"wsh(sortedmulti({threshold},{ext_keys}))"
    int_raw = f"wsh(sortedmulti({threshold},{int_keys}))"

    ext_info = rpc.call("getdescriptorinfo", ext_raw)
    int_info = rpc.call("getdescriptorinfo", int_raw)

    ext_desc = f"{ext_raw}#{ext_info['checksum']}"
    int_desc = f"{int_raw}#{int_info['checksum']}"
    return ext_desc, int_desc


def ensure_multisig_wallet(
    rpc: RegtestRPC | None = None,
    *,
    cosigner_wallets: tuple[str, str, str] = DEFAULT_COSIGNER_WALLETS,
    watch_wallet: str = DEFAULT_WATCH_WALLET,
) -> MultisigSetup:
    """Ensure 3 signer wallets and a watch-only 2-of-3 `wsh(sortedmulti(2,...))` wallet exist.

    Idempotent: inspects `listdescriptors` on the watch-only wallet and skips `importdescriptors`
    when both canonical checksummed descriptors are already active.
    """
    if (
        len(cosigner_wallets) != 3
        or len(set(cosigner_wallets)) != 3
        or any(not w.strip() for w in cosigner_wallets)
    ):
        raise ValueError("cosigner_wallets must contain exactly 3 distinct non-empty wallet names.")

    client = rpc if rpc is not None else RegtestRPC()
    client.assert_regtest()
    key_expressions_list: list[str] = []
    for name in cosigner_wallets:
        signer = client.ensure_wallet(name)
        desc_resp = signer.call("listdescriptors", False)
        key_expressions_list.append(extract_bip84_key_expression(desc_resp))

    key_expressions = (key_expressions_list[0], key_expressions_list[1], key_expressions_list[2])
    receive_desc, change_desc = derive_multisig_descriptor(client, key_expressions, threshold=2)

    watch = client.ensure_wallet(watch_wallet, disable_private_keys=True, blank=True)
    existing = {
        entry.get("desc", "")
        for entry in watch.call("listdescriptors", False).get("descriptors", [])
        if entry.get("active", True) is not False
    }

    requests: list[dict[str, Any]] = []
    if receive_desc not in existing:
        requests.append(
            {
                "desc": receive_desc,
                "active": True,
                "internal": False,
                "range": [0, 999],
                "timestamp": "now",
            }
        )
    if change_desc not in existing:
        requests.append(
            {
                "desc": change_desc,
                "active": True,
                "internal": True,
                "range": [0, 999],
                "timestamp": "now",
            }
        )

    imported = False
    if requests:
        results = watch.call("importdescriptors", requests)
        for item in results:
            if not item.get("success"):
                raise RuntimeError(f"importdescriptors failed: {results!r}")
        imported = True

    return MultisigSetup(
        watch_wallet=watch_wallet,
        cosigner_wallets=cosigner_wallets,
        xpub_expressions=key_expressions,
        receive_descriptor=receive_desc,
        change_descriptor=change_desc,
        imported=imported,
    )


def run_multisig_psbt_flow(
    rpc: RegtestRPC | None = None,
    *,
    cosigner_wallets: tuple[str, str, str] = DEFAULT_COSIGNER_WALLETS,
    watch_wallet: str = DEFAULT_WATCH_WALLET,
    recipient_wallet: str = DEFAULT_RECIPIENT_WALLET,
    spend_amount_btc: Decimal = DEFAULT_SPEND_AMOUNT_BTC,
    fee_rate_sat_vb: int = DEFAULT_FEE_RATE_SAT_VB,
    signing_indices: tuple[int, int] = (0, 1),
) -> MultisigPSBTResult:
    """Create, partially sign (2 of 3), combine, finalize, verify, and broadcast a multisig PSBT.

    Also verifies threshold enforcement by confirming a single partial signature does NOT finalize.
    """
    if not spend_amount_btc.is_finite() or spend_amount_btc <= Decimal("0"):
        raise ValueError(
            f"spend_amount_btc must be a finite positive Decimal, got {spend_amount_btc}"
        )
    if fee_rate_sat_vb <= 0:
        raise ValueError(f"fee_rate_sat_vb must be positive, got {fee_rate_sat_vb}")
    if (
        len(signing_indices) != 2
        or len(set(signing_indices)) != 2
        or any(i not in (0, 1, 2) for i in signing_indices)
    ):
        raise ValueError(
            f"signing_indices must be 2 distinct indices in (0, 1, 2), got {signing_indices!r}"
        )

    client = rpc if rpc is not None else RegtestRPC()
    client.assert_regtest()
    setup = ensure_multisig_wallet(
        client,
        cosigner_wallets=cosigner_wallets,
        watch_wallet=watch_wallet,
    )

    watch = client.for_wallet(watch_wallet)
    signer_1 = client.for_wallet(cosigner_wallets[signing_indices[0]])
    signer_2 = client.for_wallet(cosigner_wallets[signing_indices[1]])
    recipient = client.ensure_wallet(recipient_wallet)

    funding_address: str | None = None
    funding_txid: str | None = None

    watch_balance = Decimal(str(watch.call("getbalance")))
    min_required = spend_amount_btc + Decimal("0.01")
    if watch_balance < min_required:
        funding_address = watch.call("getnewaddress", "multisig_deposit", "bech32")
        # Mine coinbase blocks directly to the watch-only P2WSH address when funding is needed.
        client.ensure_funded(watch, min_required, address=funding_address)
        funded_utxos = watch.call("listunspent", 1, 9999999, [funding_address])
        if funded_utxos:
            funding_txid = str(funded_utxos[0]["txid"])

    recipient_address: str = recipient.call("getnewaddress", "multisig_payout", "bech32")
    change_address: str = watch.call("getrawchangeaddress", "bech32")

    funded = watch.call(
        "walletcreatefundedpsbt",
        [],
        [{recipient_address: format(spend_amount_btc, "f")}],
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

    # Sign independently on two separate cosigner wallets without finalizing.
    signed_1 = signer_1.call("walletprocesspsbt", unsigned_psbt, True, "ALL", True, False)
    signed_2 = signer_2.call("walletprocesspsbt", unsigned_psbt, True, "ALL", True, False)

    # Confirm 1-of-3 signature is insufficient to finalize.
    single_check = client.call("finalizepsbt", signed_1["psbt"])
    single_sig_complete = bool(single_check.get("complete"))
    if single_sig_complete:
        raise RuntimeError(
            "Security invariant violated: 1-of-3 signature finalized a 2-of-3 multisig!"
        )

    combined_psbt: str = client.call("combinepsbt", [signed_1["psbt"], signed_2["psbt"]])
    finalized = client.call("finalizepsbt", combined_psbt)
    combined_complete = bool(finalized.get("complete"))
    if not combined_complete or "hex" not in finalized:
        raise RuntimeError(f"Expected complete 2-of-3 finalized transaction, got: {finalized!r}")
    final_hex: str = finalized["hex"]

    decoded = client.call("decoderawtransaction", final_hex)
    mempool_check = client.call("testmempoolaccept", [final_hex])
    if not mempool_check or not mempool_check[0].get("allowed"):
        raise RuntimeError(f"Multisig transaction rejected by mempool policy: {mempool_check!r}")

    txid: str = client.call("sendrawtransaction", final_hex)
    confirm_address: str = signer_1.call("getnewaddress", "mining", "bech32")
    block_hash = client.mine_blocks(1, confirm_address)[0]

    confirmed = client.call("getrawtransaction", txid, True, block_hash)
    confirmations = int(confirmed.get("confirmations", 0))
    if confirmations < 1:
        raise RuntimeError(f"Expected >= 1 confirmation for {txid}, got {confirmations}")

    return MultisigPSBTResult(
        setup=setup,
        funding_address=funding_address,
        funding_txid=funding_txid,
        recipient_address=recipient_address,
        spend_amount_btc=format(spend_amount_btc, "f"),
        fee_btc=format(fee_btc, "f"),
        fee_rate_sat_vb=fee_rate_sat_vb,
        single_sig_complete=single_sig_complete,
        combined_complete=combined_complete,
        txid=txid,
        vsize=int(decoded["vsize"]),
        psbt_version=psbt_version,
        block_hash=block_hash,
        confirmations=confirmations,
        unsigned_psbt=unsigned_psbt,
        combined_psbt=combined_psbt,
    )


def main() -> None:
    """CLI entrypoint printing the 2-of-3 multisig PSBT result as formatted JSON."""
    result = run_multisig_psbt_flow()
    print(json.dumps(result.to_dict(), indent=2))


if __name__ == "__main__":
    main()
