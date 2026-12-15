"""Date checks for the weekly newsletter. No LLM is involved in anything here.

Two gates, both in code:
  verify_items()  before writing: keep only articles whose own page or address gives a
                  publication date inside the coverage week. The search engine's date can only
                  rule an article out, never in: it is often the date of the last update, and
                  stock-quote and category pages are "updated" every day.
  enforce()       after writing: every story must link to a verified article, one story per
                  article. Other stories are removed, and the printed dates are overwritten with
                  the verified ones.
"""
import json
import re
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime
from email.utils import parsedate_to_datetime
from urllib.parse import urlsplit

import requests
from bs4 import BeautifulSoup

USER_AGENT = "SEA-India-Manufacturing-Watch/1.0 (publication date check)"
PAGE_TIMEOUT = 12
PAGE_MAX_BYTES = 3_000_000

STORY = ".card, .g-card, .s-card, .p-card"
SOURCE_LINE = ".src, .g-src, .s-src, .p-src"


# ── reading dates ─────────────────────────────────────────────────────────────
def parse_date(raw) -> date | None:
    """Read a publication date. Returns None when the text is missing or ambiguous."""
    if not isinstance(raw, str) or not raw.strip() or raw.strip().lower() == "n/d":
        return None
    raw = raw.strip()
    # 2026-12-11, 2026-12-11T16:10:13+09:00, 2026-12-11 16:10
    m = re.match(r"(\d{4})-(\d{2})-(\d{2})(?!\d)", raw)
    if m:
        try:
            return date(*map(int, m.groups()))
        except ValueError:
            return None
    # Thu, 08 May 2025 08:26:39 GMT  (the format Tavily sends)
    try:
        return parsedate_to_datetime(raw).date()
    except (TypeError, ValueError, IndexError):
        pass
    for pattern in ("%d %b %Y", "%d %B %Y", "%B %d, %Y", "%b %d, %Y", "%Y/%m/%d"):
        try:
            return datetime.strptime(raw, pattern).date()
        except ValueError:
            continue
    return None   # includes 12/10/2026, which could be either 12 October or 10 December


def url_date(url: str) -> date | None:
    """A full date in the address, e.g. /2026/12/11/ or /2026-12-11-some-title."""
    path = urlsplit(url).path
    m = (re.search(r"/(20\d{2})/(\d{1,2})/(\d{1,2})(?:/|$)", path)
         or re.search(r"(?<!\d)(20\d{2})-(\d{2})-(\d{2})(?!\d)", path))
    if not m:
        return None
    try:
        return date(*map(int, m.groups()))
    except ValueError:
        return None


def _jsonld_dates(node) -> list[date]:
    """datePublished of article and page objects, at any depth of a JSON-LD block."""
    found = []
    if isinstance(node, list):
        for n in node:
            found += _jsonld_dates(n)
    elif isinstance(node, dict):
        kinds = node.get("@type") or ""
        kinds = " ".join(map(str, kinds)) if isinstance(kinds, list) else str(kinds)
        if re.search(r"Article|Posting|Report|WebPage", kinds):
            found.append(parse_date(node.get("datePublished")))
        for key in ("@graph", "mainEntity"):
            if key in node:
                found += _jsonld_dates(node[key])
    return [d for d in found if d]


def page_date(html: str) -> date | None:
    """The article's own publication date. Earliest wins, so an update cannot hide an old story."""
    soup = BeautifulSoup(html, "html.parser")
    found = []
    for tag in soup.find_all("meta"):
        key = (tag.get("property") or tag.get("name") or tag.get("itemprop") or "").lower()
        if key in {"article:published_time", "og:article:published_time", "datepublished",
                   "pubdate", "publishdate", "publish-date", "publish_date", "parsely-pub-date",
                   "dc.date.issued", "dcterms.created", "date"}:
            found.append(parse_date(tag.get("content")))
    for tag in soup.find_all("script", type=re.compile("ld\\+json", re.I)):
        try:
            found += _jsonld_dates(json.loads(tag.string or "", strict=False))
        except (ValueError, TypeError):
            continue
    found = [d for d in found if d]
    return min(found) if found else None


