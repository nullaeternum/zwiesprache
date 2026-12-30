"""Entry point used by the app bundle (and for development)."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from backend.server import run  # noqa: E402

if __name__ == "__main__":
    run()
