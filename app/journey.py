"""Collaboration journey: one strip on the project page that says where a team is and what to do next, plus the
reminders that keep it moving without anyone chasing the team.

Stages come only from what really happened (seats filled, milestones planned and ticked off by the team, the lead's
completion confirmed by members); nothing here marks progress on its own. Daily (run_reminders):
  * a milestone due within 2 days: one reminder to the team
  * a milestone past its date and not ticked: one overdue notice to the team
  * every milestone ticked and the project not completed: one prompt to the lead to record the outcome
Weekly (weekly_summary, Mondays): a short summary to each team that did something or has something due.
Each notice is sent once (timestamps on the row), so a restart or a second run never repeats it.
"""
import logging
from datetime import datetime, timedelta, date
from sqlmodel import Session, select
from .db import engine
from .models import Project, Role, Application, Milestone, TeamTask, User, Notification

log = logging.getLogger("journey")
STAGES = [("discover", "Discovery"), ("form", "Team formation"), ("plan", "Planning"), ("run", "Execution"), ("done", "Completion")]


def today_tw():
    return (datetime.utcnow() + timedelta(hours=8)).date()


def _d(s):
    try: return date.fromisoformat(s) if s else None
    except ValueError: return None


def team_ids(s, pr):
    acc = s.exec(select(Application.user_id).join(Role, Role.id == Application.role_id)
                 .where(Role.project_id == pr.id, Application.status == "accepted", Role.advisor == False)).all()
    return [pr.owner_id] + [u for u in acc if u != pr.owner_id]


def journey(s, pr, user, ti, tasks=None):
    """What the strip shows. ti: team_info(); tasks: workspace.tasks_for() (may be None)."""
    today = today_tw()
    ms = s.exec(select(Milestone).where(Milestone.project_id == pr.id).order_by(Milestone.done, Milestone.due == "", Milestone.due, Milestone.id)).all()
    seats = [r for r in s.exec(select(Role).where(Role.project_id == pr.id)).all() if not r.advisor]
    open_seats = [r for r in seats if not r.filled]
    members = ti["members"]
    names = {pr.owner_id: s.get(User, pr.owner_id)} | {u.id: u for u, _ in members}
    dated = [m for m in ms if m.due]
    done_ms = [m for m in ms if m.done]
    flags = {
        "discover": bool(members),
        "form": bool(members) and (not open_seats or bool(dated)),   # a team that has started planning has formed, even with a seat still open
        "plan": bool(dated),
        "run": bool(ms) and len(done_ms) == len(ms),
        "done": pr.status == "completed",
    }
    if flags["done"]: flags = {k: True for k in flags}
    cur = next((k for k, _ in STAGES if not flags[k]), None)   # stages are passed in order: the first one not reached is current
    seen_cur = False; stages = []
    for k, l in STAGES:
        if k == cur: seen_cur = True
        stages.append(dict(key=k, label=l, state="current" if k == cur else ("todo" if seen_cur else "done")))
    rows = []
    for m in ms:
        d = _d(m.due); late = bool(d and not m.done and d < today); soon = bool(d and not m.done and 0 <= (d - today).days <= 2)
        rows.append(dict(m=m, owner=names.get(m.owner_id), late=late, soon=soon, days=(d - today).days if d else None))
    nxt = next((r for r in rows if not r["m"].done), None)
    is_owner = bool(user and user.id == pr.owner_id)
    gap = ti["gap"]
    if cur == "discover":
        step = ("Invite people who complete your team: see the suggestions below." if is_owner else "The lead is looking for teammates.")
    elif cur == "form":
        miss = ", ".join(gap.get("must_missing") or [])
        step = f"{len(open_seats)} seat{'s' if len(open_seats) != 1 else ''} still open" + (f" · missing: {miss}" if miss else "") + "."
    elif cur == "plan":
        step = "Plan your first milestone: what, by when, and who owns it."
    elif cur == "run":
        if nxt:
            who = f" ({nxt['owner'].name or nxt['owner'].handle})" if nxt["owner"] else ""
            when = (f"was due {nxt['m'].due}" if nxt["late"] else f"due {nxt['m'].due}") if nxt["m"].due else "no date yet"
            step = f"Next: {nxt['m'].title}{who}, {when}."
        else: step = "Add the next milestone."
    elif cur == "done":
        step = ("Every milestone is done. Mark the project complete and confirm what each person did." if is_owner
                else "Every milestone is done. The lead can now record the outcome.")
    else:
        step = f"Completed{(' on ' + pr.completed_at.strftime('%Y-%m-%d')) if getattr(pr, 'completed_at', None) else ''}. It is on each member's track record."
    task_rows = list(tasks or [])
    return dict(stages=stages, current=cur, step=step, rows=rows, ms_done=len(done_ms), ms_total=len(ms),
                late=sum(1 for r in rows if r["late"]), people=[names[i] for i in names if names[i]],
                tasks_done=sum(1 for t in task_rows if t.done),
                tasks_total=len(task_rows))


