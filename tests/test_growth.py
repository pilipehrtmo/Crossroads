"""Project alerts, admin analytics, sharing, the team checklist and example projects, through the real code paths."""
import re
from datetime import datetime, timedelta
import pytest
from fastapi.testclient import TestClient
from sqlmodel import Session, select
from app.main import app
from app.db import engine, init_db
from app.models import (User, Project, Role, Application, Notification, ProjectAlert, TeamTask, SiteSetting, Block, Invitation, Report,
                        Affiliation, Institution)
from app.security import hash_password
from app import alerts as AL, analytics as AN, share as SH

PW = "Tr0ub4dor&3xyz"
pytestmark = pytest.mark.skipif(not str(engine.url).startswith("sqlite"), reason="needs the test SQLite database")


def mk(s, h, **kw):
    d = dict(email=f"{h}@x.tw", handle=h, name=h.title(), password_hash=hash_password(PW), email_verified=True, verified=True)
    d.update(kw); u = User(**d); s.add(u); s.commit(); s.refresh(u); return u


@pytest.fixture()
def w():
    init_db()
    from app.main import HITS; HITS.clear()
    with Session(engine) as s:
        for t in (TeamTask, ProjectAlert, Notification, Invitation, Block, Report, Application, Role, Project, Affiliation, SiteSetting, User):
            for row in s.exec(select(t)).all(): s.delete(row)
        s.commit()
        lead = mk(s, "lead", skills="python")
        fit = mk(s, "fit", skills="figma, user research", project_alerts="instant")
        week = mk(s, "week", skills="figma, ui design", project_alerts="weekly")
        part = mk(s, "part", skills="user research", project_alerts="instant")              # covers only one of two must-haves
        unver = mk(s, "unver", skills="figma, user research", verified=False, project_alerts="instant")
        off = mk(s, "off", skills="figma, user research", project_alerts="off")
        demo = mk(s, "demo", skills="figma, user research", project_alerts="instant", origin="demo")
        blk = mk(s, "blk", skills="figma, user research", project_alerts="instant")
        prof = mk(s, "prof", role="faculty", is_faculty=True, skills="figma, user research", project_alerts="instant")
        s.add(Block(blocker_id=lead.id, blocked_id=blk.id)); s.commit()
        admin = mk(s, "boss", is_admin=True)
        return {u.handle: u.id for u in (lead, fit, week, part, unver, off, demo, blk, prof, admin)}


def login(email):
    c = TestClient(app)
    tok = re.search(r'name="csrf" value="([^"]+)"', c.get("/login").text)[1]
    c.post("/login", data=dict(csrf=tok, email=email, password=PW))
    return c, tok


def csrf(c, path): return re.search(r'name="csrf" value="([^"]+)"', c.get(path).text)[1]


def publish(c, tok, title="Bus stop app", must="figma, user research", nice="", deadline=""):
    import json
    seats = [dict(name="UX designer", skills=must, nice_skills=nice, about="", must="", nice="", years=0, years_in="", beginner=False, adv=False)]
    data = dict(csrf=tok, kind="Side project", title=title, description="A small app that shows when the next campus bus arrives, for students.",
                hours="4", deadline=deadline, roles_json=json.dumps(seats))
    return c.post("/projects/new", data=data)


def alerted(uid):
    with Session(engine) as s: return s.exec(select(ProjectAlert).where(ProjectAlert.user_id == uid)).all()


def make_project(s, owner, title="Bus stop app", must="figma, user research", origin="real", created=None):
    p = Project(owner_id=owner, title=title, description="d", origin=origin, created=created or datetime.utcnow()); s.add(p); s.commit(); s.refresh(p)
    s.add(Role(project_id=p.id, name="UX designer", skills=must)); s.commit(); s.refresh(p); s.expunge(p); return p


def test_instant_alert_goes_only_to_eligible_people(w):
    with Session(engine) as s: p = make_project(s, w["lead"])
    assert AL.publish_now(p.id) == 1
    assert [a.project_id for a in alerted(w["fit"])] == [p.id]
    for h in ("part", "unver", "off", "demo", "blk", "prof", "lead", "week"): assert not alerted(w[h]), h
    with Session(engine) as s:
        n = s.exec(select(Notification).where(Notification.user_id == w["fit"], Notification.kind == "project_match")).all()
        assert len(n) == 1 and "Bus stop app needs a UX designer" in n[0].text
    assert AL.publish_now(p.id) == 0                                     # never twice


def test_publishing_through_the_form_sends_the_alert(w):
    c, tok = login("lead@x.tw")
    r = publish(c, csrf(c, "/projects/new"))
    assert r.status_code == 200
    assert len(alerted(w["fit"])) == 1


