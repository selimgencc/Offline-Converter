"""``python -m offconv.cli`` - equivalent to the ``offconv`` console script (Section 7)."""
from __future__ import annotations

import sys

from offconv.cli.main import main

if __name__ == "__main__":
    sys.exit(main())
