"""Application lifecycle (app/lifecycle.py): reminders, expiry, re-applying, join-by dates, response history.

Runs the real job against the throw-away SQLite test database, with a fixed "now" so day boundaries are exact."""
import re
from datetime import datetime, timedelta
import pytest
from fastapi.testclient import TestClient
from sqlmodel import Session, select
from app.main import app
from app.db import engine, init_db
from app.models import User, Project, Role, Application, Notification, DataVersion, Opening, OpeningApp
from app.security import hash_password
from app import lifecycle as LC

PW = "Tr0ub4dor&3xyz"
pytestmark = pytest.mark.skipif(not str(engine.url).startswith("sqlite"), reason="needs the test SQLite database")
T0 = datetime(2026, 12, 1, 3, 0, 0)   # feature switched on (UTC)


def mk(s, h, **kw):
    d = dict(email=f"{h}@x.tw", handle=h, name=h.title(), password_hash=hash_password(PW), email_verified=True, verified=True)
    d.update(kw); u = User(**d); s.add(u); s.commit(); s.refresh(u); return u


@pytest.fixture()
def world():
    init_db()
    from app.main import HITS; HITS.clear()
    with Session(engine) as s:
        for t in (Notification, OpeningApp, Opening, Application, Role, Project, User):
            for row in s.exec(select(t)).all(): s.delete(row)
        dv = s.get(DataVersion, LC.KEY)
        if dv: s.delete(dv)
        s.commit()
        s.add(DataVersion(key=LC.KEY, version="1", applied_at=T0)); s.commit()
        lead = mk(s, "lead"); ana = mk(s, "ana"); ben = mk(s, "ben")
        pr = Project(owner_id=lead.id, title="Campus map", description="d", deadline="2027-06-01"); s.add(pr); s.commit(); s.refresh(pr)
        r = Role(project_id=pr.id, name="Designer", skills="figma"); s.add(r); s.commit(); s.refresh(r)
        a = Application(role_id=r.id, user_id=ana.id, message="I would like to help with the design.", at=T0 + timedelta(hours=1)); s.add(a)
        s.commit(); s.refresh(a)
        return dict(lead=lead.id, ana=ana.id, ben=ben.id, pr=pr.id, r=r.id, a=a.id)


def notes(uid, kind=None):
    with Session(engine) as s:
        q = select(Notification).where(Notification.user_id == uid)
        if kind: q = q.where(Notification.kind == kind)
        return s.exec(q).all()


def app_(aid):
    with Session(engine) as s: return s.get(Application, aid)


def test_nothing_happens_before_day_3(world):
    out = LC.run(T0 + timedelta(days=3))   # 3 days after the feature started, but the application is 1 hour younger
    assert out["reminded"] == 0 and app_(world["a"]).reminded_at is None


def test_reminder_warning_expiry_each_once(world):
    at = app_(world["a"]).at
    assert LC.run(at + timedelta(days=3))["reminded"] == 1
    assert LC.run(at + timedelta(days=3, hours=5))["reminded"] == 0          # second run: nothing new
    assert len(notes(world["lead"], "app_reminder")) == 1
    assert "1 application to Campus map waiting for your answer" in notes(world["lead"], "app_reminder")[0].text
    assert LC.run(at + timedelta(days=12))["warned"] == 1
    assert LC.run(at + timedelta(days=12, hours=1))["warned"] == 0
    assert app_(world["a"]).status == "pending"
    assert LC.run(at + timedelta(days=14) - timedelta(seconds=1))["expired"] == 0   # one second early: still pending
    assert LC.run(at + timedelta(days=14))["expired"] == 1
    a = app_(world["a"]); assert a.status == "expired" and a.expired_at is not None
    assert LC.run(at + timedelta(days=15))["expired"] == 0
    mine = notes(world["ana"], "app_expired")
    assert len(mine) == 1 and "not a rejection" in mine[0].text and "apply again" in mine[0].text
    assert len(notes(world["lead"], "app_expired_lead")) == 1
    assert not notes(world["ana"], "app_decision")                            # never turned into a rejection
    with Session(engine) as s: assert s.get(Role, world["r"]).filled is False   # it never held the seat


def test_old_applications_get_their_full_clock_from_the_switch_on_date(world):
    with Session(engine) as s:
        old = Application(role_id=world["r"], user_id=world["ben"], message="An application from long before.", at=T0 - timedelta(days=60))
        s.add(old); s.commit(); s.refresh(old); oid = old.id
    LC.run(T0 + timedelta(minutes=5))
    assert app_(oid).status == "pending" and app_(oid).reminded_at is None
    LC.run(T0 + timedelta(days=3)); assert app_(oid).reminded_at is not None
    LC.run(T0 + timedelta(days=13, hours=23)); assert app_(oid).status == "pending"
    LC.run(T0 + timedelta(days=14)); assert app_(oid).status == "expired"


def test_a_step_is_claimed_by_exactly_one_run(world):
    now = app_(world["a"]).at + timedelta(days=14)
    s1, s2 = Session(engine), Session(engine)
    try:
        assert LC._claim(s1, Application, world["a"], "expired_at", now) is True; s1.commit()
        assert LC._claim(s2, Application, world["a"], "expired_at", now) is False; s2.rollback()
    finally: s1.close(); s2.close()


def test_decided_application_is_never_expired(world):
    with Session(engine) as s:
        a = s.get(Application, world["a"]); a.status = "rejected"; a.decided_at = a.at + timedelta(days=1); s.add(a); s.commit()
    LC.run(app_(world["a"]).at + timedelta(days=30))
    assert app_(world["a"]).status == "rejected" and app_(world["a"]).expired_at is None