def test_applicants_and_members_are_not_alerted(w):
    with Session(engine) as s:
        p = make_project(s, w["lead"]); r = s.exec(select(Role).where(Role.project_id == p.id)).first()
        s.add(Application(role_id=r.id, user_id=w["fit"], message="hello there, I'd like to join")); s.commit()
    assert AL.publish_now(p.id) == 0


def test_professor_led_research_respects_university(w):
    with Session(engine) as s:
        p = make_project(s, w["lead"]); pid = p.id; p = s.get(Project, pid); p.kind, p.research_mode, p.institution_id = "Research", "advisor", 99999; s.add(p); s.commit()
    assert AL.publish_now(pid) == 0                                     # nobody belongs to that university


def test_weekly_digest_once_and_only_recent_projects(w):
    with Session(engine) as s:
        p1 = make_project(s, w["lead"], "Fresh one", "figma"); p2 = make_project(s, w["lead"], "Old one", "figma", created=datetime.utcnow() - timedelta(days=9))
    assert AL.weekly() >= 1
    got = {a.project_id for a in alerted(w["week"])}
    assert got == {p1.id}
    with Session(engine) as s:
        assert s.exec(select(Notification).where(Notification.user_id == w["week"], Notification.kind == "project_digest")).first().link == "/matches"
    AL.weekly()
    with Session(engine) as s:
        assert len(s.exec(select(Notification).where(Notification.user_id == w["week"], Notification.kind == "project_digest")).all()) == 1
    c, _ = login("week@x.tw")
    assert "Fresh one" in c.get("/matches").text


def test_alert_setting_saved_and_validated(w):
    c, tok = login("fit@x.tw")
    c.post("/profile/alerts", data=dict(csrf=csrf(c, "/notifications"), pref="off"))
    with Session(engine) as s: assert s.get(User, w["fit"]).project_alerts == "off"
    c.post("/profile/alerts", data=dict(csrf=csrf(c, "/notifications"), pref="hourly"))
    with Session(engine) as s: assert s.get(User, w["fit"]).project_alerts == "weekly"


def test_analytics_counts_only_real_people_and_valid_funnels(w):
    with Session(engine) as s:
        p = make_project(s, w["lead"]); r = s.exec(select(Role).where(Role.project_id == p.id)).first()
        s.add(Application(role_id=r.id, user_id=w["fit"], message="m" * 30, status="accepted", decided_at=datetime.utcnow()))
        s.add(Application(role_id=r.id, user_id=w["unver"], message="m" * 30))
        s.add(Application(role_id=r.id, user_id=w["demo"], message="m" * 30)); s.commit()
        make_project(s, w["demo"], "Demo thing", origin="demo")
        start, end = AN.period("", "")
        d = AN.compute(s, start, end, "week")
    cur = d["cur"]
    assert cur["projects"] == 1 and cur["apps_sent"] == 2 and cur["apps_people"] == 2 and cur["apps_accepted"] == 1
    steps = [n for _, n, _ in d["funnel"]]
    assert all(a >= b for a, b in zip(steps, steps[1:]))                # every step is a subset of the one before
    assert steps[0] == 8                                                 # 9 non-admin people minus the demo account
    assert d["snap"]["verified_profs"] == 1 and d["snap"]["left_out_projects"] == 1
    assert all(r is None or 0 <= r <= 100 for _, _, r in d["funnel"] + d["pfunnel"])


def test_analytics_admin_only_and_bad_dates(w):
    c, _ = login("fit@x.tw")
    assert c.get("/admin/analytics").status_code == 404
    c, _ = login("boss@x.tw")
    r = c.get("/admin/analytics?frm=nonsense&to=2026-13-40&by=year")
    assert r.status_code == 200 and "Analytics" in r.text
    assert c.get("/admin/analytics?frm=2026-01-01&to=2026-12-31&by=month").status_code == 200


def test_period_rate():
    assert AN.rate(1, 0) is None and AN.rate(1, 3) == 33
    s, e = AN.period("2026-12-10", "2026-12-01"); assert s < e


