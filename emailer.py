"""
emailer.py — HTML email composer and Gmail SMTP sender.

Produces a professional, structured research digest email.
Uses Gmail App Password via SMTP (no OAuth2 needed).
"""

import json
import logging
import os
import smtplib
from datetime import datetime
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from typing import List, Dict

logger = logging.getLogger(__name__)

# ── CSS / styling constants ───────────────────────────────────────────

_CSS = """
<style>
  body { font-family: 'Segoe UI', Arial, sans-serif; background:#f5f6f8; margin:0; padding:0; }
  .wrapper { max-width:780px; margin:0 auto; background:#ffffff; }
  .header  { background:#1a2744; color:#ffffff; padding:28px 32px; }
  .header h1 { margin:0; font-size:20px; font-weight:600; }
  .header .meta { font-size:13px; color:#a8b8d8; margin-top:6px; }
  .stats { display:flex; gap:20px; padding:18px 32px; background:#eef1f8;
           border-bottom:1px solid #dde2ee; flex-wrap:wrap; }
  .stat  { text-align:center; }
  .stat .num  { font-size:26px; font-weight:700; color:#1a2744; }
  .stat .lbl  { font-size:11px; color:#7a88aa; text-transform:uppercase; letter-spacing:.5px; }
  .section-title { font-size:13px; font-weight:700; color:#7a88aa;
                   text-transform:uppercase; letter-spacing:.8px;
                   padding:20px 32px 8px; border-top:3px solid #e8ecf5; margin-top:12px; }
  .card { border:1px solid #e2e6f0; border-radius:8px; margin:8px 24px 12px;
          padding:18px 20px; background:#fafbfd; }
  .card.highlight { border-left:4px solid #2563eb; background:#f0f4ff; }
  .card-title { font-size:15px; font-weight:600; color:#1a2744; margin:0 0 6px; line-height:1.4; }
  .card-title a { color:#1a2744; text-decoration:none; }
  .card-title a:hover { text-decoration:underline; color:#2563eb; }
  .card-meta { font-size:12px; color:#6b7a99; margin-bottom:8px; }
  .badge { display:inline-block; padding:2px 8px; border-radius:12px; font-size:11px;
           font-weight:600; margin-right:4px; margin-bottom:4px; }
  .badge-topic { background:#dbeafe; color:#1d4ed8; }
  .badge-score { background:#dcfce7; color:#166534; }
  .kw-list { font-size:11px; color:#7c3aed; margin:4px 0; }
  .summary { font-size:13px; color:#374151; margin:8px 0 4px;
             border-left:3px solid #93c5fd; padding-left:10px; }
  .card-links { margin-top:10px; font-size:12px; }
  .card-links a { color:#2563eb; text-decoration:none; margin-right:12px; }
  .card-links a:hover { text-decoration:underline; }
  .failed { background:#fff8f0; border:1px solid #fcd5a0; border-radius:8px;
            margin:8px 24px; padding:12px 16px; font-size:12px; color:#92400e; }
  .footer { background:#f0f2f8; padding:16px 32px; font-size:11px; color:#9aa3bc;
            text-align:center; border-top:1px solid #dde2ee; }
</style>
"""


def _fmt_authors(authors: list) -> str:
    if not authors:
        return ''
    if isinstance(authors, str):
        try:
            authors = json.loads(authors)
        except Exception:
            return authors
    shown = authors[:4]
    suffix = ' et al.' if len(authors) > 4 else ''
    return ', '.join(shown) + suffix


def _relevance_bar(score: int, max_score: int = 30) -> str:
    pct = min(int((score / max_score) * 100), 100)
    return f'<span class="badge badge-score">★ {score}</span>'


def _card_html(item: dict, highlight: bool = False) -> str:
    title   = item.get('title', 'Untitled')
    url     = item.get('canonical_url', '#')
    pdf     = item.get('pdf_url', '')
    doi     = item.get('doi', '')
    authors = _fmt_authors(item.get('authors', []))
    date    = item.get('publication_date', '')
    source  = item.get('source_name', '')
    topic   = item.get('main_topic', '')
    kws     = item.get('matched_keywords', [])
    if isinstance(kws, str):
        try:
            kws = json.loads(kws)
        except Exception:
            kws = [kws]
    score   = item.get('relevance_score', 0)
    summary = item.get('summary', '')

    cls = 'card highlight' if highlight else 'card'
    kw_html = ' · '.join(f'<em>{k}</em>' for k in kws[:8])

    doi_link = ''
    if doi:
        doi_str = doi if doi.startswith('http') else f'https://doi.org/{doi}'
        doi_link = f'<a href="{doi_str}">DOI</a>'

    pdf_link = f'<a href="{pdf}">📄 PDF</a>' if pdf else ''

    return f"""
<div class="{cls}">
  <div class="card-title"><a href="{url}">{title}</a></div>
  <div class="card-meta">
    {'<strong>' + source + '</strong> · ' if source else ''}
    {date or ''}
    {' · ' + authors if authors else ''}
  </div>
  <div>
    <span class="badge badge-topic">{topic}</span>
    {_relevance_bar(score)}
  </div>
  {'<div class="kw-list">🔑 ' + kw_html + '</div>' if kws else ''}
  {'<div class="summary">' + summary + '</div>' if summary else ''}
  <div class="card-links">
    <a href="{url}">🔗 View paper</a>
    {pdf_link}
    {doi_link}
  </div>
</div>"""


