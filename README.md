# Canyon Reader

A to-be-read picker for dividedsky's Goodreads + StoryGraph lists, styled after an afternoon at Skylight Books in Los Feliz: a diamond-rafter skylight, ficus branches overhead, picks standing on a wooden shelf with handwritten staff-pick cards.

Sibling of [Movie Matrix](https://github.com/dividedsky6/movie-matrix).

## What it does

- **Ring the bell** (or press `P`) for 1–5 random books from the to-read list.
- **Filters:** length (pages), section (Fiction, Mystery & Crime, Music, Los Angeles, Ireland, In Translation…), publication era, and how long a book has been on the list ("Gathering dust" = 1 yr+).
- **Swap** any single pick with the ↻ on its card.
- **Blind Date with a Book** (or `B`): one book from the whole list, wrapped in kraft paper with a few clues. Unwrap when ready.
- **Hold Shelf:** set aside up to 6 picks, reorder them, and share them as a 4:5 or 9:16 image.
- **No repeats:** you aren't shown a book again until you've seen everything that matches.
- Links on every card to Skylight Books, Libro.fm and StoryGraph; the cover opens Goodreads.
- Daylight and Evening lighting (auto-switches at 7pm). Installable to a home screen.

## How the list stays current

`scripts/build_tbr.py` merges `data/goodreads_library_export.csv` and `data/storygraph_export.csv` into `books.json`: matched on ISBN, then title; anything read, reading or DNF on either service is dropped. Sections and the handwritten notes live in `data/shelf-notes.json`.

The **Sync to-read list** action runs every 6 hours. It also fills in covers, page counts and descriptions from Open Library (cached in `data/openlibrary-cache.json`).

- **Goodreads, automatic:** add a repository variable `GOODREADS_USER_ID` (Settings → Secrets and variables → Actions → Variables) set to the number in your Goodreads profile URL. The action then reads your to-read, currently-reading and read shelves from Goodreads' public RSS feed.
- **StoryGraph, by hand:** StoryGraph has no feed. Replace `data/storygraph_export.csv` with a fresh export and push, or drop the CSV into the app's Back room to update just that browser.

New books that aren't in `shelf-notes.json` get sections guessed from their Open Library subjects and show the jacket copy instead of a handwritten note.

## Hosting

Turn on GitHub Pages (Settings → Pages → Deploy from branch → `main` / root). The page is plain HTML with no build step.

Not affiliated with Skylight Books.
