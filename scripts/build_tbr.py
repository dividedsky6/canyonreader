#!/usr/bin/env python3
"""Build books.json for Canyon Reader from Goodreads + StoryGraph.

Sources, all optional except that at least one must give books:
  data/goodreads_library_export.csv   Goodreads  > My Books > Import/Export
  data/storygraph_export.csv          StoryGraph > Manage Account > Export
  Goodreads shelf widget              the newest 100 books on the to-read,
                                      currently-reading and read shelves of
                                      GOODREADS_USER_ID (default 150078292), from
                                      the widget Goodreads offers for embedding.
                                      (Goodreads retired its RSS feeds in Oct 2026.)

What it does:
  * merges both services into one to-be-read list (matched on ISBN, then title)
  * drops anything marked read (or currently reading) on either service
  * adds shelf sections and bookseller notes from data/shelf-notes.json
  * with --enrich, looks each book up on Open Library (cover, pages, year,
    subjects, description) and remembers the answers in data/openlibrary-cache.json
  * with --enrich, checks whether each book is an audiobook on Audible (public
    catalog) and on Spotify (needs SPOTIFY_CLIENT_ID / SPOTIFY_CLIENT_SECRET),
    remembered in data/listen-cache.json

Writes books.json and sync-status.json. Only the standard library is used.
"""
import csv
import html
import json
import os
import re
import sys
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA = os.path.join(ROOT, "data")
GR_CSV = os.path.join(DATA, "goodreads_library_export.csv")
SG_CSV = os.path.join(DATA, "storygraph_export.csv")
NOTES = os.path.join(DATA, "shelf-notes.json")
OL_CACHE = os.path.join(DATA, "openlibrary-cache.json")
LISTEN_CACHE = os.path.join(DATA, "listen-cache.json")
SPOTIFY_SAVED = os.path.join(DATA, "spotify-saved.json")  # last good copy of the saved-audiobooks list
FIRST_SEEN = os.path.join(DATA, "goodreads-first-seen.json")  # stands in for "date added" on new books
DEFAULT_GR_USER = "150078292"
RECHECK_DAYS = 14
OUT = os.path.join(ROOT, "books.json")
STATUS = os.path.join(ROOT, "sync-status.json")
UA = "CanyonReader/1.0 (+https://github.com/dividedsky6/canyonreader)"


def now():
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


# ---------- normalising ----------

def isbn13(raw):
    s = re.sub(r"[^0-9Xx]", "", raw or "")
    if len(s) == 13 and s.startswith(("978", "979")):
        return s
    if len(s) == 10:
        core = "978" + s[:9]
        total = sum(int(d) * (1 if i % 2 == 0 else 3) for i, d in enumerate(core))
        return core + str((10 - total % 10) % 10)
    return ""


def fold(s):
    s = unicodedata.normalize("NFKD", s or "")
    return "".join(c for c in s if not unicodedata.combining(c)).lower()


def clean_title(t):
    t = re.sub(r"\s*\([^)]*#\s*\d+[^)]*\)\s*$", "", (t or "").strip())  # "(Philip Marlowe, #1)"
    t = re.sub(r"\s*\((?:Vintage Departures|Landmarks)\)", "", t)
    return re.sub(r"\s+", " ", t).strip()


def title_key(t):
    t = fold(clean_title(t))
    t = re.split(r"[:–—]| - ", t)[0]
    t = re.sub(r"[^a-z0-9 ]+", "", t.replace("&", " and "))
    t = re.sub(r"^(the|a|an) ", "", t.strip())
    return re.sub(r"\s+", "-", t.strip())


def clean_author(a):
    a = re.sub(r"\s+", " ", (a or "").replace("-", " ").strip())
    if a and a == a.lower():
        a = a.title()
    return a


def ymd(s):
    s = (s or "").strip()
    m = re.match(r"(\d{4})[/-](\d{2})[/-](\d{2})", s)
    return f"{m.group(1)}-{m.group(2)}-{m.group(3)}" if m else ""


