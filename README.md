# Research Monitor
**Automated daily digest for V2G / BMS / EV Charging research papers**

Checks 25+ academic sources, filters by your research topics,
summarises papers with Claude, and sends a structured HTML email at 07:00.

---

## Architecture

```
┌─────────────────────────────────────────────────────────────────┐
│  SCHEDULER (cron, 05:00 UTC = 07:00 Berlin)                     │
│           ↓                                                      │
│  main.py (orchestrator)                                          │
│    ├── fetcher.py  ──────────────────────────────────────────┐  │
│    │     ├─ arXiv API        (eess.SY, cs.SY)                │  │
│    │     ├─ IEEE Xplore API  (requires free API key)         │  │
│    │     ├─ Semantic Scholar API (no key required)           │  │
│    │     ├─ RSS/Atom feeds   (25+ journals, IEEE, MDPI...)   │  │
│    │     └─ HTML scraper     (fallback for custom sources)   │  │
│    │                                                          │  │
│    ├── db.py (SQLite state store) ◄──────────────────────────┘  │
│    │     ├─ Deduplication   (hash / DOI / URL / title-norm)     │
│    │     ├─ Per-source last-checked timestamps                   │
│    │     └─ Run logging                                          │
│    │                                                             │
│    ├── relevance.py                                              │
│    │     ├─ Keyword scoring  (primary +5 title, +3 abstract)     │
│    │     ├─ Source priority bonus                                │
│    │     └─ Claude API  →  2-line summary + topic inference      │
│    │                                                             │
│    └── emailer.py                                               │
│          ├─ HTML digest composition                              │
│          └─ Gmail SMTP (App Password)                            │
└─────────────────────────────────────────────────────────────────┘
```

---

## Prerequisites

| Requirement | Notes |
|-------------|-------|
| Python 3.10+ | `python3 --version` |
| Gmail account | With 2FA enabled |
| Gmail App Password | myaccount.google.com → Security → App passwords |
| Anthropic API key | console.anthropic.com |
| IEEE API key (optional) | developer.ieee.org — free, 200 req/day |

---

## Quick Start

```bash
# 1. Clone / download the project
cd research_monitor

# 2. Run the setup script (creates venv, installs deps, optional cron)
bash setup.sh

# 3. Fill in credentials
nano .env
#   ANTHROPIC_API_KEY=sk-ant-...
#   GMAIL_SENDER=your.address@gmail.com
#   GMAIL_APP_PASSWORD=xxxx-xxxx-xxxx-xxxx

# 4. (Optional) Add your own bookmarks
nano sources.yaml    # follow the template at the bottom of the file

# 5. Test run
source venv/bin/activate
python main.py
```

---

## Gmail App Password Setup

1. Go to **myaccount.google.com → Security**
2. Enable **2-Step Verification** if not already enabled
3. Go to **App passwords** (search for it in the search bar)
4. Select app: **Mail**, device: **Other → "Research Monitor"**
5. Copy the 16-character password into `.env` as `GMAIL_APP_PASSWORD`

> **Important:** This is different from your normal Gmail password.
> Never share or commit this value.

---

## Adding Your Custom Sources

Open `sources.yaml` and append entries like:

```yaml
- name: "Your Lab / Conference Name"
  url: "https://yoursite.org/rss"   # or listing page URL
  source_type: journal              # journal | conference | lab | news | blog
  method: rss                       # rss | api | html
  priority: high                    # high | medium | low
  enabled: true
```

**Finding RSS feeds:**
- Most journal sites: look for the RSS icon, or try `/rss`, `/feed`, `/atom`
- IEEE Xplore journals: `https://ieeexplore.ieee.org/rss/TOC<JOURNAL_ID>.XML`
- ScienceDirect journals: `https://rss.sciencedirect.com/publication/science/<ISSN-without-dash>`
- MDPI journals: `https://www.mdpi.com/rss/journal/<journal-slug>`

---

## Relevance Scoring

| Match type | Score |
|-----------|-------|
| Primary keyword in **title** | +5 |
| Primary keyword in **abstract** | +3 |
| Secondary keyword in **title** | +2 |
| Secondary keyword in **abstract** | +1 |
| High-priority source bonus | +2 |
| Medium-priority source bonus | +1 |

Default threshold: **3** (configurable in `config.yaml → research.relevance_threshold`)

---

## Deduplication Logic

The system prevents duplicate emails using 4 independent checks (any match = skip):

1. **SHA-256 hash** of DOI (preferred), or URL, or title+date+source
2. **DOI exact match**
3. **Canonical URL exact match**
4. **Normalised title match** (lowercase, punctuation stripped)

---

## Scheduling

The cron entry added by `setup.sh`:
```
0 5 * * * cd /path/to/research_monitor && ./venv/bin/python main.py >> logs/cron.log 2>&1
```

- **05:00 UTC** = 07:00 CEST (summer) / 06:00 CET (winter)
- Adjust the hour to `6` for exact 07:00 CET in winter

Check your cron jobs: `crontab -l`
Edit: `crontab -e`

---

## File Structure

```
research_monitor/
├── main.py          # Orchestrator — run this
├── db.py            # SQLite state store + deduplication
├── fetcher.py       # Multi-strategy source fetcher
├── relevance.py     # Keyword scoring + Claude summarization
├── emailer.py       # HTML email composer + Gmail SMTP
├── config.yaml      # All settings
├── sources.yaml     # Source list (add your bookmarks here)
├── .env             # Secrets (never commit this)
├── .env.template    # Template for .env
├── requirements.txt # Python dependencies
├── setup.sh         # One-time setup script
├── state/
│   └── research_monitor.db   # SQLite database (auto-created)
└── logs/
    └── monitor.log            # Rotating log file
```

---

## Troubleshooting

**No email received:**
- Check `logs/monitor.log` for errors
- Verify `.env` values are correct
- Check Gmail spam folder
- Test SMTP manually: `python -c "from emailer import *; print('OK')"`

**"Gmail authentication failed":**
- You must use an **App Password**, not your normal Gmail password
- 2FA must be enabled on your Google account

**arXiv returning no results:**
- Check your internet connection
- arXiv API may be rate-limited; wait a few minutes and retry

**IEEE returning no results:**
- Ensure `IEEE_API_KEY` is set in `.env`
- Free tier: 200 requests/day — the monitor uses ~12/run

**"ANTHROPIC_API_KEY not set":**
- Make sure `.env` exists and has `ANTHROPIC_API_KEY=sk-ant-...`
- Or set it directly: `export ANTHROPIC_API_KEY=sk-ant-...`

---

## Cost Estimate (monthly)

| Service | Usage | Est. cost |
|---------|-------|-----------|
| Claude API | ~30 summaries/day × 600 tokens = ~18k tokens/day | ~$0.50/month |
| Gmail SMTP | Free (App Password) | $0 |
| IEEE API | Free tier (200 req/day) | $0 |
| Semantic Scholar | Free (no key needed) | $0 |

---

## Extending the System

**Add a new retrieval method:** subclass or extend `SourceFetcher` in `fetcher.py`

**Change email frequency to weekly:**
```yaml
# config.yaml
email:
  frequency: "weekly"
```
Then set cron to `0 5 * * 1` (Mondays at 05:00 UTC).

**Increase lookback window:**
```yaml
fetcher:
  lookback_days: 14
```

**Add more keywords:**
```yaml
research:
  keywords:
    primary:
      - "your new keyword"
```