def login(email):
    c = TestClient(app)
    tok = re.search(r'name="csrf" value="([^"]+)"', c.get("/login").text)[1]
    c.post("/login", data=dict(csrf=tok, email=email, password=PW))
    return c


def csrf(c, path): return re.search(r'name="csrf" value="([^"]+)"', c.get(path).text)[1]


def test_expired_can_apply_again_and_cannot_be_accepted(world):
    LC.run(app_(world["a"]).at + timedelta(days=14))
    lead = login("lead@x.tw")
    t = csrf(lead, f"/projects/{world['pr']}")
    lead.post(f"/applications/{world['a']}/accepted", data=dict(csrf=t))
    assert app_(world["a"]).status == "expired"                    # an expired application can't be accepted
    with Session(engine) as s: assert s.get(Role, world["r"]).filled is False
    ana = login("ana@x.tw")
    page = ana.get(f"/projects/{world['pr']}").text
    assert "Apply again" in page and "It was not rejected" in page
    t = csrf(ana, f"/projects/{world['pr']}")
    ana.post(f"/roles/{world['r']}/apply", data=dict(csrf=t, message="Still very keen to help with the map design."))
    a = app_(world["a"])
    assert a.status == "pending" and a.expired_at is None and a.reminded_at is None and a.warned_at is None
    assert a.at > datetime.utcnow() - timedelta(minutes=5)          # a fresh 14-day clock
    with Session(engine) as s:
        assert len(s.exec(select(Application).where(Application.role_id == world["r"], Application.user_id == world["ana"])).all()) == 1


def test_lead_sees_how_long_each_applicant_waited(world):
    with Session(engine) as s:
        a = s.get(Application, world["a"]); a.at = datetime.utcnow() - timedelta(days=5); s.add(a); s.commit()
        dv = s.get(DataVersion, LC.KEY); dv.applied_at = datetime.utcnow() - timedelta(days=30); s.add(dv); s.commit()
    html = login("lead@x.tw").get(f"/projects/{world['pr']}").text
    assert "Waiting 5 days" in html and "expires in 8 days without an answer" in html
    assert "Waiting 5 days" not in login("ben@x.tw").get(f"/projects/{world['pr']}").text   # only the lead (and admins)


def test_accept_records_decision_time(world):
    lead = login("lead@x.tw")
    lead.post(f"/applications/{world['a']}/accepted", data=dict(csrf=csrf(lead, f"/projects/{world['pr']}")))
    a = app_(world["a"]); assert a.status == "accepted" and a.decided_at is not None


def test_opening_applications_expire_too(world):
    with Session(engine) as s:
        o = Opening(owner_id=world["lead"], title="Lab helper"); s.add(o); s.commit(); s.refresh(o)
        x = OpeningApp(opening_id=o.id, user_id=world["ana"], message="Interested in the lab work.", at=T0 + timedelta(hours=2)); s.add(x); s.commit(); s.refresh(x)
        xid = x.id
    LC.run(T0 + timedelta(days=14, hours=2))
    with Session(engine) as s: assert s.get(OpeningApp, xid).status == "expired"
    assert any("Lab helper" in n.text for n in notes(world["ana"], "app_expired"))


def test_join_by_date_uses_taiwan_calendar(world):
    with Session(engine) as s:
        p = s.get(Project, world["pr"]); p.deadline = "2026-12-10"; s.add(p); s.commit()
    LC.deadlines(Session(engine), datetime(2026, 12, 10, 15, 30))   # 23:30 on the 10th in Taiwan: still the last day
    with Session(engine) as s: assert s.get(Project, world["pr"]).status == "open"
    with Session(engine) as s: LC.deadlines(s, datetime(2026, 12, 10, 16, 30))   # 00:30 on the 11th in Taiwan (still the 10th in UTC)
    with Session(engine) as s: assert s.get(Project, world["pr"]).status == "closed"
    assert len(notes(world["lead"], "project_closed")) == 1
    assert len(notes(world["ana"], "project_closed_applicant")) == 1
    with Session(engine) as s:
        ex = Project(owner_id=world["lead"], title="[Example] x", description="d", deadline="2026-12-01", origin="seed"); s.add(ex); s.commit(); exid = ex.id
    with Session(engine) as s: LC.deadlines(s, datetime(2026, 12, 12))
    assert len(notes(world["lead"], "project_closed")) == 1        # closed once, told once
    with Session(engine) as s: assert s.get(Project, exid).status == "open"   # sample content is never touched
    assert app_(world["a"]).status == "pending"                     # applications are not touched


def test_join_by_warning_once(world):
    with Session(engine) as s:
        p = s.get(Project, world["pr"]); p.deadline = "2026-12-13"; s.add(p); s.commit()
        LC.deadlines(s, datetime(2026, 12, 10, 2)); LC.deadlines(s, datetime(2026, 12, 11, 2))
    assert len(notes(world["lead"], "project_deadline")) == 1


def test_response_record_needs_three_and_counts_expired_as_unanswered(world):
    with Session(engine) as s: assert LC.response_record(s, world["lead"]) is None
    now = datetime.utcnow()
    with Session(engine) as s:
        for i, st in enumerate(["accepted", "rejected", "expired", "withdrawn"]):
            u = mk(s, f"p{i}")
            s.add(Application(role_id=world["r"], user_id=u.id, status=st, at=now - timedelta(days=10), decided_at=now - timedelta(days=8) if st in ("accepted", "rejected") else None))
        s.commit()
        rec = LC.response_record(s, world["lead"], now)
    assert rec == dict(total=3, answered=2, median_days=2, timed=2)