def num(s):
    try:
        return int(float(str(s).strip()))
    except (TypeError, ValueError):
        return None


# ---------- readers ----------

def read_csv(path):
    if not os.path.exists(path):
        return []
    with open(path, encoding="utf-8-sig", newline="") as f:
        return [r for r in csv.DictReader(f) if any((v or "").strip() for v in r.values())]


def from_goodreads_csv():
    out = []
    for r in read_csv(GR_CSV):
        shelf = (r.get("Exclusive Shelf") or "").strip()
        orig = num(r.get("Original Publication Year"))
        pub = num(r.get("Year Published"))
        out.append({
            "src": "goodreads",
            "status": {"to-read": "to-read", "read": "read", "currently-reading": "reading"}.get(shelf, shelf),
            "title": clean_title(r.get("Title")),
            "author": clean_author(r.get("Author")),
            "isbn": isbn13(r.get("ISBN13")) or isbn13(r.get("ISBN")),
            "gr": (r.get("Book Id") or "").strip(),
            "pages": num(r.get("Number of Pages")),
            "year": orig if orig is not None else pub,
            "added": ymd(r.get("Date Added")),
            "rating": float(r.get("My Rating") or 0) or None,
            "binding": (r.get("Binding") or "").strip(),
        })
    return out


def from_storygraph_csv():
    out = []
    for r in read_csv(SG_CSV):
        authors = [a.strip() for a in (r.get("Authors") or "").split(",") if a.strip()]
        status = (r.get("Read Status") or "").strip()
        rating = r.get("Star Rating") or ""
        out.append({
            "src": "storygraph",
            "status": {"currently-reading": "reading", "did-not-finish": "dnf"}.get(status, status),
            "title": clean_title(r.get("Title")),
            "author": clean_author(authors[0] if authors else ""),
            "authors": authors,
            "isbn": isbn13(r.get("ISBN/UID")),
            "format": (r.get("Format") or "").strip(),
            "added": ymd(r.get("Date Added")),
            "rating": float(rating) if rating.strip() else None,
        })
    return out


def fetch(url, accept="*/*", headers=None, data=None):
    h = {"User-Agent": UA, "Accept": accept}
    h.update(headers or {})
    req = urllib.request.Request(url, headers=h, data=data)
    with urllib.request.urlopen(req, timeout=30) as r:
        return r.read().decode("utf-8", "replace")


WIDGET_CAP = 100  # the Goodreads shelf widget shows at most the 100 newest books on a shelf


def widget_url(user_id, shelf):
    q = urllib.parse.urlencode({
        "shelf": shelf, "num_books": str(WIDGET_CAP), "sort": "date_added", "order": "d",
        "show_author": "1", "show_cover": "1", "show_title": "1", "show_rating": "0",
        "show_review": "0", "show_tags": "0", "cover_size": "medium", "cover_position": "left",
        "widget_id": f"canyonreader_{shelf.replace('-', '_')}",
    })
    return f"https://www.goodreads.com/review/custom_widget/{user_id}?{q}"


def parse_widget(js, status):
    """The widget is a script that writes HTML into the page; pull the books out of it."""
    body = js.replace('\\"', '"').replace("\\/", "/").replace("\\n", "\n").replace("\\'", "'")
    out, seen = [], set()
    for chunk in re.split(r'class="gr_custom_each_container', body)[1:]:
        img = re.search(r'<img[^>]*src="([^"]+)"', chunk)
        m = re.search(r"/book/show/(\d+)", chunk) or (img and re.search(r"/(\d+)\.(?:_[^./]*_\.)?jpe?g", img.group(1)))
        gr = m.group(1) if m else ""
        t = re.search(r'gr_custom_title[^"]*"[^>]*>\s*<a[^>]*?(?:title="([^"]*)")?[^>]*>(.*?)</a>', chunk, re.S)
        title = html.unescape((t.group(1) or re.sub(r"<[^>]+>", "", t.group(2))) if t else "").strip()
        a = re.search(r'gr_custom_author[^"]*"[^>]*>.*?<a[^>]*>(.*?)</a>', chunk, re.S)
        author = html.unescape(re.sub(r"<[^>]+>", "", a.group(1))).strip() if a else ""
        cover = ""
        if img and "nophoto" not in img.group(1):
            cover = re.sub(r"\._S[XY]\d+_", "", img.group(1))
        ident = gr or title_key(title)
        if not title or ident in seen:
            continue
        seen.add(ident)
        out.append({"src": "goodreads", "status": status, "title": clean_title(title), "author": clean_author(author),
                    "isbn": "", "gr": gr, "pages": None, "year": None, "added": "", "rating": None, "cover": cover})
    return out


