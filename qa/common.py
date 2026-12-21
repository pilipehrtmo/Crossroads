"""Shared settings for the QA scripts. Everything comes from environment variables, so the same scripts run on a
laptop, in this sandbox and in GitHub Actions.

  QA_PORT      port of the running server (default 8040)
  QA_DB        Postgres database the server uses (default qa)
  QA_PG        how to reach Postgres: "su" (run psql as the postgres user, local sandbox) or "env" (psql with the
               standard PGHOST/PGPORT/PGUSER/PGPASSWORD variables, used in CI). Default: su
  QA_PGPORT    Postgres port for QA_PG=su (default 5433)
  QA_LOG_DIR   where qa/run_server.sh writes server logs (default /var/tmp/lt); the scripts read emailed links there
  QA_SHOTS     folder for screenshots (default <QA_LOG_DIR>/shots)
"""
import os, subprocess

PORT = int(os.getenv("QA_PORT", "8040"))
DB = os.getenv("QA_DB", "qa")
B = f"http://localhost:{PORT}"
LOG_DIR = os.getenv("QA_LOG_DIR", "/var/tmp/lt")
SHOTS = os.getenv("QA_SHOTS", os.path.join(LOG_DIR, "shots"))
os.makedirs(SHOTS, exist_ok=True)
PW = "Tr0ub4dor&3xyz"   # test-only password used by every QA account


def log(port=None):
    """Path of the server log for a port (emails are printed there when no mail service is configured)."""
    return os.path.join(LOG_DIR, f"srv_{port or PORT}.log")


def q(sql, db=None):
    """Run one SQL statement against the test database and return its text output (never use on production)."""
    db = db or DB
    sql = sql.replace('\\"', '"')   # older scripts pre-escaped quotes for the shell; undo that here
    if os.getenv("QA_PG", "su") == "env":
        cmd = ["psql", "-d", db, "-tAc", sql]
    else:
        esc = sql.replace('"', '\\"')
        cmd = ["su", "postgres", "-c", f"psql -p {os.getenv('QA_PGPORT', '5433')} -d {db} -tAc \"{esc}\""]
    return subprocess.run(cmd, capture_output=True, text=True).stdout.strip()


def totp(sec, t=None):
    """Current six-digit code for a base32 two-step secret (RFC 6238, 30 s steps)."""
    import base64, hmac, hashlib, struct, time
    k = base64.b32decode(sec + "=" * (-len(sec) % 8)); h = hmac.new(k, struct.pack(">Q", int((t or time.time()) // 30)), hashlib.sha1).digest(); o = h[-1] & 15
    return str((struct.unpack(">I", h[o:o + 4])[0] & 0x7FFFFFFF) % 10 ** 6).zfill(6)


def admin_two_step(c, email, db=None, password=PW):
    """Give a signed-in admin client a fresh two-step sign-in, as a real admin does: every /admin page needs it.
    Resets the account's two-step first, takes a one-time setup code from scripts/mfa_admin.py and enrolls."""
    import re, sys, time
    db = db or DB
    q(f"update \"user\" set mfa_on=false, mfa_secret='', mfa_last_step=0, mfa_recovery='', mfa_fails=0, mfa_locked_until=null where email='{email}'", db)
    r = c.get("/admin", follow_redirects=False)
    if r.status_code == 200: return True
    pg = c.get(r.headers["location"]); tok = re.search(r'name="csrf" value="([^"]+)"', pg.text)[1]
    sec = re.search(r"<code>([A-Z2-7]+)</code>", pg.text)[1]
    env = dict(os.environ, DB_URL=f"{os.getenv('QA_PG_URL', 'postgresql+psycopg2://postgres@127.0.0.1:5433')}/{db}", SECRET_KEY="audit-secret")
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    out = subprocess.run([os.getenv("QA_PYTHON", sys.executable), "scripts/mfa_admin.py", "setup-code", email], capture_output=True, text=True, env=env, cwd=root).stdout
    sc = re.search(r"([A-Z2-9]{4}-[A-Z2-9]{4}-[A-Z2-9]{4})", out)[1]
    c.post("/mfa/setup", data=dict(csrf=tok, password=password, setup_code=sc, code=totp(sec)))
    return c.get("/admin", follow_redirects=False).status_code == 200
