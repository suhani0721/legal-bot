"""
Load the law books (PDFs in the books/ folder) into Supabase.

    python scripts/ingest.py                 # load every book not loaded yet
    python scripts/ingest.py --check         # only show how the books will be split (free, no AI used)
    python scripts/ingest.py --force BNS.pdf # delete and load this book again

Run it on your laptop once, and again whenever you add or update a book.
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
INSERT_BATCH = 100


def already_loaded(book: str) -> int:
    resp = db().table("law_chunks").select("id", count="exact").eq("book", book).limit(1).execute()
    return resp.count or 0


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
    if existing:
        # Half-loaded earlier, or the book changed: start this book again from zero.
        print(f"   deleting the old {existing} pieces...")
        db().table("law_chunks").delete().eq("book", book).execute()

    print("   creating embeddings (this can take a few minutes because of free limits)...")
    for start in range(0, len(rows), EMBED_BATCH):
        batch = rows[start:start + EMBED_BATCH]
        vectors = ai.embed([r["content"] for r in batch], patient=True)
        for row, vec in zip(batch, vectors):
            row["embedding"] = vec
        done = min(start + EMBED_BATCH, len(rows))
        print(f"   embedded {done}/{len(rows)}", end="\r", flush=True)
        time.sleep(0.7)  # stay under the free per-minute limit
    print()

    for start in range(0, len(rows), INSERT_BATCH):
        db().table("law_chunks").insert(rows[start:start + INSERT_BATCH]).execute()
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
            print(f"\n   ❌ Gemini embedding failed: {exc}\n   Wait a while (free limit) and run the same command again.")
            return 1
    print("\nAll done." if not args.check else "\nCheck finished. Nothing was uploaded.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
