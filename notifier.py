"""Notifications: Telegram (primary, HTTPS) + HTTPS email API. SMTP is blocked
on this VM.

Every alert goes through `deliver()`:
  - try Telegram first (purpose-built plain-text templates);
  - on failure fall back to the email provider (if configured);
  - if both fail the alert is written to state/alerts_pending.json and retried
    on the next scan (`flush_alerts`).  An alert is only dropped (moved to
    state/alerts_dead.json) after ALERT_MAX_ATTEMPTS tries, and that itself is
    logged.  Nothing is ever silently lost.
"""
import json, os, time
from pathlib import Path
import requests

ROOT = Path(__file__).resolve().parent
OUTBOX = ROOT / "state" / "outbox"
OUTBOX.mkdir(parents=True, exist_ok=True)

DEFAULT_MAX_ATTEMPTS = 20


def _esc(s):
    return (str(s).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;"))


def build_signal_email(sig):
    d = "LONG" if sig["dir"] == 1 else "SHORT"
    color = "#0f9d58" if sig["dir"] == 1 else "#d93025"
    rows = [
        ("Symbol", sig["sym"]),
        ("Direction", d),
        ("Setup", "A - Sweep -> BOS -> OB/FVG retest" if sig["setup"] == "A" else "B - 4H zone retest + LTF CHoCH"),
        ("Entry", sig["price"]),
        ("Stop loss", sig["stop"]),
        ("Take profit", sig["tp"]),
        ("Risk : Reward", "1 : %.1f" % sig["rr"]),
        ("Stop distance", "%.2f ATR" % sig["risk_atr"]),
        ("1H ADX", sig["adx"]),
        ("4H bias", "BULL" if sig["bias"] == 1 else "BEAR"),
        ("Time (UTC)", sig["time"]),
    ]
    table = "".join("<tr><td style='padding:4px 10px;color:#666'>%s</td><td style='padding:4px 10px;font-weight:600'>%s</td></tr>" % (_esc(k), _esc(v)) for k, v in rows)
    html = """<div style="font-family:Arial,sans-serif;max-width:560px">
<h2 style="color:%s">SMC 3TF Signal: %s %s</h2>
<table style="border-collapse:collapse;border:1px solid #ddd">%s</table>
<p style="color:#888;font-size:12px">Demo signal only - not financial advice. Generated %s UTC.</p></div>""" % (color, _esc(sig["sym"]), d, table, time.strftime("%Y-%m-%d %H:%M:%S", time.gmtime()))
    subject = "SMC %s %s @ %s | SL %s TP %s (1:%s)" % (sig["sym"], d, sig["price"], sig["stop"], sig["tp"], sig["rr"])
    return subject, html


def build_outcome_email(sig, outcome):
    d = "LONG" if sig["dir"] == 1 else "SHORT"
    if outcome == "TP":
        color, tail = "#0f9d58", "target hit"
    elif outcome == "SL":
        color, tail = "#d93025", "stopped out"
    else:
        color, tail = "#888888", "time exit (72 h)"
    subject = "SMC %s %s %s - %s" % (sig["sym"], d, outcome, tail)
    html = """<div style="font-family:Arial,sans-serif;max-width:560px">
<h2 style="color:%s">Trade %s: %s %s</h2>
<table style="border-collapse:collapse;border:1px solid #ddd">
<tr><td style="padding:4px 10px;color:#666">Entry</td><td style="padding:4px 10px;font-weight:600">%s</td></tr>
<tr><td style="padding:4px 10px;color:#666">Stop</td><td style="padding:4px 10px">%s</td></tr>
<tr><td style="padding:4px 10px;color:#666">Target</td><td style="padding:4px 10px">%s</td></tr>
<tr><td style="padding:4px 10px;color:#666">Result</td><td style="padding:4px 10px;font-weight:600">%s</td></tr>
</table><p style="color:#888;font-size:12px">Demo signal only.</p></div>""" % (
        color, outcome, _esc(sig["sym"]), d, sig["price"], sig["stop"], sig["tp"], outcome)
    return subject, html


def _provider_ready():
    from config import EMAIL_PROVIDER, EMAIL_API_KEY, EMAIL_TO
    return EMAIL_PROVIDER != "none" and bool(EMAIL_API_KEY) and bool(EMAIL_TO)


def _tg_ready():
    from config import TELEGRAM_BOT_TOKEN, TELEGRAM_CHAT_ID
    return bool(TELEGRAM_BOT_TOKEN) and bool(TELEGRAM_CHAT_ID)


def _num(x, fmt=".2f"):
    try:
        return ("%" + fmt) % float(x)
    except Exception:
        return str(x)


def _px(sym, x):
    """Price formatting by instrument: FX pairs need 5dp, gold 2dp, BTC 2dp."""
    s = str(sym or "").upper()
    if s in ("BTCUSD", "XAUUSD", "ETHUSD"):
        return _num(x, ".2f")
    if s.endswith("JPY"):
        return _num(x, ".3f")
    return _num(x, ".5f")


def _setup_label(s):
    return "A · Sweep → BOS → OB/FVG retest" if s == "A" else "B · 4H zone retest + LTF CHoCH"


def _sig_why_tg(sig):
    """One-line rationale so the alert can be judged without opening a chart."""
    setup = sig.get("setup", "B")
    if setup == "A":
        core = "Sweep → BOS → retest"
    else:
        core = "4H zone retest + LTF CHoCH"
    return core


def format_signal_tg(sig):
    """Purpose-built Telegram text for a new signal (plain text, emoji-led)."""
    d = sig.get("dir", 0)
    long_ = d == 1
    head = "LONG" if long_ else "SHORT"
    arrow = "▲" if long_ else "▼"
    setup = sig.get("setup", "B")
    sym = sig.get("sym", "")
    lines = [
        "🔔 SMC SIGNAL · %s %s %s" % (arrow, sym, head),
        "Setup %s  |  R:R 1:%.1f  |  %.2f ATR" % (setup, float(sig.get("rr", 0) or 0),
                                                  float(sig.get("risk_atr", 0) or 0)),
        "",
        "Entry  %s" % _px(sym, sig.get("price")),
        "Stop   %s" % _px(sym, sig.get("stop")),
        "Target %s" % _px(sym, sig.get("tp")),
        "",
        "4H bias  %s  ·  1H ADX %s" % ("BULL" if sig.get("bias") == 1 else "BEAR", sig.get("adx", "?")),
        "Zone     %s" % (("%s–%s" % (_px(sym, (sig.get("zone") or [0, 0])[0]),
                                       _px(sym, (sig.get("zone") or [0, 0])[1])))
                         if sig.get("zone") else "—"),
        "Why      %s" % _sig_why_tg(sig),
        "",
        "%s UTC  ·  demo signal, not financial advice" % str(sig.get("time", ""))[:16],
    ]
    return "\n".join(lines)


def format_outcome_tg(sig, outcome):
    """Purpose-built Telegram text for a closed trade."""
    d = "LONG" if sig.get("dir", 0) == 1 else "SHORT"
    icon = {"TP": "✅", "SL": "🛑", "TIME": "⏰"}.get(outcome, "ℹ️")
    tail = {"TP": "TARGET HIT", "SL": "STOPPED OUT", "TIME": "TIME EXIT"}.get(outcome, outcome)
    r = sig.get("r_result", 0.0)
    r_txt = "%.2fR" % float(r or 0)
    if outcome == "TIME":
        res = "flat  (time exit)" if abs(float(r or 0)) < 1e-9 else "%sR" % r_txt
    else:
        res = "%+.2fR" % float(r or 0)
    sym = sig.get("sym", "")
    lines = [
        "%s %s — %s %s" % (icon, tail, sym, d),
        "Result  %s" % res,
        "",
        "Entry   %s" % _px(sym, sig.get("price")),
        "Close   %s" % _px(sym, sig.get("close_price")),
        "Target  %s" % _px(sym, sig.get("tp")),
        "Stop    %s" % _px(sym, sig.get("stop")),
        "",
        "%s UTC" % str(sig.get("closed_at", ""))[:19],
        "Signal  %s" % str(sig.get("id", ""))[:60],
    ]
    return "\n".join(lines)


def format_gap_tg(hours, last_scan):
    return "\n".join([
        "⚠️ SMC BOT RESUMED",
        "",
        "No scans for %.1f h (last %s UTC)." % (hours, last_scan),
        "All open signals were re-checked on resume.",
    ])


def _tg_text(subject, html):
    """Fallback: turn arbitrary HTML into compact plain text (used for alerts
    that have no purpose-built formatter)."""
    import re, html as _html
    body = re.sub(r"<br\s*/?>", "\n", html)
    body = re.sub(r"</tr>", "\n", body)
    body = re.sub(r"</t[dh]>", "  ", body)
    body = re.sub(r"<[^>]+>", "", body)
    body = _html.unescape(body)
    lines = [ln.strip() for ln in body.splitlines() if ln.strip()]
    return (subject + "\n\n" + "\n".join(lines))[:3900]


# ------------------------------------------------------------------ telegram
_tg_last_sent = 0.0


def _tg_send_text(text, retries=2):
    """POST to Telegram sendMessage with retry on network error / 429 / 5xx.

    Returns (ok, err).  Honours retry_after from Telegram 429 responses and
    spaces messages at least TG_MIN_INTERVAL apart (Telegram documents
    "avoid more than one message per second in a single chat").
    """
    global _tg_last_sent
    from config import TELEGRAM_BOT_TOKEN, TELEGRAM_CHAT_ID, TG_MIN_INTERVAL
    if not _tg_ready():
        return False, "telegram not configured"
    last_err = ""
    for attempt in range(retries + 1):
        try:
            gap = time.time() - _tg_last_sent
            if gap < TG_MIN_INTERVAL:
                time.sleep(TG_MIN_INTERVAL - gap)
            r = requests.post("https://api.telegram.org/bot%s/sendMessage" % TELEGRAM_BOT_TOKEN,
                              json={"chat_id": TELEGRAM_CHAT_ID, "text": text[:4096],
                                    "disable_web_page_preview": True}, timeout=20)
            _tg_last_sent = time.time()
            if r.status_code == 200 and r.json().get("ok"):
                return True, ""
            last_err = r.text[:200]
            if r.status_code == 429:
                try:
                    wait = float(r.json().get("parameters", {}).get("retry_after", 2))
                except Exception:
                    wait = 2.0
                time.sleep(min(wait, 30))
                continue
            if r.status_code >= 500:
                time.sleep(1.5)
                continue
            return False, last_err
        except Exception as e:
            last_err = str(e)[:200]
            time.sleep(1.0)
    return False, last_err


def send_signal_tg(sig):
    return _tg_send_text(format_signal_tg(sig))


def send_gap_tg(hours, last_scan):
    return _tg_send_text(format_gap_tg(hours, last_scan))


def send_outcome_tg(sig, outcome):
    return _tg_send_text(format_outcome_tg(sig, outcome))


def send_telegram(subject, html):
    return _tg_send_text(_tg_text(subject, html))


# ------------------------------------------------------------------ email
def _send_email(subject, html):
    """HTTPS email API. Returns (ok, err, configured)."""
    from config import EMAIL_PROVIDER, EMAIL_API_KEY, EMAIL_FROM, EMAIL_TO
    if not _provider_ready():
        return False, "no email provider configured", False
    try:
        if EMAIL_PROVIDER == "resend":
            r = requests.post("https://api.resend.com/emails",
                headers={"Authorization": "Bearer " + EMAIL_API_KEY, "Content-Type": "application/json"},
                json={"from": EMAIL_FROM, "to": EMAIL_TO, "subject": subject, "html": html}, timeout=20)
            ok = r.status_code in (200, 201)
        elif EMAIL_PROVIDER == "sendgrid":
            r = requests.post("https://api.sendgrid.com/v3/mail/send",
                headers={"Authorization": "Bearer " + EMAIL_API_KEY, "Content-Type": "application/json"},
                json={"personalizations": [{"to": [{"email": x} for x in EMAIL_TO]}],
                      "from": {"email": EMAIL_FROM}, "subject": subject,
                      "content": [{"type": "text/html", "value": html}]}, timeout=20)
            ok = r.status_code in (200, 202)
        elif EMAIL_PROVIDER == "brevo":
            r = requests.post("https://api.brevo.com/v3/smtp/email",
                headers={"api-key": EMAIL_API_KEY, "Content-Type": "application/json"},
                json={"sender": {"email": EMAIL_FROM}, "to": [{"email": x} for x in EMAIL_TO],
                      "subject": subject, "htmlContent": html}, timeout=20)
            ok = r.status_code in (200, 201)
        else:
            return False, "unknown email provider %s" % EMAIL_PROVIDER, True
        return ok, ("" if ok else r.text[:200]), True
    except Exception as e:
        return False, str(e)[:200], True


def _to_outbox(subject, html):
    fn = OUTBOX / ("%s_%d.html" % (time.strftime("%Y%m%d_%H%M%S", time.gmtime()), int(time.time() * 1000) % 100000))
    try:
        fn.write_text("<h1>%s</h1>%s" % (_esc(subject), html))
    except Exception:
        pass


# ------------------------------------------------------------------ delivery
def _text_for(rec):
    kind = rec.get("kind")
    if kind == "signal":
        return format_signal_tg(rec["sig"])
    if kind == "outcome":
        return format_outcome_tg(rec["sig"], rec.get("outcome", ""))
    if kind == "gap":
        return format_gap_tg(rec.get("hours", 0), rec.get("last_scan", ""))
    return _tg_text(rec.get("subject", ""), rec.get("html", ""))


def _deliver_now(rec):
    """Try Telegram then email for one alert record. Returns (ok, err)."""
    from state_store import append_log
    ok, err = _tg_send_text(_text_for(rec))
    if ok:
        append_log("telegram SENT | %s |" % rec.get("subject", ""))
        return True, ""
    ok_e, err_e, configured = _send_email(rec.get("subject", ""), rec.get("html", ""))
    if ok_e:
        append_log("email SENT | %s |" % rec.get("subject", ""))
        return True, ""
    if configured:
        append_log("email FAILED | %s | %s" % (rec.get("subject", ""), err_e))
    msg = "telegram: %s" % err
    if configured:
        msg += " | email: %s" % err_e
    return False, msg


def _max_attempts():
    try:
        from config import ALERT_MAX_ATTEMPTS
        return int(ALERT_MAX_ATTEMPTS)
    except Exception:
        return DEFAULT_MAX_ATTEMPTS


def _park_dead(rec, err):
    from state_store import load_dead, save_dead, append_log
    dead = load_dead()
    dead.append(rec)
    save_dead(dead)
    append_log("ALERT DEAD after %d attempts | %s | %s" % (int(rec.get("attempts", 0)), rec.get("subject", ""), err))


def deliver(rec):
    """Deliver an alert with persistence: on failure the record is queued for
    retry on the next scan (state/alerts_pending.json)."""
    from state_store import load_alerts, save_alerts, append_log
    ok, err = _deliver_now(rec)
    if ok:
        return True, ""
    rec["attempts"] = int(rec.get("attempts", 0)) + 1
    rec["first_ts"] = rec.get("first_ts") or time.time()
    rec["last_err"] = err
    rec["last_try"] = time.strftime("%Y-%m-%d %H:%M:%S", time.gmtime())
    if rec["attempts"] >= _max_attempts():
        _park_dead(rec, err)
        return False, err
    pending = load_alerts()
    pending.append(rec)
    save_alerts(pending)
    append_log("ALERT QUEUED (attempt %d) | %s | %s" % (rec["attempts"], rec.get("subject", ""), err))
    return False, err


def flush_alerts():
    """Retry queued alerts. Called at the end of every scan/monitor cycle.
    Returns (sent_count, remaining_count)."""
    from state_store import load_alerts, save_alerts, append_log
    pending = load_alerts()
    if not pending:
        return 0, 0
    keep, sent = [], 0
    for rec in pending:
        ok, err = _deliver_now(rec)
        if ok:
            sent += 1
            continue
        rec["attempts"] = int(rec.get("attempts", 0)) + 1
        rec["last_err"] = err
        rec["last_try"] = time.strftime("%Y-%m-%d %H:%M:%S", time.gmtime())
        if rec["attempts"] >= _max_attempts():
            _park_dead(rec, err)
        else:
            keep.append(rec)
    save_alerts(keep)
    if sent or keep:
        append_log("alert queue: sent %d, still pending %d" % (sent, len(keep)))
    return sent, len(keep)


# ------------------------------------------------------------------ legacy
def send(subject, html):
    """Generic alert (used for test emails). Telegram first, then email, then
    outbox. Returns True if delivered by any channel."""
    if _tg_ready():
        ok, err = send_telegram(subject, html)
        if ok:
            return True
    ok, err, configured = _send_email(subject, html)
    if ok:
        return True
    _to_outbox(subject, html)
    from state_store import append_log
    append_log("email OUTBOX | %s | %s" % (subject, (err or "")[:120]))
    return False
