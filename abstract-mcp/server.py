"""
abstract-chain-mcp: a small MCP server that reads a wallet on the Abstract
chain (chain id 2741) via the Etherscan v2 API, and prices tokens via the
DefiLlama coins API. Designed to be called from a Cowork live artifact.

Tools exposed:
  - get_native_eth_balance(address)
  - get_token_balance(token_contract, address)
  - get_address_summary(address)        # one-shot snapshot for the artifact
  - lookup_token_metadata(token_contract)

Configuration (env vars):
  ETHERSCAN_API_KEY     required. Free key from https://etherscan.io/myapikey
                        (a v2 key works across all supported chains).
  ETHERSCAN_BASE_URL    optional. Defaults to https://api.etherscan.io/v2/api.
                        Override with https://api.abscan.org/api if you prefer
                        to call abscan.org directly. Note: abscan.org may
                        require a different API key / parameter shape.
  HOST, PORT            optional. Defaults to 0.0.0.0:8000.
"""
from __future__ import annotations

import asyncio
import os
from typing import Any

import httpx
from mcp.server.fastmcp import FastMCP

ABSTRACT_CHAIN_ID = "2741"
ETHERSCAN_BASE_URL = os.getenv(
    "ETHERSCAN_BASE_URL",
    "https://api.etherscan.io/v2/api",
)
ETHERSCAN_API_KEY = os.getenv("ETHERSCAN_API_KEY", "")
DEFILLAMA_BASE_URL = "https://coins.llama.fi"
HTTP_TIMEOUT = 20.0

HOST = os.getenv("HOST", "0.0.0.0")
PORT = int(os.getenv("PORT", "8000"))

mcp = FastMCP("abstract-chain", host=HOST, port=PORT)


# ---------- HTTP helpers ----------

async def _etherscan_get(
    client: httpx.AsyncClient, params: dict[str, str]
) -> Any:
    """Call the Etherscan v2 endpoint and return the unwrapped `result`.

    Etherscan responses look like {"status": "1", "message": "OK", "result": ...}
    A status of "0" can be either a real error or a benign "no records found";
    we treat the latter as an empty result.
    """
    qp: dict[str, str] = {**params, "chainid": ABSTRACT_CHAIN_ID}
    if ETHERSCAN_API_KEY:
        qp["apikey"] = ETHERSCAN_API_KEY
    r = await client.get(ETHERSCAN_BASE_URL, params=qp, timeout=HTTP_TIMEOUT)
    r.raise_for_status()
    data = r.json()
    if not isinstance(data, dict):
        return data
    if data.get("status") == "0":
        msg = (data.get("message") or "").strip()
        if msg in ("No transactions found", "No records found"):
            return []
        raise RuntimeError(
            f"Etherscan error: {msg} - {data.get('result')}"
        )
    return data.get("result")


async def _defillama_prices(
    client: httpx.AsyncClient, keys: list[str]
) -> dict[str, dict[str, Any]]:
    """Batch-fetch USD prices from DefiLlama. Keys look like
    'abstract:0xabc...' for tokens or 'coingecko:ethereum' for ETH."""
    if not keys:
        return {}
    joined = ",".join(keys)
    r = await client.get(
        f"{DEFILLAMA_BASE_URL}/prices/current/{joined}",
        timeout=HTTP_TIMEOUT,
    )
    r.raise_for_status()
    return r.json().get("coins", {}) or {}


# ---------- Token discovery ----------

async def _detect_token_contracts(
    client: httpx.AsyncClient, address: str, max_transfers: int = 10000
) -> dict[str, dict[str, Any]]:
    """Walk recent ERC-20 transfer history to discover every token contract
    this address has ever interacted with. Returns
    {contract_lower: {symbol, name, decimals}}."""
    contracts: dict[str, dict[str, Any]] = {}
    page = 1
    offset = 10000  # Etherscan max page size
    seen = 0
    while seen < max_transfers:
        rows = await _etherscan_get(
            client,
            {
                "module": "account",
                "action": "tokentx",
                "address": address,
                "page": str(page),
                "offset": str(offset),
                "sort": "desc",
            },
        )
        if not rows or not isinstance(rows, list):
            break
        for tx in rows:
            ca = (tx.get("contractAddress") or "").lower()
            if not ca or ca in contracts:
                continue
            try:
                decimals = int(tx.get("tokenDecimal") or 18)
            except (TypeError, ValueError):
                decimals = 18
            contracts[ca] = {
                "symbol": tx.get("tokenSymbol") or "?",
                "name": tx.get("tokenName") or tx.get("tokenSymbol") or "?",
                "decimals": decimals,
            }
        seen += len(rows)
        if len(rows) < offset:
            break
        page += 1
    return contracts


