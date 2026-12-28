# SMC 3TF Trading Bot — InstaBox deployment

Real-time demo signal bot running on InstaBox VM `m_agrlailwsflbyfnv34bo2nmnbe`.

## Strategy (validated by backtest on VM fresh data)

- **HTF 4H** — EMA50/200 bias, ADX(14) ≥ 18, unmitigated OB/FVG zones, dealing-range equilibrium.
- **MTF 1H** — liquidity sweep of last 3 swings → same-direction BOS → OB/FVG born on that break.
- **LTF 15M** — retest of zone + 15M CHoCH or rejection candle; entry at next 15M open.
- **Setup A**: sweep → BOS → retest, target **5R**.
- **Setup B**: 4H zone retest + LTF CHoCH, target **4R**.
- Portfolio caps: max **1 signal/day**, **5/week** across all 10 symbols — enforced in the scanner, across symbols. When several symbols qualify in the same scan the ranking is: setup A first, then the tighter stop distance. Candidates that lose the cap race are stored as `capped` (visible in the dashboard, never alerted, not counted in stats).
- **One engine, two setups.** Setup A and B share the same 3TF structure and are A/B tested together. Backtest says B carries most of the volume (about 2/3 of trades) and A the better hit rate; neither is traded alone.

Backtest on fresh TradingView data (10 symbols, 72 days, fixed target, stop-first fills):

| | 1/day · 5/week (live setting) | 2/day · 10/week (old setting) |
|---|---|---|
| Trades | 42 | 73 |
| Win rate | 40.5% | 31.5% |
| Profit factor | 2.92 | 1.98 |
| Net R | +48R | +49R |
| Max DD | −5R | −10R |
| Trades/week | ~4.1 | ~7.1 |

The single setting beats the old one on every risk-adjusted measure: same total R with 28% fewer trades, half the drawdown, higher win rate. It also loses less when the top 3 winners are removed (+33R vs +34R of 49R spent on that). The 2/day setting is what the README originally quoted; it was never enforced in code before this change.

Backtest caveats: 72 days is a small sample; the last 2-week block is negative (−4R); per-symbol results are uneven (AUDUSD +13R, NZDUSD +11R, USDCAD −3R, XAUUSD −1R over the sample). Re-run `python backtest.py` after any parameter change.

## Files

| File | Purpose |
|---|---|
| `app.py` | Flask dashboard + background scanner loop |
| `strategy.py` | 3TF SMC engine (Setup A/B) |
| `datafeed.py` | TradingView websocket bars + scanner quotes |
| `scanner.py` | scan + open-trade monitor + email dispatch |
| `notifier.py` | Telegram (primary, purpose-built templates) + HTTPS email with outbox fallback |
| `state_store.py` | persistent JSON state, scan log |
| `config.py` | symbols, strategy parameters, email/scan settings |
| `templates/dashboard.html` | dark dashboard with canvas candlestick chart |
| `smcbot.service` | systemd unit |
| `.env.example` | email secrets template |

## Live dashboard

Public URL (works while the sandbox runs):

**https://8000-agrlailwsflbyfnv34bo2nmnbe.instabox.tech**

## Start / stop / status

```bash
ssh -p 2222 ibssh_vnd3t3okjl7oxeehv6gx7v3nsm@ssh.instabox.sh

# status
sudo systemctl status smcbot

# logs
sudo journalctl -u smcbot -f
tail -f ~/smcbot/logs/bot.log
tail -f ~/smcbot/logs/service.log

# restart
sudo systemctl restart smcbot

# enable on boot
sudo systemctl enable smcbot
```

## Configure email alerts

