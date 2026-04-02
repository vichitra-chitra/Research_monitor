"""
db.py — SQLite state store
Tracks seen items, deduplicates, records per-source last-check timestamps.
"""

import hashlib
import json
import logging
import sqlite3
from datetime import datetime
from pathlib import Path
from typing import Optional

logger = logging.getLogger(__name__)

SCHEMA = """
CREATE TABLE IF NOT EXISTS items (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    item_hash       TEXT    NOT NULL UNIQUE,
    doi             TEXT,
    canonical_url   TEXT,
    title           TEXT,
    title_norm      TEXT,          -- lower-cased, stripped for fuzzy dedup
    authors         TEXT,          -- JSON array
    publication_date TEXT,
    source_name     TEXT,
    source_url      TEXT,
    pdf_url         TEXT,
    abstract        TEXT,
    matched_keywords TEXT,         -- JSON array
    main_topic      TEXT,
    relevance_score INTEGER,
    summary         TEXT,
    sent_in_email   INTEGER DEFAULT 0,
    first_seen_at   TEXT,
    last_checked_at TEXT
);

CREATE INDEX IF NOT EXISTS idx_item_hash   ON items(item_hash);
CREATE INDEX IF NOT EXISTS idx_doi         ON items(doi);
CREATE INDEX IF NOT EXISTS idx_url         ON items(canonical_url);
CREATE INDEX IF NOT EXISTS idx_title_norm  ON items(title_norm);

CREATE TABLE IF NOT EXISTS sources (
    source_name     TEXT PRIMARY KEY,
    last_checked_at TEXT,
    last_item_count INTEGER DEFAULT 0,
    consecutive_failures INTEGER DEFAULT 0
);

CREATE TABLE IF NOT EXISTS run_log (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    run_at          TEXT,
    sources_checked INTEGER,
    new_items       INTEGER,
    email_sent      INTEGER,
    duration_sec    REAL,
    notes           TEXT
);
"""


def _normalize_title(title: str) -> str:
    """Strip punctuation, lowercase, collapse spaces — for fuzzy dedup."""
    import re
    t = title.lower()
    t = re.sub(r'[^\w\s]', ' ', t)
    t = re.sub(r'\s+', ' ', t).strip()
    return t


def _make_hash(item: dict) -> str:
    """Deterministic fingerprint: prefer DOI → URL → title+date."""
    if item.get('doi'):
        raw = f"doi:{item['doi'].strip().lower()}"
    elif item.get('canonical_url'):
        raw = f"url:{item['canonical_url'].strip().lower()}"
    elif item.get('pdf_url'):
        raw = f"pdf:{item['pdf_url'].strip().lower()}"
    else:
        title = (item.get('title') or '').strip().lower()
        date  = (item.get('publication_date') or '')[:10]
        src   = (item.get('source_name') or '').strip().lower()
        raw   = f"title:{title}|date:{date}|src:{src}"
    return hashlib.sha256(raw.encode()).hexdigest()[:32]


