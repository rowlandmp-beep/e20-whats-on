"""Daily scraper for the E20 / Hackney Wick what's on app.
Each source is one function returning a list of events. To add a source, write a
function like sadlers() and add it to SOURCES at the bottom."""
import json, re, hashlib, datetime as dt
from pathlib import Path
from urllib.parse import urljoin
import requests
from bs4 import BeautifulSoup

ROOT = Path(__file__).parent
OUT = ROOT / "data" / "events.json"
DBG = ROOT / "debug"
TODAY = dt.date.today()
UA = {"User-Agent": "Mozilla/5.0 (personal family events app)"}
MONTHS = {m: i for i, m in enumerate("jan feb mar apr may jun jul aug sep oct nov dec".split(), 1)}
MON = r"(Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)[a-z]*"


def get(url):
    r = requests.get(url, headers=UA, timeout=30)
    r.raise_for_status()
    return r.text


def soup(html):
    return BeautifulSoup(html, "html.parser")


def dump(name, html):
    DBG.mkdir(exist_ok=True)
    (DBG / f"{name}.html").write_text(html[:400000], encoding="utf-8")


def mk(d, mon, y):
    m = MONTHS[mon[:3].lower()]
    if y:
        y = int(y)
        y = y + 2000 if y < 100 else y
    else:
        y = TODAY.year
        if dt.date(y, m, int(d)) < TODAY - dt.timedelta(days=60):
            y += 1
    return dt.date(y, m, int(d))


def parse_dates(text):
    """Returns (start, end) as dates, or (None, None). Handles 01/10/2026 - 31/12/2026,
    '13 December - 3 January 2027', '13 - 14 March 2026' and '16 December 2026'."""
    t = re.sub(r"[\u2013\u2014]", "-", text).replace("\u2019", "'")
    found = re.findall(r"(\d{2})/(\d{2})/(\d{4})", t)
    if found:
        ds = [dt.date(int(y), int(m), int(d)) for d, m, y in found]
        return ds[0], ds[-1]
    try:
        r = re.search(rf"(\d{{1,2}})(?:\s+{MON})?(?:\s+(\d{{2,4}}))?\s*-\s*(\d{{1,2}})\s+{MON}(?:\s+(\d{{2,4}}))?", t)
        if r:
            d1, m1, y1, d2, m2, y2 = r.groups()
            end = mk(d2, m2, y2)
            start = mk(d1, m1 or m2, y1 or y2)
            if start > end:
                start = start.replace(year=start.year - 1)
            return start, end
        s = re.search(rf"(\d{{1,2}})\s+{MON}(?:\s+(\d{{2,4}}))?", t)
        if s:
            d = mk(s.group(1), s.group(2), s.group(3))
            return d, d
    except ValueError:
        pass
    return None, None


CATS = [
    ("family", r"family|kids?\b|child|toddler|baby|teen|under[- ]?5|snowman|panto|story|freestyle|santa"),
    ("fitness", r"\brun|parkrun|5km|10km|swim|yoga|fitness|gym|cycl|velodrome|dance floor|class"),
    ("food", r"food|market|brunch|supper|dinner|tasting|brewery|beer|caf[eé]|pop-?up|feast|baking"),
    ("nightlife", r"\bdj\b|club night|\blate\b|rave|after ?party"),
    ("music", r"concert|live music|gig|band|choir|abba"),
]


def category(text, default="other"):
    t = text.lower()
    for name, pat in CATS:
        if re.search(pat, t):
            return name
    return default


def status_of(text):
    t = text.lower()
    if "sold out" in t:
        return "sold_out"
    if "tickets available soon" in t or "on sale soon" in t:
        return "soon"
    if "get tickets" in t or re.search(r"£\s?\d", t):
        return "on_sale"
    return None


