"""Application lifecycle: no application waits forever (seat applications and research-position applications).

Clock: an application's clock starts when it was sent (`at`, UTC). Applications that already existed when this feature
was switched on start their clock at that moment instead (DataVersion "app_lifecycle"), so a deploy never expires a
backlog nobody was warned about.

  day 3   the person who decides (project lead / professor) gets one reminder
  day 12  one more reminder: "expires in 2 days"
  day 14  the application expires. Expired is NOT a rejection: the applicant is told plainly, and may apply again
          while the project or position is still recruiting. Nothing is ever accepted or rejected automatically.

Every step is idempotent: each is one UPDATE ... WHERE <step not done yet>, so a second run, or two servers running
the job at once, can never send a notification twice. A pending application never holds a seat (only `accepted`
does), so an expired one frees nothing and blocks nothing. All times are UTC; dates shown to people are counted in days.

Project join-by dates (Taiwan calendar date, UTC+8): the lead is warned 3 days before, and the day after the date has
passed an open project is set to "Not recruiting" (the lead can reopen it with a new date). Nothing is deleted.
Only real projects: sample ([Example]) and demo projects are never changed by this job.
"""
from collections import defaultdict
from datetime import datetime, timedelta
from sqlalchemy import update as sa_update
from sqlmodel import Session, select
from .models import Application, Role, Project, OpeningApp, Opening, User, DataVersion, Notification

REMIND_DAYS, WARN_DAYS, EXPIRE_DAYS = 3, 12, 14
DEADLINE_WARN_DAYS = 3
KEY = "app_lifecycle"


def started(s, now=None):
    """When this feature was first switched on (recorded once)."""
    row = s.get(DataVersion, KEY)
    if not row:
        row = DataVersion(key=KEY, version="1", applied_at=now or datetime.utcnow(), summary="application reminders and expiry switched on")
        s.add(row); s.commit(); s.refresh(row)
    return row.applied_at


def clock(a, start):
    return max(a.at, start) if start else a.at


def expires_at(a, start):
    return clock(a, start) + timedelta(days=EXPIRE_DAYS)


def waiting_days(a, now=None):
    return max(0, ((now or datetime.utcnow()) - a.at).days)


def _claim(s, model, aid, col, now, need_pending=True):
    """Mark one step done in ONE statement that only succeeds the first time. True = this run owns the step."""
    q = sa_update(model).where(model.id == aid, getattr(model, col) == None)
    if need_pending: q = q.where(model.status == "pending")
    vals = {col: now}
    if col == "expired_at": vals["status"] = "expired"
    return s.execute(q.values(**vals)).rowcount == 1


def _plural(n, word): return f"{n} {word}{'s' if n != 1 else ''}"


def run(now=None, engine=None):
    """The hourly job. Returns counts (for tests and the log)."""
    from .notify import notify
    if engine is None:
        from .db import engine
    now = now or datetime.utcnow()
    out = dict(reminded=0, warned=0, expired=0, deadline_warned=0, closed=0)
    with Session(engine) as s:
        start = started(s, now)
        remind, warn = defaultdict(list), defaultdict(list)   # (lead, link, title, pid) -> applications
        for model, parent in ((Application, "seat"), (OpeningApp, "opening")):
            for a in s.exec(select(model).where(model.status == "pending")).all():
                base = clock(a, start)
                if parent == "seat":
                    r = s.get(Role, a.role_id); p = s.get(Project, r.project_id) if r else None
                    if not p: continue
                    owner, link, title, pid, what = p.owner_id, f"/projects/{p.id}#seats", p.title, p.id, "project"
                else:
                    o = s.get(Opening, a.opening_id)
                    if not o: continue
                    owner, link, title, pid, what = o.owner_id, f"/openings/{o.id}#applicants", o.title, None, "position"
                if now >= base + timedelta(days=EXPIRE_DAYS):
                    if _claim(s, model, a.id, "expired_at", now):
                        s.commit(); out["expired"] += 1
                        notify(s, [a.user_id], "app_expired",
                               f"Your application to {title} expired: there was no answer within {EXPIRE_DAYS} days. This is not a rejection, and you can apply again while it is still recruiting.",
                               link.split("#")[0], pid)
                        notify(s, [owner], "app_expired_lead", f"An application to {title} expired after {EXPIRE_DAYS} days without an answer", link, pid)
                    else: s.rollback()
                elif now >= base + timedelta(days=WARN_DAYS):
                    if _claim(s, model, a.id, "warned_at", now): s.commit(); warn[(owner, link, title, pid)].append(a); out["warned"] += 1
                    else: s.rollback()
                elif now >= base + timedelta(days=REMIND_DAYS):
                    if _claim(s, model, a.id, "reminded_at", now): s.commit(); remind[(owner, link, title, pid)].append(a); out["reminded"] += 1
                    else: s.rollback()
        for (owner, link, title, pid), xs in remind.items():
            notify(s, [owner], "app_reminder", f"{_plural(len(xs), 'application')} to {title} waiting for your answer", link, pid)
        for (owner, link, title, pid), xs in warn.items():
            notify(s, [owner], "app_warning", f"{_plural(len(xs), 'application')} to {title} will expire in {EXPIRE_DAYS - WARN_DAYS} days unless you answer", link, pid)
        out.update(deadlines(s, now))
    return out


