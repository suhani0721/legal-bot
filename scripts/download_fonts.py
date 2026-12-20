"""
Downloads the free Noto fonts the bot needs to write Hindi, Tamil, Urdu, etc.
into PDF files and flowchart images.

You normally do NOT need to run this: the fonts are already in the fonts/ folder.
Run it only if that folder is empty or a font is missing:

    python scripts/download_fonts.py
"""
import sys
import urllib.request
from pathlib import Path

FONTS_DIR = Path(__file__).resolve().parent.parent / "fonts"
BASE = "https://raw.githubusercontent.com/notofonts/notofonts.github.io/main/fonts/{family}/hinted/ttf/{family}-{style}.ttf"

FAMILIES = [
    "NotoSans",            # English / Latin letters
    "NotoSansDevanagari",  # Hindi, Marathi
    "NotoSansBengali",     # Bengali, Assamese
    "NotoSansGurmukhi",    # Punjabi
    "NotoSansGujarati",    # Gujarati
    "NotoSansOriya",       # Odia
    "NotoSansTamil",       # Tamil
    "NotoSansTelugu",      # Telugu
    "NotoSansKannada",     # Kannada
    "NotoSansMalayalam",   # Malayalam
    "NotoNaskhArabic",     # Urdu
]


def main() -> int:
    FONTS_DIR.mkdir(exist_ok=True)
    failed = 0
    for family in FAMILIES:
        for style in ("Regular", "Bold"):
            target = FONTS_DIR / f"{family}-{style}.ttf"
            if target.exists() and target.stat().st_size > 10_000:
                print(f"  already have {target.name}")
                continue
            url = BASE.format(family=family, style=style)
            try:
                with urllib.request.urlopen(url, timeout=60) as resp:
                    target.write_bytes(resp.read())
                print(f"  downloaded {target.name}")
            except Exception as exc:  # noqa: BLE001 - show any problem to the user
                failed += 1
                print(f"  FAILED {target.name}: {exc}")
    print("Done." if not failed else f"{failed} font(s) failed - check your internet and run again.")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