def make_event(source, title, url, venue, text, start, end, default_cat="other"):
    price = re.search(r"£\s?\d+(?:\.\d\d)?", text)
    free = bool(re.search(r"\bfree\b", text, re.I)) and not price
    eid = hashlib.md5(f"{source}|{url}|{title}|{start}".encode()).hexdigest()[:12]
    return {
        "id": eid, "source": source, "title": title, "url": url, "venue": venue,
        "start": start.isoformat() if start else None,
        "end": end.isoformat() if end else None,
        "price": price.group(0) if price else None, "free": free,
        "status": status_of(text), "cat": category(title + " " + text, default_cat),
        "time": (lambda m: m.group(0) if m else None)(re.search(
            r"\b\d{1,2}(?:[:.]\d\d)?\s?(?:am|pm)(?:\s*-\s*\d{1,2}(?:[:.]\d\d)?\s?(?:am|pm))?", text, re.I)),
    }


def card(a, levels=4):
    """Text of the card an anchor sits in: climb until a date shows up or the text gets long."""
    node, text = a, a.get_text(" ", strip=True)
    for _ in range(levels):
        if node.parent is None:
            break
        node = node.parent
        text = node.get_text(" ", strip=True)
        if parse_dates(text)[0] or len(text) > 500:
            break
    return node, text.replace("\u2019", "'")


# ---------- sources ----------

def render(url, scrolls=4):
    """Load a page in a headless browser (for sites that fill their list with a script)."""
    from playwright.sync_api import sync_playwright
    with sync_playwright() as p:
        b = p.chromium.launch()
        pg = b.new_page()
        pg.goto(url, wait_until="networkidle", timeout=60000)
        for _ in range(scrolls):
            pg.mouse.wheel(0, 4000)
            pg.wait_for_timeout(800)
            for btn in pg.query_selector_all("text=/load more|show more/i"):
                try:
                    btn.click()
                    pg.wait_for_timeout(800)
                except Exception:
                    pass
        html = pg.content()
        b.close()
    return html


def page_event(source, url, s, venue, default_cat):
    """Read one event page: title from the heading, dates from the text just after it."""
    h1 = s.find("h1") or s.title
    title = h1.get_text(" ", strip=True) if h1 else ""
    if len(title) < 4:
        return None
    text = s.get_text(" ", strip=True).replace("\u2019", "'")
    i = text.find(title)
    win = text[i:i + 900] if i >= 0 else text[:900]
    m = re.search(r"(\d{2}/\d{2}/\d{4})(?:\s*-\s*(\d{2}/\d{2}/\d{4}))?", win[:400])
    try:
        if m:
            f = lambda x: dt.datetime.strptime(x, "%d/%m/%Y").date()
            start, end = f(m.group(1)), (f(m.group(2)) if m.group(2) else None)
        else:
            start, end = parse_dates(win[:350])
    except ValueError:
        return None
    if not start:
        return None  # not an event page (no date), so skip it
    return make_event(source, title, url, venue, win, start, end, default_cat)


def detail_adapter(source, listing_url, link_re, venue, default_cat="other", js=False, cap=100):
    """Open the listing page, follow every event link, and read the date from each event page.
    To add a venue: add one line to SOURCES at the bottom using this."""
    def run():
        html = render(listing_url) if js else get(listing_url)
        dump(source.replace(" ", "_"), html)
        links = {}
        for a in soup(html).find_all("a", href=True):
            u = urljoin(listing_url, a["href"]).split("#")[0]
            if re.search(link_re, u) and u.rstrip("/") != listing_url.rstrip("/"):
                links.setdefault(u, 1)
        out = {}
        for u in list(links)[:cap]:
            try:
                ev = page_event(source, u, soup(get(u)), venue, default_cat)
            except Exception:
                continue
            if ev:
                out[u] = ev
        return list(out.values())
    return run


def extras():
    """Hand-kept list for places that only post on Instagram or Facebook. Edit extra.json."""
    p = ROOT / "extra.json"
    out = []
    for x in (json.loads(p.read_text()) if p.exists() else []):
        start = dt.date.fromisoformat(x["date"])
        end = dt.date.fromisoformat(x["end"]) if x.get("end") else None
        out.append(make_event("Local extras", x["title"], x.get("url", ""), x.get("venue", ""),
                              x.get("notes", "") + " " + x["title"], start, end, x.get("category", "other")))
    return out


