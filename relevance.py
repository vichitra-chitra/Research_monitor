"""
relevance.py — Keyword-based relevance scoring + Claude summarization.

Scoring:
  - Primary keyword match in title     → +5 per hit
  - Primary keyword match in abstract  → +3 per hit
  - Secondary keyword in title         → +2 per hit
  - Secondary keyword in abstract      → +1 per hit
  - Source priority bonus: high=+2, medium=+1, low=0

Claude is called only for items above the threshold, to generate
a 2-line summary and infer the main research topic.
"""

import json
import logging
import os
import time
from typing import Tuple, List, Optional

import anthropic

logger = logging.getLogger(__name__)


TOPIC_MAP = {
    'vehicle-to-grid': 'Vehicle-to-Grid (V2G)',
    'v2g': 'Vehicle-to-Grid (V2G)',
    'iso 15118': 'ISO 15118 / Smart Charging Protocol',
    'mispel': 'MiSPeL / German Market Integration',
    'smart charging': 'Smart Charging',
    'battery degradation': 'Battery Degradation & Lifetime',
    'battery management': 'Battery Management Systems',
    'bms': 'Battery Management Systems',
    'frequency regulation': 'Frequency Regulation / Grid Services',
    'ancillary services': 'Ancillary Services / Grid Services',
    'day-ahead market': 'Electricity Market Participation',
    'load shifting': 'Load Shifting / Demand Response',
    'tru': 'Transport Refrigeration Unit (TRU)',
}


class RelevanceClassifier:

    def __init__(self, config: dict):
        self.cfg = config
        self.kw_primary   = [k.lower() for k in config['research']['keywords']['primary']]
        self.kw_secondary = [k.lower() for k in config['research']['keywords']['secondary']]
        self.threshold    = config['research']['relevance_threshold']

        api_key = os.getenv('ANTHROPIC_API_KEY', '')
        if not api_key:
            raise EnvironmentError("ANTHROPIC_API_KEY not set in environment")
        self.client = anthropic.Anthropic(api_key=api_key)
        self.model  = config['claude']['model']
        self.max_tokens = config['claude']['max_tokens']

    # ── Scoring ───────────────────────────────────────────

    def score(self, item: dict) -> Tuple[int, List[str]]:
        """
        Returns (score, matched_keywords).
        score >= threshold → include in digest.
        """
        title    = (item.get('title', '') or '').lower()
        abstract = (item.get('abstract', '') or '').lower()
        combined = title + ' ' + abstract
        priority = item.get('source_priority', 'medium')

        total   = 0
        matched = set()

        for kw in self.kw_primary:
            if kw in title:
                total += 5
                matched.add(kw)
            elif kw in abstract:
                total += 3
                matched.add(kw)

        for kw in self.kw_secondary:
            if kw in title:
                total += 2
                matched.add(kw)
            elif kw in combined:
                total += 1
                matched.add(kw)

        priority_bonus = {'high': 2, 'medium': 1, 'low': 0}.get(priority, 0)
        total += priority_bonus

        return total, sorted(matched)

    def infer_topic(self, item: dict) -> str:
        """Map matched keywords to a human-readable main topic."""
        kws = [k.lower() for k in (item.get('matched_keywords') or [])]
        title_low = (item.get('title', '') or '').lower()
        combined = ' '.join(kws) + ' ' + title_low

        for trigger, label in TOPIC_MAP.items():
            if trigger in combined:
                return label
        return 'EV Energy Systems'

    # ── Summarisation ─────────────────────────────────────

    def summarize(self, item: dict) -> str:
        """
        Call Claude to produce a strict 2-line factual summary.
        Falls back to a keyword-based stub if API call fails.
        """
        title    = item.get('title', '')
        abstract = item.get('abstract', '') or ''
        authors  = ', '.join(item.get('authors', [])[:3]) or 'Unknown'
        source   = item.get('source_name', '')
        kws      = ', '.join(item.get('matched_keywords', []))

        # Build prompt — strict, hallucination-resistant
        abstract_section = (
            f"Abstract: {abstract[:800]}"
            if abstract
            else "(No abstract available — summarise from title and metadata only, and note the absence.)"
        )

        prompt = f"""You are a scientific summarizer for a researcher specializing in V2G, BMS, EV charging optimization, and electricity markets.

Title: {title}
Authors: {authors}
Source: {source}
Matched keywords: {kws}
{abstract_section}

Write EXACTLY 2 sentences:
1. What the paper does / proposes (method or contribution).
2. The key result or finding.

Rules:
- Be factual and concise. No filler phrases.
- If no abstract is available, state that clearly in sentence 1 and base sentence 2 on the title only.
- Do NOT hallucinate details not present in the text above.
- Output only the 2 sentences, no numbering, no labels."""

        try:
            response = self.client.messages.create(
                model=self.model,
                max_tokens=self.max_tokens,
                messages=[{'role': 'user', 'content': prompt}]
            )
            text = response.content[0].text.strip()
            # Ensure max 2 lines
            lines = [s.strip() for s in text.split('\n') if s.strip()]
            return ' '.join(lines[:2])

        except anthropic.RateLimitError:
            logger.warning("Claude rate limit hit — using stub summary")
            time.sleep(10)
            return self._stub_summary(item)
        except Exception as e:
            logger.error(f"Claude summarize error: {e}")
            return self._stub_summary(item)

    def _stub_summary(self, item: dict) -> str:
        """Fallback summary when Claude is unavailable."""
        abstract = item.get('abstract', '')
        if abstract:
            # Return first 2 sentences of abstract
            import re
            sents = re.split(r'(?<=[.!?])\s+', abstract.strip())
            return ' '.join(sents[:2])
        return f"Paper on {item.get('title', 'unknown topic')}. (Full summary unavailable — Claude API unreachable.)"
