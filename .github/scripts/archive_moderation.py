"""Delete processed moderation_*.json files after their commits reached main."""

import sys
from pathlib import Path


def main():
    raw = sys.argv[1] if len(sys.argv) > 1 else ""
    names = [name for name in raw.removeprefix("PROCESSED=").split(",") if name]
    removed = 0
    for name in names:
        path = Path(name)
        if path.is_file():
            path.unlink()
            removed += 1
    print(f"Archived {removed} moderation request(s)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
