"""Update data/events.json — REAL Cape Cod events scraped from public sources.

Deterministic, no API key required. Aggregates a rolling ~3-week window of
dated events from three kinds of source, each handled by one parser:

  1. ChamberMaster / GrowthZone chambers (9 town chambers, Cape-wide)
     -> stable DOM: .gz-events-card / .gz-card-date / .gz-events-card-title
  2. "The Events Calendar" (Tribe) REST API  -> clean JSON, e.g. Payomet
  3. schema.org Event JSON-LD on a calendar page -> e.g. Heritage Museums

Each event is normalised to the app's event-card shape, geocoded to its town,
de-duplicated, filtered to the upcoming window, and written to data/events.json.

No Facebook/Instagram (blocked + ToS). Social-only venues are intentionally
omitted. Add sources to SOURCES below — every new venue widens the net.

Run:  python scripts/update_events.py
"""
from __future__ import annotations

import html
import re
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import requests
from bs4 import BeautifulSoup

sys.path.insert(0, str(Path(__file__).parent))
from lib.io import now_iso, safe_write

OUT = Path(__file__).parent.parent / "data" / "events.json"

WINDOW_DAYS = 45          # how far ahead to look (covers holiday planning ~6 weeks out)
PER_SOURCE_CAP = 40       # don't let one source flood the feed
TOTAL_CAP = 400
# Full browser-like headers, not just a UA: SiteGround/Shield bot-walls (Cape Cod
# Beer, Highfield Hall — Aug 2026) serve a captcha to requests missing
# Accept/Accept-Language, but pass the same request when they're present.
UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                    "(KHTML, like Gecko) Chrome/124 Safari/537.36",
      "Accept": "text/html,application/xhtml+xml,application/json;q=0.9,*/*;q=0.8",
      "Accept-Language": "en-US,en;q=0.9"}
TIMEOUT = 25

# ---- Cape Cod town / village coordinates (for geolocating cards) -------------
TOWN_COORDS = {
    "Provincetown": (42.0587, -70.1787), "Truro": (41.9979, -70.0492),
    "North Truro": (42.0392, -70.0900), "Wellfleet": (41.9362, -70.0331),
    "Eastham": (41.8300, -69.9740), "Orleans": (41.7901, -69.9873),
    "Brewster": (41.7601, -70.0819), "Harwich": (41.6863, -70.0780),
    "Harwich Port": (41.6709, -70.0772), "West Harwich": (41.6770, -70.1050),
    "Chatham": (41.6815, -69.9597), "Dennis": (41.7353, -70.1936),
    "East Dennis": (41.7486, -70.1597), "Dennisport": (41.6553, -70.1331),
    "West Dennis": (41.6620, -70.1700), "South Dennis": (41.6900, -70.1500),
    "Yarmouth": (41.7038, -70.2286), "Yarmouth Port": (41.7038, -70.2419),
    "South Yarmouth": (41.6680, -70.1770), "West Yarmouth": (41.6510, -70.2400),
    "Hyannis": (41.6520, -70.2828), "Barnstable": (41.7003, -70.2995),
    "West Barnstable": (41.7000, -70.3700), "Centerville": (41.6481, -70.3447),
    "Osterville": (41.6281, -70.3858), "Cotuit": (41.6151, -70.4361),
    "Marstons Mills": (41.6590, -70.4150), "Mashpee": (41.6481, -70.4822),
    "Sandwich": (41.7590, -70.4940), "East Sandwich": (41.7400, -70.4500),
    "Falmouth": (41.5515, -70.6148), "West Falmouth": (41.6040, -70.6370),
    "North Falmouth": (41.6460, -70.6180), "Woods Hole": (41.5246, -70.6731),
    "East Falmouth": (41.5760, -70.5530), "Bourne": (41.7412, -70.5990),
    "Buzzards Bay": (41.7456, -70.6181), "Cataumet": (41.6700, -70.6200),
}
DEFAULT_COORD = (41.668, -70.250)  # Mid-Cape
TOWN_ALIASES = {"Dennis Port": "Dennisport", "Yarmouthport": "Yarmouth Port",
                "So. Yarmouth": "South Yarmouth", "W. Yarmouth": "West Yarmouth",
                "W. Dennis": "West Dennis", "E. Dennis": "East Dennis",
                "E. Sandwich": "East Sandwich", "Wellfleet Center": "Wellfleet"}
_TOWN_NAMES = sorted(list(TOWN_COORDS) + list(TOWN_ALIASES), key=len, reverse=True)

def town_in(text: str) -> str | None:
    """The most specific Cape town/village named in an address or venue string."""
    t = (text or "").replace("\\,", ",")
    # Prefer the town written right before ", MA" / the ZIP ("…Falmouth Rd, Hyannis, MA").
    m = re.search(r"([A-Za-z. ]+?)\s*,?\s*(?:MA|Mass\.?|Massachusetts)\b", t)
    if m:
        cand = m.group(1).strip().split(",")[-1].strip()
        for name in _TOWN_NAMES:
            if cand.lower() == name.lower():
                return TOWN_ALIASES.get(name, name)
    for name in _TOWN_NAMES:
        if re.search(r"(?<![A-Za-z])" + re.escape(name) + r"(?![A-Za-z])", t, re.I):
            return TOWN_ALIASES.get(name, name)
    return None

