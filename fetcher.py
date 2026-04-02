"""
fetcher.py — Multi-strategy source fetcher

Priority order per source:
  1. arXiv API        (for arXiv sources)
  2. IEEE Xplore API  (if IEEE_API_KEY set)
  3. Semantic Scholar API (keyword search)
  4. RSS/Atom feed    (feedparser)
  5. HTML scraping    (BeautifulSoup, last resort)
"""

import logging
import time
from datetime import datetime, timedelta, timezone
from typing import List, Dict, Optional
from urllib.parse import urlencode, quote_plus

import feedparser
import requests
from bs4 import BeautifulSoup

logger = logging.getLogger(__name__)


def _parse_date(date_str: Optional[str]) -> Optional[str]:
    """Normalise various date formats to ISO 8601 YYYY-MM-DD."""
    if not date_str:
        return None
    import email.utils
    for fmt in ('%Y-%m-%dT%H:%M:%SZ', '%Y-%m-%dT%H:%M:%S',
                '%Y-%m-%d', '%d %b %Y', '%B %d, %Y',
                '%a, %d %b %Y %H:%M:%S %z', '%a, %d %b %Y %H:%M:%S GMT'):
        try:
            return datetime.strptime(date_str.strip()[:25], fmt).strftime('%Y-%m-%d')
        except (ValueError, TypeError):
            pass
    # email.utils fallback (RSS standard)
    try:
        t = email.utils.parsedate_to_datetime(date_str)
        return t.strftime('%Y-%m-%d')
    except Exception:
        pass
    return None


