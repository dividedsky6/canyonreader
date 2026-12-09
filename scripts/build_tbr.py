#!/usr/bin/env python3
"""Build books.json for Canyon Reader from Goodreads + StoryGraph.

Sources, all optional except that at least one must give books:
  data/goodreads_library_export.csv   Goodreads  > My Books > Import/Export
  data/storygraph_export.csv          StoryGraph > Manage Account > Export
  Goodreads RSS                       set GOODREADS_USER_ID (repo variable) and
                                      the to-read and read shelves are read live

What it does:
  * merges both services into one to-be-read list (matched on ISBN, then title)
  * drops anything marked read (or currently reading) on either service
  * adds shelf sections and bookseller notes from data/shelf-notes.json
  * with --enrich, looks each book up on Open Library (cover, pages, year,
    subjects, description) and remembers the answers in data/openlibrary-cache.json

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


def fetch(url, accept="*/*"):
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": accept})
    with urllib.request.urlopen(req, timeout=30) as r:
        return r.read().decode("utf-8", "replace")


def from_goodreads_rss(user_id):
    """Returns (entries, complete_to_read). Raises on network trouble."""
    out, shelves_ok = [], {}
    for shelf in ("to-read", "currently-reading", "read"):
        seen = set()
        for page in range(1, 41):
            url = f"https://www.goodreads.com/review/list_rss/{user_id}?shelf={shelf}&page={page}"
            root = ET.fromstring(fetch(url, "application/rss+xml"))
            items = root.findall("./channel/item")
            fresh = 0
            for it in items:
                g = lambda tag: (it.findtext(tag) or "").strip()
                bid = g("book_id")
                if not bid or bid in seen:
                    continue
                seen.add(bid)
                fresh += 1
                added = ""
                try:
                    added = parsedate_to_datetime(g("user_date_added")).strftime("%Y-%m-%d")
                except (TypeError, ValueError):
                    pass
                book = it.find("book")
                pages = num(book.findtext("num_pages")) if book is not None else None
                img = g("book_large_image_url") or g("book_image_url")
                if "nophoto" in img:
                    img = ""
                desc = re.sub(r"<[^>]+>", " ", html.unescape(g("book_description")))
                out.append({
                    "src": "goodreads",
                    "status": {"to-read": "to-read", "read": "read", "currently-reading": "reading"}[shelf],
                    "title": clean_title(g("title")),
                    "author": clean_author(g("author_name")),
                    "isbn": isbn13(g("isbn")),
                    "gr": bid,
                    "pages": pages,
                    "year": num(g("book_published")),
                    "added": added,
                    "rating": float(g("user_rating") or 0) or None,
                    "cover": img,
                    "desc": re.sub(r"\s+", " ", desc).strip(),
                })
            if not items or not fresh:
                break
            time.sleep(1)
        shelves_ok[shelf] = True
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
    ("Film, TV & Media", r"motion picture|film|television|hollywood|broadcast|journalism|magazine|media"),
    ("Los Angeles", r"los angeles|california"),
    ("Sports", r"soccer|football|sport|basketball|baseball|athlet"),
    ("Ireland", r"ireland|irish"),
    ("History & Politics", r"\bhistory\b|politic|war\b|government"),
    ("Reportage & Travel", r"travel|description and travel|journalis"),
    ("Business & Ideas", r"business|economic|management|marketing|psycholog"),
    ("Drama", r"\bdrama\b|plays\b"),
    ("Sci-Fi & Strange", r"science fiction|fantasy|horror|dystopi"),
    ("Memoir & Lives", r"biography|autobiograph|memoir"),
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


# ---------- main ----------

def main():
    enrich = "--enrich" in sys.argv
    notes = {}
    if os.path.exists(NOTES):
        with open(NOTES, encoding="utf-8") as f:
            notes = json.load(f)

    status = {"ok": True, "message": "Built from the saved exports"}
    gr_entries = from_goodreads_csv()
    uid = os.environ.get("GOODREADS_USER_ID", "").strip()
    if uid:
        try:
            live = from_goodreads_rss(uid)
            if live:
                live_ids = {e["gr"] for e in live}
                # Goodreads RSS is the truth for anything on a shelf now; keep CSV reads it no longer lists.
                gr_entries = live + [e for e in gr_entries if e["gr"] not in live_ids and e["status"] == "read"]
                status = {"ok": True, "message": "Synced from Goodreads"}
        except Exception as e:  # network trouble: keep going with the CSVs
            status = {"ok": False, "message": f"Could not read Goodreads RSS ({e}); used the saved exports"}

    lib = Library()
    for e in gr_entries + from_storygraph_csv():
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
        bk["sections"] = sections
        if n.get("note"):
            bk["note"] = n["note"]
        elif desc:
            bk["jacket"] = shorten(desc)
        if n.get("translated"):
            bk["translated"] = True
        books.append(bk)

    books.sort(key=lambda x: x["added"] or "9999")
    payload = {"generated": now(), "count": len(books), "books": books,
               "read": sorted(read, key=lambda r: (-(r["r"] or 0), r["t"]))}

    try:
        with open(OUT, encoding="utf-8") as f:
            old = json.load(f)
    except (OSError, ValueError):
        old = {}
    if old.get("books") != books or old.get("read") != payload["read"]:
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
