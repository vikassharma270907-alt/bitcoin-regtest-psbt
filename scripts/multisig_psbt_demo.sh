#!/usr/bin/env bash
set -euo pipefail

# Idempotent Bitcoin Core 32.1 regtest 2-of-3 wsh(sortedmulti(2,...)) PSBT demo.
export PATH="$HOME/.local/bin:$PATH"

command -v bitcoin-cli >/dev/null 2>&1 || { echo "Error: bitcoin-cli not found in PATH" >&2; exit 1; }
command -v jq >/dev/null 2>&1 || { echo "Error: jq not found in PATH" >&2; exit 1; }

CLI=(bitcoin-cli -regtest)
COSIGNER_1="${COSIGNER_1:-cosigner_1}"
COSIGNER_2="${COSIGNER_2:-cosigner_2}"
COSIGNER_3="${COSIGNER_3:-cosigner_3}"
WATCH_WALLET="${WATCH_WALLET:-multisig_watch}"
RECIPIENT_WALLET="${RECIPIENT_WALLET:-multisig_recipient}"
SPEND_BTC="${SPEND_BTC:-0.25}"
FEE_RATE_SAT_VB="${FEE_RATE_SAT_VB:-2}"

ensure_wallet() {
  local wallet="$1"
  local disable_priv="${2:-false}"
  local blank="${3:-false}"
  local listed load_err
  listed=$("${CLI[@]}" listwallets)
  if echo "$listed" | jq -e --arg w "$wallet" 'index($w) != null' >/dev/null; then
    return 0
  fi
  if load_err=$("${CLI[@]}" loadwallet "$wallet" 2>&1 >/dev/null); then
    return 0
  fi
  if [[ "$load_err" == *"error code: -35"* ]]; then
    return 0
  fi
  if [[ "$load_err" != *"error code: -18"* ]]; then
    echo "Error: loadwallet failed for $wallet: $load_err" >&2
    exit 1
  fi
  "${CLI[@]}" createwallet "$wallet" "$disable_priv" "$blank" "" false true >/dev/null
}

normalize_amount() {
  local raw="$1"
  if [[ "$raw" == .* ]]; then
    raw="0$raw"
  fi
  if [[ ! "$raw" =~ ^[0-9]+(\.[0-9]+)?$ ]]; then
    echo "Error: invalid BTC amount: $1" >&2
    exit 1
  fi
  if ! jq -en --argjson a "$raw" '$a > 0' >/dev/null; then
    echo "Error: BTC amount must be > 0, got: $1" >&2
    exit 1
  fi
  echo "$raw"
}

assert_regtest() {
  local info chain
  info=$("${CLI[@]}" getblockchaininfo)
  chain=$(echo "$info" | jq -r '.chain')
  if [ "$chain" != "regtest" ]; then
    echo "Error: refusing to run against non-regtest chain: $chain" >&2
    exit 1
  fi
  echo "$info" | jq '{chain, blocks}'
}

needs_funding() {
  local balance="$1"
  local target="$2"
  jq -en --argjson b "$balance" --argjson t "$target" \
    '($b * 100000000 | round) < (($t * 100000000 | round) + 1000000)' >/dev/null
}

SPEND_BTC=$(normalize_amount "$SPEND_BTC")
if [[ ! "$FEE_RATE_SAT_VB" =~ ^[1-9][0-9]*$ ]]; then
  echo "Error: FEE_RATE_SAT_VB must be a positive integer, got: $FEE_RATE_SAT_VB" >&2
  exit 1
fi
if [ "$COSIGNER_1" = "$COSIGNER_2" ] || [ "$COSIGNER_1" = "$COSIGNER_3" ] || [ "$COSIGNER_2" = "$COSIGNER_3" ]; then
  echo "Error: COSIGNER_1, COSIGNER_2, and COSIGNER_3 must be distinct wallet names" >&2
  exit 1
fi

echo "[0/7] Checking regtest node..."
assert_regtest

