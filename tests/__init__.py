"""Tests for Zwiesprache. Run them all with ./test.sh

Everything runs against a throwaway data folder: your real library is never opened."""
import os
import tempfile

_tmp = tempfile.TemporaryDirectory(prefix="zwiesprache-test-")
os.environ["ZW_DATA"] = _tmp.name            # must be set before backend.paths is imported
