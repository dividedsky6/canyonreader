# Canyon Reader

A to-be-read picker for dividedsky's [Goodreads to-read shelf](https://www.goodreads.com/review/list/150078292?shelf=to-read), styled after the open-air shelves at Bart's Books in Ojai: barn-red bookcases under a tin roof, string lights, books on the honor system. The header photo is dividedsky's own film shot of the store. Set in Jost, a Futura-style sans.

Sibling of [Movie Matrix](https://github.com/dividedsky6/movie-matrix).

## What it does

- **PICK** (the coin, or press `P`) pulls 1–5 random books onto the shelf, each with a tag tied on in twine.
- **Audible and Spotify:** each tag shows whether the book is an audiobook on Audible (with its length) and on Spotify, linking straight to it. A **Listen** filter picks only books you can stream.
- **Other filters:** length, section (Fiction, Mystery & Crime, Music, Los Angeles, Ireland, In Translation…), publication era, and how long a book has been on the list.
- **Swap** any single pick with the ↻ on its tag.
- **After Hours** (or `H`): one book from the whole list, spine-out with a few clues. Drop a coin in the honor box to see it.
- **Your Stack:** set aside up to 6 picks, reorder them, and share them as a 4:5 or 9:16 image.
- **No repeats:** you won't see a book again until you've seen everything that matches.
- Afternoon and Dusk light (the string lights come on after 6pm). Installable to a home screen.

## How the list stays current

The **Sync Goodreads to-read shelf** action runs every 6 hours, like Movie Matrix's Letterboxd sync. `scripts/build_tbr.py`:

1. reads the to-read, currently-reading and read shelves of Goodreads user `150078292` from Goodreads' RSS feed (see below for the feed key);
2. adds StoryGraph to-reads from `data/storygraph_export.csv`, and drops anything read on either service;
3. fills in covers, page counts and descriptions from Open Library (`data/openlibrary-cache.json`);
4. checks the Audible catalog and Spotify for an audiobook of each book, re-checking every 14 days (`data/listen-cache.json`).

Sections and the pencilled notes live in `data/shelf-notes.json`. New books without a note get sections guessed from Open Library subjects and show the jacket copy.

### Connecting the Goodreads feed

Goodreads only serves a shelf feed for profiles anyone can view, and usually only with the feed's private `key`.

1. Goodreads → Account settings → Settings → **Privacy** → *Who can view my profile*: **anyone**.
2. On the desktop website, open your to-read shelf and copy the **RSS** link at the bottom of the page (it contains `key=`). Add it as a repository secret named `GOODREADS_RSS`.
3. Run the action once from the Actions tab.

The feed only lists the newest 100 books on a shelf, so older to-reads come from `data/goodreads_library_export.csv` until the feed shows them read. Until the feed works, the list comes from that export.

### Turning on the Spotify check

Spotify needs a free developer app. At [developer.spotify.com/dashboard](https://developer.spotify.com/dashboard), create an app (any name; redirect URI `http://127.0.0.1:8888/callback`; tick Web API). Then add its **Client ID** and **Client secret** as repository secrets named `SPOTIFY_CLIENT_ID` and `SPOTIFY_CLIENT_SECRET` (Settings → Secrets and variables → Actions). Until then, tags link to a Spotify search instead.

## Hosting

GitHub Pages: Settings → Pages → Deploy from branch → `main` / root. Plain HTML, no build step.

Fan-made; not affiliated with Bart's Books. Jost is under the SIL Open Font License (`fonts/Jost-OFL.txt`).
