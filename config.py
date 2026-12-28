"""SMC 3TF bot configuration. Secrets come from environment / .env only."""
import os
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
