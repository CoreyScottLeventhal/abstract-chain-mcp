# abstract-chain-mcp

A small remote MCP server that reads a wallet on the **Abstract** chain
(chain id `2741`) via the Etherscan v2 API, and prices held tokens via the
DefiLlama coins API. Built so a Cowork live artifact can call it via
`window.cowork.callMcpTool()`.

## What it gives you

| Tool | Purpose |
|---|---|
| `get_native_eth_balance(address)` | ETH balance + USD value |
| `get_token_balance(token_contract, address)` | One ERC-20 balance + USD value |
| `get_address_summary(address)` | One-shot: ETH + every non-zero ERC-20 + USD totals (the call your dashboard makes every refresh) |
| `lookup_token_metadata(token_contract)` | Symbol / name / decimals for a contract |

`get_address_summary` returns a shape like:

```json
{
  "address": "0x...",
  "chain": "Abstract",
  "chain_id": 2741,
  "native": { "symbol": "ETH", "balance": 1.23, "usd_price": 3500.0, "value_usd": 4305.0 },
  "tokens": [
    { "contract": "0x...", "symbol": "PNGU", "name": "Pudgy Penguin Token",
      "decimals": 18, "balance": 1250.0, "usd_price": 0.012, "value_usd": 15.0 }
  ],
  "token_count": 1,
  "total_value_usd": 4320.0
}
```

## Setup

**1. Get a free Etherscan API key.** A v2 key works across every Etherscan-supported chain in one. Generate one at <https://etherscan.io/myapikey>.

**2. Verify Abstract is supported by Etherscan v2.** Visit <https://docs.etherscan.io/etherscan-v2/contract-verification/supported-chains> and confirm `2741` (Abstract) is listed. If it isn't yet, either:

- set `ETHERSCAN_BASE_URL=https://api.abscan.org/api` in your env (abscan.org is itself an Etherscan-family deployment and should accept the same query shape — you may need a separate abscan API key from <https://abscan.org/>), or
- swap to a different upstream provider in `_etherscan_get`.

## Run locally (development)

```bash
cd abstract-mcp
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env  # then edit .env to add ETHERSCAN_API_KEY
set -a; source .env; set +a
python server.py
# Server is now serving streamable-http MCP at http://localhost:8000/mcp/
```

Quick smoke test (won't fully exercise the MCP protocol, just confirms it's up):

```bash
curl -i http://localhost:8000/mcp/   # expect a 307 or 4xx, not a connection error
```

## Deploy

The server needs to be reachable over HTTPS for Cowork to connect. Pick one:

### Render (free tier, easiest)

A `render.yaml` is included.

1. Push this folder to a GitHub repo.
2. On Render, **New → Blueprint** and point it at the repo.
3. Set the `ETHERSCAN_API_KEY` env var in the dashboard (it is `sync: false` on purpose).
4. Render will build the Docker image and give you a URL like `https://abstract-chain-mcp.onrender.com`. Your MCP endpoint is that URL with `/mcp` on the end.

### Fly.io

```bash
fly launch --no-deploy           # accepts the included Dockerfile
fly secrets set ETHERSCAN_API_KEY=...
fly deploy
```

### Railway / Cloud Run / Heroku / etc.

Any platform that runs a Dockerfile and lets you set env vars works. The container listens on `$PORT` (defaults to `8000`) and serves on `/mcp/`.

### Local + tunnel (testing only — don't use long-term)

```bash
python server.py &
ngrok http 8000
# Use the https://*.ngrok-free.app URL + /mcp as your MCP endpoint.
```

## Connect to Cowork

In Cowork, go to **Settings → Connectors / Capabilities** and add a custom MCP server. Enter the public URL of your server with `/mcp` on the end, e.g.:

```
https://abstract-chain-mcp.onrender.com/mcp
```

(If your Cowork plan / admin policy doesn't expose a "Add custom MCP" option, you'll need to ask your workspace admin, or fall back to a deployment where the connector is already in the registry.)

Once it's connected, the four tools become callable from chat as
`mcp__<server-uuid>__get_address_summary`, etc., and from the live PNL
artifact via `window.cowork.callMcpTool("mcp__<uuid>__get_address_summary", { address })`.

## Limitations / honest caveats

- **Token discovery is via transfer history.** If the wallet received an ERC-20 by some non-`Transfer`-emitting mechanism (rare), it won't be discovered. In practice every standards-compliant ERC-20 mint or send fires a `Transfer` event and shows up.
- **USD prices for obscure Abstract tokens may be missing.** DefiLlama indexes a lot but not everything. Tokens without a price come back with `usd_price: null` / `value_usd: null` — the artifact can render them as "amount only".
- **Rate limits.** Etherscan free tier is 5 calls/sec, 100k/day. `get_address_summary` issues roughly `1 + (#unique tokens ever transferred)` calls; for a typical retail wallet that's well within budget. Heavy automated polling could hit caps.
- **`tokeninfo` may be Pro-only on Etherscan.** `lookup_token_metadata` falls back to reading metadata from a recent `tokentx` row, which is on the free tier.
- **No write tools.** Read-only by design. Nothing here can move funds.

## Verifying it works

After deploy, hit it from a chat with the Cowork connector connected:

> "Use my abstract-chain MCP to call `get_address_summary` for `0xe28efCbb08066D687D76119fE6aBECD721eFDB90`."

You should see the JSON shape above. Once that works, the live PNL artifact build can resume.

## Files

```
abstract-mcp/
├── server.py            # FastMCP server, ~250 LOC
├── requirements.txt     # mcp, httpx
├── .env.example         # ETHERSCAN_API_KEY etc.
├── Dockerfile           # python:3.12-slim, exposes 8000
├── render.yaml          # Render Blueprint deploy
└── README.md            # this file
```