class SourceFetcher:
    """Fetches items from all source types. Returns list of raw item dicts."""

    def __init__(self, config: dict):
        self.cfg = config
        self.timeout  = config['fetcher']['request_timeout']
        self.delay    = config['fetcher']['rate_limit_delay']
        self.retries  = config['fetcher']['max_retries']
        self.backoff  = config['fetcher']['retry_backoff_factor']
        self.ua       = config['fetcher']['user_agent']
        self.lookback = config['fetcher']['lookback_days']
        self.kw_primary   = [k.lower() for k in config['research']['keywords']['primary']]
        self.kw_secondary = [k.lower() for k in config['research']['keywords']['secondary']]
        self.all_kw = self.kw_primary + self.kw_secondary

        import os
        self.ieee_key    = os.getenv('IEEE_API_KEY', '')
        self._domain_last_req: Dict[str, float] = {}

    # ── Public entry point ────────────────────────────────

    def fetch(self, source: dict, last_checked: Optional[datetime]) -> List[dict]:
        cutoff = last_checked or (datetime.utcnow() - timedelta(days=self.lookback))

        method = source.get('method', 'rss').lower()
        name   = source['name']

        if 'arxiv' in name.lower():
            return self._fetch_arxiv(source, cutoff)
        if name == 'IEEE Xplore' and self.ieee_key:
            return self._fetch_ieee(source, cutoff)
        if name == 'Semantic Scholar':
            return self._fetch_semantic_scholar(source, cutoff)
        if method == 'rss':
            return self._fetch_rss(source, cutoff)
        if method == 'html':
            return self._fetch_html(source, cutoff)
        if method == 'api':
            return self._fetch_rss(source, cutoff)  # generic fallback
        logger.warning(f"No handler for source method '{method}' on {name}")
        return []

    # ── Helpers ───────────────────────────────────────────

    def _throttle(self, url: str):
        from urllib.parse import urlparse
        domain = urlparse(url).netloc
        last = self._domain_last_req.get(domain, 0)
        wait = self.delay - (time.time() - last)
        if wait > 0:
            time.sleep(wait)
        self._domain_last_req[domain] = time.time()

    def _get(self, url: str, params: dict = None, headers: dict = None) -> requests.Response:
        hdrs = {'User-Agent': self.ua}
        if headers:
            hdrs.update(headers)
        self._throttle(url)
        for attempt in range(self.retries):
            try:
                r = requests.get(url, params=params, headers=hdrs,
                                 timeout=self.timeout)
                r.raise_for_status()
                return r
            except requests.RequestException as e:
                if attempt < self.retries - 1:
                    sleep_time = self.backoff ** attempt
                    logger.debug(f"Retry {attempt+1}/{self.retries} for {url}: {e} — sleeping {sleep_time}s")
                    time.sleep(sleep_time)
                else:
                    raise

    def _within_window(self, pub_date_str: Optional[str], cutoff: datetime) -> bool:
        if not pub_date_str:
            return True  # include items with unknown date
        try:
            d = datetime.strptime(pub_date_str[:10], '%Y-%m-%d').replace(
                tzinfo=timezone.utc)
            return d >= cutoff.replace(tzinfo=timezone.utc)
        except ValueError:
            return True

    def _build_arxiv_query(self) -> str:
        """Build an arXiv search query from primary keywords."""
        terms = [f'ti:"{kw}" OR abs:"{kw}"' for kw in self.kw_primary]
        return ' OR '.join(terms)

    # ── arXiv API ─────────────────────────────────────────

    def _fetch_arxiv(self, source: dict, cutoff: datetime) -> List[dict]:
        """
        Uses the arXiv export search API (Atom feed).
        Docs: https://export.arxiv.org/help/api
        """
        cat = 'eess.SY' if 'eess' in source['name'] else 'cs.SY'
        query = self._build_arxiv_query()
        params = {
            'search_query': f'cat:{cat} AND ({query})',
            'start': 0,
            'max_results': 50,
            'sortBy': 'submittedDate',
            'sortOrder': 'descending',
        }
        try:
            r = self._get('https://export.arxiv.org/search/', params=params)
        except Exception as e:
            raise RuntimeError(f"arXiv API error: {e}")

        feed = feedparser.parse(r.text)
        items = []
        for entry in feed.entries:
            pub = _parse_date(getattr(entry, 'published', None) or
                              getattr(entry, 'updated', None))
            if not self._within_window(pub, cutoff):
                continue

            # Extract PDF link
            pdf_url = None
            for link in getattr(entry, 'links', []):
                if link.get('type') == 'application/pdf':
                    pdf_url = link['href']
                    break
            if not pdf_url and hasattr(entry, 'id'):
                pdf_url = entry.id.replace('/abs/', '/pdf/') + '.pdf'

            doi = None
            for link in getattr(entry, 'links', []):
                if 'doi.org' in link.get('href', ''):
                    doi = link['href']
                    break

            authors = [a.get('name', '') for a in getattr(entry, 'authors', [])]

            items.append({
                'title':            entry.get('title', '').replace('\n', ' ').strip(),
                'canonical_url':    entry.get('link', entry.get('id', '')),
                'pdf_url':          pdf_url,
                'doi':              doi,
                'authors':          authors,
                'publication_date': pub,
                'abstract':         getattr(entry, 'summary', '').replace('\n', ' ').strip(),
                'source_url':       source['url'],
            })

        return items

    # ── IEEE Xplore API ───────────────────────────────────

    def _fetch_ieee(self, source: dict, cutoff: datetime) -> List[dict]:
        """
        IEEE Xplore REST API v1.
        Docs: https://developer.ieee.org/docs/read/IEEE_Xplore_API_Specification
        Requires free API key: developer.ieee.org
        """
        date_str = cutoff.strftime('%Y%m%d')
        all_items = []

        for kw in self.kw_primary[:6]:  # limit to avoid quota burn
            params = {
                'querytext': kw,
                'start_record': 1,
                'max_records': 25,
                'start_year': cutoff.year,
                'sort_order': 'desc',
                'sort_field': 'article_number',
                'apikey': self.ieee_key,
            }
            try:
                r = self._get('https://ieeexplore.ieee.org/rest/search', params=params,
                              headers={'Accept': 'application/json'})
                data = r.json()
            except Exception as e:
                logger.warning(f"IEEE API error for '{kw}': {e}")
                continue

            for art in data.get('articles', []):
                pub = _parse_date(art.get('publication_date') or
                                  str(art.get('publication_year', '')))
                if not self._within_window(pub, cutoff):
                    continue

                doi = art.get('doi', '')
                all_items.append({
                    'title':            art.get('title', ''),
                    'canonical_url':    art.get('html_url', ''),
                    'pdf_url':          art.get('pdf_url', ''),
                    'doi':              doi,
                    'authors':          [a['full_name'] for a in art.get('authors', {}).get('authors', [])],
                    'publication_date': pub,
                    'abstract':         art.get('abstract', ''),
                    'source_url':       source['url'],
                })
            time.sleep(self.delay)

        return all_items

    # ── Semantic Scholar API ──────────────────────────────

    def _fetch_semantic_scholar(self, source: dict, cutoff: datetime) -> List[dict]:
        """
        Semantic Scholar Graph API — no key needed for <100 req/5min.
        Docs: https://api.semanticscholar.org/api-docs/graph
        """
        all_items = []
        year_from = cutoff.year

        for kw in self.kw_primary[:5]:
            params = {
                'query': kw,
                'limit': 20,
                'fields': 'title,authors,year,abstract,externalIds,openAccessPdf,publicationDate',
                'publicationDateOrYear': f'{year_from}-',
            }
            try:
                r = self._get('https://api.semanticscholar.org/graph/v1/paper/search',
                              params=params)
                data = r.json()
            except Exception as e:
                logger.warning(f"Semantic Scholar error for '{kw}': {e}")
                continue

            for paper in data.get('data', []):
                pub_date = paper.get('publicationDate') or str(paper.get('year', ''))
                pub = _parse_date(pub_date)
                if not self._within_window(pub, cutoff):
                    continue

                doi  = (paper.get('externalIds') or {}).get('DOI', '')
                arxiv_id = (paper.get('externalIds') or {}).get('ArXiv', '')
                url  = f"https://www.semanticscholar.org/paper/{paper.get('paperId', '')}"
                pdf  = (paper.get('openAccessPdf') or {}).get('url', '')
                if arxiv_id:
                    url = f"https://arxiv.org/abs/{arxiv_id}"
                    pdf = pdf or f"https://arxiv.org/pdf/{arxiv_id}.pdf"

                all_items.append({
                    'title':            paper.get('title', ''),
                    'canonical_url':    url,
                    'pdf_url':          pdf,
                    'doi':              doi,
                    'authors':          [a.get('name', '') for a in (paper.get('authors') or [])],
                    'publication_date': pub,
                    'abstract':         paper.get('abstract', '') or '',
                    'source_url':       source['url'],
                })
            time.sleep(self.delay)

        return all_items

    # ── RSS / Atom feed ───────────────────────────────────

    def _fetch_rss(self, source: dict, cutoff: datetime) -> List[dict]:
        try:
            r = self._get(source['url'])
            feed = feedparser.parse(r.text)
        except Exception as e:
            raise RuntimeError(f"RSS fetch failed: {e}")

        if feed.bozo and not feed.entries:
            raise RuntimeError(f"Feed parse error: {feed.bozo_exception}")

        items = []
        for entry in feed.entries:
            pub = _parse_date(
                getattr(entry, 'published', None) or
                getattr(entry, 'updated', None) or
                getattr(entry, 'dc_date', None)
            )
            if not self._within_window(pub, cutoff):
                continue

            # Abstract: prefer 'summary' then 'content'
            abstract = getattr(entry, 'summary', '')
            if not abstract and hasattr(entry, 'content'):
                abstract = entry.content[0].get('value', '') if entry.content else ''
            # Strip HTML tags from abstract
            if abstract:
                abstract = BeautifulSoup(abstract, 'html.parser').get_text(' ', strip=True)

            doi = None
            for link in getattr(entry, 'links', []):
                if 'doi.org' in link.get('href', ''):
                    doi = link['href'].split('doi.org/')[-1]
                    break
            if not doi and hasattr(entry, 'prism_doi'):
                doi = entry.prism_doi

            authors = []
            if hasattr(entry, 'authors'):
                authors = [a.get('name', '') for a in entry.authors]
            elif hasattr(entry, 'author'):
                authors = [entry.author]

            pdf_url = None
            for link in getattr(entry, 'links', []):
                href = link.get('href', '')
                if href.endswith('.pdf') or 'pdf' in link.get('type', ''):
                    pdf_url = href
                    break

            items.append({
                'title':            (getattr(entry, 'title', '') or '').strip(),
                'canonical_url':    getattr(entry, 'link', ''),
                'pdf_url':          pdf_url,
                'doi':              doi,
                'authors':          authors,
                'publication_date': pub,
                'abstract':         abstract[:2000],
                'source_url':       source['url'],
            })

        return items

    # ── HTML scraping fallback ────────────────────────────

    def _fetch_html(self, source: dict, cutoff: datetime) -> List[dict]:
        """
        Generic HTML scraper for listing pages.
        Looks for <article>, <h2><a>, common academic page patterns.
        """
        try:
            r = self._get(source['url'])
        except Exception as e:
            raise RuntimeError(f"HTML fetch failed: {e}")

        soup = BeautifulSoup(r.text, 'html.parser')
        items = []

        # Try common patterns: article tags, h2/h3 with links
        candidates = (
            soup.find_all('article')
            or soup.find_all(class_=lambda c: c and 'article' in c.lower())
            or []
        )
        # Fallback: headings with links
        if not candidates:
            candidates = [h.parent for h in soup.find_all(['h2', 'h3'])
                          if h.find('a')]

        for node in candidates[:30]:
            a_tag = node.find('a', href=True)
            if not a_tag:
                continue
            title = a_tag.get_text(strip=True)
            href  = a_tag['href']
            if not href.startswith('http'):
                from urllib.parse import urljoin
                href = urljoin(source['url'], href)

            items.append({
                'title':            title,
                'canonical_url':    href,
                'pdf_url':          None,
                'doi':              None,
                'authors':          [],
                'publication_date': None,
                'abstract':         '',
                'source_url':       source['url'],
            })

        if not items:
            logger.warning(f"HTML scraper found no items at {source['url']}")
        return items
