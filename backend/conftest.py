"""Test-suite settings that must be in place before the app is imported.

The API refuses to serve data when no sign-in is set up. The tests run without
a sign-in, so they say so with the developer flag. A test that checks the
refusal removes the flag for itself.
"""

from __future__ import annotations

import os

os.environ.setdefault("KRAKEN_DEV_NO_AUTH", "1")
