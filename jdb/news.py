"""Notizie dai feed RSS di Google News (gratis, nessuna chiave, non usa il budget API).
Si salvano solo titolo, fonte, data e link."""
from __future__ import annotations

import datetime as dt
import email.utils
import logging
import re
import xml.etree.ElementTree as ET
from urllib.parse import quote_plus

import requests

from .ingest import norm_name

log = logging.getLogger(__name__)

CATEGORIES = {
    "Infortuni e squalifiche": ['"J.League" injury', '"J1 League" injured', '"J.League" suspension'],
    "Trasferimenti": ['"J.League" transfer', '"J1 League" signs', '"J2 League" signs'],
    "Allenatori": ['"J.League" manager', '"J1 League" head coach', '"J.League" coach sacked'],
    "Emperor's Cup": ['"Emperor\'s Cup" football Japan'],
    "Notizie": ['"J1 League"', '"J2 League"', '"J.League"'],
}
FEED = "https://news.google.com/rss/search?q={q}&hl=en-US&gl=US&ceid=US:en"


def parse_rss(xml_text: str) -> list[dict]:
    items = []
    root = ET.fromstring(xml_text)
    for it in root.iter("item"):
        title = (it.findtext("title") or "").strip()
        link = (it.findtext("link") or "").strip()
        if not title or not link:
            continue
        src_el = it.find("source")
        source = src_el.text.strip() if src_el is not None and src_el.text else None
        if source and title.endswith(" - " + source):
            title = title[: -len(" - " + source)]
        pub = None
        if it.findtext("pubDate"):
            try:
                pub = email.utils.parsedate_to_datetime(it.findtext("pubDate"))
                if pub.tzinfo is None:
                    pub = pub.replace(tzinfo=dt.timezone.utc)
            except (TypeError, ValueError):
                pub = None
        items.append({"title": title, "url": link, "source": source, "published_at": pub})
    return items


def team_matcher(db):
    """Associa una notizia alla squadra citata nel titolo (nome completo o parola distintiva)."""
    teams = db.q("SELECT id, name FROM teams WHERE NOT is_national")
    pats = []
    for t in teams:
        name = t["name"] or ""
        if len(norm_name(name)) < 4:
            continue
        pats.append((re.compile(r"\b" + re.escape(name) + r"\b", re.I), int(t["id"])))
    def match(title: str) -> int | None:
        for pat, tid in pats:
            if pat.search(title):
                return tid
        return None
    return match


def fetch_news(db, session: requests.Session | None = None, days: int = 14) -> int:
    session = session or requests.Session()
    match = team_matcher(db)
    n = 0
    for category, queries in CATEGORIES.items():
        for q in queries:
            url = FEED.format(q=quote_plus(f"{q} when:{days}d"))
            try:
                r = session.get(url, timeout=30, headers={"User-Agent": "Mozilla/5.0 (samurai-db personal)"})
                r.raise_for_status()
                items = parse_rss(r.text)
            except Exception as e:  # una fonte che non risponde non deve fermare il resto
                log.warning("news %s: %s", q, e)
                continue
            for it in items:
                db.exec("""INSERT INTO news(category, title, url, source, published_at, language, team_id)
                           VALUES (%s,%s,%s,%s,%s,'en',%s) ON CONFLICT (url) DO NOTHING""",
                        (category, it["title"], it["url"], it["source"], it["published_at"], match(it["title"])))
                n += 1
    db.exec("DELETE FROM news WHERE COALESCE(published_at, fetched_at) < now() - interval '90 days'")
    db.commit()
    return n
