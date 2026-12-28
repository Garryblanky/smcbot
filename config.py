"""SMC 3TF bot configuration. Secrets come from environment / .env only."""
import os
import secrets
from pathlib import Path
try:
    from dotenv import load_dotenv
    load_dotenv(Path(__file__).resolve().parent / ".env")
except Exception:
    pass

ROOT = Path(__file__).resolve().parent
STATE_DIR = ROOT / "state"
REPORTS_DIR = ROOT / "reports"
LOG_DIR = ROOT / "logs"
for _d in (STATE_DIR, REPORTS_DIR, LOG_DIR):
    _d.mkdir(parents=True, exist_ok=True)

# ---- Telegram (HTTPS; primary notification channel) ----
TELEGRAM_BOT_TOKEN = os.getenv("SMC_TELEGRAM_BOT_TOKEN", "")
TELEGRAM_CHAT_ID = os.getenv("SMC_TELEGRAM_CHAT_ID", "")

# ---- Email (HTTPS API; SMTP is blocked on this VM) ----
EMAIL_PROVIDER = os.getenv("SMC_EMAIL_PROVIDER", "resend")  # resend | sendgrid | brevo | none
EMAIL_API_KEY = os.getenv("SMC_EMAIL_API_KEY", "")
EMAIL_FROM = os.getenv("SMC_EMAIL_FROM", "SMC Bot <onboarding@resend.dev>")
EMAIL_TO = [x.strip() for x in os.getenv("SMC_EMAIL_TO", "").split(",") if x.strip()]

# ---- Symbols: (name, tradingview symbol, market) ----
SYMBOLS = [
    ("XAUUSD", "OANDA:XAUUSD", "cfd"),
    ("EURUSD", "OANDA:EURUSD", "forex"),
    ("GBPUSD", "OANDA:GBPUSD", "forex"),
    ("USDJPY", "OANDA:USDJPY", "forex"),
    ("USDCHF", "OANDA:USDCHF", "forex"),
    ("AUDUSD", "OANDA:AUDUSD", "forex"),
    ("NZDUSD", "OANDA:NZDUSD", "forex"),
    ("USDCAD", "OANDA:USDCAD", "forex"),
    ("EURJPY", "OANDA:EURJPY", "forex"),
    ("BTCUSD", "BITSTAMP:BTCUSD", "crypto"),
]

# ---- Strategy parameters (validated in backtest) ----
PARAMS = dict(
    pivot_len=3,
    sweep_lookback_bars_1h=30,     # 1H bars from sweep to BOS
    entry_window_bars_15m=40,      # 15M bars from BOS to entry
    cooldown_bars_15m=8,
    min_adx=18.0,
    zone_tol_atr=0.10,
    stop_buf_atr=0.05,
    min_risk_atr=0.35,
    max_stop_atr=2.5,
    ltf_shift_window=8,
    ltf_stop_lookback=6,
    rr_setup_a=5.0,
    rr_setup_b=4.0,
    session_start_utc=7,
    session_end_utc=17,
    allow_crypto_24h=True,
    risk_pct=0.5,                  # % of equity risked per trade (for sizing info)
    equity=10000.0,                # reference account size for sizing
    time_exit_hours=72,            # close an open signal after this many hours (time exit)
    # ---- portfolio caps (validated in backtest) ----
    # 1 signal/day + 5/week is the best operating point. The 2/day + 10/week
    # setting the README originally quoted was never enforced in code and
    # backtests worse (PF 1.98 vs 2.92 over the same 72 days).
    max_signals_day=1,
    max_signals_week=5,
)

SCAN_INTERVAL_MIN = int(os.getenv("SMC_SCAN_INTERVAL_MIN", "15"))
PORT = int(os.getenv("SMC_PORT", "8000"))

# ---- Data freshness guards ----
# A signal is only emitted when all three timeframes are fresh. If TradingView
# stops updating (weekend, feed outage, lag), the bot must stay silent instead
# of alerting off stale bars. 0 = disabled.
MAX_BAR_AGE_MIN = int(os.getenv("SMC_MAX_BAR_AGE_MIN", "120"))
# Quotes older than this are not trusted for TP/SL checks. 0 = disabled.
MAX_QUOTE_AGE_MIN = int(os.getenv("SMC_MAX_QUOTE_AGE_MIN", "60"))

# ---- Alerts ----
# An alert that fails to send is persisted and re-delivered on the next scan.
# Give up on one after this many attempts (kept in the dead-letter file).
ALERT_MAX_ATTEMPTS = int(os.getenv("SMC_ALERT_MAX_ATTEMPTS", "20"))
# Minimum seconds between two messages to the same Telegram chat.
# Telegram documents "avoid more than one message per second in a single chat".
TG_MIN_INTERVAL = float(os.getenv("SMC_TG_MIN_INTERVAL", "1.1"))

# ---- Heartbeat (written every loop tick, watched by smcbot-watchdog) ----
HEARTBEAT_FILE = STATE_DIR / "heartbeat.json"
# If the heartbeat is older than this, the watchdog alerts. Must be > 2 x scan interval.
HEARTBEAT_STALE_MIN = int(os.getenv("SMC_HEARTBEAT_STALE_MIN", "45"))
# If the newest scan (scan_status.json last_scan) is older than this, the
# watchdog restarts the bot even when the heartbeat looks fresh (a loop that
# is running but failing to finish a scan). Must be > 2 x scan interval.
SCAN_STALE_MIN = int(os.getenv("SMC_SCAN_STALE_MIN", "60"))
# If the scan loop has not written a heartbeat for this many minutes while a
# scan is in progress, the loop is considered hung and the watchdog restarts
# the bot. The loop writes progress heartbeats every few symbols, so this is
# much shorter than HEARTBEAT_STALE_MIN on purpose.
LOOP_STUCK_MIN = int(os.getenv("SMC_LOOP_STUCK_MIN", "20"))

# ---- Dashboard auth ----
# Local control endpoints (/api/scan_now, /api/test_email) require this token
# in an X-Auth header or ?token= query parameter. If the env var is empty the
# token is generated once and stored in state/api_token (0600) so that the
# dashboard, the CLI and the tests all agree on the same value.
def _load_api_token():
    p = STATE_DIR / "api_token"
    try:
        t = p.read_text().strip()
        if t:
            return t
    except Exception:
        pass
    t = secrets.token_urlsafe(24)
    try:
        p.write_text(t + "\n")
        os.chmod(p, 0o600)
    except Exception:
        pass
    return t

API_TOKEN = os.getenv("SMC_API_TOKEN", "") or _load_api_token()