def from_goodreads_widget(user_id):
    """Newest 100 books on the to-read, currently-reading and read shelves, from Goodreads' embeddable widget."""
    out = []
    for shelf, status in (("to-read", "to-read"), ("currently-reading", "reading"), ("read", "read")):
        rows = parse_widget(fetch(widget_url(user_id, shelf), "text/javascript, */*"), status)
        if shelf == "to-read" and not rows:
            raise ValueError("the to-read widget came back empty (is the Goodreads profile visible to anyone?)")
        out.extend(rows)
        time.sleep(1)
    return out


# ---------- merging ----------

class Library:
    def __init__(self):
        self.books, self.by_isbn, self.by_title = [], {}, {}

    def find(self, e):
        if e["isbn"] and e["isbn"] in self.by_isbn:
            return self.by_isbn[e["isbn"]]
        return self.by_title.get(title_key(e["title"]))

    def add(self, e):
        b = self.find(e)
        if b is None:
            b = {"entries": []}
            self.books.append(b)
        b["entries"].append(e)
        if e["isbn"]:
            self.by_isbn.setdefault(e["isbn"], b)
        self.by_title.setdefault(title_key(e["title"]), b)
        return b


def first(entries, field, prefer="goodreads"):
    ordered = sorted(entries, key=lambda e: e["src"] != prefer)
    for e in ordered:
        v = e.get(field)
        if v not in (None, "", []):
            return v
    return None


def shorten(text, limit=240):
    text = re.sub(r"\s+", " ", text or "").strip()
    if len(text) <= limit:
        return text
    cut = text[:limit]
    stop = max(cut.rfind(". "), cut.rfind("! "), cut.rfind("? "))
    return (cut[: stop + 1] if stop > 80 else cut.rsplit(" ", 1)[0] + "…").strip()


# ---------- Open Library ----------

AUTO_SECTIONS = [
    ("Mystery & Crime", r"detective|mystery|crime|noir|murder|police"),
    ("Music", r"\bmusic|rock|musician|punk|jazz|bands?\b|concert"),
    ("Film & TV", r"motion picture|film|television|hollywood|broadcast|journalism|magazine|media"),
    ("Los Angeles", r"los angeles|california"),
    ("Sports", r"soccer|football|sport|basketball|baseball|athlet"),
    ("Ireland", r"ireland|irish"),
    ("History & Politics", r"\bhistory\b|politic|war\b|government"),
    ("Reportage & Travel", r"travel|description and travel|journalis"),
    ("Business & Media", r"business|economic|management|marketing|psycholog"),
    ("Drama", r"\bdrama\b|plays\b"),
    ("Sci-Fi & Strange", r"science fiction|fantasy|horror|dystopi"),
    ("Memoir & Lives", r"biography|autobiograph|memoir"),
    ("Art & Ideas", r"philosoph|ethics|rhetoric|art\b|criticism"),
    ("Fiction", r"\bfiction\b|novel"),
]