1. Copy `.env.example` to `.env` and fill in a real HTTPS email API key.
   - [Resend](https://resend.com): free tier; set `SMC_EMAIL_PROVIDER=resend` and `SMC_EMAIL_API_KEY=re_...`
   - SendGrid: `SMC_EMAIL_PROVIDER=sendgrid`, `SMC_EMAIL_API_KEY=SG...`
   - Brevo: `SMC_EMAIL_PROVIDER=brevo`, `SMC_EMAIL_API_KEY=xkeysib-...`
2. Restart: `sudo systemctl restart smcbot`
3. Click **Test email** in the dashboard to verify.

If no provider is configured, emails are saved to `state/outbox/` and logged.

## Important notes

- This is a **demo signal bot**. No live broker integration; signals are for information.
- SMTP ports are blocked on this InstaBox VM, so email uses HTTPS APIs only.
- The 10 symbols are: XAUUSD, EURUSD, GBPUSD, USDJPY, USDCHF, AUDUSD, NZDUSD, USDCAD, EURJPY, BTCUSD.
- The session window is 07:00–17:00 UTC (forex); BTCUSD is allowed 24/7.
- The scanner runs every 15 minutes; you can also press **Scan now** in the dashboard.

## Hardening for live use (added 2026-12-28)

Changes made so the bot is safe to treat as if real capital were on it:

| Area | What was wrong | What it does now |
|---|---|---|
| **Alert delivery** | A failed Telegram send fell through to a broken email provider and the message was lost in `state/outbox` | Every alert goes through `notifier.deliver()`: Telegram → email → persistent queue (`state/alerts_pending.json`), retried on every scan. Dead-lettered only after 20 attempts, and that is logged (`state/alerts_dead.json`) |
| **Telegram rate limit** | No spacing of messages; Telegram 429s were possible | Messages to the chat are spaced ≥1.1 s apart, 429 `retry_after` is honoured, 5xx/network errors retried twice |
| **Lost close alerts** | If the process died after writing a close but before sending the message, the outcome alert was lost | Close is committed atomically (`state_store.update_signal`), then queued; `reconcile_closed_alerts()` sends any missing outcome alert exactly once (last 7 days) |
| **Stale market data** | A dead/stale TradingView feed would be scanned anyway and could emit a signal off old bars | A symbol is skipped (and logged: `STALE <sym> …`) unless every timeframe's newest bar is current: staleness is measured to the bar's OPEN time and allowed up to `SMC_MAX_BAR_AGE_MIN` (120) + the bar interval (so a 4H bar is valid up to 360 min). Disable with 0 |
| **Time exit** | Age was measured from `created` (scan time), not from the signal bar's time | Age is measured from the signal bar's timestamp; `close_price` is the price at the close check |
| **TP/SL detection** | Only the current quote was checked, so a wick between two 15-min scans could hit TP or SL unseen | The 15M OHLC path since the signal is checked bar-by-bar (high/low), then the quote. If one bar touches both levels, **SL wins** (stop-first, same as the backtest) |
| **Watchdog** | Nothing noticed if the process hung or died | `watchdog.py` (cron every 10 min) checks heartbeat file, `systemctl is-active smcbot`, and `/healthz`; restarts the service if down, sends one Telegram alert (30 min throttle) and a "recovered" message |
| **Heartbeat** | No liveness signal | `app.py` writes `state/heartbeat.json` after every loop tick and at startup; `/api/data` exposes it |
| **Control-endpoint auth** | `POST /api/scan_now` and `/api/test_email` were unauthenticated | Both require the API token (`X-Auth` header / `?token=`); token is generated once in `state/api_token` (0600) or set with `SMC_API_TOKEN`. `SMC_READ_TOKEN` optionally locks the whole dashboard |
| **State backups** | Only `signals.json.bak` snapshot lines | `backup.py` (cron 00:10 UTC) copies state to `state/backups/YYYYMMDD/`, keeping 14 days |
| **Merge precedence** | Fixed in 2026-12-28: a closed record on disk can never be reopened or have its outcome overwritten by a stale scan; incoming outcome fills a missing one | `state_store._merge` documented precedence: closed > open; disk-closed wins on conflict |

### Cron jobs (installed on the VM)

```
# every 10 min: watchdog (heartbeat + service + healthz, restarts + alerts)
*/10 * * * * cd ~/smcbot && .venv/bin/python probe.py

# 00:10 UTC daily: state snapshot
10 0 * * * cd ~/smcbot && .venv/bin/python backup.py
```

Logs: `logs/watchdog.log`, `logs/probe.log`.

### Dashboard token

`state/api_token` holds the token for **Scan now** and **Test email**. The
dashboard asks for it once per browser tab (kept in `sessionStorage`). Read
it on the server with `cat ~/smcbot/state/api_token`.