class Database:
    def __init__(self, db_path: str):
        path = Path(db_path)
        path.parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(str(path), check_same_thread=False)
        self.conn.row_factory = sqlite3.Row
        self.conn.executescript(SCHEMA)
        self.conn.commit()
        logger.debug(f"Database opened: {path}")

    # ── Deduplication ──────────────────────────────────────

    def is_seen(self, item: dict) -> bool:
        """Return True if this item was already processed (any dedupe method)."""
        item_hash = _make_hash(item)
        item['item_hash'] = item_hash  # store on item for later use

        cur = self.conn.cursor()

        # 1. Hash match
        if cur.execute("SELECT 1 FROM items WHERE item_hash=?", (item_hash,)).fetchone():
            return True

        # 2. DOI match
        doi = (item.get('doi') or '').strip()
        if doi and cur.execute("SELECT 1 FROM items WHERE doi=?", (doi,)).fetchone():
            return True

        # 3. Canonical URL match
        url = (item.get('canonical_url') or '').strip()
        if url and cur.execute("SELECT 1 FROM items WHERE canonical_url=?", (url,)).fetchone():
            return True

        # 4. Normalised title similarity (exact-normal match)
        title = item.get('title', '')
        if title:
            norm = _normalize_title(title)
            if norm and cur.execute(
                "SELECT 1 FROM items WHERE title_norm=?", (norm,)
            ).fetchone():
                return True

        return False

    # ── Storage ────────────────────────────────────────────

    def store_item(self, item: dict):
        """Persist a new item. item_hash must already be set."""
        now = datetime.utcnow().isoformat()
        item.setdefault('item_hash', _make_hash(item))

        self.conn.execute("""
            INSERT OR IGNORE INTO items (
                item_hash, doi, canonical_url, title, title_norm,
                authors, publication_date, source_name, source_url,
                pdf_url, abstract, matched_keywords, main_topic,
                relevance_score, summary, sent_in_email,
                first_seen_at, last_checked_at
            ) VALUES (
                :item_hash, :doi, :canonical_url, :title, :title_norm,
                :authors, :publication_date, :source_name, :source_url,
                :pdf_url, :abstract, :matched_keywords, :main_topic,
                :relevance_score, :summary, 0,
                :first_seen_at, :last_checked_at
            )
        """, {
            'item_hash':       item.get('item_hash'),
            'doi':             item.get('doi'),
            'canonical_url':   item.get('canonical_url'),
            'title':           item.get('title'),
            'title_norm':      _normalize_title(item.get('title') or ''),
            'authors':         json.dumps(item.get('authors') or []),
            'publication_date': item.get('publication_date'),
            'source_name':     item.get('source_name'),
            'source_url':      item.get('source_url') or item.get('canonical_url'),
            'pdf_url':         item.get('pdf_url'),
            'abstract':        item.get('abstract'),
            'matched_keywords': json.dumps(item.get('matched_keywords') or []),
            'main_topic':      item.get('main_topic'),
            'relevance_score': item.get('relevance_score', 0),
            'summary':         item.get('summary'),
            'first_seen_at':   now,
            'last_checked_at': now,
        })
        self.conn.commit()

    def mark_items_sent(self, hashes: list):
        if hashes:
            placeholders = ','.join('?' * len(hashes))
            self.conn.execute(
                f"UPDATE items SET sent_in_email=1 WHERE item_hash IN ({placeholders})",
                hashes
            )
            self.conn.commit()

    # ── Source tracking ─────────────────────────────────────

    def get_last_checked(self, source_name: str) -> Optional[datetime]:
        row = self.conn.execute(
            "SELECT last_checked_at FROM sources WHERE source_name=?", (source_name,)
        ).fetchone()
        if row and row['last_checked_at']:
            return datetime.fromisoformat(row['last_checked_at'])
        return None

    def update_last_checked(self, source_name: str, item_count: int = 0):
        now = datetime.utcnow().isoformat()
        self.conn.execute("""
            INSERT INTO sources (source_name, last_checked_at, last_item_count, consecutive_failures)
            VALUES (?, ?, ?, 0)
            ON CONFLICT(source_name) DO UPDATE SET
                last_checked_at = excluded.last_checked_at,
                last_item_count = excluded.last_item_count,
                consecutive_failures = 0
        """, (source_name, now, item_count))
        self.conn.commit()

    def record_source_failure(self, source_name: str):
        self.conn.execute("""
            INSERT INTO sources (source_name, consecutive_failures)
            VALUES (?, 1)
            ON CONFLICT(source_name) DO UPDATE SET
                consecutive_failures = consecutive_failures + 1
        """, (source_name,))
        self.conn.commit()

    # ── Run logging ─────────────────────────────────────────

    def log_run(self, sources_checked: int, new_items: int,
                email_sent: bool, duration_sec: float, notes: str = ''):
        self.conn.execute("""
            INSERT INTO run_log (run_at, sources_checked, new_items, email_sent, duration_sec, notes)
            VALUES (?, ?, ?, ?, ?, ?)
        """, (datetime.utcnow().isoformat(), sources_checked, new_items,
              1 if email_sent else 0, duration_sec, notes))
        self.conn.commit()

    def close(self):
        self.conn.close()
