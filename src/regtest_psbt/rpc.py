"""Cookie-first Bitcoin Core JSON-RPC client using only Python stdlib."""

from __future__ import annotations

import base64
import ipaddress
import json
import os
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field, replace
from decimal import Decimal
from pathlib import Path
from typing import Any

DEFAULT_RPC_HOST = "127.0.0.1"
DEFAULT_RPC_PORT = 18443
DEFAULT_COOKIE_PATH = Path.home() / ".bitcoin" / "regtest" / ".cookie"

# Bitcoin Core RPC error codes relevant to idempotent wallet operations.
RPC_WALLET_NOT_FOUND = -18
RPC_WALLET_ALREADY_EXISTS = -4
RPC_WALLET_ALREADY_LOADED = -35


class BitcoinRPCError(RuntimeError):
    """Raised when bitcoind returns a JSON-RPC or HTTP error."""

    def __init__(
        self,
        message: str,
        *,
        method: str,
        code: int | None = None,
        status: int | None = None,
    ) -> None:
        self.message = message
        self.method = method
        self.code = code
        self.status = status
        prefix = f"RPC {method} failed"
        if code is not None:
            prefix += f" (code {code})"
        elif status is not None:
            prefix += f" (HTTP {status})"
        super().__init__(f"{prefix}: {message}")


def _validate_rpc_host(host: str) -> str:
    """Reject URL metacharacters and non-loopback hosts for cleartext regtest RPC."""
    cleaned = host.strip()
    if not cleaned:
        return DEFAULT_RPC_HOST
    bare = cleaned[1:-1] if cleaned.startswith("[") and cleaned.endswith("]") else cleaned
    if any(ch in bare for ch in ("@", "/", "?", "#", "%", " ", "\t", "\n", "\r")):
        raise ValueError(f"Invalid BITCOIN_RPC_HOST: {host!r}")
    if bare.lower() == "localhost":
        return bare
    try:
        addr = ipaddress.ip_address(bare)
    except ValueError as exc:
        raise ValueError(
            f"BITCOIN_RPC_HOST must be a loopback IP or localhost for cleartext regtest RPC, "
            f"got {host!r}"
        ) from exc
    if not addr.is_loopback:
        raise ValueError(
            f"Refusing non-loopback cleartext RPC host {host!r}; regtest RPC is loopback-only."
        )
    return bare


