"""Pages for the two discovery views: /discover (where your skills are needed) and /map (cross-university links)."""
from fastapi import Request, Depends
from sqlmodel import Session
from .db import get_session
from .main import app, render, me, go, pick_lang


@app.get("/discover")
def discover_page(req: Request, user=Depends(me), s: Session = Depends(get_session)):
    if not user: return go("/login?next=/discover")
    from . import potential as PT
    from .foryou import Me
    lang = pick_lang(req)
    rows = PT.discover(s, user, lang)
    comps = PT.competitions(s, user, lang) if not user.is_faculty else []
    return render(req, "discover.html", user, rows=rows, comps=comps, missing=Me(user).missing())


@app.get("/map")
def map_page(req: Request, user=Depends(me), s: Session = Depends(get_session)):
    from . import collab_map as CM
    return render(req, "map.html", user, m=CM.cached(s, pick_lang(req)))