# ---------- MCP tools ----------

@mcp.tool()
async def get_native_eth_balance(address: str) -> dict[str, Any]:
    """Return ETH balance for an address on Abstract, with USD value.

    Args:
        address: 0x-prefixed Abstract wallet address.
    """
    async with httpx.AsyncClient() as client:
        wei_task = _etherscan_get(
            client,
            {
                "module": "account",
                "action": "balance",
                "address": address,
                "tag": "latest",
            },
        )
        prices_task = _defillama_prices(client, ["coingecko:ethereum"])
        wei, prices = await asyncio.gather(wei_task, prices_task)
        eth = int(wei or 0) / 1e18
        eth_usd = prices.get("coingecko:ethereum", {}).get("price")
        return {
            "address": address,
            "balance_wei": str(wei),
            "balance_eth": eth,
            "eth_usd": eth_usd,
            "value_usd": (eth * eth_usd) if eth_usd else None,
        }


@mcp.tool()
async def get_token_balance(
    token_contract: str, address: str
) -> dict[str, Any]:
    """Return ERC-20 balance for a single token on Abstract, plus USD value.

    Args:
        token_contract: 0x-prefixed ERC-20 contract address.
        address: 0x-prefixed wallet address.
    """
    contract_lower = token_contract.lower()
    async with httpx.AsyncClient() as client:
        balance_task = _etherscan_get(
            client,
            {
                "module": "account",
                "action": "tokenbalance",
                "contractaddress": token_contract,
                "address": address,
                "tag": "latest",
            },
        )
        # tokeninfo can be Pro-only on some chains. Run, but tolerate failure.
        meta_task = _etherscan_get(
            client,
            {
                "module": "token",
                "action": "tokeninfo",
                "contractaddress": token_contract,
            },
        )
        prices_task = _defillama_prices(
            client, [f"abstract:{contract_lower}"]
        )
        raw, meta_res, prices = await asyncio.gather(
            balance_task, meta_task, prices_task, return_exceptions=True
        )

        if isinstance(raw, Exception):
            raise raw

        meta: dict[str, Any] = {}
        if not isinstance(meta_res, Exception):
            if isinstance(meta_res, list) and meta_res:
                meta = meta_res[0]
            elif isinstance(meta_res, dict):
                meta = meta_res

        # Fallback: ask transfer history for symbol/decimals if metadata blank
        if not meta:
            recent = await _etherscan_get(
                client,
                {
                    "module": "account",
                    "action": "tokentx",
                    "contractaddress": token_contract,
                    "address": address,
                    "page": "1",
                    "offset": "1",
                    "sort": "desc",
                },
            )
            if isinstance(recent, list) and recent:
                row = recent[0]
                meta = {
                    "symbol": row.get("tokenSymbol"),
                    "tokenName": row.get("tokenName"),
                    "decimals": row.get("tokenDecimal"),
                }

        try:
            decimals = int(
                meta.get("divisor") or meta.get("decimals") or 18
            )
        except (TypeError, ValueError):
            decimals = 18
        symbol = meta.get("symbol") or "?"
        name = meta.get("tokenName") or meta.get("name") or symbol
        balance = int(raw or 0) / (10 ** decimals)

        prices_dict = prices if isinstance(prices, dict) else {}
        price_info = prices_dict.get(f"abstract:{contract_lower}", {})
        price = price_info.get("price")

        return {
            "contract": token_contract,
            "symbol": symbol,
            "name": name,
            "decimals": decimals,
            "balance_raw": str(raw),
            "balance": balance,
            "usd_price": price,
            "value_usd": (balance * price) if price else None,
        }