# ---- Sources ----------------------------------------------------------------
# kind: "chambermaster" (base list URL), "tribe" (wp-json api URL), "jsonld" (page URL)
CHAMBERS = [
    ("Provincetown", "https://ptownchamber.com/calendar-of-events/", "custom_ptown"),
    ("Eastham",   "https://members.easthamchamber.com/events",        "chambermaster"),
    ("Orleans",   "https://members.orleanscapecod.org/events",        "chambermaster"),
    ("Brewster",  "https://members.brewster-capecod.com/events",      "chambermaster"),
    ("Chatham",   "https://business.chathaminfo.com/events",          "chambermaster"),
    ("Harwich",   "https://business.harwichcc.com/events",            "chambermaster"),
    ("Dennis",    "https://business.dennischamber.com/calendar",       "chambermaster"),
    ("Yarmouth",  "https://business.yarmouthcapecod.com/events",      "chambermaster"),
    ("Hyannis",   "https://business.hyannis.com/events",              "chambermaster"),
    ("Mashpee",   "https://business.mashpeechamber.com/events",       "chambermaster"),
    ("Bourne",    "https://www.capecodcanalchamber.org/all-events/",  "custom_canal"),
    # NOTE (Jul 2026): Falmouth / Sandwich / Wellfleet / Truro chambers were tried
    # here but none expose machine-readable events — Falmouth's ChamberMaster host
    # (web.falmouthchamber.com) fails the TLS handshake, Sandwich is a static
    # brochure site, and Wellfleet + Truro sit behind a 429 bot-wall. They only
    # produced log-spam and zero events, so they're intentionally omitted. The
    # Outer Cape is still covered by Provincetown/Eastham/Orleans/Brewster.
    # NOTE (Dec 2026): every ChamberMaster chamber above has returned 0 events on every
    # run since at least Sept. In a browser these pages now show a Cloudflare "Just a
    # moment…" check, which the runner can't pass. fetch() now logs the HTTP status so
    # the run log shows it. Town libraries + ArtsCapeCod (VENUES) fill the gap.
]
# Full organization names for crediting each listing ("via …" on every event card).
CREDIT = {
    "Provincetown": "Provincetown Chamber of Commerce",
    "Eastham": "Eastham Chamber of Commerce",
    "Orleans": "Orleans Chamber of Commerce",
    "Brewster": "Brewster Chamber of Commerce",
    "Chatham": "Chatham Chamber of Commerce",
    "Harwich": "Harwich Chamber of Commerce",
    "Dennis": "Dennis Chamber of Commerce",
    "Yarmouth": "Yarmouth Chamber of Commerce",
    "Hyannis": "Hyannis Area Chamber of Commerce",
    "Mashpee": "Mashpee Chamber of Commerce",
    "Bourne": "Cape Cod Canal Region Chamber of Commerce",
    "Provincetown Events": "Ptownie.com",
    "Heritage Museums": "Heritage Museums & Gardens",
    "Highfield Hall": "Highfield Hall & Gardens",
    "Cape Cod Beer": "Cape Cod Beer",
    "Payomet": "Payomet Performing Arts Center",
    "Melody Tent": "Cape Cod Melody Tent",
    "Eldredge Library": "Eldredge Public Library",
    "Yarmouth Libraries": "Yarmouth Town Libraries",
    "Dennis Library": "Dennis Public Library",
    "Sandwich Library": "Sandwich Public Library",
    "Arts Foundation": "Arts Foundation of Cape Cod (ArtsCapeCod.org)",
}
VENUES = [
    # (display name, town, kind, url, venue_coord_override or None)
    ("Payomet",            "Truro",     "tribe",  "https://payomet.org/wp-json/tribe/events/v1/events", (42.0392, -70.0731)),
    ("Cape Cod Beer",      "Hyannis",   "tribe",  "https://capecodbeer.com/wp-json/tribe/events/v1/events", (41.6650, -70.2860)),
    ("Highfield Hall",     "Falmouth",  "tribe",  "https://highfieldhallandgardens.org/wp-json/tribe/events/v1/events", (41.5560, -70.6230)),
    ("Heritage Museums",   "Sandwich",  "jsonld", "https://heritagemuseumsandgardens.org/events-calendar/all-events/", (41.7560, -70.4980)),
    # aggregators + nightlife with clean structured feeds
    ("Provincetown Events","Provincetown","jsonld","https://ptownie.com/provincetown-calendar/", (42.0587, -70.1787)),
    ("Pier 37 Boathouse",  "Falmouth",  "jsonld", "https://www.falmouthpier37.com/events/category/live-music/", (41.5510, -70.6140)),
    ("Sundancers",         "West Dennis","ics",   "https://sundancerscapecod.com/entertainment/", (41.6620, -70.1700)),
    # Squarespace event collections (clean JSON via ?format=json). These read fine;
    # they simply have no upcoming events posted when the taprooms are quiet.
    ("Devil's Purse",      "South Dennis","squarespace","https://www.devilspurse.com/events", (41.6900, -70.1500)),
    ("Cape Cod Winery",    "Falmouth",  "squarespace","https://www.capecodwinery.com/events", (41.5760, -70.5530)),
    # Major venue (added Jul 2026). Melody Tent has no Tribe API, but each show's
    # detail page carries schema.org Event JSON-LD — parse_melody walks the listing
    # to those detail pages. (Cape Playhouse + WHAT were tried too but only expose
    # JS ticketing widgets — OvationTix/etix — with no server-side event feed, and
    # their multi-week theatre "runs" don't map to single-date cards; omitted.)
    ("Melody Tent",        "Hyannis",   "melody", "https://www.melodytent.org/events/", (41.6531, -70.2917)),
    # Dec 2026: town libraries + the Arts Foundation's Cape-wide calendar, to cover the
    # towns whose chamber calendars now sit behind a Cloudflare bot check (Chatham,
    # Dennis, Yarmouth, Hyannis…). Each has a machine-readable feed run by the
    # organizer itself. coord=None -> the town is read from each event's own address.
    ("Eldredge Library",   "Chatham",   "ics",    "https://eldredgelibrary.libcal.com/ical_subscribe.php?src=p&cid=21029", None),
    ("Yarmouth Libraries", "Yarmouth",  "ics",    "https://yarmouthlibraries.libcal.com/ical_subscribe.php?src=p&cid=20976", None),
    ("Dennis Library",     "Dennisport","tribe",  "https://dennispubliclibrary.org/wp-json/tribe/events/v1/events", None),
    ("Sandwich Library",   "Sandwich",  "assabet","https://sandwichpubliclibrary.assabetinteractive.com/calendar/", None),
    ("Arts Foundation",    "",          "ics",    "https://artscapecod.org/wp-json/apollo/v1/calendar/subscribe/all", None),
]
# Sources whose own photos aren't used: library and community listings often picture
# people (site rule: scenery photos only), so their cards fall back to the default art.
NO_IMAGES = {"Eldredge Library", "Yarmouth Libraries", "Dennis Library", "Sandwich Library",
             "Arts Foundation"}
