# Solana Ecosystem Auto-Updating Report & Interactive Dashboard

Zero-API-key, fully automated report on the current state of the Solana ecosystem.
Built with Python **stdlib only** — Solana public RPC + DeFiLlama + CoinGecko.
No accounts, no keys, no dependencies.

**Live demo:** https://blink-guests-book-expansys.trycloudflare.com/dashboard.html (hosted) · or run locally (below)

---

## What it reports (10+ live metrics)

| Area | Metrics | Source |
|---|---|---|
| Network | Health, current slot, block time (UTC), epoch + progress, TPS (4-sample window), transaction count | Solana public RPC (`getHealth`, `getSlot`, `getBlockTime`, `getEpochInfo`, `getRecentPerformanceSamples`) |
| Validators | Active vs delinquent counts + %, total active stake, top 5 validators by stake (node, stake, commission) | `getVoteAccounts` |
| Supply | Total + circulating SOL | `getSupply` |
| Economy | SOL price, TVL + 24h change, DEX volume (latest day), stablecoin supply on Solana | CoinGecko + DeFiLlama (`/v2/chains`, `/v2/historicalChainTvl/Solana`, `/overview/dexs/Solana`, `/stablecoins`) |

## Automation

- Runs headlessly every hour (`solana_report.py --cron`), writes three outputs:
  - `dashboard.html` — self-contained dark-theme interactive dashboard (no JS deps)
  - `report.md` — human-readable Markdown
  - `data/report.json` — machine-readable structured snapshot
- Rolling history persisted to `data/history.json` (last 144 snapshots = 6 days).
- Cron is **silent by default** and only emits when an anomaly fires (see below).

## Anomaly detection

Rolling z-score vs the trailing history window (≥8 samples, |z| ≥ 2.0 flags) on:
- TPS (network performance)
- Solana TVL
- SOL price
- Delinquent validator count

Flags appear in all three outputs as `⚠️ Anomaly` sections (e.g. a TPS crash, a
delinquency spike, or a sharp TVL/price move). The detector is deliberately simple
(z-score) and self-adapts: it needs no thresholds to tune, just history.

## Setup & run

```bash
# no pip install needed — stdlib only
python3 solana_report.py          # collect + render all outputs
python3 solana_report.py --cron   # silent cron mode (prints only anomalies)
```

Optional: override the RPC endpoint with `SOLANA_RPC_URL` (default: public mainnet).
To host the dashboard:

```bash
python3 -m http.server 8090   # serves dashboard.html at /dashboard.html
```

To schedule hourly updates (macOS launchd example):

```xml
<key>StartInterval</key><integer>3600</integer>
<key>ProgramArguments</key><array><string>/usr/bin/python3</string>
<string>/path/to/solana_report.py</string><string>--cron</string></array>
```

## Data sources & integration notes

- **Solana RPC** (`api.mainnet-beta.solana.com`): JSON-RPC methods `getHealth`,
  `getSlot`, `getBlockTime`, `getEpochInfo`, `getRecentPerformanceSamples`,
  `getVoteAccounts`, `getSupply`. Retry + backoff on 429 rate limits.
- **DeFiLlama** (keyless): chain TVL, historical TVL (for the 24h change),
  Solana DEX volume series, per-chain stablecoin circulating supply
  (`chainCirculating[Solana].current.peggedUSD`).
- **CoinGecko** (keyless): SOL price.
- Extendable: the collection layer is one function per source; adding Dune,
  sentiment (X), or daily-active-address series is a single function hook.
  (Omitted deliberately to honor the no-API-key constraint.)

## Why this design

- **No keys = zero ops.** No signups, no rotation, no billing — it just runs.
- **Self-adapting anomaly detection** instead of hard-coded thresholds.
- **Three output formats from one pass** — HTML for humans, MD for reading,
  JSON for machines/agents.

## Repo layout

```
solana_report.py       # collector + anomaly detector + all three renderers
data/history.json      # rolling snapshots (auto-generated)
data/report.json       # latest machine-readable snapshot (auto-generated)
report.md              # latest markdown report (auto-generated)
dashboard.html         # latest dashboard (auto-generated)
```

---
*Generated hourly. No API keys. No dependencies. MIT.*
