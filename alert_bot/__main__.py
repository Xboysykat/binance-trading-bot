"""python -m alert_bot [--check] [--mode alert|paper|trade]"""

import sys

from .bot import main

if __name__ == "__main__":
    sys.exit(main())
