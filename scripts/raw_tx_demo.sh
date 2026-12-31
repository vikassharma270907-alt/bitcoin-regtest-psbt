#!/usr/bin/env bash
set -euo pipefail

# Idempotent Bitcoin Core 32.1 regtest raw-transaction demo using descriptor wallets & PSBT RPCs.
export PATH="$HOME/.local/bin:$PATH"

command -v bitcoin-cli >/dev/null 2>&1 || { echo "Error: bitcoin-cli not found in PATH" >&2; exit 1; }
command -v jq >/dev/null 2>&1 || { echo "Error: jq not found in PATH" >&2; exit 1; }

CLI=(bitcoin-cli -regtest)
SENDER_WALLET="${SENDER_WALLET:-raw_sender}"
RECEIVER_WALLET="${RECEIVER_WALLET:-raw_receiver}"
AMOUNT_BTC="${AMOUNT_BTC:-0.5}"
FEE_RATE_SAT_VB="${FEE_RATE_SAT_VB:-2}"

ensure_wallet() {
  local wallet="$1"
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
  "${CLI[@]}" createwallet "$wallet" false false "" false true >/dev/null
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

AMOUNT_BTC=$(normalize_amount "$AMOUNT_BTC")
if [[ ! "$FEE_RATE_SAT_VB" =~ ^[1-9][0-9]*$ ]]; then
  echo "Error: FEE_RATE_SAT_VB must be a positive integer, got: $FEE_RATE_SAT_VB" >&2
  exit 1
fi

echo "[1/7] Checking regtest node..."
assert_regtest

echo "[2/7] Ensuring descriptor wallets ($SENDER_WALLET, $RECEIVER_WALLET)..."
ensure_wallet "$SENDER_WALLET"
ensure_wallet "$RECEIVER_WALLET"

BALANCE=$("${CLI[@]}" -rpcwallet="$SENDER_WALLET" getbalance)
if needs_funding "$BALANCE" "$AMOUNT_BTC"; then
  echo "[3/7] Mining regtest blocks to fund $SENDER_WALLET..."
  MINE_ADDR=$("${CLI[@]}" -rpcwallet="$SENDER_WALLET" getnewaddress "mining" "bech32")
  for _ in 1 2 3 4 5; do
    "${CLI[@]}" generatetoaddress 101 "$MINE_ADDR" >/dev/null
    BALANCE=$("${CLI[@]}" -rpcwallet="$SENDER_WALLET" getbalance)
    needs_funding "$BALANCE" "$AMOUNT_BTC" || break
  done
  if needs_funding "$BALANCE" "$AMOUNT_BTC"; then
    echo "Error: $SENDER_WALLET balance ($BALANCE BTC) still below required target ($AMOUNT_BTC + 0.01 BTC)." >&2
    exit 1
  fi
else
  echo "[3/7] $SENDER_WALLET already funded (balance=$BALANCE BTC)."
fi

RECIPIENT_ADDR=$("${CLI[@]}" -rpcwallet="$RECEIVER_WALLET" getnewaddress "raw_tx_recipient" "bech32")
CHANGE_ADDR=$("${CLI[@]}" -rpcwallet="$SENDER_WALLET" getrawchangeaddress "bech32")

echo "[4/7] Creating funded PSBT (fee_rate=${FEE_RATE_SAT_VB} sat/vB)..."
OUTPUTS_JSON=$(jq -nc --arg addr "$RECIPIENT_ADDR" --arg amt "$AMOUNT_BTC" '[{($addr): $amt}]')
OPTIONS_JSON=$(jq -nc --arg chg "$CHANGE_ADDR" --argjson fr "$FEE_RATE_SAT_VB" '{changeAddress: $chg, fee_rate: $fr}')
FUNDED=$("${CLI[@]}" -rpcwallet="$SENDER_WALLET" walletcreatefundedpsbt '[]' "$OUTPUTS_JSON" 0 "$OPTIONS_JSON" true)
UNSIGNED_PSBT=$(echo "$FUNDED" | jq -r '.psbt')
FEE_BTC=$(echo "$FUNDED" | jq -r '.fee')

echo "[5/7] Signing and finalizing PSBT..."
PROCESSED=$("${CLI[@]}" -rpcwallet="$SENDER_WALLET" walletprocesspsbt "$UNSIGNED_PSBT" true "ALL" true false)
SIGNED_PSBT=$(echo "$PROCESSED" | jq -r '.psbt')
FINALIZED=$("${CLI[@]}" finalizepsbt "$SIGNED_PSBT")
COMPLETE=$(echo "$FINALIZED" | jq -r '.complete')
if [ "$COMPLETE" != "true" ]; then
  echo "Error: expected complete finalized transaction, got: $FINALIZED" >&2
  exit 1
fi
SIGNED_HEX=$(echo "$FINALIZED" | jq -r '.hex')

echo "[6/7] Verifying mempool acceptance and broadcasting..."
ACCEPT=$("${CLI[@]}" testmempoolaccept "$(jq -nc --arg h "$SIGNED_HEX" '[$h]')")
if [ "$(echo "$ACCEPT" | jq -r '.[0].allowed')" != "true" ]; then
  echo "Error: mempool rejected transaction: $ACCEPT" >&2
  exit 1
fi
TXID=$("${CLI[@]}" sendrawtransaction "$SIGNED_HEX")

echo "[7/7] Mining 1 confirmation block and reading confirmed tx..."
CONFIRM_ADDR=$("${CLI[@]}" -rpcwallet="$SENDER_WALLET" getnewaddress "mining" "bech32")
BLOCK_HASH=$("${CLI[@]}" generatetoaddress 1 "$CONFIRM_ADDR" | jq -r '.[0]')
"${CLI[@]}" getrawtransaction "$TXID" true "$BLOCK_HASH" | jq --arg fee "$FEE_BTC" --arg amt "$AMOUNT_BTC" --arg to "$RECIPIENT_ADDR" '{txid, vsize, weight, confirmations, amount_btc: $amt, fee_btc: $fee, recipient: $to}'