@mcp.tool()
async def get_address_summary(address: str) -> dict[str, Any]:
    """One-shot snapshot of an Abstract wallet for portfolio dashboards:
    native ETH balance + every non-zero ERC-20 holding + USD prices.

    The artifact calls this on each refresh.

    Args:
        address: 0x-prefixed wallet address.
    """
    async with httpx.AsyncClient() as client:
        # 1. ETH balance and 2. token discovery in parallel
        eth_wei_task = _etherscan_get(
            client,
            {
                "module": "account",
                "action": "balance",
                "address": address,
                "tag": "latest",
            },
        )
        detected_task = _detect_token_contracts(client, address)
        eth_wei, detected = await asyncio.gather(
            eth_wei_task, detected_task
        )

        # 3. Current balance per discovered contract, in parallel
        balance_tasks = {
            ca: _etherscan_get(
                client,
                {
                    "module": "account",
                    "action": "tokenbalance",
                    "contractaddress": ca,
                    "address": address,
                    "tag": "latest",
                },
            )
            for ca in detected.keys()
        }
        if balance_tasks:
            results = await asyncio.gather(
                *balance_tasks.values(), return_exceptions=True
            )
        else:
            results = []
        raw_by_contract: dict[str, str] = {}
        for ca, res in zip(balance_tasks.keys(), results):
            raw_by_contract[ca] = (
                str(res) if not isinstance(res, Exception) else "0"
            )

        # 4. Filter to non-zero balances
        held = {
            ca: meta
            for ca, meta in detected.items()
            if int(raw_by_contract.get(ca, "0") or "0") > 0
        }

        # 5. Batch USD prices (ETH + each held token)
        price_keys = ["coingecko:ethereum"] + [
            f"abstract:{ca}" for ca in held.keys()
        ]
        prices = await _defillama_prices(client, price_keys)

        eth_amount = int(eth_wei or 0) / 1e18
        eth_price = prices.get("coingecko:ethereum", {}).get("price")
        eth_usd = (eth_amount * eth_price) if eth_price else None

        tokens: list[dict[str, Any]] = []
        total_token_usd = 0.0
        for ca, meta in held.items():
            decimals = meta["decimals"]
            balance = int(raw_by_contract[ca]) / (10 ** decimals)
            price_info = prices.get(f"abstract:{ca}", {})
            price = price_info.get("price")
            value = (balance * price) if price else None
            if value:
                total_token_usd += value
            tokens.append(
                {
                    "contract": ca,
                    "symbol": meta["symbol"],
                    "name": meta["name"],
                    "decimals": decimals,
                    "balance": balance,
                    "usd_price": price,
                    "value_usd": value,
                }
            )

        # Most valuable first
        tokens.sort(key=lambda t: t.get("value_usd") or 0, reverse=True)

        return {
            "address": address,
            "chain": "Abstract",
            "chain_id": int(ABSTRACT_CHAIN_ID),
            "native": {
                "symbol": "ETH",
                "balance": eth_amount,
                "usd_price": eth_price,
                "value_usd": eth_usd,
            },
            "tokens": tokens,
            "token_count": len(tokens),
            "total_value_usd": (eth_usd or 0) + total_token_usd,
        }


@mcp.tool()
async def lookup_token_metadata(token_contract: str) -> dict[str, Any]:
    """Return symbol/name/decimals for a token contract on Abstract.
    Tries Etherscan tokeninfo first, falls back to a single transfer event.

    Args:
        token_contract: 0x-prefixed ERC-20 contract address.
    """
    async with httpx.AsyncClient() as client:
        try:
            meta_res = await _etherscan_get(
                client,
                {
                    "module": "token",
                    "action": "tokeninfo",
                    "contractaddress": token_contract,
                },
            )
            if isinstance(meta_res, list) and meta_res:
                m = meta_res[0]
                return {
                    "contract": token_contract,
                    "symbol": m.get("symbol"),
                    "name": m.get("tokenName") or m.get("name"),
                    "decimals": int(
                        m.get("divisor") or m.get("decimals") or 18
                    ),
                    "source": "etherscan/tokeninfo",
                }
        except Exception:
            pass

        # Fallback: any recent transfer of the token will carry metadata
        rows = await _etherscan_get(
            client,
            {
                "module": "account",
                "action": "tokentx",
                "contractaddress": token_contract,
                "page": "1",
                "offset": "1",
                "sort": "desc",
            },
        )
        if isinstance(rows, list) and rows:
            row = rows[0]
            return {
                "contract": token_contract,
                "symbol": row.get("tokenSymbol"),
                "name": row.get("tokenName"),
                "decimals": int(row.get("tokenDecimal") or 18),
                "source": "etherscan/tokentx",
            }
        return {
            "contract": token_contract,
            "symbol": None,
            "name": None,
            "decimals": 18,
            "source": "default",
        }


if __name__ == "__main__":
    mcp.run(transport="streamable-http")