# Per-source cap overrides (the Arts Foundation calendar spans the whole Cape).
SOURCE_CAP = {"Arts Foundation": 90}
# Same title from one source: keep the next few dates only (daily exhibitions and
# weekly storytimes would otherwise crowd out everything else).
MAX_REPEATS = 3
# Internal library business, not public events.
SKIP_TITLE = re.compile(
    r"\breserved\b|library closed|\bclosed\b.*(day|holiday)|^closed\b|board of|trustees|"
    r"friends (of .*)?meeting|annual meeting|\bcommission\b|\bcommittee\b|study room|"
    r"\besol\b|tech help|by appointment|\bcancel+ed\b|postponed|"
    r"reserve for staff|library is closed|libraries? closing|vacation week|"
    r"^virtual\b|\bvirtual:|zoom event|^zoom\b|\bonline only\b", re.I)

# Weekly farmers markets — fixed schedules, generated (not scraped) so they never
# silently vanish. (weekday: Mon=0) Verified for the 2026 season, Jul 2026.
# Orleans hours/locations re-verified Oct 2026 against the market's MarketSpread listings
# (summer: May 2–Nov 28, 19 Old Colony Way; winter: Dec 5–Apr 24, 5 Namskaket Rd).
# Optional 8th field = (credit name, source URL) so every market is credited to its organizer.
MARKETS = [
    # town, venue/address, weekday, start "HH:MM", end "HH:MM", (lat,lng), season (start,end) iso
    ("Falmouth",     "Marine Park, 180 Scranton Ave",       3, "11:00", "15:00", (41.5487, -70.6060), ("2026-05-21", "2026-10-15")),
    ("Orleans",      "19 Old Colony Way",                   5, "09:00", "12:00", (41.7900, -69.9900), ("2026-05-02", "2026-11-28"),
     ("Orleans Farmers Market", "https://www.orleansfarmersmarket.org")),
    ("Orleans",      "5 Namskaket Rd (winter market)",      5, "10:00", "12:00", (41.7900, -69.9900), ("2026-12-05", "2027-04-24"),
     ("Orleans Farmers Market", "https://www.orleansfarmersmarket.org")),
    ("Chatham",      "60 Meetinghouse Rd (Rte 137)",        1, "15:00", "18:00", (41.6960, -69.9740), ("2026-05-19", "2026-10-20")),
    ("Sandwich",     "Oakcrest Cove, 34 Quaker Mtghouse Rd",1, "09:00", "13:00", (41.7420, -70.4820), ("2026-06-09", "2026-10-13")),
    ("Wellfleet",    "The Grove, 200 Main St",              2, "08:00", "12:00", (41.9310, -70.0290), ("2026-06-03", "2026-09-30")),
    ("Provincetown", "Ryder St at Town Hall",               5, "09:00", "13:00", (42.0580, -70.1840), ("2026-05-16", "2026-10-31")),
]

def synth_markets(now, horizon) -> list[dict]:
    """Generate each market's occurrences inside the window as normal events."""
    from datetime import date as _date
    out = []
    from zoneinfo import ZoneInfo
    et = ZoneInfo("America/New_York")  # EDT/EST — the Orleans market runs year-round
    day = now.astimezone(et).date()
    while day <= horizon.astimezone(et).date():
        for m in MARKETS:
            town, venue, wd, t0, t1, (lat, lng), (s0, s1) = m[:7]
            credit_name, credit_url = (m[7] if len(m) > 7 else (f"{m[0]} Farmers Market", ""))
            if day.weekday() != wd:
                continue
            if not (_date.fromisoformat(s0) <= day <= _date.fromisoformat(s1)):
                continue
            hh, mm = map(int, t0.split(":"))
            start = datetime(day.year, day.month, day.day, hh, mm, tzinfo=et)
            if start < now - timedelta(hours=6):
                continue
            h0 = int(t0.split(':')[0]); h1 = int(t1.split(':')[0])
            fmt = lambda h: f"{(h-1)%12+1}:00 {'AM' if h<12 else 'PM'}"
            out.append({
                "id": f"market-{slugify(town)}-{day.isoformat()}",
                "category": "farmers_market", "tag": "🥕 FARMERS MARKET",
                "title": f"{town} Farmers Market",
                "venue": venue, "town": town, "lat": lat, "lng": lng,
                "time": f"{day.strftime('%a %b')} {day.day} · {fmt(h0)}–{fmt(h1)}",
                "start": start.isoformat(),
                "info": "Local produce, baked goods, flowers & more.",
                "price": "Free", "source": credit_name, "credit": credit_name, "source_url": credit_url,
                "img": None,
            })
        day += timedelta(days=1)
    return out

