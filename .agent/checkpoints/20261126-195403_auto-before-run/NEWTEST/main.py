"""Entry point: python main.py <command> ..."""

import sys

from taskman.cli import run

if __name__ == "__main__":
    sys.exit(run())