def fetch_page_date(url: str) -> date | None:
    """Open the article and read its date. None when the site refuses or shows no date."""
    if urlsplit(url).scheme not in ("http", "https"):
        return None
    try:
        with requests.get(url, timeout=PAGE_TIMEOUT, stream=True,
                          headers={"User-Agent": USER_AGENT}) as r:
            if r.status_code != 200 or "html" not in r.headers.get("Content-Type", ""):
                return None
            data = b""
            for chunk in r.iter_content(65536):
                data += chunk
                if len(data) >= PAGE_MAX_BYTES:
                    break
        return page_date(data.decode(r.encoding or "utf-8", errors="replace"))
    except (requests.RequestException, LookupError, ValueError):
        return None


# ── gate 1: search results ────────────────────────────────────────────────────
def norm_url(url: str) -> str:
    """Same article, same key: ignores http/https, www, query tracking and a final slash."""
    p = urlsplit((url or "").strip())
    host = p.netloc.lower().removeprefix("www.")
    query = "&".join(q for q in p.query.split("&")
                     if q and not re.match(r"(utm_|fbclid|gclid)", q, re.I))
    return f"{host}{p.path.rstrip('/')}" + (f"?{query}" if query else "")


def verify_items(items: list[dict], start: date, end: date, fetch=fetch_page_date, log=None):
    """Split search results into (kept, dropped).

    Kept items gain "date" (the verified date) and "date_from" (article page or address).
    Dropped items gain "reason". Each article is checked and kept once, however many searches
    returned it.
    """
    unique: dict[str, dict] = {}
    for it in items:
        if it.get("url"):
            unique.setdefault(norm_url(it["url"]), dict(it))

    # Only open pages the search engine does not already place outside the week.
    def outside(d):
        return d is not None and not (start <= d <= end)

    to_open = [it for it in unique.values()
               if not outside(parse_date(it.get("published"))) and not outside(url_date(it["url"]))]
    with ThreadPoolExecutor(max_workers=12) as pool:
        opened = dict(zip((norm_url(it["url"]) for it in to_open),
                          pool.map(lambda it: fetch(it["url"]), to_open)))

    kept, dropped = [], []
    for key, it in unique.items():
        own = [(d, src) for d, src in ((opened.get(key), "article page"),
                                       (url_date(it["url"]), "article address")) if d]
        hint = [(d, src) for d, src in ((parse_date(it.get("published")), "search engine"),) if d]
        bad = next(((d, src) for d, src in own + hint if outside(d)), None)
        if bad:
            it["reason"] = f"published {bad[0]:%d %b %Y} ({bad[1]})"
            dropped.append(it)
        elif not own:
            it["reason"] = "publication date not confirmed by the article"
            dropped.append(it)
        else:
            it["date"], it["date_from"] = own[0]
            kept.append(it)
    if log:
        for it in dropped:
            log.info(f"    dropped: {it['reason']}: {it['url'][:110]}")
    return kept, dropped


# ── gate 2: the written newsletter ────────────────────────────────────────────
_STOP = set("the and for with from into over its has have will been are was new says plans plan of in "
            "to on at by as an or be is it first second".split())


def _words(text: str) -> set[str]:
    return {w for w in re.findall(r"[a-z0-9]+", text.lower()) if len(w) > 1 and w not in _STOP}


def _best(text: str, stories: list[dict]) -> tuple[float, dict | None]:
    """The story that shares most of this line's words, and the share."""
    words = _words(text)
    if not words:
        return 0.0, None
    return max(((len(words & s["words"]) / len(words), s) for s in stories),
               key=lambda t: t[0], default=(0.0, None))


def _pretty(d: date) -> str:
    return f"{d.day} {d:%b %Y}"


def _set_date(line, when: date) -> None:
    """Replace whatever precedes the link in a source line with the verified date."""
    link = line.find("a")
    while link.parent is not line:
        link = link.parent
    for node in list(link.previous_siblings):
        node.extract()
    link.insert_before(f"{_pretty(when)} · ")