def ol_lookup(b, cache):
    key = b["key"]
    if key in cache and cache[key].get("v") == 2:
        return cache[key]
    hit, failed = {}, False
    fields = "key,title,author_name,first_publish_year,number_of_pages_median,cover_i,subject"
    queries = []
    if b.get("isbn"):
        queries.append({"isbn": b["isbn"]})
    queries.append({"title": re.split(r":", b["title"])[0], "author": b["author"]})
    for q in queries:
        q.update({"fields": fields, "limit": "1"})
        try:
            docs = json.loads(fetch("https://openlibrary.org/search.json?" + urllib.parse.urlencode(q), "application/json")).get("docs", [])
        except (urllib.error.URLError, ValueError, TimeoutError, OSError):
            docs, failed = [], True
        time.sleep(0.6)
        if docs:
            hit = docs[0]
            break
    if failed and not hit:
        return {}  # network trouble: try again next run
    rec = {"v": 2, "checked": now()}
    if hit:
        rec.update({
            "work": hit.get("key", ""),
            "cover_i": hit.get("cover_i"),
            "pages": hit.get("number_of_pages_median"),
            "year": hit.get("first_publish_year"),
            "subjects": [s for s in (hit.get("subject") or [])][:30],
        })
        if rec["work"]:
            try:
                w = json.loads(fetch(f"https://openlibrary.org{rec['work']}.json", "application/json"))
                d = w.get("description")
                d = d.get("value") if isinstance(d, dict) else d
                rec["desc"] = shorten(re.sub(r"\(\[source\].*$|-{3,}.*$", "", d or "", flags=re.S), 600)
            except (urllib.error.URLError, ValueError, TimeoutError, OSError):
                pass
            time.sleep(0.6)
    cache[key] = rec
    return rec


# ---------- Audible & Spotify ----------

def surname(name):
    parts = re.sub(r"[^a-z ]", " ", fold(name)).split()
    parts = [p for p in parts if p not in ("jr", "sr", "ii", "iii")]
    return parts[-1] if parts else ""


def same_book(book, title, authors):
    tk, bk = title_key(title), book["key"]
    if not (tk == bk or tk.startswith(bk + "-") or bk.startswith(tk + "-")):
        return False
    want = surname(book["author"])
    return not want or any(want in fold(a) for a in authors)


BAD_AUDIBLE = re.compile(r"summary|study guide|analysis of|sparknotes|book review", re.I)


def audible_lookup(book):
    q = {"keywords": re.split(r":", book["title"])[0], "author": book["author"], "num_results": "10",
         "products_sort_by": "Relevance", "response_groups": "contributors,product_attrs,product_desc"}
    data = json.loads(fetch("https://api.audible.com/1.0/catalog/products?" + urllib.parse.urlencode(q), "application/json"))
    for p in data.get("products", []):
        authors = [a.get("name", "") for a in p.get("authors") or []]
        title = p.get("title", "")
        if BAD_AUDIBLE.search(title + " " + (p.get("subtitle") or "")):
            continue
        if same_book(book, title, authors) and p.get("asin"):
            out = {"url": f"https://www.audible.com/pd/{p['asin']}"}
            if p.get("runtime_length_min"):
                out["mins"] = int(p["runtime_length_min"])
            narr = [n.get("name") for n in p.get("narrators") or [] if n.get("name")]
            if narr:
                out["narrator"] = narr[0]
            return out
    return None


