"""Allow execution via `python -m src.triage`."""

import sys

from .cli import main

if __name__ == "__main__":
    sys.exit(main())
