"""Admin analytics (/admin/analytics): the real state of Crossroads, counted from the database. Nothing is estimated.

Who counts: only REAL records (origin "real"), never seed/demo content, admins or banned accounts (same rule as
/impact). Every number is a COUNT over rows, and each says what it counts: people, projects or applications.

The funnels are cohorts, so every step is a subset of the step before it and no rate can go above 100 %:
  people:   signed up in the period -> verified (student badge or verified professor) -> sent at least one
            application (ever) -> had at least one application accepted (ever)
  projects: published in the period -> received at least one application -> at least one member accepted -> completed
A rate is "-" when the step before it is 0. The comparison is with the period of the same length just before.
"""
from collections import Counter, defaultdict
from datetime import date, datetime, timedelta
from fastapi import Request, Depends, HTTPException, Form
from sqlmodel import Session, select
from .models import User, Project, Role, Application, Affiliation
from .main import app, render, me, go
from .db import get_session

REAL = "real"


def real_person(u): return bool(u) and (u.origin or REAL) == REAL and not u.is_admin and not u.banned


def period(frm: str, to: str, today=None):
    """(start, end) as dates, end inclusive. Defaults: the last 90 days. Bad input falls back to the default."""
    today = today or datetime.utcnow().date()
    try: end = datetime.strptime(to, "%Y-%m-%d").date() if to else today
    except ValueError: end = today
    try: start = datetime.strptime(frm, "%Y-%m-%d").date() if frm else end - timedelta(days=89)
    except ValueError: start = end - timedelta(days=89)
    if start > end: start, end = end, start
    if (end - start).days > 3 * 366: start = end - timedelta(days=3 * 366)
    return start, end


def _in(d, start, end): return d is not None and start <= d.date() <= end


def bucket(d: date, by: str) -> date:
    return d.replace(day=1) if by == "month" else d - timedelta(days=d.weekday())   # weeks start on Monday


def rate(a, b): return None if not b else round(100 * a / b)


