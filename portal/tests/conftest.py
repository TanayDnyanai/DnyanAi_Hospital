"""Test-only environment defaults for portal session signing."""

import os

os.environ.setdefault("PORTAL_ENV", "test")
os.environ.setdefault("DNYANAI_SESSION_SECRET", "test-only-session-secret")
