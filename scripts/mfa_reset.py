"""Break-glass: remove an admin's two-step authenticator from the server console, when no admin can sign in.
Run on the server (e.g. Render Shell):  python scripts/mfa_reset.py admin@example.com
The admin sets up a new authenticator at the next admin page. Logged in VerificationEvent as mfa_reset (actor 0)."""
import os, sys
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from app.main import app  # noqa: F401  (loads every module, so the tables and routes exist)
from app.mfa import console_reset

if __name__ == "__main__":
    if len(sys.argv) != 2: raise SystemExit("usage: python scripts/mfa_reset.py <admin email>")
    print("Authenticator removed; it is set up again at the next admin page." if console_reset(sys.argv[1]) else "No admin account with that email.")
