"""Sharing a project outside Crossroads: a public link with a preview card (Open Graph), LINE, a QR code and a
downloadable story card (drawn in the visitor's own browser, so Chinese titles render with their fonts).

Only what the project page already shows to a logged-out visitor is used: the title, kind, tagline or the start of the
description, the open seats and the join-by date. Never contacts, applications, documents, team-only links or members'
details. Example projects can be shared too (their page clearly says they are examples and take no applications);
demo projects (presentation accounts) and projects of banned accounts cannot.
"""
import io, re
from functools import lru_cache
from fastapi import HTTPException, Depends
from fastapi.responses import Response
from sqlmodel import Session
from .models import Project, User
from .main import app, BASE_URL
from .db import get_session


def shareable(s, pr):
    if not pr or (pr.origin or "real") not in ("real", "seed"): return False
    owner = s.get(User, pr.owner_id)
    return bool(owner and (owner.origin or "real") in ("real", "seed") and not owner.banned)


def public_url(pid): return f"{BASE_URL.rstrip('/')}/projects/{pid}"


def message(pr, seats, url, lang="en"):
    """The text that goes with a LINE or WhatsApp share, ending with the link. Only public details."""
    t = pr.title.strip()
    if lang == "zh":
        return (f"來加入 Crossroads 上的「{t}」！開放職位：{'、'.join(seats)}。在這裡申請：{url}" if seats
                else f"看看 Crossroads 上的「{t}」：{url}")
    return (f"Join \"{t}\" on Crossroads! Open seats: {', '.join(seats)}. Apply here: {url}" if seats
            else f"Check out \"{t}\" on Crossroads: {url}")


def summary(pr, n=180):
    t = re.sub(r"\s+", " ", (pr.tagline or pr.description or "")).strip()
    return t if len(t) <= n else t[:n - 1].rsplit(" ", 1)[0] + "…"


@lru_cache(maxsize=256)
def _qr_svg(url):
    import qrcode, qrcode.image.svg
    buf = io.BytesIO()
    qrcode.make(url, image_factory=qrcode.image.svg.SvgPathImage, box_size=10, border=2).save(buf)
    svg = buf.getvalue().decode()
    return svg[svg.index("<svg"):]


@app.get("/projects/{pid}/qr.svg")
def project_qr(pid: int, s: Session = Depends(get_session)):
    pr = s.get(Project, pid)
    if not shareable(s, pr): raise HTTPException(404)
    svg = _qr_svg(public_url(pid)).replace("<svg ", '<svg style="background:#fff" ', 1)
    return Response(svg, media_type="image/svg+xml", headers={"Cache-Control": "public, max-age=86400"})


@lru_cache(maxsize=256)
def _qr_png(url):
    import qrcode
    buf = io.BytesIO()
    qrcode.make(url, box_size=12, border=2).save(buf, format="PNG")
    return buf.getvalue()


@app.get("/projects/{pid}/qr.png")
def project_qr_png(pid: int, s: Session = Depends(get_session)):
    pr = s.get(Project, pid)
    if not shareable(s, pr): raise HTTPException(404)
    return Response(_qr_png(public_url(pid)), media_type="image/png", headers={"Cache-Control": "public, max-age=86400"})