class DigestEmailer:

    def __init__(self, config: dict):
        self.cfg = config
        self.recipient = config['email']['recipient']
        self.sender    = os.getenv('GMAIL_SENDER', '')
        self.password  = os.getenv('GMAIL_APP_PASSWORD', '')
        self.smtp_host = config['email']['smtp_host']
        self.smtp_port = config['email']['smtp_port']

        if not self.sender or not self.password:
            raise EnvironmentError(
                "GMAIL_SENDER and GMAIL_APP_PASSWORD must be set in .env"
            )

    def send_digest(self, items: List[dict], failed: List[dict],
                    run_start: datetime):
        """Compose and send the HTML digest email."""
        if not items and self.cfg['email']['send_only_if_new']:
            logger.info("No new items — email skipped.")
            return

        date_str = run_start.strftime('%d %b %Y')
        n = len(items)

        # Sort by relevance score descending
        sorted_items = sorted(items, key=lambda x: x.get('relevance_score', 0), reverse=True)
        top3 = sorted_items[:3]
        rest = sorted_items[3:]

        # Topics breakdown
        topic_counts: Dict[str, int] = {}
        for item in items:
            t = item.get('main_topic', 'Other')
            topic_counts[t] = topic_counts.get(t, 0) + 1

        subject = (
            f"[Research Update] V2G / BMS / EV Charging — "
            f"{n} new paper{'s' if n != 1 else ''} — {date_str}"
        )

        html = self._build_html(
            date_str, n, top3, rest, failed, topic_counts, run_start
        )
        self._send(subject, html)

    def _build_html(self, date_str, n, top3, rest, failed,
                    topic_counts, run_start) -> str:
        # Header
        topics_str = (
            'Battery Management · EV Charging · Vehicle-to-Grid · '
            'Electricity Market · ISO 15118 · MiSPeL'
        )
        checked_str = run_start.strftime('%Y-%m-%d %H:%M UTC')

        top_topics_html = ''.join(
            f'<span class="badge badge-topic">{t} ({c})</span> '
            for t, c in sorted(topic_counts.items(), key=lambda x: -x[1])
        )

        stats_html = f"""
<div class="stats">
  <div class="stat"><div class="num">{n}</div><div class="lbl">New papers</div></div>
  <div class="stat"><div class="num">{len(top3)}</div><div class="lbl">Top picks</div></div>
  <div class="stat"><div class="num">{len(failed)}</div><div class="lbl">Failed sources</div></div>
  <div class="stat"><div class="num">{len(topic_counts)}</div><div class="lbl">Topic areas</div></div>
</div>"""

        # Top highlights
        highlights_html = ''
        if top3:
            highlights_html = '<div class="section-title">🏆 Top Highlights</div>'
            for item in top3:
                highlights_html += _card_html(item, highlight=True)

        # Rest of items
        rest_html = ''
        if rest:
            rest_html = f'<div class="section-title">📄 All New Papers ({len(rest)} more)</div>'
            for item in rest:
                rest_html += _card_html(item, highlight=False)

        # Failed sources
        failed_html = ''
        if failed:
            failed_html = '<div class="section-title">⚠️ Skipped / Failed Sources</div>'
            for f in failed:
                failed_html += f"""
<div class="failed">
  <strong>{f['name']}</strong> — {f.get('reason', 'Unknown error')}
  {' | <a href="' + f['url'] + '">' + f['url'][:60] + '</a>' if f.get('url') else ''}
</div>"""

        footer_html = f"""
<div class="footer">
  Research Monitor · Checked: {checked_str} ·
  Topics: Battery Management, EV Charging, V2G, Electricity Markets, ISO 15118, MiSPeL<br>
  <em>Generated automatically. Summaries produced by Claude (Anthropic).</em>
</div>"""

        return f"""<!DOCTYPE html>
<html lang="en">
<head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">{_CSS}</head>
<body>
<div class="wrapper">
  <div class="header">
    <h1>📡 Research Digest — {date_str}</h1>
    <div class="meta">
      Topics: {topics_str}<br>
      Period: Last 7 days · Checked: {checked_str}
    </div>
  </div>
  {stats_html}
  <div style="padding:12px 32px 4px;font-size:12px;color:#6b7a99;">
    Topic breakdown: {top_topics_html}
  </div>
  {highlights_html}
  {rest_html}
  {failed_html}
  {footer_html}
</div>
</body></html>"""

    def _send(self, subject: str, html: str):
        msg = MIMEMultipart('alternative')
        msg['Subject'] = subject
        msg['From']    = f"Research Monitor <{self.sender}>"
        msg['To']      = self.recipient

        # Plain-text fallback
        plain = (
            f"Research Digest\n{'='*50}\n"
            f"Open in an HTML-capable email client to view the full digest.\n"
        )
        msg.attach(MIMEText(plain, 'plain'))
        msg.attach(MIMEText(html, 'html'))

        try:
            with smtplib.SMTP(self.smtp_host, self.smtp_port) as server:
                server.ehlo()
                server.starttls()
                server.login(self.sender, self.password)
                server.sendmail(self.sender, self.recipient, msg.as_string())
            logger.info(f"Email sent to {self.recipient}: {subject}")
        except smtplib.SMTPAuthenticationError:
            raise RuntimeError(
                "Gmail authentication failed. "
                "Check GMAIL_APP_PASSWORD in .env (must be an App Password, not your main password)."
            )
        except Exception as e:
            raise RuntimeError(f"SMTP send failed: {e}")