# ---- Category / tag inference -----------------------------------------------
CATEGORY_TAGS = [
    ("music",   "🎵 LIVE MUSIC",  ["concert", "live music", "band", "jazz", "acoustic", "dj", "symphony", "blues", "rock", "folk", "open mic", "songwriter", "orchestra"]),
    ("comedy",  "😂 COMEDY",       ["comedy", "comedian", "stand-up", "standup", "improv"]),
    ("theater", "🎭 THEATER",      ["theater", "theatre", "play", "musical", "stage", "drama", "cabaret", "opera"]),
    ("film",    "🎬 FILM",         ["film", "movie", "cinema", "screening", "drive-in"]),
    ("market",  "🥕 MARKET",       ["farmers market", "farmers' market", "market", "craft fair"]),
    ("art",     "🎨 ART",          ["gallery", "exhibit", "art ", "artist", "painting", "sculpture", "opening reception"]),
    ("family",  "👨‍👩‍👧 FAMILY",       ["story time", "children", "kids", "family", "puppet", "petting"]),
    ("food",    "🍴 FOOD & DRINK", ["tasting", "wine", "beer", "oyster", "dinner", "brunch", "food", "clambake", "happy hour", "brewery"]),
    ("festival","🎪 FESTIVAL",     ["festival", "parade", "fair", "celebration", "fireworks", "carnival"]),
    ("talk",    "🎙️ TALK",         ["lecture", "talk", "author", "reading", "presentation", "workshop", "history"]),
]

def categorize(text: str) -> tuple[str, str]:
    t = (text or "").lower()
    for cat, tag, kws in CATEGORY_TAGS:
        if any(k in t for k in kws):
            return cat, tag
    return "event", "📅 EVENT"


# ---- Date parsing -----------------------------------------------------------
MONTHS = {m: i for i, m in enumerate(
    ["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"], 1)}

def cm_build_date(mon_name: str, day: int, year=None):
    mon = MONTHS.get((mon_name or "")[:3].lower())
    if not mon:
        return None
    now = datetime.now(timezone.utc)
    if year is None:                       # infer: roll to next year if already well past
        year = now.year
        try:
            cand = datetime(year, mon, day, tzinfo=timezone.utc)
        except ValueError:
            return None
        if cand < now - timedelta(days=2):
            year += 1
    try:
        return datetime(year, mon, day, tzinfo=timezone.utc)
    except ValueError:
        return None

_CM_DATE = re.compile(
    r"(Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)[a-z]*\.?\s+(\d{1,2})(?:,?\s*(\d{4}))?", re.I)

def parse_chambermaster_date(s: str):
    """Parse 'Saturday Jun 6, 2026' OR 'FRI June 5' (year inferred)."""
    m = _CM_DATE.search(s or "")
    if not m:
        return None
    return cm_build_date(m.group(1), int(m.group(2)), int(m.group(3)) if m.group(3) else None)

# Cape Cod listings publish local clock times. A time with no offset is Eastern time, not UTC
# (treating it as UTC made a 5 PM event look like it started at noon and vanish early).
# Date-only values stay at midnight UTC, the app's "all-day" convention.
ET = __import__("zoneinfo").ZoneInfo("America/New_York")

def parse_iso(s: str):
    if not s:
        return None
    s = s.strip().replace("Z", "+00:00")
    has_clock = bool(re.search(r"\d[ T]\d{2}:\d{2}", s))
    for fmt in (None,):
        try:
            dt = datetime.fromisoformat(s)
            if dt.tzinfo:
                return dt
            return dt.replace(tzinfo=ET) if has_clock else dt.replace(tzinfo=timezone.utc)
        except ValueError:
            pass
    m = re.match(r"(\d{4})-(\d{2})-(\d{2})[ T](\d{2}):(\d{2})", s)
    if m:
        return datetime(*[int(x) for x in m.groups()], tzinfo=ET)
    m = re.match(r"(\d{4})-(\d{2})-(\d{2})", s)
    if m:
        return datetime(int(m.group(1)), int(m.group(2)), int(m.group(3)), tzinfo=timezone.utc)
    return None

def fmt_when(dt: datetime, has_time: bool) -> str:
    day = dt.strftime("%a %b ") + str(dt.day)
    if has_time:
        t = dt.strftime("%I:%M %p").lstrip("0")
        return f"{day} · {t}"
    return day


# ---- Parsers ----------------------------------------------------------------
def describe(r) -> str:
    """One-line summary of a response that didn't parse: status, type, and any bot-wall marker."""
    t = r.text[:3000]
    wall = next((w for w in ("sgcaptcha", "Just a moment", "cf-chl", "captcha", "Access Denied") if w in t), "")
    return f"HTTP {r.status_code} {r.headers.get('content-type', '')[:30]} {len(r.text)}B" + (f" [{wall}]" if wall else "")

def fetch(url: str):
    try:
        r = requests.get(url, headers=UA, timeout=TIMEOUT)
    except requests.RequestException as e:
        print(f"[hermes]   fetch failed {url.split('?')[0]}: {type(e).__name__}", file=sys.stderr)
        raise
    if not r.ok:
        # Chamber sites behind Cloudflare answer the runner with 403 "Just a moment…";
        # say so in the log instead of silently returning zero events.
        wall = " (bot check)" if ("Just a moment" in r.text[:3000] or "cf-chl" in r.text[:3000]) else ""
        print(f"[hermes]   HTTP {r.status_code}{wall} {url.split('?')[0]}", file=sys.stderr)
    r.raise_for_status()
    return r

