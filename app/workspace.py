"""Team workspace: a small shared checklist for a team after people join (not a chat).

Who sees and edits it: the lead, accepted members and accepted advisors (advisor.people / roles_of), and admins.
Anyone on the team can add an item and tick items off; an item is deleted only by the person who wrote it or the lead.
Pinned links already exist: the project's links marked "Team only" (shown only to the team on the project page).
"""
from datetime import datetime
from fastapi import Request, Depends, Form, HTTPException
from sqlmodel import Session, select
from .models import Project, TeamTask
from .main import app, me, go, limited
from .db import get_session
from .advisor import people, roles_of

MAX_TASKS = 60


def can_use(s, pr, user):
    return bool(user and pr and roles_of(user, people(s, pr))["insider"])


def tasks_for(s, pr, user):
    if not can_use(s, pr, user): return None
    return s.exec(select(TeamTask).where(TeamTask.project_id == pr.id).order_by(TeamTask.done, TeamTask.id)).all()


@app.post("/projects/{pid}/tasks", dependencies=[limited("taskadd", 120, 3600)])
def task_add(pid: int, title: str = Form(""), user=Depends(me), s: Session = Depends(get_session)):
    pr = s.get(Project, pid)
    if not pr: raise HTTPException(404)
    if not can_use(s, pr, user): raise HTTPException(403, "Only the team can change its checklist.")
    title = " ".join(title.split())[:140]
    if len(title) < 2: return go(f"/projects/{pid}?n=taskshort#workspace")
    if len(s.exec(select(TeamTask.id).where(TeamTask.project_id == pid)).all()) >= MAX_TASKS: return go(f"/projects/{pid}?n=taskmax#workspace")
    s.add(TeamTask(project_id=pid, title=title, created_by=user.id)); s.commit()
    return go(f"/projects/{pid}#workspace")


@app.post("/tasks/{tid}/{action}", dependencies=[limited("taskedit", 300, 3600)])
def task_edit(tid: int, action: str, user=Depends(me), s: Session = Depends(get_session)):
    t = s.get(TeamTask, tid); pr = s.get(Project, t.project_id) if t else None
    if not pr or action not in ("toggle", "delete"): raise HTTPException(404)
    if not can_use(s, pr, user): raise HTTPException(403, "Only the team can change its checklist.")
    if action == "toggle":
        t.done = not t.done; t.done_by, t.done_at = (user.id, datetime.utcnow()) if t.done else (0, None); s.add(t)
    elif user.id in (t.created_by, pr.owner_id) or user.is_admin: s.delete(t)
    s.commit()
    return go(f"/projects/{pr.id}#workspace")