def test_public_project_page_shows_share_tools_but_nothing_private(w):
    with Session(engine) as s:
        lead = s.get(User, w["lead"]); lead.line = "lead-line-id"; lead.contact = "0912-345-678"; s.add(lead); s.commit()
        p = make_project(s, w["lead"]); q = s.get(Project, p.id); q.links = '[{"label": "Team drive", "url": "https://drive.example.com/secret", "team": true}]'; s.add(q)
        r = s.exec(select(Role).where(Role.project_id == p.id)).first()
        s.add(Application(role_id=r.id, user_id=w["fit"], message="my private application note")); s.commit()
    html = TestClient(app).get(f"/projects/{p.id}").text
    assert 'property="og:title" content="Bus stop app"' in html and "og.png" in html
    assert "line.me/R/share?text=" in html and "wa.me/?text=" in html and "Apply%20here" in html and f"/projects/{p.id}/qr.png" in html and "Sign up to apply" in html
    for secret in ("lead-line-id", "0912-345-678", "drive.example.com/secret", "my private application note", "fit@x.tw"):
        assert secret not in html, secret
    q = TestClient(app).get(f"/projects/{p.id}/qr.svg"); assert q.status_code == 200 and q.text.startswith("<svg")
    assert TestClient(app).get(f"/projects/{p.id}/qr.png").headers["content-type"] == "image/png"


def test_example_projects_can_be_shared_but_take_no_real_applications(w):
    with Session(engine) as s: p = make_project(s, w["lead"], "[Example] Sample", origin="seed"); rid = s.exec(select(Role).where(Role.project_id == p.id)).first().id
    assert TestClient(app).get(f"/projects/{p.id}/qr.svg").status_code == 200
    with Session(engine) as s: d = make_project(s, w["demo"], "Demo thing", origin="demo")
    assert TestClient(app).get(f"/projects/{d.id}/qr.svg").status_code == 404           # demo content is never shared
    c, tok = login("fit@x.tw")
    html = c.get(f"/projects/{p.id}").text
    assert "Example project." in html and "line.me/R/share" in html and f'action="/roles/{rid}/apply"' not in html
    c.post(f"/roles/{rid}/apply", data=dict(csrf=csrf(c, f"/projects/{p.id}"), message="I would like to join this project please."))
    with Session(engine) as s: assert not s.exec(select(Application).where(Application.role_id == rid)).all()


def test_admin_can_hide_examples_from_home(w):
    with Session(engine) as s: make_project(s, w["lead"], "[Example] Sample", origin="seed"); make_project(s, w["lead"], "Real thing")
    assert "[Example] Sample" in TestClient(app).get("/").text
    c, tok = login("boss@x.tw")
    c.post("/admin/examples", data=dict(csrf=csrf(c, "/admin"), hide="1"))
    home = TestClient(app).get("/").text
    assert "[Example] Sample" not in home and "Real thing" in home
    u, _ = login("fit@x.tw")
    assert u.post("/admin/examples", data=dict(csrf=csrf(u, "/activity"), hide="0")).status_code == 404


def test_team_checklist_is_team_only(w):
    with Session(engine) as s:
        p = make_project(s, w["lead"]); r = s.exec(select(Role).where(Role.project_id == p.id)).first()
        s.add(Application(role_id=r.id, user_id=w["fit"], message="m" * 30, status="accepted")); r.filled = True; s.add(r); s.commit()
    lead, _ = login("lead@x.tw")
    lead.post(f"/projects/{p.id}/tasks", data=dict(csrf=csrf(lead, f"/projects/{p.id}"), title="Draw the first wireframes"))
    mem, _ = login("fit@x.tw")
    html = mem.get(f"/projects/{p.id}").text
    assert "Team checklist" in html and "Draw the first wireframes" in html
    with Session(engine) as s: tid = s.exec(select(TeamTask)).first().id
    mem.post(f"/tasks/{tid}/toggle", data=dict(csrf=csrf(mem, f"/projects/{p.id}")))
    with Session(engine) as s: t = s.get(TeamTask, tid); assert t.done and t.done_by == w["fit"]
    mem.post(f"/tasks/{tid}/delete", data=dict(csrf=csrf(mem, f"/projects/{p.id}")))   # not theirs and not the lead: stays
    with Session(engine) as s: assert s.get(TeamTask, tid) is not None
    out, _ = login("week@x.tw")
    assert "Draw the first wireframes" not in out.get(f"/projects/{p.id}").text
    assert out.post(f"/tasks/{tid}/toggle", data=dict(csrf=csrf(out, f"/projects/{p.id}"))).status_code == 403
    assert "Draw the first wireframes" not in TestClient(app).get(f"/projects/{p.id}").text
    lead.post(f"/tasks/{tid}/delete", data=dict(csrf=csrf(lead, f"/projects/{p.id}")))
    with Session(engine) as s: assert s.get(TeamTask, tid) is None


def test_chinese_pages_render(w):
    with Session(engine) as s: p = make_project(s, w["lead"])
    c, _ = login("fit@x.tw"); c.cookies.set("lang", "zh")
    assert "分享這個專案" in c.get(f"/projects/{p.id}").text
    assert "適合你的新專案" in c.get("/notifications").text
    assert "適合你技能的專案" in c.get("/matches").text