def _cm_event(title, dt, town, url):
    return {"title": html.unescape(title), "start": dt, "has_time": False,
            "town": town, "venue": "", "price": "", "url": url, "img": None}

JUNK_TITLES = {"read more", "details", "more info", "view details", "buy tickets", "register"}

def parse_chambermaster(town: str, base: str) -> list[dict]:
    """Handles all three GrowthZone/ChamberMaster layouts seen on the Cape:
       A) .gz-events-card list   B) .gz-cards calendar grid   C) detail-link fallback."""
    out, seen = [], set()

    def add(title, dt, url):
        title = re.sub(r"\s+", " ", title).strip()
        if not title or len(title) < 4 or title.lower() in JUNK_TITLES or not dt:
            return
        key = (title.lower(), dt.date())
        if key in seen:
            return
        seen.add(key)
        out.append(_cm_event(title, dt, town, url))

    for url in (base, base.rstrip("/") + "/calendar", base.rstrip("/") + "/events"):
        try:
            soup = BeautifulSoup(fetch(url).text, "html.parser")
        except Exception:
            continue

        # Layout A — list view: .gz-events-card with .gz-card-date
        for c in soup.select(".gz-events-card"):
            t = c.select_one(".gz-events-card-title, .gz-card-title")
            d = c.select_one(".gz-card-date")
            link = c.select_one('a[href*="etails/"]')
            if t and d:
                add(t.get_text(" ", strip=True), parse_chambermaster_date(d.get_text(" ", strip=True)),
                    link.get("href") if link else url)

        # Layout B — calendar grid: .gz-cards with .gz-card-month/.gz-card-dday
        if not out:
            yr = None
            hdr = soup.select_one(".gz-calendar-month-text")
            if hdr:
                ym = re.search(r"(\d{4})", hdr.get_text())
                yr = int(ym.group(1)) if ym else None
            for c in soup.select(".gz-cards .card, .gz-cards .gz-card"):
                t = c.select_one(".gz-card-title")
                mo = c.select_one(".gz-card-month")
                dd = c.select_one(".gz-card-dday")
                if not (t and mo and dd):
                    continue
                try:
                    day = int(re.sub(r"\D", "", dd.get_text()))
                except ValueError:
                    continue
                dt = cm_build_date(mo.get_text(strip=True), day, yr)
                link = c.select_one("a[href]")
                add(t.get_text(" ", strip=True), dt, link.get("href") if link else url)

        # Layout E — GrowthZone month-grid calendar (seen on Yarmouth, Aug 2026):
        # <td.gz-cal-days><div.gz-cal-day>DAYNUM <ul><li.gz-cal-event><a>Title
        # Month/year come from a header like "August 2026" elsewhere on the page.
        if not out:
            hdr = None
            for el in soup.select('[class*="date"], [class*="month"], h1, h2, h3'):
                hm = re.search(r"(Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)[a-z]*\s+(\d{4})",
                               el.get_text(" ", strip=True))
                if hm:
                    hdr = hm
                    break
            if hdr:
                mon = MONTHS.get(hdr.group(1)[:3].lower())
                yr = int(hdr.group(2))
                # active dates only — leading/trailing cells belong to other months
                for cell in soup.select(".gz-cal-day.gz-cal-activedate"):
                    dm = re.match(r"\s*(\d{1,2})", cell.get_text(" ", strip=True))
                    if not dm:
                        continue
                    try:
                        dt = datetime(yr, mon, int(dm.group(1)), tzinfo=timezone.utc)
                    except (ValueError, TypeError):
                        continue
                    for a in cell.select("li.gz-cal-event a[href]"):
                        add(a.get_text(" ", strip=True), dt, a.get("href"))

        # Layout D — legacy "mn-" ChamberMaster theme (date lives inside each .mn-listing)
        if not out:
            for item in soup.select(".mn-listing"):
                t = item.select_one(".mn-title")
                if not t:
                    continue
                dt = parse_chambermaster_date(item.get_text(" ", strip=True))
                link = item.select_one('a[href*="etails/"]') or item.select_one("a[href]")
                add(t.get_text(" ", strip=True), dt, link.get("href") if link else url)

        # Layout C — last-ditch fallback: detail links + nearest date (year optional)
        if not out:
            for a in soup.select('a[href*="etails/"]'):
                title = a.get_text(" ", strip=True)
                if not title or len(title) < 4 or title.lower() in JUNK_TITLES:
                    continue
                anc, dt = a, None
                for _ in range(5):
                    if anc.parent:
                        anc = anc.parent
                    de = anc.select_one(".gz-card-date") if hasattr(anc, "select_one") else None
                    if de:
                        dt = parse_chambermaster_date(de.get_text(" ", strip=True))
                        if dt:
                            break
                if not dt:
                    dt = parse_chambermaster_date(re.sub(r"\s+", " ", anc.get_text(" ", strip=True)))
                add(title, dt, a.get("href"))

        if out:
            break
    return out