def compute(s, start: date, end: date, by="week"):
    users = {u.id: u for u in s.exec(select(User)).all()}
    people = {i: u for i, u in users.items() if real_person(u)}
    projects = {p.id: p for p in s.exec(select(Project)).all() if (p.origin or REAL) == REAL and p.owner_id in people}
    roles = {r.id: r for r in s.exec(select(Role)).all()}
    apps = [a for a in s.exec(select(Application)).all() if a.user_id in people and a.role_id in roles and roles[a.role_id].project_id in projects]

    def verified(u): return bool(u.verified or u.is_faculty)
    applied_ever = {a.user_id for a in apps}
    accepted_ever = {a.user_id for a in apps if a.status == "accepted"}

    def window(a0, a1):
        cohort = [u for u in people.values() if _in(u.created, a0, a1)]
        v = [u for u in cohort if verified(u)]
        ap = [u for u in v if u.id in applied_ever]
        ac = [u for u in ap if u.id in accepted_ever]
        projs = [p for p in projects.values() if _in(p.created, a0, a1)]
        got_app = {roles[a.role_id].project_id for a in apps if a.user_id != projects[roles[a.role_id].project_id].owner_id}
        got_mem = {roles[a.role_id].project_id for a in apps if a.status == "accepted" and not roles[a.role_id].advisor
                   and a.user_id != projects[roles[a.role_id].project_id].owner_id}
        pa = [p for p in projs if p.id in got_app]; pm = [p for p in pa if p.id in got_mem]; pc = [p for p in pm if p.status == "completed"]
        sent = [a for a in apps if _in(a.at, a0, a1)]
        return dict(
            signups=len(cohort), verified=len(v), applied=len(ap), accepted=len(ac),
            projects=len(projs), proj_with_app=len(pa), proj_with_member=len(pm), proj_completed=len(pc),
            apps_sent=len(sent), apps_people=len({a.user_id for a in sent}),
            apps_accepted=sum(1 for a in sent if a.status == "accepted"),
            apps_expired=sum(1 for a in sent if a.status == "expired"),
            apps_pending=sum(1 for a in sent if a.status == "pending"),
            completed=sum(1 for p in projects.values() if _in(p.completed_at, a0, a1)),
            verified_students_now=sum(1 for u in people.values() if u.verified and u.role != "faculty" and u.created.date() <= a1),
            verified_profs_now=sum(1 for u in people.values() if u.is_faculty and u.created.date() <= a1))

    cur = window(start, end)
    length = (end - start).days + 1
    prev = window(start - timedelta(days=length), start - timedelta(days=1))

    # trend: one row per week or month in the period
    keys = []
    d = bucket(start, by)
    while d <= end:
        keys.append(d)
        d = (d.replace(year=d.year + (d.month == 12), month=d.month % 12 + 1) if by == "month" else d + timedelta(days=7))
    tr = {k: Counter() for k in keys}
    def add(dt, what):
        if _in(dt, start, end):
            k = bucket(dt.date(), by)
            if k in tr: tr[k][what] += 1
    for u in people.values(): add(u.created, "signups")
    for p in projects.values(): add(p.created, "projects"); add(p.completed_at, "completed")
    for a in apps:
        add(a.at, "applications")
        if a.status == "accepted": add(a.decided_at or a.at, "accepted")
    trend = [dict(k=k, **{x: tr[k][x] for x in ("signups", "projects", "applications", "accepted", "completed")}) for k in keys]

    # universities of the people who signed up in the period (their current affiliation; never guessed)
    from .academics import inst_name
    aff = {a.user_id: a.institution_id for a in s.exec(select(Affiliation).where(Affiliation.current == True)).all()}
    unis = Counter(aff.get(u.id) for u in people.values() if _in(u.created, start, end))
    uni_rows = sorted(((inst_name(i) if i else "University not set", n) for i, n in unis.items()), key=lambda x: (-x[1], x[0]))

    snap = dict(people=len(people), verified_students=sum(1 for u in people.values() if u.verified and u.role != "faculty"),
                verified_profs=sum(1 for u in people.values() if u.is_faculty), open_projects=sum(1 for p in projects.values() if p.status == "open"),
                projects=len(projects), applications=len(apps), accepted=sum(1 for a in apps if a.status == "accepted"),
                completed=sum(1 for p in projects.values() if p.status == "completed"),
                left_out_people=sum(1 for u in users.values() if not real_person(u)),
                left_out_projects=sum(1 for p in s.exec(select(Project)).all() if p.id not in projects))
    funnel = [("Signed up", cur["signups"], None), ("Verified", cur["verified"], rate(cur["verified"], cur["signups"])),
              ("Sent an application", cur["applied"], rate(cur["applied"], cur["verified"])),
              ("Accepted into a team", cur["accepted"], rate(cur["accepted"], cur["applied"]))]
    pfunnel = [("Published", cur["projects"], None), ("Got an application", cur["proj_with_app"], rate(cur["proj_with_app"], cur["projects"])),
               ("Got a member", cur["proj_with_member"], rate(cur["proj_with_member"], cur["proj_with_app"])),
               ("Completed", cur["proj_completed"], rate(cur["proj_completed"], cur["proj_with_member"]))]
    return dict(cur=cur, prev=prev, trend=trend, unis=uni_rows, snap=snap, funnel=funnel, pfunnel=pfunnel, length=length)


@app.get("/admin/analytics")
def analytics_page(req: Request, frm: str = "", to: str = "", by: str = "week", user=Depends(me), s: Session = Depends(get_session)):
    if not (user and user.is_admin): raise HTTPException(404)
    by = by if by in ("week", "month") else "week"
    start, end = period(frm, to)
    data = compute(s, start, end, by)
    peak = max([max(r["signups"], r["applications"], r["projects"]) for r in data["trend"]] + [1])
    return render(req, "admin_analytics.html", user, start=start, end=end, by=by, peak=peak, **data)


@app.post("/admin/examples")
def admin_examples(hide: str = Form("1"), user=Depends(me), s: Session = Depends(get_session)):
    """Hide or show the [Example] projects on the home page. Nothing is deleted."""
    if not (user and user.is_admin): raise HTTPException(404)
    from .models import SiteSetting
    row = s.get(SiteSetting, "hide_examples") or SiteSetting(key="hide_examples")
    row.value, row.updated_by, row.updated = ("1" if hide == "1" else "0"), user.id, datetime.utcnow()
    s.add(row); s.commit()
    return go("/admin#examples")