def vam():
    """V&A has a plain page per day; keep only the V&A East venues."""
    out = {}
    for i in range(21):
        d = TODAY + dt.timedelta(days=i)
        try:
            html = get(f"https://www.vam.ac.uk/whatson/{d:%Y/%m/%d}/day")
        except Exception:
            continue
        if i == 0:
            dump("vam", html)
        for a in soup(html).find_all("a", href=True):
            title = a.get_text(" ", strip=True)
            node, text = card(a, 3)
            if len(text) > 600 or "V&A East" not in text or len(title) < 4 or title.lower().startswith("v&a east"):
                continue
            if not re.search(r"free|£|sold out|tickets available soon|now open|on now", text, re.I):
                continue
            url = urljoin("https://www.vam.ac.uk", a["href"])
            ongoing = re.search(r"on now|now open|closes|until", text, re.I)
            venue = "V&A East Storehouse" if "Storehouse" in text else "V&A East Museum"
            ev = make_event("V&A East", title, url, venue, text, None if ongoing else d, None, "arts")
            out.setdefault(url, ev)
    return list(out.values())


def sadlers():
    """Sadler's Wells list pages, keeping only Sadler's Wells East (Stratford)."""
    out = {}
    for q in ["", "?month=1", "?month=2", "?month=3", "?month=4"]:
        try:
            html = get("https://www.sadlerswells.com/whats-on/list" + q)
        except Exception:
            continue
        if not q:
            dump("sadlers", html)
        for a in soup(html).select("a[href*='/whats-on/']"):
            node, text = card(a)
            if "Sadler's Wells East" not in text:
                continue
            h = node.find(["h2", "h3", "h4"])
            title = (h or a).get_text(" ", strip=True)
            if len(title) < 4 or title.lower() in ("get tickets", "more info", "all events"):
                continue
            url = urljoin("https://www.sadlerswells.com", a["href"])
            start, end = parse_dates(text)
            out.setdefault(url, make_event("Sadler's Wells East", title, url, "Sadler's Wells East", text, start, end, "arts"))
    return list(out.values())


OP = "https://www.queenelizabetholympicpark.co.uk"
SOURCES = {
    "Olympic Park": detail_adapter("Olympic Park", OP + "/whats-on",
                                   r"queenelizabetholympicpark\.co\.uk/(node/\d+|whats-on/|festival/)",
                                   "Queen Elizabeth Olympic Park", js=True, cap=120),
    "Stratford Cross": detail_adapter("Stratford Cross",
                                      "https://www.stratfordcross.co.uk/explore/discover-whats-here/whats-on",
                                      r"/discover-whats-here/whats-on/[^/]+/?$", "Stratford Cross", js=True),
    "V&A East": vam,
    "Sadler's Wells East": sadlers,
    "Local extras": extras,
}
ALLOW_EMPTY = {"Local extras"}


def main():
    prev = json.loads(OUT.read_text()) if OUT.exists() else {}
    old = {e["id"]: e for e in prev.get("events", [])}
    events, meta = [], {}
    for name, fn in SOURCES.items():
        err = None
        try:
            got = fn()
            if not got and name not in ALLOW_EMPTY:
                err = "no events found"
        except Exception as ex:
            got, err = [], str(ex)[:200]
        if not got and name not in ALLOW_EMPTY:  # keep last good data rather than wiping the source
            got = [e for e in old.values() if e["source"] == name]
        meta[name] = {"count": len(got), "error": err}
        events += got
    keep = []
    for e in events:
        e["first_seen"] = old.get(e["id"], {}).get("first_seen", TODAY.isoformat())
        last = e["end"] or e["start"]
        if last is None or last >= TODAY.isoformat():
            keep.append(e)
    OUT.parent.mkdir(exist_ok=True)
    OUT.write_text(json.dumps({
        "updated": TODAY.isoformat(),
        "baseline": prev.get("baseline") or TODAY.isoformat(),
        "sources": meta, "events": sorted(keep, key=lambda e: (e["start"] or "9", e["title"])),
    }, indent=1, ensure_ascii=False), encoding="utf-8")
    print(json.dumps(meta, indent=1))


if __name__ == "__main__":
    main()
