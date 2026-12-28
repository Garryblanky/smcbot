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