# ---------- automatic reminders (scheduled in main.py) ----------
def claim(s, model, rid, col, now, also=None):
    """Mark a notice as sent before sending it, in one conditional UPDATE: only the run whose UPDATE changed the row
    sends, so two overlapping runs (a restart catch-up and the daily job) can never both send. At most once."""
    from sqlalchemy import update
    tbl = model.__table__
    vals = {col: now}
    if also: vals[also] = __import__("sqlalchemy").func.coalesce(getattr(tbl.c, also), now)
    r = s.exec(update(tbl).where(tbl.c.id == rid, getattr(tbl.c, col) == None).values(**vals))
    s.commit()
    return r.rowcount == 1


def run_reminders(today=None):
    from .notify import notify
    today = today or today_tw(); now = datetime.utcnow(); sent = 0
    with Session(engine) as s:
        for m in s.exec(select(Milestone).where(Milestone.done == False, Milestone.due != "")).all():
          try:
            pr = s.get(Project, m.project_id); d = _d(m.due)
            if not pr or not d or pr.status == "completed" or (pr.origin or "real") != "real": continue
            link = f"/projects/{pr.id}#ms-{m.id}"   # one link per milestone, so two notices never merge into one
            if d < today and not m.late_at:
                if not claim(s, Milestone, m.id, "late_at", now, also="soon_at"): continue
                notify(s, team_ids(s, pr), "milestone", f"Overdue on {pr.title}: “{m.title}” was due {m.due}. Tick it off if it's done, or set a new date.", link, pr.id); sent += 1
            elif 0 <= (d - today).days <= 2 and not m.soon_at:
                if not claim(s, Milestone, m.id, "soon_at", now): continue
                notify(s, team_ids(s, pr), "milestone", f"Coming up on {pr.title}: “{m.title}” is due {m.due}.", link, pr.id); sent += 1
          except Exception as e: s.rollback(); log.error("milestone reminder %s failed: %s", m.id, e)   # one bad row never stops the rest
        for pr in s.exec(select(Project).where(Project.status != "completed", Project.wrapup_at == None)).all():
            if (pr.origin or "real") != "real": continue
            ms = s.exec(select(Milestone).where(Milestone.project_id == pr.id)).all()
            if ms and all(x.done for x in ms) and len(team_ids(s, pr)) > 1:
                if not claim(s, Project, pr.id, "wrapup_at", now): continue
                notify(s, [pr.owner_id], "milestone", f"Every milestone on {pr.title} is done. Ready to mark it complete and record what each person did?", f"/projects/{pr.id}#complete", pr.id); sent += 1
    return sent


def weekly_summary(now=None):
    """One line per active team: what got done in the last 7 days and what is due next."""
    from .notify import notify
    now = now or datetime.utcnow(); since = now - timedelta(days=7); today = (now + timedelta(hours=8)).date(); sent = 0
    with Session(engine) as s:
        for pr in s.exec(select(Project).where(Project.status != "completed")).all():
            if (pr.origin or "real") != "real": continue
            ids = team_ids(s, pr)
            if len(ids) < 2: continue
            tdone = len(s.exec(select(TeamTask.id).where(TeamTask.project_id == pr.id, TeamTask.done == True, TeamTask.done_at > since)).all())
            mdone = len(s.exec(select(Milestone.id).where(Milestone.project_id == pr.id, Milestone.done == True, Milestone.done_at > since)).all())
            nxt = [m for m in s.exec(select(Milestone).where(Milestone.project_id == pr.id, Milestone.done == False, Milestone.due != "")).all() if _d(m.due)]
            nxt.sort(key=lambda m: m.due)
            if not (tdone or mdone or nxt): continue
            if s.exec(select(Notification.id).where(Notification.project_id == pr.id, Notification.kind == "teamweek",
                                                   Notification.created > now - timedelta(days=6))).first(): continue   # already sent this week
            bits = []
            if tdone or mdone: bits.append(f"{tdone} checklist item{'s' if tdone != 1 else ''} and {mdone} milestone{'s' if mdone != 1 else ''} done this week")
            if nxt: bits.append(f"next: “{nxt[0].title}” due {nxt[0].due}")
            notify(s, ids, "teamweek", f"{pr.title}: " + "; ".join(bits) + ".", f"/projects/{pr.id}#journey", pr.id, instant_ok=False)
            sent += 1
    return sent
