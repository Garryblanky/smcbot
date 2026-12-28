"""Email notifications via HTTPS (SMTP is blocked on this VM).

Providers: resend | sendgrid | brevo | none.  Configure SMC_EMAIL_PROVIDER,
SMC_EMAIL_API_KEY, SMC_EMAIL_FROM, SMC_EMAIL_TO (comma separated) in env/.env.
If nothing is configured, emails are written to state/outbox/ and logged so
nothing is lost.
"""
import json, os, time
from pathlib import Path
import requests

ROOT = Path(__file__).resolve().parent
OUTBOX = ROOT / "state" / "outbox"
OUTBOX.mkdir(parents=True, exist_ok=True)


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


def _tg_text(subject, html):
    """Turn the HTML email into a compact plain-text Telegram message."""
    import re, html as _html
    body = re.sub(r"<br\s*/?>", "\n", html)
    body = re.sub(r"</tr>", "\n", body)
    body = re.sub(r"</t[dh]>", "  ", body)
    body = re.sub(r"<[^>]+>", "", body)
    body = _html.unescape(body)
    lines = [ln.strip() for ln in body.splitlines() if ln.strip()]
    return (subject + "\n\n" + "\n".join(lines))[:3900]


def send_telegram(subject, html):
    from config import TELEGRAM_BOT_TOKEN, TELEGRAM_CHAT_ID
    try:
        r = requests.post(
            "https://api.telegram.org/bot%s/sendMessage" % TELEGRAM_BOT_TOKEN,
            json={"chat_id": TELEGRAM_CHAT_ID, "text": _tg_text(subject, html),
                  "disable_web_page_preview": True},
            timeout=20)
        if r.status_code == 200 and r.json().get("ok"):
            return True, ""
        return False, r.text[:200]
    except Exception as e:
        return False, str(e)[:200]


def send(subject, html):
    """Send via Telegram (primary) and/or HTTPS email API; outbox fallback."""
    from config import EMAIL_PROVIDER, EMAIL_API_KEY, EMAIL_FROM, EMAIL_TO
    from state_store import append_log
    if _tg_ready():
        ok_tg, err_tg = send_telegram(subject, html)
        if ok_tg:
            append_log("telegram SENT | %s |" % subject)
            return True
    ok = False
    err = ""
    if _provider_ready():
        try:
            if EMAIL_PROVIDER == "resend":
                r = requests.post("https://api.resend.com/emails",
                    headers={"Authorization": "Bearer " + EMAIL_API_KEY, "Content-Type": "application/json"},
                    json={"from": EMAIL_FROM, "to": EMAIL_TO, "subject": subject, "html": html}, timeout=20)
                ok = r.status_code in (200, 201)
                err = r.text[:200]
            elif EMAIL_PROVIDER == "sendgrid":
                r = requests.post("https://api.sendgrid.com/v3/mail/send",
                    headers={"Authorization": "Bearer " + EMAIL_API_KEY, "Content-Type": "application/json"},
                    json={"personalizations": [{"to": [{"email": x} for x in EMAIL_TO]}],
                          "from": {"email": EMAIL_FROM}, "subject": subject,
                          "content": [{"type": "text/html", "value": html}]}, timeout=20)
                ok = r.status_code in (200, 202)
                err = r.text[:200]
            elif EMAIL_PROVIDER == "brevo":
                r = requests.post("https://api.brevo.com/v3/smtp/email",
                    headers={"api-key": EMAIL_API_KEY, "Content-Type": "application/json"},
                    json={"sender": {"email": EMAIL_FROM}, "to": [{"email": x} for x in EMAIL_TO],
                          "subject": subject, "htmlContent": html}, timeout=20)
                ok = r.status_code in (200, 201)
                err = r.text[:200]
        except Exception as e:
            err = str(e)[:200]
    if not ok:
        fn = OUTBOX / ("%s_%d.html" % (time.strftime("%Y%m%d_%H%M%S", time.gmtime()), int(time.time() * 1000) % 100000))
        fn.write_text("<h1>%s</h1>%s" % (_esc(subject), html))
        err = err or "no email provider configured"
        if _tg_ready():
            err = "telegram: " + err_tg + " | email: " + err
    from state_store import append_log
    append_log("email %s | %s | %s" % ("SENT" if ok else "OUTBOX", subject, "" if ok else err))
    return ok
