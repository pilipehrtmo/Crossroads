"""Pages for the two discovery views: /discover (where your skills are needed) and /map (cross-university links)."""
from fastapi import Request, Depends
from sqlmodel import Session, select
from .db import get_session
from .main import app, render, me, go, pick_lang


def wanted_skills(s, user, n=6):
    """Must-have skills the open seats of real, open projects ask for most, without the ones this person has."""
    from collections import Counter
    from .models import Project, Role
    from .skills import tags
    q = select(Role.skills).join(Project, Project.id == Role.project_id).where(Project.status == "open", Project.origin == "real",
        Project.owner_id != user.id, Role.filled == False, Role.advisor == False)  # noqa: E712
    from .semantic import Skills
    mine, c = Skills(tags(user.skills)), Counter()
    for txt in s.exec(q).all(): c.update(t for t in set(tags(txt)) if t not in mine)
    return c.most_common(n)


@app.get("/discover")
def discover_page(req: Request, user=Depends(me), s: Session = Depends(get_session)):
    if not user: return go("/login?next=/discover")
    from . import potential as PT
    from .foryou import Me
    lang = pick_lang(req)
    rows = PT.discover(s, user, lang)
    comps = PT.competitions(s, user, lang) if not user.is_faculty else []
    return render(req, "discover.html", user, rows=rows, comps=comps, missing=Me(user).missing(), wanted=[] if rows else wanted_skills(s, user))


@app.get("/map")
def map_page(req: Request, user=Depends(me), s: Session = Depends(get_session)):
    from . import collab_map as CM
    return render(req, "map.html", user, m=CM.cached(s, pick_lang(req)))
