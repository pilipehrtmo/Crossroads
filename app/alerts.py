"""Project alerts: tell students about newly published projects that fit them, even when they are not on the site.

Who is told about a new project, for ONE open seat (not an advisor seat) that has must-have skills:
  * a verified student (the student badge), not banned, with skills on their profile;
  * whose skills cover EVERY must-have skill of that seat, by the same rule as everywhere else (matching.coverage:
    exact skill, alias, or a very close synonym when MiniLM is on). Nice-to-have skills never make up for a missing one;
  * who may join it (eligibility.for_project: professor-led research is for its own university only);
  * who is not the lead, not already on the team or an applicant, and has not blocked or been blocked by the lead;
  * real people only hear about real projects (sample and demo content never reaches them);
  * whose setting (User.project_alerts) is "instant" (one notification when the project is published) or "weekly"
    (one notification a week listing the week's matches). "off" = never.
Each person hears about each project at most once (ProjectAlert, unique per person and project). Emails follow the
person's normal email setting; the alert itself lives in the bell like every other notification.
No score is shown: the message says which seat's must-have skills they cover, which is exactly what was checked.
"""
import os, threading
from datetime import datetime, timedelta
from fastapi import Request, Depends, Form
from sqlalchemy.exc import IntegrityError
from sqlmodel import Session, select
from .models import User, Project, Role, Application, ProjectAlert
from .main import app, render, me, go, limited, days_left
from .db import get_session

PREFS = ["off", "instant", "weekly"]


def _matches(s, pr, users=None):
    """[(user, role)] for one project: the first open seat each eligible person fully covers."""
    from .matching import coverage
    from .eligibility import for_project
    from .invites import blocked
    if pr.status != "open": return []
    d = days_left(pr.deadline)
    if d is not None and d < 0: return []
    seats = [r for r in s.exec(select(Role).where(Role.project_id == pr.id, Role.filled == False, Role.advisor == False).order_by(Role.id)).all() if (r.skills or "").strip()]
    if not seats: return []
    owner = s.get(User, pr.owner_id)
    if not owner: return []
    real = (pr.origin or "real") == "real" and (owner.origin or "real") == "real"
    inside = set(s.exec(select(Application.user_id).join(Role, Role.id == Application.role_id).where(Role.project_id == pr.id)).all())
    if users is None:
        users = s.exec(select(User).where(User.verified == True, User.banned == False, User.role != "faculty", User.skills != "")).all()
    out = []
    for u in users:
        if u.id == pr.owner_id or u.id in inside or not u.verified or u.banned or u.role == "faculty" or not (u.skills or "").strip(): continue
        if ((u.origin or "real") == "real") != real: continue   # real people never meet sample or demo projects (and the other way round)
        if blocked(s, pr.owner_id, u.id): continue
        for r in seats:
            c = coverage(u.skills, r)
            if c["must"] and not c["must_missing"] and for_project(s, u, pr, r)[0]:
                out.append((u, r)); break
    return out


def _claim(s, uid, pid, rid, mode, now):
    """Record that this person is told about this project. False = they already were (unique per person and project)."""
    if s.exec(select(ProjectAlert.id).where(ProjectAlert.user_id == uid, ProjectAlert.project_id == pid)).first(): return False
    s.add(ProjectAlert(user_id=uid, project_id=pid, role_id=rid, mode=mode, sent_at=now if mode == "weekly" else None, created=now))
    try: s.commit(); return True
    except IntegrityError: s.rollback(); return False   # another run told them a moment ago


def publish_now(pid, engine=None):
    """Right after a project is published: instant alerts. Returns how many people were told."""
    from .notify import notify
    if engine is None:
        from .db import engine
    n = 0; now = datetime.utcnow()
    with Session(engine) as s:
        pr = s.get(Project, pid)
        if not pr: return 0
        users = s.exec(select(User).where(User.project_alerts == "instant", User.verified == True, User.banned == False, User.skills != "")).all()
        for u, r in _matches(s, pr, users):
            if _claim(s, u.id, pr.id, r.id, "instant", now):
                notify(s, [u.id], "project_match", f"New project that fits your skills: {pr.title} needs a {r.name}", f"/projects/{pr.id}#seat-{r.id}", pr.id, pr.owner_id)
                n += 1
    return n


def on_publish(pid):
    """Called by the publish route. Runs in the background so publishing never waits for matching."""
    def run():
        try: publish_now(pid)
        except Exception as e: print(">>> project alerts failed:", type(e).__name__, str(e)[:200], flush=True)
    if os.getenv("ALERTS_ASYNC", "1") == "0": run()
    else: threading.Thread(target=run, daemon=True).start()


def weekly(now=None, engine=None):
    """Once a week: one notification per person with "weekly" set, for the past week's projects that fit them."""
    from .notify import notify
    if engine is None:
        from .db import engine
    now = now or datetime.utcnow(); told = 0
    with Session(engine) as s:
        projs = s.exec(select(Project).where(Project.status == "open", Project.created > now - timedelta(days=7))).all()
        users = s.exec(select(User).where(User.project_alerts == "weekly", User.verified == True, User.banned == False, User.skills != "")).all()
        found = {}
        for pr in projs:
            for u, r in _matches(s, pr, users): found.setdefault(u.id, []).append((pr, r))
        for uid, items in found.items():
            new = [(pr, r) for pr, r in items if _claim(s, uid, pr.id, r.id, "weekly", now)]
            if not new: continue
            text = (f"This week's project that fits your skills: {new[0][0].title}" if len(new) == 1
                    else f"{len(new)} new projects this week fit your skills")
            notify(s, [uid], "project_digest", text, "/matches"); told += 1
    return told


def weekly_job():
    try: print(">>> weekly project alerts:", weekly(), flush=True)
    except Exception as e: print(">>> weekly project alerts failed:", type(e).__name__, str(e)[:200], flush=True)


@app.get("/matches")
def matches_page(req: Request, user=Depends(me), s: Session = Depends(get_session)):
    """The projects this person was told about in the last 60 days, with the seat that fits them."""
    if not user: return go("/login")
    rows = s.exec(select(ProjectAlert).where(ProjectAlert.user_id == user.id, ProjectAlert.created > datetime.utcnow() - timedelta(days=60))
                  .order_by(ProjectAlert.created.desc())).all()
    items = []
    for a in rows:
        pr = s.get(Project, a.project_id); r = s.get(Role, a.role_id) if a.role_id else None
        if not pr: continue
        d = days_left(pr.deadline)
        items.append(dict(a=a, p=pr, r=r, open=pr.status == "open" and not (d is not None and d < 0) and bool(r and not r.filled)))
    return render(req, "matches.html", user, items=items, prefs=PREFS)


@app.post("/profile/alerts", dependencies=[limited("alertpref", 30, 3600)])
def alerts_pref(pref: str = Form("weekly"), next: str = Form("/notifications"), user=Depends(me), s: Session = Depends(get_session)):
    if not user: return go("/login")
    user.project_alerts = pref if pref in PREFS else "weekly"; s.add(user); s.commit()
    return go((next if next in ("/notifications", "/matches", "/profile") else "/notifications") + "?n=alerts")