def parse_tribe(name: str, town: str, api: str, coord) -> list[dict]:
    start = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    end = (datetime.now(timezone.utc) + timedelta(days=WINDOW_DAYS)).strftime("%Y-%m-%d")
    url = f"{api}?start_date={start}&end_date={end} 23:59:59&per_page=50"
    out = []
    try:
        r = fetch(url)
    except Exception:
        return out
    try:
        data = r.json()
    except Exception:
        print(f"[hermes]   {name}: not JSON — {describe(r)}", file=sys.stderr)
        return out
    for e in data.get("events", []):
        dt = parse_iso(e.get("start_date") or e.get("utc_start_date"))
        if not dt:
            continue
        v = e.get("venue") if isinstance(e.get("venue"), dict) else {}
        venue = v.get("venue", "")
        if venue.isupper():                              # "DENNIS PUBLIC" -> organizer's name
            venue = CREDIT.get(name, venue.title())
        ev_town = town_in(v.get("city", "")) or town
        cost = html.unescape((e.get("cost") or "").strip())
        img = None
        if isinstance(e.get("image"), dict):
            img = e["image"].get("url")
        out.append({
            "title": html.unescape(e.get("title", "").strip()),
            "start": dt, "has_time": True, "town": ev_town,
            "venue": html.unescape(venue) or name, "price": cost,
            "url": e.get("url", ""), "img": img,
        })
    return out

_EVENT_TYPES = ("Event", "TheaterEvent", "MusicEvent", "Festival", "ComedyEvent",
                "DanceEvent", "ScreeningEvent", "SocialEvent", "ExhibitionEvent")

def _jsonld_event_items(soup) -> list[dict]:
    """Yield every schema.org Event-ish dict embedded in a page's ld+json blocks."""
    import json
    out = []
    for tag in soup.find_all("script", type="application/ld+json"):
        try:
            data = json.loads(tag.string or "")
        except Exception:
            continue
        items = data if isinstance(data, list) else [data]
        flat = []
        for it in items:
            if isinstance(it, dict) and "@graph" in it:
                flat.extend(it["@graph"])
            else:
                flat.append(it)
        for it in flat:
            t = it.get("@type") if isinstance(it, dict) else None
            t = t[0] if isinstance(t, list) and t else t
            if isinstance(it, dict) and t in _EVENT_TYPES:
                out.append(it)
    return out

def _ld_event_to_row(it: dict, name: str, town: str) -> dict | None:
    dt = parse_iso(it.get("startDate"))
    if not dt:
        return None
    loc = it.get("location") or {}
    venue = loc.get("name", "") if isinstance(loc, dict) else ""
    img = it.get("image")
    if isinstance(img, list):
        img = img[0] if img else None
    if isinstance(img, dict):
        img = img.get("url")
    offers = it.get("offers") or {}
    if isinstance(offers, list):
        offers = offers[0] if offers else {}
    price = ""
    if isinstance(offers, dict) and offers.get("price"):
        price = f"${offers['price']}"
    return {
        "title": html.unescape((it.get("name") or "").strip()),
        "start": dt, "has_time": "T" in str(it.get("startDate", "")),
        "town": town, "venue": html.unescape(venue) or name, "price": price,
        "url": it.get("url", "") or "", "img": img,
    }

def parse_jsonld(name: str, town: str, page: str, coord) -> list[dict]:
    try:
        soup = BeautifulSoup(fetch(page).text, "html.parser")
    except Exception:
        return []
    rows = [_ld_event_to_row(it, name, town) for it in _jsonld_event_items(soup)]
    return [r for r in rows if r]

def parse_melody(name: str, town: str, listing: str, coord) -> list[dict]:
    """Melody Tent has no Tribe API, but each show's detail page carries an Event
    JSON-LD block. Walk the listing (a[href*="/event/"]) to those pages and read it."""
    host = "https://www.melodytent.org"
    seen, links = set(), []
    for lst in (listing, host + "/upcoming-events/"):
        try:
            soup = BeautifulSoup(fetch(lst).text, "html.parser")
        except Exception:
            continue
        for a in soup.select('a[href*="/event/"]'):
            h = a.get("href") or ""
            if h.startswith("/"):
                h = host + h
            if "/event/" in h and h not in seen:
                seen.add(h)
                links.append(h)
        if links:
            break
    out = []
    for h in links[:PER_SOURCE_CAP + 8]:
        try:
            ds = BeautifulSoup(fetch(h).text, "html.parser")
        except Exception:
            continue
        for it in _jsonld_event_items(ds):
            row = _ld_event_to_row(it, name, town)
            if row:
                if not row["url"]:
                    row["url"] = h
                out.append(row)
    return out

def parse_assabet(name: str, town: str, url: str, coord) -> list[dict]:
    """Assabet Interactive library calendars (many CLAMS libraries): each month page
    carries schema.org Event JSON-LD (date + doorTime). Read this month and next."""
    now = datetime.now(ET)
    nxt = (now.replace(day=1) + timedelta(days=32))
    pages = [url.rstrip("/") + f"/{d.year}-{d.strftime('%B').lower()}/" for d in (now, nxt)]
    out = []
    for page in pages:
        try:
            soup = BeautifulSoup(fetch(page).text, "html.parser")
        except Exception:
            continue
        for it in _jsonld_event_items(soup):
            sd = str(it.get("startDate") or "")
            door = str(it.get("doorTime") or "")
            if re.fullmatch(r"\d{4}-\d{2}-\d{2}", sd) and re.fullmatch(r"\d{2}:\d{2}(:\d{2})?", door):
                it = {**it, "startDate": f"{sd}T{door[:5]}:00"}
            row = _ld_event_to_row(it, name, town)
            if row:
                row["venue"] = CREDIT.get(name, name)   # JSON-LD "location" is a room name
                out.append(row)
    return out

