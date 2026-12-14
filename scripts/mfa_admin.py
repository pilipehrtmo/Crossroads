"""Admin two-step sign-in from the server console, for when no admin can do it on the website.
Needs the production database settings (DB_URL and SECRET_KEY), e.g. in Render Shell or on a laptop with the same values.

  python scripts/mfa_admin.py setup-code <admin email>   one-time setup code (24 h) for an admin without an authenticator
  python scripts/mfa_admin.py reset <admin email>        remove a lost authenticator, then print a new setup code

Every use is logged (VerificationEvent, actor 0) and every admin is emailed."""
import os, sys
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from app.main import app  # noqa: F401  (loads every module, so the tables and routes exist)
from app.mfa import console_reset, console_setup_code

if __name__ == "__main__":
    if len(sys.argv) != 3 or sys.argv[1] not in ("setup-code", "reset"):
        raise SystemExit(__doc__)
    cmd, email = sys.argv[1], sys.argv[2]
    if cmd == "reset" and not console_reset(email): raise SystemExit("No admin account with that email.")
    code = console_setup_code(email)
    if not code: raise SystemExit("Not possible: no admin with that email, or it already has an authenticator (use reset).")
    print(f"One-time setup code for {email} (works once, for 24 hours): {code}")
