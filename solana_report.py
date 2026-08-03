#!/usr/bin/env python3
"""solana_report.py — Solana ecosystem auto-updating report & dashboard.

Zero API keys: Solana public RPC + DeFiLlama + CoinGecko. Stdlib only.

Outputs (all generated from one run):
  data/history.json   — rolling snapshots (for anomaly detection)
  report.json         — latest machine-readable snapshot
  report.md           — human-readable markdown
  dashboard.html      — self-contained dark-theme interactive dashboard

Usage:
  python3 solana_report.py            # collect + render all outputs
  python3 solana_report.py --cron     # same, but silent unless anomaly (for cron)
"""
import argparse
import json
import os
import statistics
import sys
import time
from datetime import datetime, timezone

# Reuse the solana skill's RPC plumbing (stdlib, retries on 429)
sys.path.insert(0, os.path.expanduser('~/.hermes/skills/blockchain/solana/scripts'))
from solana_client import _rpc_call, _http_get_json, lamports_to_sol, fetch_sol_price  # noqa: E402

BASE = os.path.dirname(os.path.abspath(__file__))
DATA = os.path.join(BASE, 'data')
HISTORY = os.path.join(DATA, 'history.json')
MAX_HISTORY = 144  # 6 days at hourly cadence
Z_THRESHOLD = 2.0  # anomaly flag when |z| >= 2


