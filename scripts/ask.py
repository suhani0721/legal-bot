"""
Ask the bot's brain a question from the terminal - no Telegram needed.
Good for testing that the library and AI work.

    python scripts/ask.py "What is the punishment for murder under BNS?"
    python scripts/ask.py "धारा 103 क्या है?"
    python scripts/ask.py "Arnesh Kumar v. State of Bihar arrest guidelines"   (searches the web)
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from bot import brain  # noqa: E402


def main() -> int:
    if len(sys.argv) < 2:
        print('Usage: python scripts/ask.py "your question"')
        return 1
    question = " ".join(sys.argv[1:])
    ans = brain.answer(question, progress=print)
    print("\n" + ans.label + "\n")
    print(ans.text)
    print("\n" + brain.sources_footer(ans.cited))
    if ans.problems:
        print("\n⚠️ Fact-check: " + "; ".join(ans.problems))
    print(f"\n(route: {ans.route}, language: {ans.language}, model: {ans.model})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