extract_bip84_expr() {
  local wallet="$1"
  local expr
  expr=$("${CLI[@]}" -rpcwallet="$wallet" listdescriptors false | jq -r '
    [.descriptors[]
     | select((.active // true) == true and (.internal // false) == false)
     | .desc
     | capture("^wpkh\\((?<k>\\[[0-9a-fA-F]{8}/[^\\]]+\\][tx]pub[1-9A-HJ-NP-Za-km-z]+)(?:/0/\\*|/<0;1>/\\*)\\)(?:#[a-z0-9]{8})?$").k
    ][0] // empty')
  if [ -z "$expr" ]; then
    echo "Error: could not extract external wpkh key expression from $wallet" >&2
    exit 1
  fi
  echo "$expr"
}

echo "[1/7] Ensuring cosigner, watch-only, and recipient descriptor wallets..."
ensure_wallet "$COSIGNER_1"
ensure_wallet "$COSIGNER_2"
ensure_wallet "$COSIGNER_3"
ensure_wallet "$WATCH_WALLET" true true
ensure_wallet "$RECIPIENT_WALLET"

echo "[2/7] Deriving checksummed 2-of-3 wsh(sortedmulti(2,...)) descriptors..."
K1=$(extract_bip84_expr "$COSIGNER_1")
K2=$(extract_bip84_expr "$COSIGNER_2")
K3=$(extract_bip84_expr "$COSIGNER_3")

EXT_RAW="wsh(sortedmulti(2,${K1}/0/*,${K2}/0/*,${K3}/0/*))"
INT_RAW="wsh(sortedmulti(2,${K1}/1/*,${K2}/1/*,${K3}/1/*))"

EXT_CSUM=$("${CLI[@]}" getdescriptorinfo "$EXT_RAW" | jq -r '.checksum')
INT_CSUM=$("${CLI[@]}" getdescriptorinfo "$INT_RAW" | jq -r '.checksum')

EXT_DESC="${EXT_RAW}#${EXT_CSUM}"
INT_DESC="${INT_RAW}#${INT_CSUM}"

EXISTING_DESCS=$("${CLI[@]}" -rpcwallet="$WATCH_WALLET" listdescriptors false | jq -r '.descriptors[] | select((.active // true) == true) | .desc')
IMPORT_REQ='[]'
if ! printf '%s\n' "$EXISTING_DESCS" | grep -Fxq "$EXT_DESC"; then
  IMPORT_REQ=$(echo "$IMPORT_REQ" | jq --arg d "$EXT_DESC" '. + [{desc: $d, active: true, internal: false, range: [0, 999], timestamp: "now"}]')
fi
if ! printf '%s\n' "$EXISTING_DESCS" | grep -Fxq "$INT_DESC"; then
  IMPORT_REQ=$(echo "$IMPORT_REQ" | jq --arg d "$INT_DESC" '. + [{desc: $d, active: true, internal: true, range: [0, 999], timestamp: "now"}]')
fi

if [ "$(echo "$IMPORT_REQ" | jq 'length')" -gt 0 ]; then
  echo "[3/7] Importing multisig descriptors into $WATCH_WALLET..."
  IMPORT_RES=$("${CLI[@]}" -rpcwallet="$WATCH_WALLET" importdescriptors "$IMPORT_REQ")
  if ! echo "$IMPORT_RES" | jq -e 'all(.[]; .success == true)' >/dev/null; then
    echo "Error: importdescriptors failed: $IMPORT_RES" >&2
    exit 1
  fi
else
  echo "[3/7] Descriptors already present in $WATCH_WALLET (idempotent skip)."
fi

BALANCE=$("${CLI[@]}" -rpcwallet="$WATCH_WALLET" getbalance)
if needs_funding "$BALANCE" "$SPEND_BTC"; then
  echo "[4/7] Mining regtest blocks to fund 2-of-3 P2WSH address..."
  FUND_ADDR=$("${CLI[@]}" -rpcwallet="$WATCH_WALLET" getnewaddress "multisig_deposit" "bech32")
  for _ in 1 2 3 4 5; do
    "${CLI[@]}" generatetoaddress 101 "$FUND_ADDR" >/dev/null
    BALANCE=$("${CLI[@]}" -rpcwallet="$WATCH_WALLET" getbalance)
    needs_funding "$BALANCE" "$SPEND_BTC" || break
  done
  if needs_funding "$BALANCE" "$SPEND_BTC"; then
    echo "Error: $WATCH_WALLET balance ($BALANCE BTC) still below required target ($SPEND_BTC + 0.01 BTC)." >&2
    exit 1
  fi
else
  echo "[4/7] $WATCH_WALLET already funded (balance=$BALANCE BTC)."
fi

RECIPIENT_ADDR=$("${CLI[@]}" -rpcwallet="$RECIPIENT_WALLET" getnewaddress "multisig_payout" "bech32")
CHANGE_ADDR=$("${CLI[@]}" -rpcwallet="$WATCH_WALLET" getrawchangeaddress "bech32")

echo "[5/7] Creating unsigned PSBT from watch-only wallet..."
OUTPUTS_JSON=$(jq -nc --arg addr "$RECIPIENT_ADDR" --arg amt "$SPEND_BTC" '[{($addr): $amt}]')
OPTIONS_JSON=$(jq -nc --arg chg "$CHANGE_ADDR" --argjson fr "$FEE_RATE_SAT_VB" '{changeAddress: $chg, fee_rate: $fr}')
FUNDED=$("${CLI[@]}" -rpcwallet="$WATCH_WALLET" walletcreatefundedpsbt '[]' "$OUTPUTS_JSON" 0 "$OPTIONS_JSON" true)
UNSIGNED_PSBT=$(echo "$FUNDED" | jq -r '.psbt')
FEE_BTC=$(echo "$FUNDED" | jq -r '.fee')

echo "[6/7] Signing independently on $COSIGNER_1 & $COSIGNER_2, combining, verifying threshold..."
SIG1=$("${CLI[@]}" -rpcwallet="$COSIGNER_1" walletprocesspsbt "$UNSIGNED_PSBT" true "ALL" true false | jq -r '.psbt')
SIG2=$("${CLI[@]}" -rpcwallet="$COSIGNER_2" walletprocesspsbt "$UNSIGNED_PSBT" true "ALL" true false | jq -r '.psbt')

SINGLE_COMPLETE=$("${CLI[@]}" finalizepsbt "$SIG1" | jq -r '.complete')
if [ "$SINGLE_COMPLETE" != "false" ]; then
  echo "Error: expected 1-of-3 signature to be incomplete!" >&2
  exit 1
fi

COMBINED=$("${CLI[@]}" combinepsbt "$(jq -nc --arg a "$SIG1" --arg b "$SIG2" '[$a, $b]')")
FINALIZED=$("${CLI[@]}" finalizepsbt "$COMBINED")
if [ "$(echo "$FINALIZED" | jq -r '.complete')" != "true" ]; then
  echo "Error: expected complete 2-of-3 transaction, got: $FINALIZED" >&2
  exit 1
fi
FINAL_HEX=$(echo "$FINALIZED" | jq -r '.hex')

ACCEPT=$("${CLI[@]}" testmempoolaccept "$(jq -nc --arg h "$FINAL_HEX" '[$h]')")
if [ "$(echo "$ACCEPT" | jq -r '.[0].allowed')" != "true" ]; then
  echo "Error: mempool rejected multisig transaction: $ACCEPT" >&2
  exit 1
fi

echo "[7/7] Broadcasting 2-of-3 multisig transaction and mining confirmation..."
TXID=$("${CLI[@]}" sendrawtransaction "$FINAL_HEX")
CONFIRM_ADDR=$("${CLI[@]}" -rpcwallet="$COSIGNER_1" getnewaddress "mining" "bech32")
BLOCK_HASH=$("${CLI[@]}" generatetoaddress 1 "$CONFIRM_ADDR" | jq -r '.[0]')
"${CLI[@]}" getrawtransaction "$TXID" true "$BLOCK_HASH" | jq --arg fee "$FEE_BTC" --arg amt "$SPEND_BTC" --arg to "$RECIPIENT_ADDR" --arg single "$SINGLE_COMPLETE" '{txid, vsize, weight, confirmations, single_sig_complete: ($single == "true"), spend_btc: $amt, fee_btc: $fee, recipient: $to}'
