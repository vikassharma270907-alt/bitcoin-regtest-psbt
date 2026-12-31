# bitcoin-regtest-psbt

Zero-runtime-dependency Python 3.10+ toolkit and shell demos for modern **Bitcoin Core 32.1** `regtest` descriptor wallets, raw transactions, and **2-of-3 native SegWit P2WSH (`wsh(sortedmulti(2,...))`) PSBT** workflows.

Built as clean, reproducible open-source proof-of-work for the Bitshala Fellowship and Learning Bitcoin from the Command Line (LBTCL).

## Design Principles

- **Zero third-party runtime dependencies:** `src/regtest_psbt/` uses only the Python standard library (`urllib.request`, `urllib.error`, `urllib.parse`, `base64`, `json`, `os`, `re`, `pathlib`, `dataclasses`, `decimal`, `typing`).
- **Modern Bitcoin Core 32.1 descriptor wallets only:** Uses `listdescriptors`, `getdescriptorinfo`, `importdescriptors`, `wsh(sortedmulti(2,...))`, `walletcreatefundedpsbt`, `walletprocesspsbt`, `combinepsbt`, `finalizepsbt`, `testmempoolaccept`, and `sendrawtransaction`. No deprecated legacy RPCs (`addmultisigaddress`, `createmultisig`, `settxfee`, `-paytxfee`).
- **Cookie-first JSON-RPC auth:** Automatically reads `~/.bitcoin/regtest/.cookie` on `http://127.0.0.1:18443`, with optional environment overrides:
  - `BITCOIN_RPC_HOST` (default: `127.0.0.1`)
  - `BITCOIN_RPC_PORT` (default: `18443`)
  - `BITCOIN_RPC_USER` & `BITCOIN_RPC_PASS` (must both be set if overriding cookie auth)
  - `BITCOIN_RPC_COOKIE` (optional path override)
- **Idempotent scripts & tests:** Every demo script and Python workflow can be executed repeatedly against the same `regtest` node without failing on existing wallets or descriptors.
- **Threshold check included:** Demonstrates that a single partial signature (`1-of-3`) fails `finalizepsbt` (`complete: false`), while combining two independent partial signatures (`2-of-3`) succeeds and confirms on-chain.

## Repository Layout

```text
bitcoin-regtest-psbt/
├── .github/workflows/ci.yml   # Lint, unit tests, Bitcoin Core 32.1 regtest CI
├── pyproject.toml             # Zero runtime deps; pytest/ruff in [dev]
├── scripts/
│   ├── raw_tx_demo.sh         # Idempotent bech32 raw tx via PSBT RPCs
│   └── multisig_psbt_demo.sh  # Idempotent 2-of-3 P2WSH multisig PSBT flow
├── src/regtest_psbt/
│   ├── __init__.py
│   ├── rpc.py                 # Cookie-first stdlib JSON-RPC client
│   ├── raw_tx.py              # Single-sig descriptor PSBT spend workflow
│   └── multisig.py            # 2-of-3 wsh(sortedmulti(2,...)) PSBT workflow
└── tests/
    ├── conftest.py
    ├── test_raw_tx.py
    └── test_multisig_psbt.py
```

## Quick Start (Linux / WSL2)

### 1. Install & Configure Bitcoin Core 32.1

```bash
curl -fsSLO https://bitcoincore.org/bin/bitcoin-core-32.1/SHA256SUMS
curl -fsSLO https://bitcoincore.org/bin/bitcoin-core-32.1/bitcoin-32.1-x86_64-linux-gnu.tar.gz
grep bitcoin-32.1-x86_64-linux-gnu.tar.gz SHA256SUMS | sha256sum -c -
tar -xzf bitcoin-32.1-x86_64-linux-gnu.tar.gz
install -m 0755 bitcoin-32.1/bin/bitcoind bitcoin-32.1/bin/bitcoin-cli ~/.local/bin/
```

Create `~/.bitcoin/bitcoin.conf`:

```ini
regtest=1
[regtest]
server=1
txindex=1
fallbackfee=0.0002
rpcbind=127.0.0.1
rpcallowip=127.0.0.1
rpcport=18443
```

Start the node:

```bash
bitcoind -daemonwait -regtest
bitcoin-cli -regtest getblockchaininfo
```

### 2. Run the Python Workflows (No `pip install` Required)

```bash
PYTHONPATH=src python3 -m regtest_psbt.raw_tx
PYTHONPATH=src python3 -m regtest_psbt.multisig
```

### 3. Run the Shell Demos (Idempotent)

```bash
./scripts/raw_tx_demo.sh
./scripts/multisig_psbt_demo.sh
```

Run either script a second time to verify idempotency — existing wallets and descriptors are reused cleanly.

### 4. Run Tests

Unit tests run without a running node; live integration tests are marked `@pytest.mark.regtest`:

```bash
# With dev dependencies installed (`pip install -e ".[dev]"`)
pytest -m "not regtest" -v   # unit tests only (no bitcoind required)
pytest -v                    # full suite including live regtest tests
```

## Notes on Bitcoin Core 32.1

- Legacy BDB wallets are not available; every wallet created by `RegtestRPC.ensure_wallet` is a descriptor wallet.
- `walletcreatefundedpsbt` defaults to **PSBT v2** (BIP 370) in Bitcoin Core 32.1. Both `raw_tx.py` and `multisig.py` work directly with the node's default PSBT version.
- Never commit `notes/`, `.cookie`, `bitcoin.conf`, or wallet files — they are excluded by `.gitignore`.

## License

MIT
