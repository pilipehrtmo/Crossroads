"""Two-step sign-in (TOTP, RFC 6238) for admins, required before anyone opens a verification document or changes a
verification decision or the verification registry (MFA_REQUIRED=0 switches the requirement off, e.g. in tests).
Standard library only. The secret is sealed with a key derived from SECRET_KEY (HMAC-SHA256 keystream, encrypt-then-
MAC), so a copy of the database alone does not reveal it. A confirmed code is valid for this browser session for 12 h.
"""
import base64, hashlib, hmac, io, os, secrets, struct, time
from datetime import datetime
from fastapi import Request, Depends, Form, HTTPException
from sqlmodel import Session
from .main import app, render, me, go, limited, SECRET as SECRET_KEY
from .db import get_session

FRESH = 12 * 3600


def required() -> bool: return os.getenv("MFA_REQUIRED", "1") != "0"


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


def fresh(req: Request, user) -> bool:
    return bool(user and user.mfa_on and req.session.get("mfa_uid") == user.id and time.time() - req.session.get("mfa_at", 0) < FRESH)


def gate(req: Request, user):
    """None when the admin may continue, else a redirect to set up or confirm the two-step code."""
    if not required() or fresh(req, user): return None
    nxt = req.url.path if req.method == "GET" else "/admin/verification"
    return go(("/mfa/verify" if user and user.mfa_on else "/mfa/setup") + "?next=" + nxt)


def _next(n): return n if n.startswith("/admin") else "/admin/verification"


@app.get("/mfa/setup")
def setup_page(req: Request, next: str = "/admin/verification", user=Depends(me), s: Session = Depends(get_session)):
    if not (user and user.is_admin): raise HTTPException(404)
    if user.mfa_on: return go("/mfa/verify?next=" + _next(next))
    sec = req.session.get("mfa_new") or base64.b32encode(secrets.token_bytes(20)).decode().rstrip("=")
    req.session["mfa_new"] = sec
    uri = f"otpauth://totp/Crossroads:{user.email}?secret={sec}&issuer=Crossroads"
    import qrcode, qrcode.image.svg
    buf = io.BytesIO(); qrcode.make(uri, image_factory=qrcode.image.svg.SvgPathImage, box_size=8, border=2).save(buf)
    svg = buf.getvalue().decode(); svg = svg[svg.index("<svg"):]
    return render(req, "mfa.html", user, mode="setup", svg=svg, secret=sec, next=_next(next), err=req.query_params.get("e", ""))


@app.post("/mfa/setup", dependencies=[limited("mfasetup", 10, 3600)])
def setup_confirm(req: Request, code: str = Form(""), next: str = Form("/admin/verification"), user=Depends(me), s: Session = Depends(get_session)):
    if not (user and user.is_admin): raise HTTPException(404)
    if user.mfa_on: return go("/mfa/verify?next=" + _next(next))   # replacing an authenticator needs an admin reset first, never this form
    sec = req.session.get("mfa_new")
    if not sec or not use(user, sec, code): return go("/mfa/setup?e=1&next=" + _next(next))
    user.mfa_secret, user.mfa_on = seal(sec), True; s.add(user); s.commit()   # mfa_last_step was set by use()
    req.session.pop("mfa_new", None); req.session["mfa_uid"], req.session["mfa_at"] = user.id, time.time()
    return go(_next(next))


@app.get("/mfa/verify")
def verify_page(req: Request, next: str = "/admin/verification", user=Depends(me)):
    if not (user and user.is_admin): raise HTTPException(404)
    if not user.mfa_on: return go("/mfa/setup?next=" + _next(next))
    return render(req, "mfa.html", user, mode="verify", next=_next(next), err=req.query_params.get("e", ""))


@app.post("/mfa/verify", dependencies=[limited("mfaverify", 10, 900)])
def verify_confirm(req: Request, code: str = Form(""), next: str = Form("/admin/verification"), user=Depends(me), s: Session = Depends(get_session)):
    if not (user and user.is_admin and user.mfa_on): raise HTTPException(404)
    try: ok = use(user, unseal(user.mfa_secret), code)
    except Exception: ok = False
    if not ok: return go("/mfa/verify?e=1&next=" + _next(next))
    s.add(user); s.commit()
    req.session["mfa_uid"], req.session["mfa_at"] = user.id, time.time()
    return go(_next(next))


@app.post("/admin/users/{uid}/mfa/reset", dependencies=[limited("mfareset", 10, 3600)])
def mfa_reset(req: Request, uid: int, user=Depends(me), s: Session = Depends(get_session)):
    """Lost phone: ANOTHER admin, with a fresh code of their own, removes the authenticator; the person sets up a new one."""
    from .models import User
    if not (user and user.is_admin) or uid == user.id: raise HTTPException(404)
    g = gate(req, user)
    if g: return g
    u = s.get(User, uid)
    if not u: raise HTTPException(404)
    u.mfa_secret, u.mfa_on, u.mfa_last_step = "", False, 0; s.add(u); s.commit()
    from .models import VerificationEvent
    s.add(VerificationEvent(user_id=uid, actor_id=user.id, action="mfa_reset", note="two-step authenticator removed by another admin")); s.commit()
    return go("/admin?n=mfareset")