def parse_ics(name: str, town: str, url: str, coord) -> list[dict]:
    """Parse an iCalendar feed (Squarespace ?format=ical / Tribe ?ical=1)."""
    text = ""
    sufs = ("",) if "?" in url or "/wp-json/" in url else ("?ical=1", "?format=ical", "")
    for suf in sufs:
        try:
            r = fetch(url + suf)
            if "BEGIN:VCALENDAR" in r.text[:400]:
                text = r.text
                break
            if len(sufs) == 1:
                print(f"[hermes]   {name}: not iCal — {describe(r)}", file=sys.stderr)
        except Exception:
            continue
    if "BEGIN:VEVENT" not in text:
        return []
    text = text.replace("\r\n ", "").replace("\n ", "")  # unfold wrapped lines
    out = []
    for block in text.split("BEGIN:VEVENT")[1:]:
        sm = re.search(r"\nSUMMARY[^:]*:(.+)", block)
        dm = re.search(r"\nDTSTART[^:]*:(\d{8})(?:T(\d{6})(Z)?)?", block)
        if not sm or not dm:
            continue
        d = dm.group(1)
        tm = dm.group(2)
        # "...Z" is UTC; TZID=… or floating times are local (Eastern) clock times.
        tz = timezone.utc if (dm.group(3) or not tm) else ET
        try:
            dt = datetime(int(d[:4]), int(d[4:6]), int(d[6:8]),
                          int(tm[:2]) if tm else 0, int(tm[2:4]) if tm else 0, tzinfo=tz)
        except ValueError:
            continue
        title = sm.group(1).strip().replace("\\,", ",").replace("\\;", ";").replace("\\n", " ")
        um = re.search(r"\nURL[^:]*:(\S+)", block)
        lm = re.search(r"\nLOCATION[^:]*:(.+)", block)
        loc = lm.group(1).strip().replace("\\,", ",") if lm else ""
        loc_town = town_in(loc)
        ev_town = loc_town or town
        if not ev_town:
            continue                       # Cape-wide feed: skip events with no Cape town
        venue = ""
        if loc_town:                       # "Leonard Room, South Yarmouth Library" -> the library
            parts = [x.strip() for x in loc.split(",") if x.strip() and not re.match(r"\d", x.strip())]
            named = [x for x in parts if re.search(r"Library|Museum|Center|Centre|Theat|Church|Gallery|Studio|Club", x)]
            venue = named[-1] if named else (parts[0] if parts and parts[0].lower() != loc_town.lower() else "")
        # else: a room inside the organizer's own building ("Forgeron Hall") -> organizer name
        out.append({"title": html.unescape(title), "start": dt, "has_time": bool(tm),
                    "town": ev_town, "venue": venue or CREDIT.get(name, name), "price": "",
                    "url": um.group(1).strip() if um else url, "img": None})
    return out

def parse_squarespace(name: str, town: str, url: str, coord) -> list[dict]:
    """Squarespace event collections expose clean JSON at <url>?format=json."""
    out = []
    try:
        r = requests.get(url + "?format=json",
                         headers={**UA, "Accept": "application/json"}, timeout=TIMEOUT)
        j = r.json()
    except Exception:
        return out
    host = url.split("/")[0] + "//" + url.split("/")[2]
    # Squarespace event collections in calendar view expose events under "upcoming"
    # (and "items" in list view). Merge both so we catch either layout.
    rows = (j.get("items") or []) + (j.get("upcoming") or [])
    for it in rows:
        sd = it.get("startDate") or (it.get("structuredContent") or {}).get("startDate")
        if not sd:
            continue
        try:
            dt = datetime.fromtimestamp(int(sd) / 1000, tz=timezone.utc)
        except Exception:
            continue
        title = html.unescape((it.get("title") or "").strip())
        if not title:
            continue
        u = it.get("fullUrl") or it.get("url") or ""
        if u.startswith("/"):
            u = host + u
        out.append({"title": title, "start": dt,
                    "has_time": not (dt.hour == 0 and dt.minute == 0),
                    "town": town, "venue": name, "price": "", "url": u, "img": None})
    return out

def parse_custom_ptown(town: str, url: str, *_a) -> list[dict]:
    """Provincetown Chamber: events link to /events/<slug>; dates in nearby text."""
    out = []
    try:
        soup = BeautifulSoup(fetch(url).text, "html.parser")
    except Exception:
        return out
    for a in soup.select('a[href*="/events/"]'):
        title = a.get_text(" ", strip=True)
        if not title or len(title) < 4:
            continue
        block = a
        for _ in range(3):
            if block.parent:
                block = block.parent
        txt = re.sub(r"\s+", " ", block.get_text(" ", strip=True))
        m = re.search(r"(Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)[a-z]*\.?\s+(\d{1,2})", txt)
        if not m:
            continue
        yr = datetime.now(timezone.utc).year
        try:
            dt = datetime(yr, MONTHS[m.group(1)[:3].lower()], int(m.group(2)), tzinfo=timezone.utc)
        except ValueError:
            continue
        if dt < datetime.now(timezone.utc) - timedelta(days=1):
            dt = dt.replace(year=yr + 1)
        out.append({"title": html.unescape(title), "start": dt, "has_time": False,
                    "town": town, "venue": "", "price": "", "url": a.get("href"), "img": None})
    return out

def parse_custom_canal(town: str, url: str, *_a) -> list[dict]:
    return parse_custom_ptown(town, url)  # same custom-HTML shape


