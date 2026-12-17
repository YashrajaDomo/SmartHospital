"""Shared pytest set-up: import paths for the shared library and agents, and obviously fake settings.
No real secrets are used; the HMAC key below is a test-only dummy."""
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
for p in (ROOT / "common", ROOT / "agents", ROOT / "tests"):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

os.environ.setdefault("SERVICE_NAME", "unit-test-service")
os.environ.setdefault("PATIENT_REF_HMAC_KEY", "test-dummy-hmac-key")
os.environ.setdefault("ENVIRONMENT", "test")
os.environ.setdefault("DISABLE_CONSUMERS", "1")
os.environ.setdefault("QUERY_DIR", str(ROOT / "monitoring" / "queries"))