def utcnow_iso() -> str:
    return datetime.now(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')


def load_history() -> list:
    try:
        with open(HISTORY) as f:
            return json.load(f)
    except (OSError, json.JSONDecodeError):
        return []


def save_history(history: list) -> None:
    os.makedirs(DATA, exist_ok=True)
    with open(HISTORY, 'w') as f:
        json.dump(history[-MAX_HISTORY:], f)


def zscore(value: float, series: list) -> float:
    if len(series) < 8:
        return 0.0
    mu = statistics.mean(series)
    sd = statistics.stdev(series)
    if sd == 0:
        return 0.0
    return (value - mu) / sd


def collect_rpc() -> dict:
    """Network + validator metrics from the public Solana RPC."""
    out = {}
    health = _rpc_call('getHealth')
    out['health'] = 'ok' if health == 'ok' else str(health)
    out['slot'] = _rpc_call('getSlot')
    block_time = _rpc_call('getBlockTime', [out['slot']])
    if isinstance(block_time, (int, float)):
        out['block_time_utc'] = datetime.fromtimestamp(block_time, tz=timezone.utc).isoformat()
    epoch = _rpc_call('getEpochInfo') or {}
    out['epoch'] = epoch.get('epoch')
    out['slot_index'] = epoch.get('slotIndex')
    out['slots_in_epoch'] = epoch.get('slotsInEpoch')
    out['transaction_count'] = epoch.get('transactionCount')
    samples = _rpc_call('getRecentPerformanceSamples', [4]) or []
    if samples:
        # TPS = sum(numTransactions) / sum(samplePeriodSecs) over the window
        txs = sum(s.get('numTransactions', 0) for s in samples)
        secs = sum(s.get('samplePeriodSecs', 0) for s in samples)
        out['tps'] = round(txs / secs, 2) if secs else None
        out['tps_samples'] = [s.get('numTransactions', 0) / max(s.get('samplePeriodSecs', 1), 1)
                              for s in samples]
    votes = _rpc_call('getVoteAccounts') or {}
    active, delinquent = votes.get('current', []), votes.get('delinquent', [])
    out['validators_active'] = len(active)
    out['validators_delinquent'] = len(delinquent)
    out['delinquency_pct'] = round(100 * len(delinquent) / max(len(active) + len(delinquent), 1), 2)
    stake = [lamports_to_sol(v.get('activatedStake', 0)) for v in active]
    out['active_stake_sol'] = round(sum(stake), 0)
    if stake:
        top = sorted(active, key=lambda v: v.get('activatedStake', 0), reverse=True)[:5]
        out['top_validators'] = [{
            'node': v.get('nodePubkey', '')[:12],
            'stake_sol': round(lamports_to_sol(v.get('activatedStake', 0)), 0),
            'commission': v.get('commission'),
        } for v in top]
    supply = _rpc_call('getSupply') or {}
    if supply.get('value'):
        out['supply_total_sol'] = round(lamports_to_sol(supply['value'].get('total', 0)), 0)
        out['supply_circulating_sol'] = round(lamports_to_sol(supply['value'].get('circulating', 0)), 0)
    return out


def collect_defillama() -> dict:
    """TVL, DEX volume, stablecoin supply — keyless DeFiLlama APIs."""
    out = {}
    chains = _http_get_json('https://api.llama.fi/v2/chains', timeout=20)
    if isinstance(chains, list):
        for c in chains:
            if c.get('name') == 'Solana':
                out['tvl_usd'] = round(c.get('tvl', 0) or 0, 0)
                break
    hist = _http_get_json('https://api.llama.fi/v2/historicalChainTvl/Solana', timeout=20)
    if isinstance(hist, list) and len(hist) >= 2:
        cur, prev = hist[-1].get('tvl'), hist[-2].get('tvl')
        if cur and prev:
            out['tvl_change_24h'] = round(100 * (cur - prev) / prev, 2)
    dex = _http_get_json('https://api.llama.fi/overview/dexs/Solana', timeout=20)
    if isinstance(dex, dict) and dex.get('totalDataChart'):
        out['dex_volume_24h_usd'] = round(dex['totalDataChart'][-1][1], 0)
    stables = _http_get_json('https://stablecoins.llama.fi/stablecoins?includePrices=true', timeout=20)
    if isinstance(stables, dict):
        pegged = stables.get('peggedAssets', [])
        sol_supply = 0.0
        for s in pegged:
            cc = s.get('chainCirculating') or {}
            for chain_key, val in cc.items():
                if str(chain_key).lower() == 'solana':
                    sol_supply += (val or {}).get('current', {}).get('peggedUSD', 0) or 0
        out['stablecoin_supply_usd'] = round(sol_supply, 0)
    return out


def collect_all() -> dict:
    snap = {
        'generated_at': utcnow_iso(),
        'network': collect_rpc(),
        'economy': collect_defillama(),
    }
    price = fetch_sol_price()
    if price:
        snap['economy']['sol_price_usd'] = price
    return snap


def detect_anomalies(snap: dict, history: list) -> list:
    """Flag |z|>=2 deviations vs rolling history for key metrics."""
    flags = []
    checks = [
        ('network.tps', 'TPS'),
        ('economy.tvl_usd', 'Solana TVL'),
        ('economy.sol_price_usd', 'SOL price'),
        ('network.validators_delinquent', 'delinquent validators'),
    ]
    for path, label in checks:
        cur = snap
        for part in path.split('.'):
            cur = cur.get(part) if isinstance(cur, dict) else None
        if cur is None:
            continue
        series = []
        for h in history:
            node = h
            ok = True
            for part in path.split('.'):
                node = node.get(part) if isinstance(node, dict) else None
                if node is None:
                    ok = False
                    break
            if ok:
                series.append(node)
        z = zscore(cur, series)
        if abs(z) >= Z_THRESHOLD:
            flags.append({'metric': label, 'value': cur, 'z': round(z, 2),
                          'direction': 'up' if z > 0 else 'down'})
    return flags


def _fmt_usd(v):
    return f"${v:,.0f}" if isinstance(v, (int, float)) else "n/a"


def _fmt_num(v):
    return f"{v:,.0f}" if isinstance(v, (int, float)) else "n/a"


def render_md(snap: dict, flags: list) -> str:
    n, e = snap['network'], snap['economy']
    lines = [
        '# Solana Ecosystem Report',
        f"*Generated {snap['generated_at']} UTC — auto-refreshes hourly*",
        '',
        '## Network',
        f"- Health: **{n.get('health')}** | Slot: `{n.get('slot')}` | Epoch: `{n.get('epoch')}` "
        f"({n.get('slot_index')}/{n.get('slots_in_epoch')})",
        f"- TPS (4-sample window): **{n.get('tps')}**",
        f"- Validators: **{n.get('validators_active')}** active, "
        f"**{n.get('validators_delinquent')}** delinquent ({n.get('delinquency_pct')}%)",
        f"- Active stake: **{_fmt_num(n.get('active_stake_sol'))} SOL**",
        f"- Supply: {_fmt_num(n.get('supply_total_sol'))} SOL total / "
        f"{_fmt_num(n.get('supply_circulating_sol'))} circulating",
        '',
        '## Economy',
        f"- SOL price: **${e.get('sol_price_usd'):,.2f}**" if isinstance(e.get('sol_price_usd'), (int, float)) else '- SOL price: n/a',
        f"- TVL: **{_fmt_usd(e.get('tvl_usd'))}** ({e.get('tvl_change_24h')}% 24h)",
        f"- DEX volume 24h: **{_fmt_usd(e.get('dex_volume_24h_usd'))}**",
        f"- Stablecoin supply: **{_fmt_usd(e.get('stablecoin_supply_usd'))}**",
        '',
        '## Top validators by stake',
        '| Validator | Stake (SOL) | Commission |',
        '|---|---|---|',
    ]
    for v in n.get('top_validators', []):
        lines.append(f"| {v['node']} | {v['stake_sol']:,.0f} | {v['commission']}% |")
    if flags:
        lines += ['', '## ⚠️ Anomaly flags', '']
        for f in flags:
            lines.append(f"- **{f['metric']}** = {f['value']:,.2f} (z={f['z']}, {f['direction']} "
                         f"vs {MAX_HISTORY}-sample history)")
    else:
        lines += ['', '_No anomalies detected in monitored metrics._']
    return '\n'.join(lines) + '\n'


def render_html(snap: dict, flags: list) -> str:
    n, e = snap['network'], snap['economy']
    cards = [
        ('Slot', str(n.get('slot'))), ('Epoch', str(n.get('epoch'))),
        ('TPS', str(n.get('tps'))), ('Health', str(n.get('health'))),
        ('Validators', f"{n.get('validators_active')} active / {n.get('validators_delinquent')} delinq"),
        ('Stake', f"{_fmt_num(n.get('active_stake_sol'))} SOL"),
        ('SOL price', f"${e.get('sol_price_usd'):,.2f}" if isinstance(e.get('sol_price_usd'), (int, float)) else 'n/a'),
        ('TVL', _fmt_usd(e.get('tvl_usd'))),
        ('DEX vol 24h', _fmt_usd(e.get('dex_volume_24h_usd'))),
        ('Stablecoin supply', _fmt_usd(e.get('stablecoin_supply_usd'))),
    ]
    card_html = ''.join(f'<div class="card"><div class="k">{k}</div><div class="v">{v}</div></div>'
                        for k, v in cards)
    validator_rows = ''.join(
        f'<tr><td>{v["node"]}</td><td>{v["stake_sol"]:,.0f}</td><td>{v["commission"]}%</td></tr>'
        for v in n.get('top_validators', []))
    flag_html = ''
    if flags:
        flag_html = '<div class="flags">' + ''.join(
            f'<div class="flag">⚠️ {f["metric"]} = {f["value"]:,.2f} '
            f'(z={f["z"]}, {f["direction"]})</div>' for f in flags) + '</div>'
    return f'''<!DOCTYPE html>
<html><head><meta charset="utf-8"><title>Solana Ecosystem Dashboard</title>
<style>
body{{background:#0b0e14;color:#e6e9ef;font-family:-apple-system,Segoe UI,Roboto,sans-serif;margin:0;padding:24px}}
h1{{font-size:22px;margin:0 0 4px}} .sub{{color:#8b93a7;font-size:13px;margin-bottom:20px}}
.cards{{display:grid;grid-template-columns:repeat(auto-fit,minmax(170px,1fr));gap:12px;margin-bottom:20px}}
.card{{background:#141a24;border:1px solid #232c3b;border-radius:10px;padding:14px}}
.k{{color:#8b93a7;font-size:12px;text-transform:uppercase;letter-spacing:.5px}}
.v{{font-size:20px;font-weight:600;margin-top:6px;font-variant-numeric:tabular-nums}}
table{{border-collapse:collapse;width:100%;max-width:640px;background:#141a24;border-radius:10px;overflow:hidden}}
th,td{{padding:8px 12px;text-align:left;font-size:13px}} th{{color:#8b93a7;background:#1a2230}}
tr+tr td{{border-top:1px solid #232c3b}}
.flags{{background:#2a1d12;border:1px solid #6b4a1e;border-radius:10px;padding:12px;margin-bottom:20px}}
.flag{{font-size:14px;margin:4px 0}}
</style></head><body>
<h1>Solana Ecosystem Dashboard</h1>
<div class="sub">Generated {snap['generated_at']} UTC · auto-refreshes hourly · no API keys</div>
{flag_html}
<div class="cards">{card_html}</div>
<h2 style="font-size:16px">Top validators by stake</h2>
<table><tr><th>Validator</th><th>Stake (SOL)</th><th>Commission</th></tr>{validator_rows}</table>
</body></html>'''


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument('--cron', action='store_true', help='silent mode for cron; prints anomalies only')
    args = ap.parse_args()

    history = load_history()
    snap = collect_all()
    flags = detect_anomalies(snap, history)

    os.makedirs(DATA, exist_ok=True)
    with open(os.path.join(DATA, 'report.json'), 'w') as f:
        json.dump(snap, f, indent=2)
    with open(os.path.join(BASE, 'report.md'), 'w') as f:
        f.write(render_md(snap, flags))
    with open(os.path.join(BASE, 'dashboard.html'), 'w') as f:
        f.write(render_html(snap, flags))
    save_history(history + [snap])

    if args.cron:
        if flags:
            print('[ANOMALY] ' + '; '.join(
                f"{f['metric']} {f['direction']} to {f['value']:,.2f} (z={f['z']})" for f in flags))
        return 0
    print(f"OK slot={snap['network'].get('slot')} tps={snap['network'].get('tps')} "
          f"sol=${snap['economy'].get('sol_price_usd')} tvl=${snap['economy'].get('tvl_usd'):,.0f}")
    print(f"wrote report.json report.md dashboard.html ({len(history)+1} snapshots)")
    return 0


if __name__ == '__main__':
    sys.exit(main())
