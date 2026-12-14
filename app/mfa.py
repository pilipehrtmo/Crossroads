"""Two-step sign-in (TOTP, RFC 6238) for admins. Mandatory: an admin without a confirmed authenticator cannot use ANY
/admin page or action (documents, decisions, professor cases, registry, users). It is enforced on the server for every
/admin path by admin_guard (called from a middleware in main.py), and again inside the sensitive routes (gate()),
so a hidden button or a direct request makes no difference.

ENROLLMENT needs three things: the account password, a ONE-TIME SETUP CODE, and the first code from the app.
A password alone (a phished or reused one) can therefore never claim an admin account's two-step sign-in.
Setup codes come only from places a password thief cannot reach:
  * MFA_SETUP_CODE in the server settings (Render dashboard): the FIRST admin only, once, and only while no admin
    has two-step sign-in yet. After that it is dead even if it is left in the settings.
  * an enrolled admin (with a code from the last 10 minutes) issuing one for another admin account: 24 hours, bound
    to that account, single-use. Every admin is emailed when one is issued.
  * the server console: `python scripts/mfa_admin.py invite <email>` (needs the production database settings).
  * right after a recovery code was used (with the password): 15 minutes to set up the new phone, same browser.
Then 10 recovery codes are shown ONCE.
Secrets: the TOTP secret is sealed with a key derived from SECRET_KEY (HMAC-SHA256 keystream, encrypt-then-MAC);
recovery codes and setup codes are kept only as hashes. A database copy alone reveals none of them.
Codes are single-use (no replay). 5 wrong codes (or passwords, or setup codes) in a row lock entry for 15 minutes
(stored in the database). A confirmed code counts for this browser for 12 hours; rule changes, resets, setup codes for
others and new recovery codes need a code from the last 10 minutes (step-up).
Lost phone: a recovery code; or another admin resets it, which issues a new setup code and emails every admin (so one
compromised admin cannot do it silently, and still cannot sign in as the other: that also needs their password);
with no admin able to sign in, the console script. There is no switch that turns the requirement off on the public
site: MFA_REQUIRED=0 only works on a local, non-https setup (tests, development).
Every enrollment, confirmation, failure, lock, recovery, reset, setup code and new set of codes is written to
VerificationEvent.
"""
import base64, hashlib, hmac, io, json, os, secrets, struct, sys, time
from datetime import datetime, timedelta
from fastapi import Request, Depends, Form, HTTPException
from fastapi.responses import RedirectResponse
from sqlmodel import Session, select
from .main import app, render, me, go, limited, SECRET as SECRET_KEY, PUBLIC, pw_stamp
from .db import get_session, engine
from .models import User, VerificationEvent
from .security import check_password

FRESH = 12 * 3600          # a confirmed code counts this long in one browser
STEP_UP = 10 * 60          # rule changes and other high-impact actions need a code this recent
LOCK_AFTER, LOCK_MIN = 5, 15
N_CODES = 10
ALPHA = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"   # no 0/O, 1/I


def required() -> bool:
    """Always on for the public (https) site. MFA_REQUIRED=0 is honoured only on a local, non-https setup."""
    return PUBLIC or os.getenv("MFA_REQUIRED", "1") != "0"


# ---------- secrets ----------
def _key(purpose: bytes) -> bytes: return hmac.new(SECRET_KEY.encode(), b"mfa:" + purpose, hashlib.sha256).digest()