# ---- Normalise + assemble ---------------------------------------------------
def slugify(s: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", s.lower()).strip("-")[:60]

_DATE_TAIL = re.compile(
    r"\s*(?:Sun|Mon|Tue|Wed|Thu|Fri|Sat)[a-z]*,?\s+"
    r"(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)[a-z]*\.?\s+\d{1,2}(?:,?\s*\d{4})?.*$",
    re.I)

def clean_title(t: str) -> str:
    t = _DATE_TAIL.sub("", t).strip(" -|·")
    return re.sub(r"\s+", " ", t)

CARRY_HOURS = 72

def _fresh(e: dict, now: datetime) -> bool:
    """Listing was confirmed at its source within CARRY_HOURS (seen_at set by this script)."""
    try:
        seen = datetime.fromisoformat(e["seen_at"].replace("Z", "+00:00"))
    except Exception:
        return False
    return now - seen <= timedelta(hours=CARRY_HOURS)

def main() -> None:
    now = datetime.now(timezone.utc)
    horizon = now + timedelta(days=WINDOW_DAYS)
    raw = []
    markets = synth_markets(now, horizon)
    print(f"[hermes] farmers markets -> {len(markets)} generated")

    # Some hosts (SiteGround) bot-check the runner on some runs and not others. Keep each
    # source's listings from its last good run for up to CARRY_HOURS so one bad run
    # doesn't empty that venue; anything not re-confirmed in that time drops off.
    prev_by_source: dict[str, list] = {}
    try:
        import json as _json
        for e in _json.loads(OUT.read_text(encoding="utf-8")).get("events", []):
            prev_by_source.setdefault(e.get("source", ""), []).append(e)
    except Exception:
        pass

    jobs = []
    for town, url, kind in CHAMBERS:
        jobs.append((kind, town, town, url, None))
    for name, town, kind, url, coord in VENUES:
        jobs.append((kind, name, town, url, coord))

    for kind, name, town, url, coord in jobs:
        try:
            if kind == "chambermaster":
                evs = parse_chambermaster(town, url)
            elif kind == "tribe":
                evs = parse_tribe(name, town, url, coord)
            elif kind == "jsonld":
                evs = parse_jsonld(name, town, url, coord)
            elif kind == "ics":
                evs = parse_ics(name, town, url, coord)
            elif kind == "assabet":
                evs = parse_assabet(name, town, url, coord)
            elif kind == "squarespace":
                evs = parse_squarespace(name, town, url, coord)
            elif kind == "melody":
                evs = parse_melody(name, town, url, coord)
            elif kind == "custom_ptown":
                evs = parse_custom_ptown(town, url)
            elif kind == "custom_canal":
                evs = parse_custom_canal(town, url)
            else:
                evs = []
        except Exception as e:
            print(f"[hermes] {name} failed: {e}", file=sys.stderr)
            evs = []
        kept = 0
        repeats: dict[str, int] = {}
        cap = SOURCE_CAP.get(name, PER_SOURCE_CAP)
        for e in sorted(evs, key=lambda x: x["start"]):
            if SKIP_TITLE.search(e.get("title", "")):
                continue
            dt = e["start"]
            if dt > horizon:
                continue
            if e.get("has_time", False):
                if dt < now - timedelta(hours=12):
                    continue
            elif dt.date() < now.astimezone(ET).date():
                # All-day listing: keep it through the end of its own date (ET), so today's
                # all-day events don't vanish from the feed early in the morning.
                continue
            town_name = e.get("town") or town
            lat, lng = TOWN_COORDS.get(town_name, coord or DEFAULT_COORD) if not coord else coord
            if e.get("town") and e["town"] in TOWN_COORDS:
                lat, lng = TOWN_COORDS[e["town"]]
            title = clean_title(e["title"])
            if not title or len(title) < 3:
                continue
            rk = title.lower()
            repeats[rk] = repeats.get(rk, 0) + 1
            if repeats[rk] > MAX_REPEATS:
                continue
            if e.get("has_time", False):
                dt = dt.astimezone(ET)                      # show and store the local clock time
            has_time = e.get("has_time", False) and not (dt.hour == 0 and dt.minute == 0)
            if not has_time:                                # all-day: midnight UTC of the listed date
                dt = datetime(dt.year, dt.month, dt.day, tzinfo=timezone.utc)
            cat, tag = categorize(f'{title} {e.get("venue","")}')
            raw.append({
                "id": slugify(f'{title}-{dt.strftime("%Y%m%d")}'),
                "tag": tag, "category": cat,
                "time": fmt_when(dt, has_time),
                "title": title,
                "venue": (e.get("venue") or "") if (e.get("venue") or "") != town_name else "",
                "town": town_name,
                "info": "", "price": e.get("price", "") or "",
                "lat": round(lat, 4), "lng": round(lng, 4),
                "img": None if name in NO_IMAGES else e.get("img"),
                "source": name, "credit": CREDIT.get(name, name), "source_url": e.get("url", ""),
                "start": dt.isoformat(),
                "seen_at": now_iso(),
            })
            kept += 1
            if kept >= cap:
                break
        if kept == 0 and name in prev_by_source:
            carried = [e for e in prev_by_source[name]
                       if _fresh(e, now) and now - timedelta(hours=12) <= datetime.fromisoformat(e["start"]) <= horizon]
            raw.extend(carried)
            if carried:
                print(f"[hermes] {name:16} -> 0 this run; kept {len(carried)} from the last good run", file=sys.stderr)
            continue
        print(f"[hermes] {name:16} -> {kept} events in window")

    raw.extend(markets)

    # de-dupe by id, sort by start, cap
    seen, events = set(), []
    for e in sorted(raw, key=lambda x: datetime.fromisoformat(x["start"])):
        if e["id"] in seen:
            continue
        seen.add(e["id"])
        events.append(e)
    events = events[:TOTAL_CAP]

    payload = {
        "version": "1.0", "updated_at": now_iso(),
        "window_days": WINDOW_DAYS, "count": len(events),
        "_hermes_note": "Real Cape Cod events scraped from chambers + venues. update_events.py",
        "events": events,
    }
    safe_write(OUT, payload, count_key="events", min_ratio=0.4)
    print(f"[hermes] wrote {len(events)} events to {OUT.name}")


if __name__ == "__main__":
    main()