class Spotify:
    def __init__(self):
        self.id = os.environ.get("SPOTIFY_CLIENT_ID", "").strip()
        self.secret = os.environ.get("SPOTIFY_CLIENT_SECRET", "").strip()
        self.token = None

    @property
    def on(self):
        return bool(self.id and self.secret)

    def auth(self):
        import base64
        basic = base64.b64encode(f"{self.id}:{self.secret}".encode()).decode()
        body = urllib.parse.urlencode({"grant_type": "client_credentials"}).encode()
        r = json.loads(fetch("https://accounts.spotify.com/api/token", "application/json",
                             {"Authorization": f"Basic {basic}", "Content-Type": "application/x-www-form-urlencoded"}, body))
        self.token = r["access_token"]

    def lookup(self, book):
        if not self.token:
            self.auth()
        q = f"{re.split(r':', book['title'])[0]} {book['author']}"
        url = "https://api.spotify.com/v1/search?" + urllib.parse.urlencode({"q": q, "type": "audiobook", "market": "US", "limit": "10"})
        data = json.loads(fetch(url, "application/json", {"Authorization": f"Bearer {self.token}"}))
        for it in ((data.get("audiobooks") or {}).get("items") or []):
            if not it:
                continue
            authors = [a.get("name", "") for a in it.get("authors") or []]
            if same_book(book, it.get("name", ""), authors):
                return {"url": (it.get("external_urls") or {}).get("spotify") or f"https://open.spotify.com/show/{it.get('id')}"}
        return None

    # --- your own library (needs the one-time sign-in from spotify.html) ---
    def user_token(self):
        import base64
        refresh = os.environ.get("SPOTIFY_REFRESH_TOKEN", "").strip()
        basic = base64.b64encode(f"{self.id}:{self.secret}".encode()).decode()
        body = urllib.parse.urlencode({"grant_type": "refresh_token", "refresh_token": refresh}).encode()
        r = json.loads(fetch("https://accounts.spotify.com/api/token", "application/json",
                             {"Authorization": f"Basic {basic}", "Content-Type": "application/x-www-form-urlencoded"}, body))
        if r.get("refresh_token") and r["refresh_token"] != refresh:
            print("Spotify issued a new refresh token; if the sync starts failing, sign in again on spotify.html.", file=sys.stderr)
        return r["access_token"]

    def saved_audiobooks(self):
        token, out = self.user_token(), []
        url = "https://api.spotify.com/v1/me/audiobooks?limit=50&offset=0"
        while url and len(out) < 2000:
            data = json.loads(fetch(url, "application/json", {"Authorization": f"Bearer {token}"}))
            for item in data.get("items") or []:
                ab = (item or {}).get("audiobook") or item or {}
                if not ab.get("name"):
                    continue
                title = tidy_audiobook_title(ab["name"])
                imgs = sorted(ab.get("images") or [], key=lambda i: -(i.get("width") or 0))
                raw = ab.get("html_description") or ""
                # drop the credits paragraphs Spotify puts first
                raw = re.sub(r"<p>\s*(?:Author|Narrator)\(s\):.*?</p>", " ", raw, flags=re.I | re.S)
                desc = re.sub(r"<[^>]+>", " ", html.unescape(raw or ab.get("description") or ""))
                desc = strip_credits(desc, [a.get("name", "") for a in ab.get("authors") or []],
                                     [n.get("name", "") for n in ab.get("narrators") or []])
                out.append({
                    "id": ab.get("id", ""), "title": title,
                    "author": ", ".join(a.get("name", "") for a in ab.get("authors") or []).split(",")[0].strip(),
                    "url": (ab.get("external_urls") or {}).get("spotify") or f"https://open.spotify.com/show/{ab.get('id')}",
                    "cover": imgs[0]["url"] if imgs else "", "desc": re.sub(r"\s+", " ", desc).strip()[:900],
                    "added": ymd(item.get("added_at") or "") if isinstance(item, dict) else "",
                })
            url = data.get("next")
        return out


def tidy_audiobook_title(t):
    """Audiobook listings carry edition clutter the printed book doesn't."""
    t = re.sub(r"\s*[\(\[][^\)\]]*(?:abridged|edition|book club|classics)[^\)\]]*[\)\]]", "", t, flags=re.I)
    t = re.sub(r":\s*(?:penguin|oxford|vintage|modern library)[^:]*classics.*$", "", t, flags=re.I)
    t = re.sub(r"\s+-\s+.*$", "", t)                      # "Rhetoric: ... - A Modern Translation - ..."
    t = re.sub(r":\s*a\s+novel\s*$", "", t, flags=re.I)
    if t.lower().startswith("rhetoric:"):
        t = "Rhetoric"
    return re.sub(r"\s+", " ", t).strip()


def strip_credits(text, authors, narrators):
    """Spotify descriptions open "Author(s): A, B Narrator(s): C ..." with the same names it lists."""
    t = re.sub(r"\s+", " ", text or "").strip()
    for label, names in (("Author(s):", authors), ("Narrator(s):", narrators)):
        if not t.startswith(label):
            continue
        t = t[len(label):].lstrip()
        names = sorted({n for n in names if n}, key=len, reverse=True)
        changed = True
        while changed:
            changed = False
            for n in names:
                if t.startswith(n):
                    t = t[len(n):].lstrip(" ,;&").lstrip()
                    if t.startswith("and "):
                        t = t[4:]
                    changed = True
    return t


