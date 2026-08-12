"""Build and send high-IV scanner email reports via SMTP."""

from __future__ import annotations

import os
import smtplib
import ssl
from datetime import datetime
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from typing import Any, Dict, List, Optional


DEFAULT_TO = "swapnildomde@gmail.com"


def smtp_configured() -> bool:
    return bool(os.getenv("SMTP_USER") and os.getenv("SMTP_PASS"))


def email_status() -> Dict[str, Any]:
    return {
        "configured": smtp_configured(),
        "default_to": os.getenv("EMAIL_TO", DEFAULT_TO),
        "from_addr": os.getenv("EMAIL_FROM") or os.getenv("SMTP_USER") or "",
        "host": os.getenv("SMTP_HOST", "smtp.gmail.com"),
        "port": int(os.getenv("SMTP_PORT", "587")),
    }


def _fmt(n: Any, d: int = 2) -> str:
    try:
        return f"{float(n):,.{d}f}"
    except (TypeError, ValueError):
        return "—"


def build_report_html(
    scan: Dict[str, Any],
    *,
    title: str = "PremiaDesk — High IV Option Selling Report",
) -> str:
    rows: List[Dict[str, Any]] = scan.get("rows") or []
    generated = datetime.now().strftime("%d-%b-%Y %H:%M IST")
    threshold = scan.get("threshold", 25)

    trs = []
    for i, r in enumerate(rows[:40], 1):
        strike = r.get("otm_put_strike") if r.get("best_side") == "PE" else r.get("otm_call_strike")
        trs.append(
            f"""
            <tr>
              <td>{i}</td>
              <td><b>{r.get('symbol','')}</b></td>
              <td>{r.get('sector','')}</td>
              <td>{_fmt(r.get('spot'), 2)}</td>
              <td>{_fmt(r.get('best_iv'), 1)}%</td>
              <td>{r.get('best_side','')}</td>
              <td>{_fmt(strike, 0)}</td>
              <td>{_fmt(r.get('best_premium'), 2)}</td>
              <td>{_fmt(r.get('premium_per_lot'), 0)}</td>
              <td>{_fmt(r.get('premium_yield_pct'), 2)}%</td>
            </tr>
            """
        )

    body_rows = "\n".join(trs) or "<tr><td colspan='10'>No high-IV names matched.</td></tr>"

    return f"""
    <html>
      <body style="font-family: -apple-system, Segoe UI, sans-serif; color:#14201c; background:#f4f7f4; padding:24px;">
        <div style="max-width:920px;margin:0 auto;background:#fffdf9;border:1px solid #d7e0d9;border-radius:14px;padding:22px;">
          <h1 style="margin:0 0 6px;font-size:22px;">{title}</h1>
          <p style="margin:0 0 16px;color:#5b6b64;font-size:13px;">
            Generated {generated} · Min IV ≥ {threshold}% ·
            Matched {scan.get('matched', 0)} / Universe {scan.get('total_universe', 0)} ·
            High-IV names {scan.get('high_iv_count', 0)} · Avg ATM IV {_fmt(scan.get('avg_iv'), 1)}%
          </p>
          <p style="margin:0 0 14px;font-size:13px;color:#3a4a44;">
            Top F&amp;O option-selling candidates ranked by current filters.
            Verify live NSE chain before trading.
          </p>
          <table cellpadding="8" cellspacing="0" style="width:100%;border-collapse:collapse;font-size:12px;">
            <thead>
              <tr style="background:#eef4ef;text-align:left;">
                <th>#</th><th>Symbol</th><th>Sector</th><th>Spot</th><th>Best IV</th>
                <th>Side</th><th>OTM strike</th><th>Premium</th><th>₹/lot</th><th>Yield %</th>
              </tr>
            </thead>
            <tbody>
              {body_rows}
            </tbody>
          </table>
          <p style="margin:18px 0 0;font-size:11px;color:#7a8a82;">
            PremiaDesk educational scanner — not investment advice.
          </p>
        </div>
      </body>
    </html>
    """


def build_report_text(scan: Dict[str, Any]) -> str:
    rows = scan.get("rows") or []
    lines = [
        "PremiaDesk — High IV Option Selling Report",
        f"Generated: {datetime.now().strftime('%d-%b-%Y %H:%M IST')}",
        f"Min IV: {scan.get('threshold', 25)}% | Matched: {scan.get('matched', 0)} | Avg ATM IV: {scan.get('avg_iv', 0)}%",
        "",
        f"{'#':<4}{'Symbol':<12}{'IV%':>7}{'Side':>5}{'Spot':>10}{'Prem':>9}{'₹/lot':>12}",
        "-" * 62,
    ]
    for i, r in enumerate(rows[:40], 1):
        lines.append(
            f"{i:<4}{str(r.get('symbol','')):<12}{_fmt(r.get('best_iv'),1):>7}"
            f"{str(r.get('best_side','')):>5}{_fmt(r.get('spot'),1):>10}"
            f"{_fmt(r.get('best_premium'),1):>9}{_fmt(r.get('premium_per_lot'),0):>12}"
        )
    lines.append("")
    lines.append("Educational only — verify on NSE before trading.")
    return "\n".join(lines)


def send_report_email(
    scan: Dict[str, Any],
    *,
    to_addr: Optional[str] = None,
    subject: Optional[str] = None,
) -> Dict[str, Any]:
    if not smtp_configured():
        return {
            "ok": False,
            "error": "SMTP not configured. Set SMTP_USER and SMTP_PASS in .env (Gmail App Password).",
            "status": email_status(),
        }

    to_addr = (to_addr or os.getenv("EMAIL_TO") or DEFAULT_TO).strip()
    from_addr = (os.getenv("EMAIL_FROM") or os.getenv("SMTP_USER") or "").strip()
    host = os.getenv("SMTP_HOST", "smtp.gmail.com")
    port = int(os.getenv("SMTP_PORT", "587"))
    user = os.getenv("SMTP_USER", "")
    password = os.getenv("SMTP_PASS", "")

    subject = subject or (
        f"PremiaDesk High-IV Report · {scan.get('matched', 0)} names · "
        f"IV≥{scan.get('threshold', 25)} · {datetime.now().strftime('%d-%b-%Y')}"
    )

    msg = MIMEMultipart("alternative")
    msg["Subject"] = subject
    msg["From"] = from_addr
    msg["To"] = to_addr
    msg.attach(MIMEText(build_report_text(scan), "plain", "utf-8"))
    msg.attach(MIMEText(build_report_html(scan), "html", "utf-8"))

    context = ssl.create_default_context()
    with smtplib.SMTP(host, port, timeout=30) as server:
        server.starttls(context=context)
        server.login(user, password)
        server.sendmail(from_addr, [to_addr], msg.as_string())

    return {"ok": True, "to": to_addr, "from": from_addr, "subject": subject}