def seal(secret: str) -> str:
    nonce = secrets.token_bytes(16); data = secret.encode()
    stream = b"".join(hmac.new(_key(b"enc"), nonce + struct.pack(">I", i), hashlib.sha256).digest() for i in range(len(data) // 32 + 1))
    ct = bytes(a ^ b for a, b in zip(data, stream))
    tag = hmac.new(_key(b"mac"), nonce + ct, hashlib.sha256).digest()[:16]
    return base64.urlsafe_b64encode(nonce + tag + ct).decode()


def unseal(blob: str) -> str:
    raw = base64.urlsafe_b64decode(blob.encode()); nonce, tag, ct = raw[:16], raw[16:32], raw[32:]
    if not hmac.compare_digest(tag, hmac.new(_key(b"mac"), nonce + ct, hashlib.sha256).digest()[:16]): raise ValueError("bad seal")
    stream = b"".join(hmac.new(_key(b"enc"), nonce + struct.pack(">I", i), hashlib.sha256).digest() for i in range(len(ct) // 32 + 1))
    return bytes(a ^ b for a, b in zip(ct, stream)).decode()


def totp(secret: str, t=None, step=30, digits=6) -> str:
    key = base64.b32decode(secret.upper() + "=" * (-len(secret) % 8))
    h = hmac.new(key, struct.pack(">Q", int((t or time.time()) // step)), hashlib.sha1).digest()
    o = h[-1] & 15
    return str((struct.unpack(">I", h[o:o + 4])[0] & 0x7FFFFFFF) % 10 ** digits).zfill(digits)


def step_of(secret: str, code: str, t=None):
    """The 30-second step the code belongs to (one step either side allowed for clock drift), or None."""
    code = "".join(c for c in (code or "") if c.isdigit())
    now = t or time.time()
    if len(code) != 6: return None
    for d in (-1, 0, 1):
        if hmac.compare_digest(totp(secret, now + d * 30), code): return int((now + d * 30) // 30)
    return None


def check(secret: str, code: str, t=None) -> bool:
    return step_of(secret, code, t) is not None


def use(user, secret, code) -> bool:
    """Accept a code once: a code (or an older one) that was already used is refused (no replay)."""
    st = step_of(secret, code)
    if st is None or st <= (user.mfa_last_step or 0): return False
    user.mfa_last_step = st
    return True


# ---------- recovery codes ----------
def _norm(code: str) -> str: return "".join(c for c in (code or "").upper() if c in ALPHA)


def _rhash(uid: int, code: str, salt: str) -> str:
    return hmac.new(_key(b"rec"), f"{uid}:{salt}:{_norm(code)}".encode(), hashlib.sha256).hexdigest()


def new_codes(user) -> list:
    """Make N_CODES fresh recovery codes (old ones stop working). Returns them in plain text, to show once."""
    codes = ["".join(secrets.choice(ALPHA) for _ in range(10)) for _ in range(N_CODES)]
    rows = []
    for c in codes:
        salt = secrets.token_hex(8); rows.append(f"{salt}${_rhash(user.id, c, salt)}")
    user.mfa_recovery = json.dumps(rows)
    return [c[:5] + "-" + c[5:] for c in codes]


def use_recovery(user, code: str) -> bool:
    """True and the code is used up, when it is one of this admin's unused recovery codes."""
    if len(_norm(code)) != 10: return False
    try: rows = json.loads(user.mfa_recovery or "[]")
    except Exception: return False
    for i, row in enumerate(rows):
        salt, h = row.split("$", 1)
        if hmac.compare_digest(h, _rhash(user.id, code, salt)):
            user.mfa_recovery = json.dumps(rows[:i] + rows[i + 1:]); return True
    return False


def codes_left(user) -> int:
    try: return len(json.loads(user.mfa_recovery or "[]"))
    except Exception: return 0


from .main import templates as _tpl
_tpl.env.globals["mfa_codes_left"] = codes_left


# ---------- one-time setup codes ----------
SETUP_HOURS = 24
REENROLL = 15 * 60


def _flat(code: str) -> str: return "".join(c for c in (code or "").upper() if c in ALPHA)


def any_enrolled(s) -> bool:
    return s.exec(select(User).where(User.is_admin == True, User.mfa_on == True)).first() is not None


def make_setup_code(s, target, actor_id, why) -> str:
    """A fresh one-time setup code for one admin account (older unused ones stop working). Returns it once, in the clear."""
    from .models import AuthToken
    from .security import token_hash
    for x in s.exec(select(AuthToken).where(AuthToken.user_id == target.id, AuthToken.kind == "mfasetup", AuthToken.used == False)).all():
        x.used = True; s.add(x)
    code = "".join(secrets.choice(ALPHA) for _ in range(12))
    tok = AuthToken(user_id=target.id, kind="mfasetup", token_hash=secrets.token_hex(24), expires=datetime.utcnow() + timedelta(hours=SETUP_HOURS))
    s.add(tok); s.flush()
    tok.token_hash = token_hash(f"mfasetup:{tok.id}:{code}")
    event(s, target, "mfa_setup_code_issued", why, actor=actor_id); s.commit()
    return f"{code[:4]}-{code[4:8]}-{code[8:]}"


def _bootstrap_digest(code: str) -> str: return hashlib.sha256(("bootstrap:" + code.strip()).encode()).hexdigest()[:32]


def setup_claim(s, req, user, code):
    """What lets this admin enroll now: ("reenroll", None) / ("code", token) / ("bootstrap", digest) / (None, None).
    Nothing is used up here; claim_done() does that after the authenticator code was also right."""
    from .models import AuthToken
    from .security import token_hash
    w = req.session.get("mfa_reenroll")
    if w and w[0] == user.id and time.time() - w[1] < REENROLL: return "reenroll", None
    flat = _flat(code)
    if len(flat) == 12:
        for tok in s.exec(select(AuthToken).where(AuthToken.user_id == user.id, AuthToken.kind == "mfasetup", AuthToken.used == False)).all():
            if tok.expires > datetime.utcnow() and hmac.compare_digest(tok.token_hash, token_hash(f"mfasetup:{tok.id}:{flat}")):
                return "code", tok
    boot = os.getenv("MFA_SETUP_CODE", "").strip()
    if len(boot) >= 20 and code and hmac.compare_digest(code.strip().encode(), boot.encode()) and not any_enrolled(s):
        d = _bootstrap_digest(boot)
        if not s.exec(select(VerificationEvent).where(VerificationEvent.action == "mfa_bootstrap_used", VerificationEvent.note == d)).first():
            return "bootstrap", d
    return None, None


def claim_done(s, req, user, kind, ref):
    if kind == "code": ref.used = True; s.add(ref)
    elif kind == "bootstrap": event(s, user, "mfa_bootstrap_used", ref)   # the server-settings code never works again
    req.session.pop("mfa_reenroll", None)


def _tell_admins(s, subject, text, skip=()):
    for a in s.exec(select(User).where(User.is_admin == True)).all():
        if a.id not in skip: _tell(a, subject, text)


# ---------- log, lock ----------
def event(s, user, action, note="", actor=None):
    s.add(VerificationEvent(user_id=user.id, actor_id=user.id if actor is None else actor, action=action, note=note[:300]))


def locked_for(user) -> int:
    """Seconds left on a lock after too many wrong codes (0 = not locked)."""
    u = user.mfa_locked_until
    return max(0, int((u - datetime.utcnow()).total_seconds())) if u else 0


def failed(s, user, where):
    user.mfa_fails = (user.mfa_fails or 0) + 1
    event(s, user, "mfa_failed", f"wrong code at {where} ({user.mfa_fails} in a row)")
    if user.mfa_fails >= LOCK_AFTER:
        user.mfa_locked_until, user.mfa_fails = datetime.utcnow() + timedelta(minutes=LOCK_MIN), 0
        event(s, user, "mfa_locked", f"{LOCK_AFTER} wrong codes: code entry locked for {LOCK_MIN} minutes")
    s.add(user); s.commit()


def ok(s, req, user, action, note=""):
    user.mfa_fails, user.mfa_locked_until = 0, None
    event(s, user, action, note); s.add(user); s.commit()
    req.session["mfa_uid"], req.session["mfa_at"] = user.id, time.time()


# ---------- the gate ----------
def fresh(req: Request, user, within: int = FRESH) -> bool:
    return bool(user and user.mfa_on and req.session.get("mfa_uid") == user.id and time.time() - req.session.get("mfa_at", 0) < within)


def _target(req: Request) -> str:
    """Where to go back after the code: this page for a GET, the admin page the form was on for a POST."""
    if req.method == "GET": return req.url.path
    from urllib.parse import urlparse
    ref = urlparse(req.headers.get("referer", "")).path
    return ref if ref.startswith("/admin") else "/admin/verification"


def gate(req: Request, user, recent: bool = False):
    """None when the admin may continue, else a redirect to set up or confirm the two-step code.
    recent=True: the code must be from the last STEP_UP seconds (rule changes, resets, new recovery codes)."""
    if not required(): return None
    if fresh(req, user, STEP_UP if recent else FRESH): return None
    nxt = _target(req)
    if user and user.mfa_on: return go("/mfa/verify?next=" + nxt + ("&again=1" if recent and fresh(req, user) else ""))
    return go("/mfa/setup?next=" + nxt)


def admin_guard(req: Request):
    """Called by the middleware for every /admin path, before any route runs. Returns a redirect or None."""
    if not required(): return None
    uid = req.session.get("uid")
    if not uid: return None                          # not signed in: the route itself refuses
    with Session(engine) as s:
        u = s.get(User, uid)
        if not u or u.banned or not u.is_admin: return None   # not an admin: the route itself refuses
        if req.session.get("pv") not in (None, pw_stamp(u)): return None   # logged out by a password change: me() handles it
        if fresh(req, u): return None
        nxt = _target(req)
        return RedirectResponse(("/mfa/verify" if u.mfa_on else "/mfa/setup") + "?next=" + nxt, status_code=303)


def _next(n): return n if isinstance(n, str) and n.startswith("/admin") and "//" not in n else "/admin/verification"


def _admin(user):
    if not (user and user.is_admin): raise HTTPException(404)


def _locked(req, user, mode, next_):
    w = locked_for(user)
    return render(req, "mfa.html", user, mode=mode, next=next_, locked=(w + 59) // 60) if w else None


# ---------- setup ----------
def _qr(uri):
    import qrcode, qrcode.image.svg
    buf = io.BytesIO(); qrcode.make(uri, image_factory=qrcode.image.svg.SvgPathImage, box_size=8, border=2).save(buf)
    svg = buf.getvalue().decode(); return svg[svg.index("<svg"):]


@app.get("/mfa/setup")
def setup_page(req: Request, next: str = "/admin/verification", user=Depends(me)):
    _admin(user)
    if user.mfa_on: return go("/mfa/verify?next=" + _next(next))
    try: sec = unseal(req.session["mfa_new"])
    except Exception:
        sec = base64.b32encode(secrets.token_bytes(20)).decode().rstrip("=")
        req.session["mfa_new"] = seal(sec)        # the cookie holds it sealed, never in the clear
    uri = f"otpauth://totp/Crossroads:{user.email}?secret={sec}&issuer=Crossroads"
    w = req.session.get("mfa_reenroll")
    reenroll = bool(w and w[0] == user.id and time.time() - w[1] < REENROLL)
    return render(req, "mfa.html", user, mode="setup", svg=_qr(uri), secret=sec, next=_next(next), err=req.query_params.get("e", ""),
                  reenroll=reenroll, locked=(locked_for(user) + 59) // 60)


@app.post("/mfa/setup", dependencies=[limited("mfasetup", 10, 3600)])
def setup_confirm(req: Request, code: str = Form(""), password: str = Form(""), setup_code: str = Form(""), next: str = Form("/admin/verification"),
                  user=Depends(me), s: Session = Depends(get_session)):
    _admin(user)
    nx = _next(next)
    if user.mfa_on: return go("/mfa/verify?next=" + nx)   # replacing an authenticator needs a recovery code or a reset first
    lk = _locked(req, user, "setup", nx)
    if lk: return lk
    if not check_password(password, user.password_hash):
        failed(s, user, "setup (password)"); return go("/mfa/setup?e=pw&next=" + nx)
    kind, ref = setup_claim(s, req, user, setup_code)
    if not kind:
        failed(s, user, "setup (setup code)"); return go("/mfa/setup?e=sc&next=" + nx)
    try: sec = unseal(req.session.get("mfa_new", ""))
    except Exception: return go("/mfa/setup?e=1&next=" + nx)
    if not use(user, sec, code):
        failed(s, user, "setup"); return go("/mfa/setup?e=1&next=" + nx)
    user.mfa_secret, user.mfa_on = seal(sec), True
    codes = new_codes(user)
    claim_done(s, req, user, kind, ref)
    ok(s, req, user, "mfa_enrolled", f"authenticator app set up ({ {'code': 'one-time setup code', 'bootstrap': 'first-admin setup code from the server settings', 'reenroll': 'after a recovery code'}[kind] }); 10 recovery codes issued")
    req.session.pop("mfa_new", None)
    _tell_admins(s, "Two-step sign-in was turned on for a Crossroads admin account",
                 f"An authenticator app was just set up on the admin account {user.email}. If this was not expected, "
                 "change that account's password now and reset its two-step sign-in.")
    return render(req, "mfa.html", user, mode="codes", codes=codes, next=nx)   # shown this once, never stored in the clear


# ---------- confirm ----------
@app.get("/mfa/verify")
def verify_page(req: Request, next: str = "/admin/verification", again: str = "", user=Depends(me)):
    _admin(user)
    if not user.mfa_on: return go("/mfa/setup?next=" + _next(next))
    return render(req, "mfa.html", user, mode="verify", next=_next(next), err=req.query_params.get("e", ""), again=again,
                  locked=(locked_for(user) + 59) // 60, left=codes_left(user))


@app.post("/mfa/verify", dependencies=[limited("mfaverify", 20, 900)])
def verify_confirm(req: Request, code: str = Form(""), next: str = Form("/admin/verification"), user=Depends(me), s: Session = Depends(get_session)):
    _admin(user)
    nx = _next(next)
    if not user.mfa_on: return go("/mfa/setup?next=" + nx)
    lk = _locked(req, user, "verify", nx)
    if lk: return lk
    try: good = use(user, unseal(user.mfa_secret), code)
    except Exception: good = False
    if not good:
        failed(s, user, "sign-in"); return go("/mfa/verify?e=1&next=" + nx)
    ok(s, req, user, "mfa_verified", "code confirmed")
    return go(nx)


# ---------- lost phone ----------
@app.post("/mfa/recover", dependencies=[limited("mfarecover", 10, 3600)])
def recover(req: Request, code: str = Form(""), password: str = Form(""), next: str = Form("/admin/verification"),
            user=Depends(me), s: Session = Depends(get_session)):
    """Password + one recovery code: the old authenticator is removed and setup starts again (the code is used up)."""
    _admin(user)
    nx = _next(next)
    if not user.mfa_on: return go("/mfa/setup?next=" + nx)
    lk = _locked(req, user, "verify", nx)
    if lk: return lk
    if not (check_password(password, user.password_hash) and use_recovery(user, code)):
        failed(s, user, "recovery"); return go("/mfa/verify?e=rec&next=" + nx)
    user.mfa_secret, user.mfa_on, user.mfa_last_step = "", False, 0
    event(s, user, "mfa_recovery_used", f"a recovery code removed the authenticator ({codes_left(user)} codes left); setting up a new one")
    user.mfa_fails, user.mfa_locked_until = 0, None
    s.add(user); s.commit()
    req.session.pop("mfa_at", None); req.session.pop("mfa_new", None)
    req.session["mfa_reenroll"] = [user.id, time.time()]   # 15 minutes to set up the new phone in this browser, no setup code needed
    _tell_admins(s, "A recovery code was used on a Crossroads admin account",
                 f"A recovery code was just used to remove the authenticator app from the admin account {user.email}. "
                 "If this was not expected, change that account's password now and reset its two-step sign-in.")
    return go("/mfa/setup?next=" + nx)


@app.post("/mfa/codes", dependencies=[limited("mfacodes", 5, 3600)])
def regenerate(req: Request, password: str = Form(""), user=Depends(me), s: Session = Depends(get_session)):
    """New recovery codes (the old ones stop working): needs the password and a code from the last 10 minutes."""
    _admin(user)
    g = gate(req, user, recent=True)
    if g: return g
    if not check_password(password, user.password_hash):
        failed(s, user, "new recovery codes (password)"); return go("/mfa/verify?e=pw&next=/admin")
    codes = new_codes(user)
    event(s, user, "mfa_codes_regenerated", "10 new recovery codes; the old ones no longer work"); s.add(user); s.commit()
    return render(req, "mfa.html", user, mode="codes", codes=codes, next="/admin")


def _tell(user, subject, text):
    try:
        from .mail import send_mail
        send_mail(user.email, subject, text)
    except Exception as e: print(">>> MFA NOTICE EMAIL FAILED", type(e).__name__, e)


@app.post("/admin/users/{uid}/mfa/reset", dependencies=[limited("mfareset", 10, 3600)])
def mfa_reset(req: Request, uid: int, user=Depends(me), s: Session = Depends(get_session)):
    """Lost phone and no recovery code: ANOTHER admin, with a code from the last 10 minutes, removes the authenticator.
    A new one-time setup code is shown to that admin to hand over in person; EVERY admin is emailed, so a compromised
    admin cannot do this silently (and still cannot sign in as the other: that also needs the other's password)."""
    if not (user and user.is_admin) or uid == user.id: raise HTTPException(404)
    g = gate(req, user, recent=True)
    if g: return g
    u = s.get(User, uid)
    if not u or not u.is_admin: raise HTTPException(404)
    u.mfa_secret, u.mfa_on, u.mfa_last_step, u.mfa_recovery, u.mfa_fails, u.mfa_locked_until = "", False, 0, "", 0, None
    s.add(u); event(s, u, "mfa_reset", "two-step authenticator removed by another admin", actor=user.id); s.commit()
    code = make_setup_code(s, u, user.id, f"issued with a reset by {user.email}")
    _tell_admins(s, "An admin's two-step sign-in was reset on Crossroads",
                 f"{user.email} removed the authenticator app from the admin account {u.email} and received a one-time setup code "
                 "for it. If this was not agreed, change both accounts' passwords now.")
    return render(req, "mfa.html", user, mode="issued", issued=code, target=u, hours=SETUP_HOURS)


@app.post("/admin/users/{uid}/mfa/setup-code", dependencies=[limited("mfainvite", 10, 3600)])
def mfa_setup_code(req: Request, uid: int, user=Depends(me), s: Session = Depends(get_session)):
    """A one-time setup code for ANOTHER admin account that has no authenticator yet (a new second admin)."""
    if not (user and user.is_admin) or uid == user.id: raise HTTPException(404)
    g = gate(req, user, recent=True)
    if g: return g
    u = s.get(User, uid)
    if not u or not u.is_admin or u.mfa_on: raise HTTPException(404)
    code = make_setup_code(s, u, user.id, f"issued by {user.email}")
    _tell_admins(s, "A two-step setup code was issued on Crossroads",
                 f"{user.email} issued a one-time setup code for the admin account {u.email}. It works for {SETUP_HOURS} hours, once. "
                 "If this was not agreed, change both accounts' passwords now.")
    return render(req, "mfa.html", user, mode="issued", issued=code, target=u, hours=SETUP_HOURS)


# ---------- break glass: someone with server access, when no admin can sign in ----------
def console_reset(email: str) -> bool:
    with Session(engine) as s:
        u = s.exec(select(User).where(User.email == email.strip().lower())).first()
        if not u or not u.is_admin: return False
        u.mfa_secret, u.mfa_on, u.mfa_last_step, u.mfa_recovery, u.mfa_fails, u.mfa_locked_until = "", False, 0, "", 0, None
        s.add(u); event(s, u, "mfa_reset", "two-step authenticator removed from the server console (break-glass)", actor=0); s.commit()
        return True


def console_setup_code(email: str):
    """A one-time setup code for an admin account without an authenticator, from the server console. None if not possible."""
    with Session(engine) as s:
        u = s.exec(select(User).where(User.email == email.strip().lower())).first()
        if not u or not u.is_admin or u.mfa_on: return None
        code = make_setup_code(s, u, 0, "issued from the server console")
        _tell_admins(s, "A two-step setup code was issued on Crossroads",
                     f"A one-time setup code for the admin account {u.email} was issued from the server console.")
        return code
