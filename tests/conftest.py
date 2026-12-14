"""Every test run uses its own throw-away SQLite file, never a real database (set before the app is imported)."""
import os, tempfile
os.environ["DB_URL"] = "sqlite:///" + os.path.join(tempfile.mkdtemp(prefix="mm-test-"), "test.db")
os.environ.setdefault("SECRET_KEY", "test-secret")
os.environ.setdefault("KEEP_AWAKE", "0")
os.environ.setdefault("VERIFY_CHECK_ASYNC", "0")
os.environ.setdefault("MFA_REQUIRED", "0")   # two-step codes are tested on their own (tests/test_autoverify.py)
os.environ.setdefault("ALERTS_ASYNC", "0")   # project alerts run inline, so tests see them   # run the automatic document check inline, so tests see its result
