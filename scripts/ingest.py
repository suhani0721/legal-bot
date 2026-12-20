"""
Load the law books (PDFs in the books/ folder) into Supabase.

    python scripts/ingest.py                 # load every book not loaded yet
    python scripts/ingest.py --check         # only show how the books will be split (free, no AI used)
    python scripts/ingest.py --force BNS.pdf # delete and load this book again

Run it on your laptop once, and again whenever you add or update a book.
Progress is saved after every batch: if Gemini's free daily limit stops it, run the
same command again the next day and it continues where it stopped.
"""
import argparse
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from bot import ai, config  # noqa: E402
from bot.book_parser import find_sections, read_pages, to_rows  # noqa: E402
from bot.library import db  # noqa: E402

EMBED_BATCH = 50


def already_loaded(book: str) -> int:
    resp = db().table("law_chunks").select("id", count="exact").eq("book", book).limit(1).execute()
    return resp.count or 0


def resumable(book: str, rows: list[dict], existing: int) -> bool:
    """True if the stored pieces are the first part of this book (same text), so we can continue."""
    if existing > len(rows):
        return False
    last = (db().table("law_chunks").select("content").eq("book", book)
            .order("id", desc=True).limit(1).execute().data or [{}])[0]
    return last.get("content") == rows[existing - 1]["content"]


def preview(book: str, rows: list[dict], pieces) -> None:
    out = config.BOOKS_DIR / f"_preview_{Path(book).stem}.txt"
    lines = [f"{book}: {len(pieces)} sections/pages found -> {len(rows)} pieces\n"]
    for p in pieces[:60]:
        lines.append(f"page {p.page:>4} | {p.unit} {p.section or '-':>5} | {p.heading[:80]}")
    if len(pieces) > 60:
        lines.append(f"... and {len(pieces) - 60} more")
    out.write_text("\n".join(lines), encoding="utf-8")
    print(f"   preview saved to books/{out.name} - open it to check the sections look right")


def load_book(path: Path, force: bool, check_only: bool) -> None:
    book = path.name
    info = config.book_info(book)
    print(f"\n📘 {book}  ->  {info['title']} ({info['short']})")
    pieces = find_sections(read_pages(str(path)), unit=info["unit"])
    rows = to_rows(pieces, book, info)
    kinds = {p.unit for p in pieces}
    print(f"   found {len(pieces)} parts ({', '.join(sorted(kinds))}) -> {len(rows)} pieces to store")
    preview(book, rows, pieces)
    if check_only:
        return

    existing = already_loaded(book)
    if existing == len(rows) and not force:
        print(f"   already in the database ({existing} pieces) - skipping. Use --force {book} to reload.")
        return
    if existing and (force or not resumable(book, rows, existing)):
        # Reload asked for, or the book changed since last time: start this book again from zero.
        print(f"   deleting the old {existing} pieces...")
        db().table("law_chunks").delete().eq("book", book).execute()
        existing = 0
    if existing:
        print(f"   continuing where the last run stopped ({existing}/{len(rows)} pieces already stored)")

    print("   creating embeddings (this can take a few minutes because of free limits)...")
    for start in range(existing, len(rows), EMBED_BATCH):
        batch = rows[start:start + EMBED_BATCH]
        vectors = ai.embed([r["content"] for r in batch], patient=True)
        for row, vec in zip(batch, vectors):
            row["embedding"] = vec
        db().table("law_chunks").insert(batch).execute()  # saved now, so a stop loses nothing
        done = min(start + EMBED_BATCH, len(rows))
        print(f"   stored {done}/{len(rows)}", end="\r", flush=True)
        time.sleep(0.7)  # stay under the free per-minute limit
    print()
    print(f"   ✅ stored {len(rows)} pieces")


def main() -> int:
    parser = argparse.ArgumentParser(description="Load law books into Supabase")
    parser.add_argument("--check", action="store_true", help="only show how books will be split")
    parser.add_argument("--force", nargs="*", default=[], help="reload these book file names")
    args = parser.parse_args()

    pdfs = sorted(p for p in config.BOOKS_DIR.glob("*.pdf"))
    if not pdfs:
        print("No PDFs found in the books/ folder. Download the Bare Acts first (see README, Part 5).")
        return 1
    if not args.check:
        missing = config.missing("GEMINI_API_KEY", "SUPABASE_URL", "SUPABASE_SERVICE_KEY")
        if missing:
            print(f"Missing in .env: {', '.join(missing)}")
            return 1

    names = {p.name for p in pdfs}
    for name in args.force:
        if name not in names:
            print(f"⚠️  --force {name}: no such file in books/")
    for path in pdfs:
        try:
            load_book(path, force=path.name in args.force, check_only=args.check)
        except ai.AIUnavailable as exc:
            print(f"\n   ⏸  Stopped: {exc}\n   Nothing is lost - everything stored so far is saved."
                  "\n   Run the same command again later (the daily limit resets around 1:30 PM India time)"
                  " and it continues where it stopped.")
            return 1
    print("\nAll done." if not args.check else "\nCheck finished. Nothing was uploaded.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