def tidy_blurb(text):
    """Publisher copy: drop a leading run of ALL-CAPS praise ("#1 NEW YORK TIMES BESTSELLER ...")."""
    words = re.sub(r"\s+", " ", text or "").strip().split(" ")
    run = 0
    while run < len(words) and not re.search(r"[a-z]", words[run]):
        run += 1
    if run >= 3:  # a lone "I" or "A" is just the start of a sentence
        words = words[run:]
    return " ".join(words).strip(" ·•—-")


def from_spotify_saved():
    """Saved audiobooks as to-read entries. Returns (entries, status note or None)."""
    saved, note = None, None
    if os.environ.get("SPOTIFY_REFRESH_TOKEN", "").strip():
        sp = Spotify()
        try:
            if not sp.on:
                raise ValueError("SPOTIFY_CLIENT_ID and SPOTIFY_CLIENT_SECRET are needed too")
            saved = sp.saved_audiobooks()
            with open(SPOTIFY_SAVED, "w", encoding="utf-8") as f:
                json.dump(saved, f, ensure_ascii=False, indent=1)
                f.write("\n")
            note = f"{len(saved)} saved audiobooks from your Spotify library"
        except Exception as e:  # keep the last good copy
            note = f"Could not read your Spotify library ({e})"
            print(note, file=sys.stderr)
    if saved is None and os.path.exists(SPOTIFY_SAVED):
        with open(SPOTIFY_SAVED, encoding="utf-8") as f:
            saved = json.load(f)
    entries = [{
        "src": "spotify", "status": "to-read", "title": clean_title(tidy_audiobook_title(a["title"])),
        "author": clean_author(re.sub(r",?\s+(?:PhD|Ph\.D\.|MD)$", "", a["author"])),
        "isbn": "", "pages": None, "year": None, "added": a.get("added") or "", "rating": None,
        "cover": a.get("cover") or "", "desc": tidy_blurb(a.get("desc")), "format": "audio", "spotify_url": a["url"],
    } for a in (saved or [])]
    return entries, note


def stale(rec):
    try:
        then = datetime.fromisoformat(rec["checked"].replace("Z", "+00:00"))
    except (KeyError, ValueError, TypeError, AttributeError):
        return True
    return (datetime.now(timezone.utc) - then).days >= RECHECK_DAYS


def check_listening(books, cache):
    """cache[key] = {"checked", "audible": {...} or None, "spotify": {...} or None}."""
    spotify = Spotify()
    rechecks = 0
    for b in books:
        rec = cache.get(b["key"]) or {}
        need_spotify = spotify.on and "spotify" not in rec
        if rec and not stale(rec) and not need_spotify:
            continue
        if rec and not need_spotify:
            if rechecks >= 40:  # spread re-checks over several runs
                continue
            rechecks += 1
        new, ok = dict(rec), True
        try:
            new["audible"] = audible_lookup(b)
        except Exception as e:  # keep the old answer on trouble
            print(f"Audible lookup failed for {b['title']}: {e}", file=sys.stderr)
            ok = False
        time.sleep(0.4)
        if spotify.on:
            try:
                new["spotify"] = spotify.lookup(b)
            except Exception as e:
                print(f"Spotify lookup failed for {b['title']}: {e}", file=sys.stderr)
                ok = False
            time.sleep(0.2)
        if ok:
            new["checked"] = now()
        if "audible" in new or "spotify" in new:
            cache[b["key"]] = new
    return spotify.on


# ---------- main ----------