class _NoRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Never forward Authorization headers across HTTP redirects."""

    def redirect_request(
        self,
        req: urllib.request.Request,
        fp: Any,
        code: int,
        msg: str,
        headers: Any,
        newurl: str,
    ) -> urllib.request.Request | None:
        return None


_LOCAL_OPENER = urllib.request.build_opener(
    urllib.request.ProxyHandler({}),
    _NoRedirectHandler(),
)


@dataclass(frozen=True)
class RPCConfig:
    """Connection and authentication settings for Bitcoin Core regtest JSON-RPC."""

    host: str = DEFAULT_RPC_HOST
    port: int = DEFAULT_RPC_PORT
    user: str | None = None
    password: str | None = field(default=None, repr=False)
    cookie_path: Path = DEFAULT_COOKIE_PATH
    timeout: float = 30.0
    wallet: str | None = None

    def __post_init__(self) -> None:
        object.__setattr__(self, "host", _validate_rpc_host(self.host))
        if not (1 <= self.port <= 65535):
            raise ValueError(f"BITCOIN_RPC_PORT out of range (1-65535): {self.port}")
        if bool(self.user) != bool(self.password):
            raise ValueError("Set both BITCOIN_RPC_USER and BITCOIN_RPC_PASS, or neither.")

    @classmethod
    def from_env(
        cls,
        wallet: str | None = None,
        *,
        cookie_path: Path | None = None,
        timeout: float = 30.0,
    ) -> RPCConfig:
        """Build configuration from environment variables with cookie-first defaults.

        Supported overrides:
        - BITCOIN_RPC_HOST (default: 127.0.0.1)
        - BITCOIN_RPC_PORT (default: 18443)
        - BITCOIN_RPC_USER & BITCOIN_RPC_PASS (optional; overrides cookie auth when both set)
        - BITCOIN_RPC_COOKIE (optional; path to regtest .cookie file)
        """
        host = os.environ.get("BITCOIN_RPC_HOST", DEFAULT_RPC_HOST).strip() or DEFAULT_RPC_HOST
        raw_port = os.environ.get("BITCOIN_RPC_PORT", str(DEFAULT_RPC_PORT)).strip()
        try:
            port = int(raw_port)
        except ValueError as exc:
            raise ValueError(f"BITCOIN_RPC_PORT must be an integer, got {raw_port!r}") from exc
        if not (1 <= port <= 65535):
            raise ValueError(f"BITCOIN_RPC_PORT out of range (1-65535): {port}")

        user = os.environ.get("BITCOIN_RPC_USER")
        password = os.environ.get("BITCOIN_RPC_PASS")
        if bool(user) != bool(password):
            raise ValueError("Set both BITCOIN_RPC_USER and BITCOIN_RPC_PASS, or neither.")

        resolved_cookie = (
            cookie_path
            if cookie_path is not None
            else Path(os.environ.get("BITCOIN_RPC_COOKIE", str(DEFAULT_COOKIE_PATH))).expanduser()
        )
        return cls(
            host=host,
            port=port,
            user=user if user else None,
            password=password if password else None,
            cookie_path=resolved_cookie,
            timeout=timeout,
            wallet=wallet,
        )

    @property
    def url(self) -> str:
        """Return the HTTP JSON-RPC endpoint URL without embedded credentials."""
        formatted_host = (
            f"[{self.host}]"
            if ":" in self.host and not self.host.startswith("[")
            else self.host
        )
        base = f"http://{formatted_host}:{self.port}"
        if self.wallet is not None:
            encoded_wallet = urllib.parse.quote(self.wallet, safe="")
            return f"{base}/wallet/{encoded_wallet}"
        return f"{base}/"

    def resolve_auth_header(self) -> str:
        """Return an HTTP Basic Authorization header, preferring explicit env creds else cookie."""
        if self.user is not None and self.password is not None:
            token = f"{self.user}:{self.password}".encode()
        else:
            cookie = self.cookie_path.expanduser()
            try:
                raw = cookie.read_text(encoding="utf-8").strip()
            except FileNotFoundError as exc:
                raise BitcoinRPCError(
                    f"Auth cookie not found at {cookie}. Is bitcoind running in regtest mode?",
                    method="<auth>",
                ) from exc
            except OSError as exc:
                raise BitcoinRPCError(
                    f"Failed to read auth cookie at {cookie}: {exc}",
                    method="<auth>",
                ) from exc
            if ":" not in raw:
                raise BitcoinRPCError(
                    f"Auth cookie at {cookie} has unexpected format (expected user:password).",
                    method="<auth>",
                )
            token = raw.encode("utf-8")
        encoded = base64.b64encode(token).decode("ascii")
        return f"Basic {encoded}"

    def with_wallet(self, wallet: str | None) -> RPCConfig:
        """Return a copy of this config scoped to the given wallet name."""
        return replace(self, wallet=wallet)


class RegtestRPC:
    """Minimal, zero-dependency JSON-RPC client for Bitcoin Core 32.1 regtest."""

    def __init__(self, config: RPCConfig | None = None) -> None:
        self.config = config if config is not None else RPCConfig.from_env()
        self._next_id = 1

    def for_wallet(self, wallet: str) -> RegtestRPC:
        """Return a wallet-scoped RPC client sharing the same host/auth configuration."""
        return RegtestRPC(self.config.with_wallet(wallet))

    def call(self, method: str, *params: Any) -> Any:
        """Invoke a Bitcoin Core JSON-RPC method and return the decoded result field."""
        request_id = self._next_id
        self._next_id += 1

        payload = json.dumps(
            {"jsonrpc": "2.0", "id": request_id, "method": method, "params": list(params)},
            default=str,
        ).encode("utf-8")

        req = urllib.request.Request(
            self.config.url,
            data=payload,
            method="POST",
            headers={
                "Content-Type": "application/json",
                "Authorization": self.config.resolve_auth_header(),
            },
        )

        try:
            with _LOCAL_OPENER.open(req, timeout=self.config.timeout) as resp:
                body = resp.read().decode("utf-8")
        except urllib.error.HTTPError as exc:
            raw_body = exc.read().decode("utf-8", errors="replace")
            try:
                parsed = json.loads(raw_body)
            except json.JSONDecodeError as parse_exc:
                raise BitcoinRPCError(
                    raw_body.strip() or str(exc.reason),
                    method=method,
                    status=exc.code,
                ) from parse_exc
            err = parsed.get("error") if isinstance(parsed, dict) else None
            if isinstance(err, dict):
                raise BitcoinRPCError(
                    str(err.get("message", raw_body)),
                    method=method,
                    code=err.get("code"),
                    status=exc.code,
                ) from exc
            raise BitcoinRPCError(
                raw_body.strip() or str(exc.reason),
                method=method,
                status=exc.code,
            ) from exc
        except urllib.error.URLError as exc:
            raise BitcoinRPCError(
                f"Cannot reach bitcoind at {self.config.url}: {exc.reason}",
                method=method,
            ) from exc

        try:
            data = json.loads(body)
        except json.JSONDecodeError as exc:
            raise BitcoinRPCError(
                f"Invalid JSON response: {body[:200]!r}",
                method=method,
            ) from exc

        if not isinstance(data, dict):
            raise BitcoinRPCError(
                f"Expected JSON object response, got {type(data).__name__}",
                method=method,
            )

        if data.get("error") is not None:
            err = data["error"]
            msg = str(err.get("message", err)) if isinstance(err, dict) else str(err)
            code = err.get("code") if isinstance(err, dict) else None
            raise BitcoinRPCError(msg, method=method, code=code)
        return data.get("result")

    def assert_regtest(self) -> dict[str, Any]:
        """Verify the connected node is running on regtest before mutating wallets or funds."""
        info: dict[str, Any] = self.call("getblockchaininfo")
        chain = info.get("chain")
        if chain != "regtest":
            raise RuntimeError(f"Refusing to run against non-regtest chain: {chain!r}")
        return info

    def ensure_wallet(
        self,
        name: str,
        *,
        disable_private_keys: bool = False,
        blank: bool = False,
        descriptors: bool = True,
    ) -> RegtestRPC:
        """Idempotently load or create a Bitcoin Core 32.1 descriptor wallet."""
        if not descriptors:
            raise ValueError("Bitcoin Core 32.1 requires descriptor wallets (descriptors=True).")

        node_rpc = RegtestRPC(self.config.with_wallet(None))
        loaded: list[str] = node_rpc.call("listwallets")
        if name in loaded:
            return self.for_wallet(name)

        try:
            node_rpc.call("loadwallet", name)
            return self.for_wallet(name)
        except BitcoinRPCError as exc:
            if exc.code == RPC_WALLET_ALREADY_LOADED:
                return self.for_wallet(name)
            if exc.code != RPC_WALLET_NOT_FOUND:
                raise

        try:
            node_rpc.call(
                "createwallet",
                name,
                disable_private_keys,
                blank,
                "",
                False,
                True,
            )
        except BitcoinRPCError as exc:
            if exc.code not in (RPC_WALLET_ALREADY_LOADED, RPC_WALLET_ALREADY_EXISTS):
                raise
            if exc.code == RPC_WALLET_ALREADY_EXISTS:
                try:
                    node_rpc.call("loadwallet", name)
                except BitcoinRPCError as load_exc:
                    if load_exc.code != RPC_WALLET_ALREADY_LOADED:
                        raise

        return self.for_wallet(name)

    def ensure_funded(
        self,
        wallet_rpc: RegtestRPC,
        min_btc: Decimal,
        *,
        address: str | None = None,
        max_rounds: int = 5,
    ) -> Decimal:
        """Mine regtest coinbase blocks only if spendable balance is below min_btc."""
        if not min_btc.is_finite() or min_btc < Decimal("0"):
            raise ValueError(f"min_btc must be a finite non-negative Decimal, got {min_btc}")
        balance = Decimal(str(wallet_rpc.call("getbalance")))
        if balance >= min_btc:
            return balance

        mining_addr = (
            address if address is not None else wallet_rpc.call("getnewaddress", "mining", "bech32")
        )
        for _ in range(max_rounds):
            # 101 blocks guarantees the first mined coinbase matures on regtest.
            self.call("generatetoaddress", 101, mining_addr)
            balance = Decimal(str(wallet_rpc.call("getbalance")))
            if balance >= min_btc:
                return balance
        raise RuntimeError(
            f"Wallet {wallet_rpc.config.wallet!r} still below {min_btc} BTC "
            f"after mining (balance={balance})."
        )

    def mine_blocks(self, blocks: int = 1, address: str | None = None) -> list[str]:
        """Mine regtest blocks to the supplied address (or a fresh wallet address)."""
        if blocks < 1:
            raise ValueError(f"blocks must be >= 1, got {blocks}")
        target = address if address is not None else self.call("getnewaddress", "mining", "bech32")
        return list(self.call("generatetoaddress", blocks, target))
