#!/usr/bin/env python3
"""
main.py — Research Monitor Orchestrator

Run manually:   python main.py
Scheduled via cron (see README.md):
  0 7 * * * cd /path/to/research_monitor && python main.py >> logs/cron.log 2>&1
"""

import logging
import os
import sys
import time
from datetime import datetime
from pathlib import Path

import yaml
from dotenv import load_dotenv

# Load .env before importing modules that read env vars
load_dotenv(Path(__file__).parent / '.env')

from db import Database
from fetcher import SourceFetcher
from relevance import RelevanceClassifier
from emailer import DigestEmailer


def load_config():
    base = Path(__file__).parent
    with open(base / 'config.yaml') as f:
        cfg = yaml.safe_load(f)
    with open(base / 'sources.yaml') as f:
        src = yaml.safe_load(f)
    return cfg, src


def setup_logging(cfg):
    log_dir = Path(cfg['logging']['path']).parent
    log_dir.mkdir(parents=True, exist_ok=True)

    from logging.handlers import RotatingFileHandler
    logging.basicConfig(
        level=getattr(logging, cfg['logging']['level']),
        format='%(asctime)s [%(levelname)s] %(name)s: %(message)s',
        handlers=[
            logging.StreamHandler(sys.stdout),
            RotatingFileHandler(
                cfg['logging']['path'],
                maxBytes=cfg['logging']['max_size_mb'] * 1024 * 1024,
                backupCount=cfg['logging']['backup_count']
            ),
        ]
    )


def run():
    cfg, src_cfg = load_config()
    setup_logging(cfg)
    logger = logging.getLogger('main')

    logger.info('=' * 60)
    logger.info('Research Monitor — run started')
    logger.info('=' * 60)
    start = datetime.utcnow()

    try:
        db         = Database(cfg['database']['path'])
        fetcher    = SourceFetcher(cfg)
        classifier = RelevanceClassifier(cfg)
        emailer    = DigestEmailer(cfg)
    except EnvironmentError as e:
        logger.critical(f"Configuration error: {e}")
        sys.exit(1)

    sources      = [s for s in src_cfg.get('sources', []) if s.get('enabled', True)]
    new_items    = []
    failed       = []

    logger.info(f"Processing {len(sources)} enabled sources")

    for source in sources:
        src_name = source['name']
        logger.info(f"→ {src_name}")

        try:
            last_checked = db.get_last_checked(src_name)
            raw_items    = fetcher.fetch(source, last_checked)
            logger.info(f"  {len(raw_items)} candidate(s) fetched")

            accepted = 0
            for item in raw_items:
                if db.is_seen(item):
                    continue

                score, matched_kw = classifier.score(item)
                if score < cfg['research']['relevance_threshold']:
                    continue

                item['relevance_score']  = score
                item['matched_keywords'] = matched_kw
                item['source_name']      = src_name
                item['source_priority']  = source.get('priority', 'medium')
                item['main_topic']       = classifier.infer_topic(item)

                # Summarize via Claude (rate-limited inside classifier)
                item['summary'] = classifier.summarize(item)

                db.store_item(item)
                new_items.append(item)
                accepted += 1
                logger.info(
                    f"  [NEW ✓] score={score:>2}  {item.get('title', '')[:70]}"
                )

            db.update_last_checked(src_name, item_count=accepted)
            logger.info(f"  {accepted} new relevant item(s) accepted")

        except Exception as e:
            logger.error(f"  [FAIL] {src_name}: {e}", exc_info=False)
            failed.append({
                'name':   src_name,
                'url':    source.get('url', ''),
                'reason': str(e)
            })
            db.record_source_failure(src_name)

    duration = (datetime.utcnow() - start).total_seconds()
    logger.info(f"Done. {len(new_items)} new items, {len(failed)} failures in {duration:.1f}s")

    # ── Send email ────────────────────────────────────────
    email_sent = False
    if new_items or (failed and not cfg['email']['send_only_if_new']):
        try:
            emailer.send_digest(new_items, failed, start)
            db.mark_items_sent([i['item_hash'] for i in new_items if 'item_hash' in i])
            email_sent = True
            logger.info("✉  Digest email sent.")
        except Exception as e:
            logger.error(f"Email send failed: {e}")
    else:
        logger.info("No new items — email not sent (send_only_if_new=true).")

    db.log_run(
        sources_checked=len(sources),
        new_items=len(new_items),
        email_sent=email_sent,
        duration_sec=duration,
        notes=f"{len(failed)} source failures"
    )
    db.close()
    logger.info('=' * 60)


if __name__ == '__main__':
    run()