def main():
    enrich = "--enrich" in sys.argv
    notes = {}
    if os.path.exists(NOTES):
        with open(NOTES, encoding="utf-8") as f:
            notes = json.load(f)

    status = {"ok": True, "message": "Built from the saved exports"}
    gr_entries = from_goodreads_csv()
    first_seen = {}
    if os.path.exists(FIRST_SEEN):
        with open(FIRST_SEEN, encoding="utf-8") as f:
            first_seen = json.load(f)
    uid = os.environ.get("GOODREADS_USER_ID", "").strip() or DEFAULT_GR_USER
    if uid:
        try:
            live = from_goodreads_widget(uid)
            known = {e["gr"]: e for e in gr_entries if e["gr"]}
            by_title = {title_key(e["title"]): e for e in gr_entries}
            for e in live:  # the widget has no dates, ISBNs or page counts; borrow them from the export
                old = known.get(e["gr"]) or by_title.get(title_key(e["title"]))
                if old and not e["gr"]:
                    e["gr"] = old["gr"]
                if old:
                    for f in ("isbn", "pages", "year", "added", "rating"):
                        e[f] = e[f] or old.get(f)
                e["added"] = e["added"] or first_seen.setdefault(e["gr"] or title_key(e["title"]), now()[:10])
            live_ids = {e["gr"] for e in live if e["gr"]}
            live_titles = {title_key(e["title"]) for e in live}
            widget_tr = sum(1 for e in live if e["status"] == "to-read")
            export_tr = sum(1 for e in gr_entries if e["status"] == "to-read")
            # A full widget means older books are hidden; a widget far shorter than the
            # export is more likely a hiccup than 30% of the list read at once.
            if widget_tr >= WIDGET_CAP or widget_tr < export_tr * 0.7:
                # Only the newest 100 show, so older to-reads from the export stay
                # unless the widget now shows them as read or reading.
                keep = [e for e in gr_entries if e["gr"] not in live_ids and title_key(e["title"]) not in live_titles]
            else:
                keep = [e for e in gr_entries if e["gr"] not in live_ids and title_key(e["title"]) not in live_titles
                        and e["status"] == "read"]
            gr_entries = live + keep
            status = {"ok": True, "message": "Synced from your Goodreads shelves"}
        except urllib.error.HTTPError as e:
            status = {"ok": False, "message": f"Goodreads answered {e.code} for the shelf widget; used the saved exports"}
        except Exception as e:  # network trouble: keep going with the CSVs
            status = {"ok": False, "message": f"Could not read the Goodreads shelf widget ({e}); used the saved exports"}
        with open(FIRST_SEEN, "w", encoding="utf-8") as f:
            json.dump(first_seen, f, indent=1, sort_keys=True)
            f.write("\n")

    spotify_entries, spotify_note = from_spotify_saved()
    if spotify_note:
        status["message"] += "; " + spotify_note
        if spotify_note.startswith("Could not"):
            status["ok"] = False
    lib = Library()
    for e in gr_entries + from_storygraph_csv() + spotify_entries:
        lib.add(e)

    cache = {}
    if os.path.exists(OL_CACHE):
        with open(OL_CACHE, encoding="utf-8") as f:
            cache = json.load(f)

    books, read = [], []
    for b in lib.books:
        es = b["entries"]
        statuses = {e["status"] for e in es}
        title = first(es, "title")
        author = first(es, "author")
        rating = first(es, "rating", "storygraph")
        if statuses & {"read", "reading", "dnf"}:
            if "read" in statuses:
                read.append({"t": title, "a": author, "r": rating})
            continue
        if "to-read" not in statuses:
            continue
        key = title_key(title)
        isbn = first(es, "isbn")
        bk = {
            "key": key,
            "title": title,
            "author": author,
            "isbn": isbn or "",
            "gr": first(es, "gr") or "",
            "pages": first(es, "pages"),
            "year": first(es, "year"),
            "added": min((e["added"] for e in es if e["added"]), default=""),
            "on": sorted({e["src"] for e in es}),
            "audio": any(e.get("format") == "audio" or "Audio" in (e.get("binding") or "") for e in es),
        }
        saved_url = first(es, "spotify_url")
        if saved_url:
            bk["spotify"] = {"url": saved_url, "saved": True}
        cover = first(es, "cover")
        if cover:
            bk["cover"] = cover
        desc = first(es, "desc")
        n = notes.get(key, {})
        if enrich and (not n or not bk["pages"] or not bk["year"] or not (cover or isbn)):
            ol = ol_lookup(bk, cache)
        else:
            ol = cache.get(key, {})
        if ol:
            bk["pages"] = bk["pages"] or ol.get("pages")
            bk["year"] = bk["year"] or ol.get("year")
            if ol.get("cover_i"):
                bk["ol"] = ol["cover_i"]
            desc = desc or ol.get("desc")
        if n.get("year"):
            bk["year"] = n["year"]
        if n.get("pages"):
            bk["pages"] = n["pages"]
        sections = n.get("sections")
        if not sections:
            hay = fold(" ".join((ol or {}).get("subjects", [])) + " " + (desc or ""))
            sections = [name for name, rx in AUTO_SECTIONS if re.search(rx, hay)][:2] or ["Miscellany"]
        if "zweig" in fold(author) and "Stefan Zweig" not in sections:
            sections = list(sections) + ["Stefan Zweig"]  # his own shelf
        bk["sections"] = sections
        if n.get("note"):
            bk["note"] = n["note"]
        elif desc:
            bk["jacket"] = shorten(desc)
        if n.get("translated"):
            bk["translated"] = True
        books.append(bk)

    by_key = {x["key"]: x for x in books}
    for x in list(books):
        target = by_key.get((notes.get(x["key"]) or {}).get("same_as", ""))
        if target and target is not x:
            if x.get("spotify"):
                target["spotify"] = x["spotify"]
            target["on"] = sorted(set(target["on"]) | set(x["on"]))
            target["audio"] = target["audio"] or x["audio"]
            books.remove(x)

    listen = {}
    if os.path.exists(LISTEN_CACHE):
        with open(LISTEN_CACHE, encoding="utf-8") as f:
            listen = json.load(f)
    if enrich:
        check_listening(books, listen)
        with open(LISTEN_CACHE, "w", encoding="utf-8") as f:
            json.dump(listen, f, ensure_ascii=False, indent=1, sort_keys=True)
            f.write("\n")
    checks = {"audible": False, "spotify": False, "saved": bool(spotify_entries)}
    for bk in books:
        rec = listen.get(bk["key"])
        if not rec:
            continue
        if "audible" in rec:
            checks["audible"] = True
            bk["audible"] = rec["audible"] or False
        if "spotify" in rec:
            checks["spotify"] = True
            if not (bk.get("spotify") or {}).get("saved"):
                bk["spotify"] = rec["spotify"] or False

    books.sort(key=lambda x: x["added"] or "9999")
    payload = {"generated": now(), "count": len(books), "checks": checks, "books": books,
               "read": sorted(read, key=lambda r: (-(r["r"] or 0), r["t"]))}

    try:
        with open(OUT, encoding="utf-8") as f:
            old = json.load(f)
    except (OSError, ValueError):
        old = {}
    if old.get("books") != books or old.get("read") != payload["read"] or old.get("checks") != checks:
        with open(OUT, "w", encoding="utf-8") as f:
            json.dump(payload, f, ensure_ascii=False, indent=1)
            f.write("\n")
        print(f"Wrote {len(books)} books to read ({len(read)} already read)")
    else:
        print(f"No changes: {len(books)} books")

    if enrich:
        with open(OL_CACHE, "w", encoding="utf-8") as f:
            json.dump(cache, f, ensure_ascii=False, indent=1, sort_keys=True)
            f.write("\n")

    status["count"] = len(books)
    try:
        with open(STATUS, encoding="utf-8") as f:
            prev = json.load(f)
        if {k: prev.get(k) for k in status} == status:
            return 0 if status["ok"] else 1
    except (OSError, ValueError):
        pass
    status["since"] = now()
    with open(STATUS, "w", encoding="utf-8") as f:
        json.dump(status, f, indent=2)
        f.write("\n")
    return 0 if status["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
