# SMC 3TF Trading Bot — InstaBox deployment

Real-time demo signal bot running on InstaBox VM `m_agrlailwsflbyfnv34bo2nmnbe`.

## Strategy (validated by backtest on VM fresh data)

- **HTF 4H** — EMA50/200 bias, ADX(14) ≥ 18, unmitigated OB/FVG zones, dealing-range equilibrium.
- **MTF 1H** — liquidity sweep of last 3 swings → same-direction BOS → OB/FVG born on that break.
- **LTF 15M** — retest of zone + 15M CHoCH or rejection candle; entry at next 15M open.
- **Setup A**: sweep → BOS → retest, target **5R**.
- **Setup B**: 4H zone retest + LTF CHoCH, target **4R**.
- Portfolio caps: max **2 signals/day**, **10/week** across all 10 symbols.

Backtest on fresh TradingView data (10 symbols, 72 days):

| | Result |
|---|---|
| Trades | 75 |
| Win rate | 32.0% |
| Profit factor | 2.04 |
| Net R | +53R |
| Max DD | −8R |
| Trades/week | ~7.3 |

## Files

| File | Purpose |
|---|---|
| `app.py` | Flask dashboard + background scanner loop |
| `strategy.py` | 3TF SMC engine (Setup A/B) |
| `datafeed.py` | TradingView websocket bars + scanner quotes |
| `scanner.py` | scan + open-trade monitor + email dispatch |
| `notifier.py` | HTTPS email (Resend/SendGrid/Brevo) with outbox fallback |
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
