# Trading 212 MCP Server

[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)
[![Checks](https://github.com/RohanAnandPandit/trading212-mcp-server/actions/workflows/tests.yml/badge.svg)](https://github.com/RohanAnandPandit/trading212-mcp-server/actions/workflows/tests.yml)

A [Model Context Protocol](https://modelcontextprotocol.io/) server
for the [Trading 212 public API](https://docs.trading212.com/api). It exposes
account data, positions, orders, pies, instrument metadata, and account history.
It also includes an account-currency-aware analysis prompt. It does not provide
independent market feeds, investment recommendations, or real-time streaming.

Python 3.11–3.15 is supported. The current source package version is 0.2.0;
see [the changelog](CHANGELOG.md) for upgrade details. The project uses the
official MCP Python SDK 2.x.

## Table of contents

- [Install and run](#install-and-run)
  - [Setup](#setup)
  - [Docker](#docker)
- [Claude Code plugin](#claude-code-plugin)
- [Portfolio analysis skill](#portfolio-analysis-skill)
- [Configuration](#configuration)
- [Tools](#tools)
- [Resources and prompt](#resources-and-prompt)
- [Cache and request guarantees](#cache-and-request-guarantees)
  - [Upgrading from 0.1.x](#upgrading-from-01x)
- [MCP directory listings](#mcp-directory-listings)
- [Development and security](#development-and-security)
  - [Keeping the Trading 212 schema in sync](#keeping-the-trading-212-schema-in-sync)

## Install and run

Using Claude Code? Install the [Claude Code plugin](#claude-code-plugin)
instead; it needs no clone or manual MCP configuration.

You can follow the setup below yourself or ask a coding agent such as Codex or
Claude Code to do it. Paste this prompt into the agent's chat:

```text
Read https://github.com/RohanAnandPandit/trading212-mcp-server/blob/main/README.md#setup
and follow the setup process.
```

### Setup

1. **Install prerequisites and dependencies.** You need Git,
   [uv](https://docs.astral.sh/uv/getting-started/installation/), and Python
   3.11–3.15. Choose a stable installation folder, then run:

   ```sh
   git clone https://github.com/RohanAnandPandit/trading212-mcp-server.git
   cd trading212-mcp-server
   uv sync --frozen
   ```

   If you already have a checkout, reuse it without overwriting local changes.
   Alternatively, install the package from the checkout using `pip install .`,
   then run `trading212-mcp-server`. For a locked pip installation, use
   `pip install --require-hashes -r requirements.txt` followed by
   `pip install --no-deps .`.

2. **Configure credentials locally.** Create an ignored `.env` file from
   `.env.example` if one does not already exist:

   ```sh
   cp .env.example .env
   ```

   Generate credentials in your Trading 212 account's API settings, granting
   only the permissions you need. Edit `.env` yourself to set
   `TRADING212_API_KEY` and, for Basic authentication, `TRADING212_API_SECRET`.
   API-key-only authentication remains available for existing integrations,
   where accepted by Trading 212; remove the example secret value if using it.
   Start with `ENVIRONMENT=demo` and `TRANSPORT=stdio`. Use the live environment
   only when you explicitly choose to enable operations on your real account.

   Keep credentials out of chat, commands, logs, and MCP client configuration.
   If an agent is helping, enter the values yourself; the agent must wait for
   you and must not read, display, log, or repeat them.

   The server reads `.env` in its working directory at startup. Existing
   process environment variables take precedence.

3. **Connect your MCP client.** Use your client's supported method to register
   a local stdio server named `trading212`. Choose whether the connection should
   be available only in this workspace or across your projects before saving
   it. Clients that accept `mcpServers` JSON can use:

   ```json
   {
     "mcpServers": {
       "trading212": {
         "command": "uv",
         "args": ["run", "--frozen", "--directory", "/absolute/path/to/trading212-mcp-server", "trading212-mcp-server"],
         "env": {
           "ENVIRONMENT": "demo",
           "TRANSPORT": "stdio"
         }
       }
     }
   }
   ```

   Replace the example path with your checkout's absolute path. Credentials
   stay in the checkout's `.env` file. To launch the server directly from the
   checkout, run `uv run --frozen trading212-mcp-server`.

4. **Verify the connection.** Restart your MCP client if needed and check that
   it connects to the server and discovers its tools. Setup is complete only
   when discovery succeeds. Imports and tool discovery do not make Trading 212
   requests, and no credentials are required merely to import the server. Do
   not call account or trading tools during setup. Record where the MCP
   configuration was saved and any steps that remain.

Existing configurations pointing to `src/server.py` continue to work after
`uv sync --frozen`. The script also remains the Inspector entry point:

```sh
uv run --frozen mcp dev src/server.py
```

Inspector requires Node.js and `npx`. Tool calls in Inspector use the configured
account, including mutations when you invoke those tools.

### Docker

```sh
docker build -t trading212-mcp-server .
docker run --rm -i --env-file .env trading212-mcp-server
```

For a desktop client, pass both credential variables through Docker:

```json
{
  "mcpServers": {
    "trading212": {
      "command": "docker",
      "args": ["run", "--rm", "-i", "-e", "TRADING212_API_KEY", "-e", "TRADING212_API_SECRET", "-e", "ENVIRONMENT", "trading212-mcp-server"],
      "env": {
        "TRADING212_API_KEY": "YOUR_API_KEY",
        "TRADING212_API_SECRET": "YOUR_API_SECRET",
        "ENVIRONMENT": "demo"
      }
    }
  }
}
```

The image runs as UID/GID 10001. Credentials, local caches, and development
files are excluded from the image. The default container cache is ephemeral;
mount a private directory writable by UID 10001 at `/home/app/.cache` if you
want persistence. Stdio does not require publishing a port.

## Claude Code plugin

This repository is also a Claude Code plugin marketplace. The `trading212`
plugin bundles the MCP server and the
[portfolio analysis skill](#portfolio-analysis-skill), so you don't need to
clone the repository or edit MCP configuration. You need
[uv](https://docs.astral.sh/uv/getting-started/installation/) on your `PATH`;
uv downloads a supported Python if necessary.

In a Claude Code session, run:

```text
/plugin install trading212 --marketplace RohanAnandPandit/trading212-mcp-server
```

On Claude Code versions before 2.1.275, add the marketplace first:

```text
/plugin marketplace add RohanAnandPandit/trading212-mcp-server
/plugin install trading212@trading212-mcp-server
```

Claude Code then asks for:

| Option | Meaning |
|---|---|
| API key | Required. Stored in your system's secure credential store |
| API secret | For Basic authentication; also stored securely. Leave empty only for legacy API-key-only access |
| Environment | `demo` (default) or `live`. Choose `live` only when you intend to allow operations on your real account |

To change these later, run `/plugin configure trading212@trading212-mcp-server`.
Credentials are never written to `settings.json` or a `.env` file. The plugin's
response cache is kept in Claude Code's per-plugin data directory
(`~/.claude/plugins/data/`), which survives updates and is deleted when you
uninstall the plugin.

The first start creates a virtual environment from the locked dependencies,
which can take a few seconds. Run `/mcp` to check that
`plugin:trading212:trading212` is connected. Tools appear as
`mcp__plugin_trading212_trading212__<tool>`; use those names in permission rules,
for example to require approval for order and pie mutations. If you have also
configured the server manually as `trading212`, remove one of the two to avoid
duplicate tools.

To try a local checkout without installing it, run `claude --plugin-dir .` from
the repository root.

## Portfolio analysis skill

The free, MIT-licensed [Trading 212 Portfolio Analysis skill](skills/trading212-portfolio-analysis/SKILL.md)
guides the setup above and helps an agent interpret holdings, cash, open orders,
dividends and transaction history. It requires this server to be connected
separately and does not execute trades, change pies or request exports. The
server's mutation tools remain available; use suitable API permissions and client
approval controls.

The skill is also listed for free on
[Agensi](https://www.agensi.io/skills/trading-212-portfolio-analysis).

## Configuration

| Variable | Default | Meaning |
|---|---|---|
| `TRADING212_API_KEY` | Required | Account API key |
| `TRADING212_API_SECRET` | Unset | Secret for Basic authentication |
| `ENVIRONMENT` | `demo` | `demo` or `live` |
| `TRADING212_READ_ONLY` | `false` | Set to `true` to expose only read tools and block API writes |
| `TRANSPORT` | `stdio` | `stdio`, `sse`, or `streamable-http` |
| `TRADING212_HOST` | `127.0.0.1` | HTTP bind address: `127.0.0.1`, `localhost`, or `::1` |
| `TRADING212_PORT` | `8000` | HTTP port, 1–65535 |
| `TRADING212_CACHE_DIR` | `.cache/trading212-v3` | Cache root; relative to working directory |
| `TRADING212_ACCOUNT_TTL` | `15` | Account, positions, orders, pies, export-status cache seconds |
| `TRADING212_HISTORY_TTL` | `300` | History cache seconds |
| `TRADING212_METADATA_TTL` | `3600` | Instrument and exchange cache seconds |

A TTL of zero disables caching for that category. Values must be finite and
non-negative. HTTP transports bind only to a loopback address (default
`127.0.0.1:8000`), with explicit Host/Origin restrictions; other addresses are
rejected at startup. This is a local single-account server; hosted access,
public HTTP binding, and multi-user authentication are not provided. Do not
expose it through a public proxy or tunnel.

Set `TRADING212_READ_ONLY=true` in the server environment for portfolio analysis
without write access. This hides order placement and cancellation, pie changes,
and CSV export creation. Reads, including listing existing exports, remain
available. For containers, pass the setting with `-e TRADING212_READ_ONLY=true`.
Use a Trading 212 API key with only the permissions needed for your workflow.

## Tools

All previous tool names are retained:

| Area | Tools |
|---|---|
| Account | `fetch_account_summary`, `fetch_account_cash`, `fetch_account_info` |
| Positions | `fetch_positions`, `fetch_position_by_ticker`, `fetch_all_open_positions`, `fetch_open_position_by_ticker`, `search_specific_position_by_ticker` |
| Orders | `fetch_all_orders`, `fetch_order`, `place_market_order`, `place_limit_order`, `place_stop_order`, `place_stop_limit_order`, `cancel_order` |
| Pies | `fetch_pies`, `fetch_a_pie`, `create_pie`, `update_pie`, `duplicate_pie`, `delete_pie` |
| Metadata | `search_instrument`, `search_exchange` |

`search_instrument` returns at most `limit` results (default 100, maximum
5000), with exact ticker, symbol or name matches first, then ticker prefixes,
then other matches. Rejected requests report the HTTP status and, when Trading
212 supplies one, its short error `code` (for example an order rejection
reason); other upstream error text is never returned.
| History | `fetch_historical_order_data`, `fetch_paid_out_dividends`, `fetch_transaction_list`, `fetch_exports_list`, `request_csv_export` |

Positive order quantities buy; negative quantities sell. Zero/non-finite
quantities, non-positive prices, and empty tickers are rejected. Pie updates may
include any documented field independently; `name` is optional. Export dates
must include a timezone and be ordered. Pies are deprecated upstream, but their
tools are retained.

`fetch_account_info` aliases `fetch_account_summary`. The older position tools
remain compatibility aliases. Historical tools return a single page with
`nextPagePath`; pass it unchanged as `next_page_path` (with no other filters) to
fetch the next page, and stop when it is null. The path must belong to the same
history endpoint. Limits retain their existing clamp to 1–50. Requests do not
automatically traverse all pages or follow export download links.

## Resources and prompt

Resources retain their existing URIs:

- `trading212://account/summary`, `trading212://account/cash`
- `trading212://positions`, `trading212://positions/{ticker}`
- `trading212://orders`, `trading212://orders/{order_id}`
- `trading212://pies`, `trading212://pies/{pie_id}`
- `trading212://instruments`, `trading212://exchanges`
- `trading212://history/exports`

Compatibility URIs: `trading212://account/info`,
`trading212://account/portfolio`, `trading212://account/positions`,
`trading212://account/portfolio/{ticker}`, and
`trading212://account/positions/{ticker}`.

The `analyse_trading212_data` prompt includes account currency when available
and explains GBX/GBP units. If account retrieval fails, it still returns the
base prompt and writes a generic diagnostic to stderr.

## Cache and request guarantees

Private data remains cached. Credential/base-URL fingerprints isolate SQLite
storage across accounts, secret rotations, environments, and API versions.
Authorization and cookies never enter the cache layer. Cache responses contain
financial data in plaintext; private filesystem permissions are not encryption.
Use a private local disk, not a shared or network-mounted cache directory.

Successful responses are validated against their endpoint models before caching.
Only successful GETs are cached, and expired responses are never served.
Mutations are never cached or automatically retried. After any attempted
mutation, private-cache generations advance, including when the outcome is
uncertain. A cross-process file lock covers account reads, writes, body
consumption, and invalidation, preventing older in-flight reads from
repopulating the current generation. Metadata has its own lock, so instrument
and exchange retries can run while account requests proceed. Different
credential namespaces remain independent; external trades
or writes using another API key may remain invisible until the TTL expires.

MCP tool results and resource contents carry freshness details under
`_meta["io.github.RohanAnandPandit.trading212/cache"]`: an array of `cacheHit`,
`retrievedAt` (UTC), and `ttlSeconds` records. Existing data fields remain intact.

Transient GET failures may be retried twice within a 30-second retry budget,
respecting `Retry-After` and rate-reset headers. Individual HTTP operations have
explicit timeouts. Waiting for another process's cache lock is bounded separately
at 30 seconds. A timeout, server error, or unreadable acknowledgement can mean
Trading 212 already processed a write. If the server reports an unknown outcome
for an order, check current orders and order history before submitting another
request. The server never retries the write automatically.

### Upgrading from 0.1.x

Stop older server processes, update the checkout, and run `uv sync --frozen`.
The new server never reads or migrates `.cache/hishel` or `.cache/trading212-v2`.
Within each credential cache directory, a `responses.sqlite` file written by
hishel 1.x is also ignored; current responses live in `responses-v2.sqlite`.
Those directories may contain private responses and Authorization headers.
After confirming the paths belong to this application, explicitly remove old
cache directories yourself. The upgrade does not delete user data. Rebuild
Docker images and replace any older images that may have included local files.

## MCP directory listings

Find this server on [Glama](https://glama.ai/mcp/servers/RohanAnandPandit/trading212-mcp-server),
[LobeHub](https://lobehub.com/mcp/rohananandpandit-trading212-mcp-server),
[MCP.so](https://mcp.so/servers/trading212-mcp-server),
[MCP Field](https://mcpfield.com/en/servers/trading212-mcp-server) and
[MCPVault](https://mcpvault.io/servers/trading212-mcp-server).
For the latest installation and credential-handling instructions, follow the
[setup guide](#setup).

## Development and security

See [CONTRIBUTING.md](CONTRIBUTING.md) for architecture and verification commands,
[SECURITY.md](.github/SECURITY.md) for private reporting, and
[the modernization validation report](docs/modernization.md) for checked behavior.

### Keeping the Trading 212 schema in sync

The [schema drift workflow](.github/workflows/schema-drift.yml) runs on Mondays
at 09:17 UTC. You can also select **Run workflow** in GitHub Actions. When it
finds drift, the run fails and lists changed schema paths in its log. Pull
request checks use the checked-in snapshot and run independently of this workflow.

Trading 212's live
[OpenAPI description](https://docs.trading212.com/_bundle/api.yaml) is the
authority. `docs/api.json` is the reviewable checked-in snapshot. Before making
API-facing changes or preparing a release, check it without account credentials:

```sh
uv run --with PyYAML python .agents/skills/trading212-api-sync/scripts/sync_api_schema.py --check
```

If the command reports drift, refresh the snapshot:

```sh
uv run --with PyYAML python .agents/skills/trading212-api-sync/scripts/sync_api_schema.py --update
```

Review the resulting diff rather than treating regeneration as sufficient.
Update endpoints, parameters, request and response models, enums, deprecations,
tests, and documentation where relevant, then run the full verification suite.
The repository-local `trading212-api-sync` agent skill contains the complete
workflow. The schema check only downloads public documentation; it must never
make authenticated account requests or trading mutations.

This project is independently maintained and is not affiliated with or endorsed by Trading 212.
Consult the provider's current documentation and terms. Licensed under [MIT](LICENSE).