def enforce(body: str, verified: list[dict], log=None) -> tuple[str, int]:
    """Remove every story without a verified article. Returns (html, number of stories left)."""
    dates = {norm_url(it["url"]): it["date"] for it in verified}
    soup = BeautifulSoup(body, "html.parser")
    stories, removed = [], []

    # How well each headline matches the article it links to. A headline with nothing in common
    # was picked up from a sidebar; of several stories on one article, the best match stays.
    about = {norm_url(it["url"]): _words(it["title"] + " " + urlsplit(it["url"]).path)
             for it in verified if it.get("title")}
    best: dict[str, tuple[float, int]] = {}
    mismatch = set()
    for card in soup.select(STORY):
        head = card.find(["h3", "h4"])
        words = _words(head.get_text(" ")) if head else set()
        for a in card.select(", ".join(f"{s.strip()} a[href]" for s in SOURCE_LINE.split(","))):
            key = norm_url(a["href"])
            score = len(words & about.get(key, set())) / len(words) if words else 0
            if key in about and not score:
                mismatch.add(id(card))
            elif key not in best or score > best[key][0]:
                best[key] = (score, id(card))

    for card in soup.select(STORY):
        head = card.find(["h3", "h4"])
        title = head.get_text(" ", strip=True) if head else card.get_text(" ", strip=True)[:80]
        lines = [ln for ln in card.select(SOURCE_LINE) if ln.find("a", href=True)]
        links = [a["href"] for ln in lines for a in ln.find_all("a", href=True)]
        when = [dates.get(norm_url(u)) for u in links]
        why = ("no verified article behind it" if not links or not all(when) else
               "headline does not match the linked article" if id(card) in mismatch else
               "article already used by another story"
               if not any(best[norm_url(u)][1] == id(card) for u in links) else None)
        if why:
            removed.append({"title": title, "why": why, "words": _words(card.get_text(" "))})
            card.decompose()
            continue
        for ln in lines:
            _set_date(ln, max(dates[norm_url(a["href"])] for a in ln.find_all("a", href=True)))
        stories.append({"title": title, "words": _words(card.get_text(" ")), "date": max(when)})

    def supported(text, least):
        """True when a line describes a story that is still in, and not better a removed one."""
        score, story = _best(text, stories)
        gone = [r for r in removed if r["why"] != "article already used by another story"]
        return story if score >= least and score > _best(text, gone)[0] else None

    # top stories strip
    n = 0
    for item in soup.select(".hl-item"):
        if supported(item.select_one(".hl-text").get_text(" ") if item.select_one(".hl-text")
                     else item.get_text(" "), 0.5):
            n += 1
            if item.select_one(".hl-num"):
                item.select_one(".hl-num").string = str(n)
        else:
            item.decompose()
    for strip in soup.select(".highlights"):
        if not strip.select(".hl-text"):
            strip.decompose()

    # policy table and source index: rows must describe a story that is still in
    for table, topic_col in [(t, None) for t in soup.select("table.ptable")] + \
                            [(t, 2) for t in soup.select("table.itable")]:
        n = 0
        for row in table.find_all("tr"):
            cells = row.find_all("td")
            if not cells:
                continue
            if topic_col is not None and len(cells) > topic_col:
                story = supported(cells[topic_col].get_text(" "), 0.5)
            else:
                story = supported(" ".join(c.get_text(" ") for c in cells[:2]), 0.5)
            if not story:
                row.decompose()
                continue
            n += 1
            if topic_col is not None:
                cells[0].string = str(n)
                cells[-1].string = _pretty(story["date"])
        if not n:
            table.decompose()

    # headings with nothing left under them
    for wrap in soup.select(".global-wrap, .supply-wrap, .policy-wrap"):
        if not wrap.select(f"{STORY}, table"):
            wrap.decompose()
    for rule in soup.select(".section-rule"):
        nxt = rule.find_next(lambda t: t.name == "table" or
                             set(t.get("class") or []) & {"card", "g-card", "s-card", "p-card",
                                                          "section-rule", "src-index"})
        inside = rule.select_one(STORY)
        if not inside and (nxt is None or "card" not in (nxt.get("class") or [])):
            rule.decompose()

    if log:
        for r in removed:
            log.warning(f"    removed, {r['why']}: {r['title'][:100]}")
        log.info(f"✓ Date check: {len(stories)} stories kept, {len(removed)} removed")
    return str(soup), len(stories)
