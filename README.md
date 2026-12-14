# Shelf Life

A to-be-read picker for dividedsky's [Goodreads to-read shelf](https://www.goodreads.com/review/list/150078292?shelf=to-read), styled after the open-air shelves at Bart's Books in Ojai: barn-red bookcases under a tin roof, string lights, books on the honor system. The header photo is dividedsky's own film shot of the store. Set in Jost, a Futura-style sans.

Sibling of [Movie Matrix](https://github.com/dividedsky6/movie-matrix).

## What it does

- **PICK** (bottom right, or press `P`) puts 1–5 random books face-out on the shelf, each with a tag tied on in twine. **Blind Date** sits just above it. Both bring the shelf into view, wherever you are on the page.
- **Audible and Spotify:** each tag shows whether the book is an audiobook on Audible (with its length) and on Spotify, linking straight to it. A **Listen** filter picks only books you can stream.
- **Other filters:** length, section (Fiction, Mystery & Crime, Music, Los Angeles, Ireland, In Translation…), publication era, and how long a book has been on the list.
- **Swap** any single pick with the ↻ on its tag.
- **Blind Date with a Book** (or `B`): one book from the whole list, wrapped in brown paper with a few clues written on it. Unwrap when ready.
- **The spines** around each pick are other books from your to-read list, thick or thin by page count. Tap one to pull it off the shelf.
- **Your Stack:** set aside up to 6 picks, reorder them, and share them as a 4:5 or 9:16 image.
- **No repeats:** you won't see a book again until you've seen everything that matches.
- **Four looks**, switched in the Back room like Movie Matrix: *Ojai, open air* (the Bart's Books shelves, with Afternoon and Dusk light), *Hotel reading room* (an Alpine grand hotel's library, for Stefan Zweig), *Explorers' club* (the library of an oceanographic society) and *Castle library* (an old college library at a school of magic: oak bays of vellum and calf, a leaded window, brass reading lamps, floating candles, gilt-framed portraits whose sitters stir, banners, a wax-seal PICK; each pick is sorted into one of four original houses: Starward, Moonhollow, Keystone and Folio; the blind date becomes a Sealed Tome, and stand-in covers are leather-bound). The hotel and the explorers' club are in the style of Wes Anderson; the castle is an original design.
- Installable to a home screen.

## How the list stays current

The **Sync Goodreads to-read shelf** action runs every 6 hours, like Movie Matrix's Letterboxd sync. `scripts/build_tbr.py`:

1. reads the to-read, currently-reading and read shelves of Goodreads user `150078292` from Goodreads' shelf widget (see below);
2. adds StoryGraph to-reads from `data/storygraph_export.csv`, and drops anything read on either service;
3. fills in covers, page counts and descriptions from Open Library (`data/openlibrary-cache.json`);
4. checks the Audible catalog and Spotify for an audiobook of each book, re-checking every 14 days (`data/listen-cache.json`).

Sections and the pencilled notes live in `data/shelf-notes.json`. New books without a note get sections guessed from Open Library subjects and show the jacket copy.

### How Goodreads syncs

Goodreads retired its RSS feeds in October 2026. The sync now reads the shelf widget Goodreads offers for embedding on other sites, which lists the newest 100 books on a shelf (no login or key needed, but your profile has to be visible to anyone: Goodreads → Account settings → Privacy).

- New to-reads appear on the next run. The widget gives no "date added", so a new book is dated the day the sync first sees it.
- Books you finish or start reading leave the shelf.
- Older to-reads beyond the newest 100 come from `data/goodreads_library_export.csv`. Upload a fresh export there now and then (Add file → Upload files) to keep those in step.

### Spotify: audiobook checks and your saved library

Open **[spotify.html](https://dividedsky6.github.io/canyonreader/spotify.html)** on the live site and follow it: make a free Spotify app (Premium account needed), sign in once, and add the three values it shows as repository secrets: `SPOTIFY_CLIENT_ID`, `SPOTIFY_CLIENT_SECRET`, `SPOTIFY_REFRESH_TOKEN`.

With those, every sync:
- checks Spotify for an audiobook of each book on the list;
- reads the audiobooks saved in your Spotify library (`data/spotify-saved.json`). Ones already on your list are marked *In your Spotify library*; new ones join the shelves as to-reads; ones you've marked read on Goodreads or StoryGraph stay off. The **Listen → In my Spotify library** filter picks only those.

## Hosting

GitHub Pages: Settings → Pages → Deploy from branch → `main` / root. Plain HTML, no build step.

Fan-made; not affiliated with Bart's Books. Jost and Grenze Gotisch are under the SIL Open Font License (`fonts/Jost-OFL.txt`, `fonts/GrenzeGotisch-OFL.txt`). The castle look's lettering is Harry P by Phoenix Phonts & GeM, a fan font supplied by the owner for personal use.

## Book Club tab

The **Book Club** tab (also at `#bookclub`) lists the books being read now, with links to the summaries and seminars from the BookTok chats with Claude. It reads `data/bookclub.json`: one entry per book (`key` matches `books.json` when the book is on the shelf), each with a list of `notes` (`id`, `title`, `part`, `kind`, `about`, `url`, `added`, and `page`). A note with a `page` (an HTML file in `bookclub/`) opens in the app's own reader, at `#bookclub/<id>`, so you never leave the app; `url` is the original on Claude. Add the page and the note, push, and the tab picks it up on the next load.
