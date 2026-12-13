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


def check(secret: str, code: str, t=None) -> bool:
    code = "".join(c for c in (code or "") if c.isdigit())
    now = t or time.time()
    return len(code) == 6 and any(hmac.compare_digest(totp(secret, now + d * 30), code) for d in (-1, 0, 1))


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
    sec = req.session.get("mfa_new")
    if not sec or not check(sec, code): return go("/mfa/setup?e=1&next=" + _next(next))
    user.mfa_secret, user.mfa_on = seal(sec), True; s.add(user); s.commit()
    req.session.pop("mfa_new", None); req.session["mfa_uid"], req.session["mfa_at"] = user.id, time.time()
    return go(_next(next))


@app.get("/mfa/verify")
def verify_page(req: Request, next: str = "/admin/verification", user=Depends(me)):
    if not (user and user.is_admin): raise HTTPException(404)
    if not user.mfa_on: return go("/mfa/setup?next=" + _next(next))
    return render(req, "mfa.html", user, mode="verify", next=_next(next), err=req.query_params.get("e", ""))


@app.post("/mfa/verify", dependencies=[limited("mfaverify", 10, 900)])
def verify_confirm(req: Request, code: str = Form(""), next: str = Form("/admin/verification"), user=Depends(me)):
    if not (user and user.is_admin and user.mfa_on): raise HTTPException(404)
    try: ok = check(unseal(user.mfa_secret), code)
    except Exception: ok = False
    if not ok: return go("/mfa/verify?e=1&next=" + _next(next))
    req.session["mfa_uid"], req.session["mfa_at"] = user.id, time.time()
    return go(_next(next))