def deadlines(s, now=None):
    """Join-by dates: warn the lead 3 days before (once), close recruitment once the date has passed (Taiwan time)."""
    from .notify import notify
    from .opps import today_tw
    from datetime import timezone
    today = (now.replace(tzinfo=timezone.utc).astimezone(timezone(timedelta(hours=8))).date() if now else today_tw())
    out = dict(deadline_warned=0, closed=0)
    for p in s.exec(select(Project).where(Project.status == "open", Project.deadline != "", Project.origin == "real")).all():   # sample content is left alone
        try: d = (datetime.strptime(p.deadline, "%Y-%m-%d").date() - today).days
        except ValueError: continue
        link = f"/projects/{p.id}"
        if 0 <= d <= DEADLINE_WARN_DAYS:
            text = f"{p.title}: recruitment closes on {p.deadline}"
            if not s.exec(select(Notification.id).where(Notification.user_id == p.owner_id, Notification.kind == "project_deadline", Notification.text == text)).first():
                notify(s, [p.owner_id], "project_deadline", text, link, p.id); out["deadline_warned"] += 1
        elif d < 0:
            if s.execute(sa_update(Project).where(Project.id == p.id, Project.status == "open").values(status="closed")).rowcount != 1:
                s.rollback(); continue
            s.commit(); out["closed"] += 1
            notify(s, [p.owner_id], "project_closed", f"{p.title} stopped recruiting: its join-by date ({p.deadline}) has passed. Set a new date and reopen it if you still need people.", link, p.id)
            waiting = s.exec(select(Application.user_id).join(Role, Role.id == Application.role_id)
                             .where(Role.project_id == p.id, Application.status == "pending")).all()
            if waiting:
                notify(s, list(set(waiting)), "project_closed_applicant",
                       f"{p.title} is no longer recruiting. Your application stays open until the lead answers or it expires.", link, p.id, p.owner_id)
    return out


def job():
    try: print(">>> application lifecycle:", run(), flush=True)
    except Exception as e: print(">>> application lifecycle failed:", type(e).__name__, str(e)[:200], flush=True)


def response_record(s, owner_id, now=None, days=180):
    """How a lead answers applications (shown on their projects). Counted from real rows only:
    answered = accepted or rejected; expired = no answer in 14 days. Withdrawn and "seat filled" are left out.
    None when there are fewer than 3 data points (too few to say anything fair)."""
    now = now or datetime.utcnow()
    rows = s.exec(select(Application).join(Role, Role.id == Application.role_id).join(Project, Project.id == Role.project_id)
                  .where(Project.owner_id == owner_id, Application.at > now - timedelta(days=days),
                         Application.status.in_(["accepted", "rejected", "removed", "expired"]))).all()
    if len(rows) < 3: return None
    answered = [a for a in rows if a.status != "expired"]
    times = sorted((a.decided_at - a.at).total_seconds() / 86400 for a in answered if a.decided_at and a.decided_at >= a.at)
    median = times[len(times) // 2] if times else None
    return dict(total=len(rows), answered=len(answered), median_days=None if median is None else max(0, round(median)), timed=len(times))
