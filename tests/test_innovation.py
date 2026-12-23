"""The four discovery and collaboration features, through their functions and the real routes:
complementary talent, discover your potential, the collaboration map and the team journey."""
import re
from datetime import datetime, timedelta, date
import pytest
from fastapi.testclient import TestClient
from sqlmodel import Session, select
from app.main import app, team_info
from app.db import engine, init_db
from app.models import (User, Project, Role, Application, Invitation, Block, Report, Institution, Affiliation, Milestone,
                        Notification, CandidateDismiss, Competition, TeamTask, SavedItem)
from app.security import hash_password
from app import complement as CP, potential as PT, collab_map as CM, journey as JR

PW = "Tr0ub4dor&3xyz"
pytestmark = pytest.mark.skipif(not str(engine.url).startswith("sqlite"), reason="needs the test SQLite database")


def mk(s, h, inst=None, **kw):
    d = dict(email=f"{h}@x.tw", handle=h, name=h.title(), password_hash=hash_password(PW), email_verified=True, verified=True, open_to_join=True)
    d.update(kw); u = User(**d); s.add(u); s.commit(); s.refresh(u)
    if inst: s.add(Affiliation(user_id=u.id, institution_id=inst, current=True)); s.commit()
    return u


def accept(s, uid, role):
    s.add(Application(user_id=uid, role_id=role.id, status="accepted")); role.filled = True; s.add(role); s.commit()


@pytest.fixture()
def w():
    init_db()
    from app.main import HITS; HITS.clear(); CM._CACHE.clear()
    with Session(engine) as s:
        for t in (Notification, CandidateDismiss, Milestone, TeamTask, SavedItem, Invitation, Block, Report, Application, Role, Project, Affiliation, Competition, User):
            for row in s.exec(select(t)).all(): s.delete(row)
        s.commit()
        insts = {}
        for code, zh, city in (("T901", "測試大學甲", "新竹市"), ("T902", "測試大學乙", "臺南市")):
            i = s.exec(select(Institution).where(Institution.moe_code == code)).first() or Institution(moe_code=code, name_zh=zh, name_en=zh, city=city)
            s.add(i); s.commit(); s.refresh(i); insts[code] = i.id
        A, B = insts["T901"], insts["T902"]
        lead = mk(s, "lead", A, skills="python, machine learning", open_to_join=False)
        bob = mk(s, "bob", A, skills="python, software engineering")
        cara = mk(s, "cara", A, skills="python, machine learning")                    # looks like the team, adds nothing
        dina = mk(s, "dina", B, skills="environmental science, field research")      # fills the gap, other university
        eve = mk(s, "eve", A, skills="software engineering, testing")
        pr = Project(owner_id=lead.id, title="River sensors", description="Water quality sensing for the community", hours_per_week=4)
        s.add(pr); s.commit(); s.refresh(pr)
        back = Role(project_id=pr.id, name="Backend", skills="software engineering"); s.add(back); s.commit(); s.refresh(back)
        env = Role(project_id=pr.id, name="Field scientist", skills="environmental science, ui design"); s.add(env); s.commit(); s.refresh(env)
        accept(s, bob.id, back)
        return dict(lead=lead.id, bob=bob.id, cara=cara.id, dina=dina.id, eve=eve.id, pr=pr.id, back=back.id, env=env.id, A=A, B=B)


def comps(pid):
    with Session(engine) as s:
        pr = s.get(Project, pid); return CP.complements(s, pr, team_info(s, pr)["gap"])


def names(rows): return [x["u"].handle for x in rows]


def login(email):
    c = TestClient(app)
    tok = re.search(r'name="csrf" value="([^"]+)"', c.get("/login").text)[1]
    c.post("/login", data=dict(csrf=tok, email=email, password=PW))
    return c


def tok(c, path="/activity"): return re.search(r'name="csrf" value="([^"]+)"', c.get(path).text)[1]


# ---------- complementary talent ----------
def test_gap_filler_beats_lookalike(w):
    rows = comps(w["pr"])
    assert names(rows) == ["dina"]                       # cara has the most in common with the team but adds nothing
    x = rows[0]
    assert x["fills_must"] == ["environmental science"] and x["seat"].id == w["env"] and x["other_uni"]
    assert any("no one on your team has it" in r for r in x["why"]) and "From another university" in x["why"]
    assert x["count"] == "1 of 2 must-have skills" and x["pct"] == 50   # same rule as every other match on the site


def test_member_leaving_reopens_the_gap(w):
    assert "eve" not in names(comps(w["pr"]))           # bob already brings software engineering
    with Session(engine) as s:
        a = s.exec(select(Application).where(Application.user_id == w["bob"])).first(); a.status = "removed"
        r = s.get(Role, w["back"]); r.filled = False; s.add(a); s.add(r); s.commit()
    assert "eve" in names(comps(w["pr"]))


def test_member_joining_closes_the_gap(w):
    with Session(engine) as s: accept(s, w["dina"], s.get(Role, w["env"]))
    assert comps(w["pr"]) == []                           # no open seat left, nothing missing to fill


def test_requirement_change_and_profile_change_update_the_list(w):
    with Session(engine) as s:
        r = s.get(Role, w["env"]); r.skills = "environmental science, figma"; s.add(r)
        c = s.get(User, w["cara"]); c.skills = "python, figma"; s.add(c); s.commit()
    assert set(names(comps(w["pr"]))) == {"dina", "cara"}


def test_people_who_already_applied_are_not_suggested_again(w):
    with Session(engine) as s: s.add(Application(user_id=w["dina"], role_id=w["env"], status="pending")); s.commit()
    assert comps(w["pr"]) == []


def test_unavailable_blocked_and_dismissed_people_drop_out(w):
    with Session(engine) as s:
        d = s.get(User, w["dina"]); d.open_to_join = False; s.add(d); s.commit()
    assert comps(w["pr"]) == []
    with Session(engine) as s:
        d = s.get(User, w["dina"]); d.open_to_join = True; s.add(d)
        s.add(Block(blocker_id=w["dina"], blocked_id=w["lead"])); s.commit()
    assert comps(w["pr"]) == []
    with Session(engine) as s:
        for b in s.exec(select(Block)).all(): s.delete(b)
        s.commit()
    c = login("lead@x.tw"); t = tok(c, f"/projects/{w['pr']}")
    r = c.post(f"/projects/{w['pr']}/complements/{w['dina']}/dismiss", data=dict(csrf=t), follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"].endswith("#complete-team")
    assert comps(w["pr"]) == []


def test_only_the_lead_sees_and_dismisses(w):
    c = login("lead@x.tw")
    assert "People who complete your team" in c.get(f"/projects/{w['pr']}").text
    o = login("eve@x.tw")
    assert "People who complete your team" not in o.get(f"/projects/{w['pr']}").text
    assert o.post(f"/projects/{w['pr']}/complements/{w['dina']}/dismiss", data=dict(csrf=tok(o))).status_code == 403


def test_invite_from_project_page_returns_there_and_ignores_free_urls(w):
    c = login("lead@x.tw"); t = tok(c, f"/projects/{w['pr']}")
    r = c.post(f"/roles/{w['env']}/invite/{w['dina']}", data=dict(csrf=t, back="project"), follow_redirects=False)
    assert r.headers["location"] == f"/projects/{w['pr']}?n=invited#complete-team"
    r = c.post(f"/roles/{w['env']}/invite/{w['eve']}", data=dict(csrf=t, back="https://evil.example"), follow_redirects=False)
    assert r.headers["location"].startswith(f"/roles/{w['env']}/candidates")
    page = c.get(f"/projects/{w['pr']}").text
    assert "Invited · pending" in page


# ---------- discover your potential ----------
def disc(h):
    with Session(engine) as s: return PT.discover(s, s.exec(select(User).where(User.handle == h)).first())


def test_discover_shows_where_a_student_fills_a_gap(w):
    rows = disc("dina")
    assert len(rows) == 1 and rows[0]["r"].id == w["env"] and rows[0]["fills"] == ["environmental science"]
    x = rows[0]
    assert x["grow"].endswith("ui design") and x["elig"] == "Open to students from every university"
    assert any("doesn't have yet" in y for y in x["why"])


def test_discover_skips_closed_expired_applied_and_ineligible(w):
    assert disc("dina")
    with Session(engine) as s:
        pr = s.get(Project, w["pr"]); pr.deadline = (date.today() - timedelta(days=2)).isoformat(); s.add(pr); s.commit()
    assert disc("dina") == []                                                    # join-by date passed
    with Session(engine) as s:
        pr = s.get(Project, w["pr"]); pr.deadline = ""; s.add(pr)
        s.add(Application(user_id=w["dina"], role_id=w["env"], status="pending")); s.commit()
    assert disc("dina") == []                                                    # already applied
    with Session(engine) as s:
        for a in s.exec(select(Application).where(Application.user_id == w["dina"])).all(): s.delete(a)
        pr = s.get(Project, w["pr"]); pr.kind, pr.research_mode, pr.institution_id = "Research", "advisor", w["A"]; s.add(pr); s.commit()
    assert disc("dina") == []                                                    # professor-led research at another university


def test_discover_uses_interests_and_hours_not_only_skills(w):
    with Session(engine) as s:
        d = s.get(User, w["dina"]); d.interests = "community"; s.add(d); s.commit()
    assert any("interest in community" in y for y in disc("dina")[0]["why"])
    with Session(engine) as s:
        d = s.get(User, w["dina"]); d.hours = 1; s.add(d); s.commit()
    assert disc("dina") == []                                                    # 4 h/week needed, 1 offered


def test_new_scraped_competition_reaches_discover(w):
    with Session(engine) as s:
        d = s.get(User, w["dina"]); d.interests = "environment"; s.add(d)
        soon = (date.today() + timedelta(days=20)).isoformat()
        s.add(Competition(title="Environment hackathon 2027", url="https://x.tw/env", source="bhuntr", deadline=soon, category="Social Impact"))
        s.add(Competition(title="Old environment contest", url="https://x.tw/old", source="bhuntr", deadline="2020-01-01", category="Social Impact"))
        s.commit()
        got = [x["c"].title for x in PT.competitions(s, s.get(User, w["dina"]))]
    assert got == ["Environment hackathon 2027"]


def test_discover_page_needs_login_and_renders(w):
    assert TestClient(app).get("/discover", follow_redirects=False).status_code == 303
    assert "Field scientist" in login("dina@x.tw").get("/discover").text


# ---------- collaboration map ----------
def mapdata():
    with Session(engine) as s: return CM.build(s)


def test_map_draws_only_real_cross_university_activity(w):
    m = mapdata(); assert m["edges"] == []                                       # bob is from the lead's own university
    with Session(engine) as s: s.add(Application(user_id=w["dina"], role_id=w["env"], status="pending")); s.commit()
    e = mapdata()["edges"]; assert len(e) == 1 and e[0]["applied"] == 1 and e[0]["team"] == 0
    with Session(engine) as s:
        a = s.exec(select(Application).where(Application.user_id == w["dina"])).first(); a.status = "accepted"; s.add(a); s.commit()
    e = mapdata()["edges"][0]; assert e["team"] == 1 and e["done"] == 0
    with Session(engine) as s:
        pr = s.get(Project, w["pr"]); pr.status = "completed"; s.add(pr); s.commit()
    assert mapdata()["edges"][0]["done"] == 1


def test_demo_and_example_data_never_draw_lines(w):
    with Session(engine) as s:
        demo = mk(s, "demo", w["B"], skills="environmental science", origin="demo")
        s.add(Application(user_id=demo.id, role_id=w["env"], status="accepted"))
        ex = Project(owner_id=w["lead"], title="Example", origin="seed"); s.add(ex); s.commit(); s.refresh(ex)
        r = Role(project_id=ex.id, name="x", skills="environmental science"); s.add(r); s.commit()
        s.add(Application(user_id=w["dina"], role_id=r.id, status="accepted")); s.commit()
    assert mapdata()["edges"] == []


def test_map_counts_not_names_and_small_numbers_hidden(w):
    m = mapdata()
    a = next(n for n in m["nodes"] if n["id"] == w["A"]); b = next(n for n in m["nodes"] if n["id"] == w["B"])
    assert a["students"] == "4" and b["students"] == "fewer than 3"
    html = TestClient(app).get("/map").text
    assert "Where universities meet" in html and "Dina" not in html and "River sensors" not in html


# ---------- team journey ----------
def jr(user_h="lead"):
    with Session(engine) as s:
        pr = s.get(Project, w_pid[0]); u = s.exec(select(User).where(User.handle == user_h)).first()
        return JR.journey(s, pr, u, team_info(s, pr), [])
w_pid = [0]


def test_stages_follow_what_really_happened(w):
    w_pid[0] = w["pr"]
    j = jr(); st = {x["key"]: x["state"] for x in j["stages"]}
    assert st == {"discover": "done", "form": "current", "plan": "todo", "run": "todo", "done": "todo"}
    assert "1 seat still open" in j["step"] and "environmental science" in j["step"]
    with Session(engine) as s:
        accept(s, w["dina"], s.get(Role, w["env"]))
        s.add(Milestone(project_id=w["pr"], title="Prototype", due=(date.today() + timedelta(days=9)).isoformat(), owner_id=w["bob"])); s.commit()
    j = jr(); assert j["current"] == "run" and j["step"].startswith("Next: Prototype (Bob)")
    with Session(engine) as s:
        for m in s.exec(select(Milestone)).all(): m.done = True; s.add(m)
        s.commit()
    j = jr(); assert j["current"] == "done" and "Mark the project complete" in j["step"]


def test_reminders_once_each_and_completion_prompt(w):
    today = JR.today_tw()
    with Session(engine) as s:
        s.add(Milestone(project_id=w["pr"], title="Soon", due=(today + timedelta(days=1)).isoformat()))
        s.add(Milestone(project_id=w["pr"], title="Late", due=(today - timedelta(days=1)).isoformat())); s.commit()
    assert JR.run_reminders() == 2 and JR.run_reminders() == 0                  # never repeated
    with Session(engine) as s:
        txt = [n.text for n in s.exec(select(Notification).where(Notification.user_id == w["bob"])).all()]
        assert any("Coming up" in t for t in txt) and any("Overdue" in t for t in txt)
        for m in s.exec(select(Milestone)).all(): m.done = True; s.add(m)
        s.commit()
    assert JR.run_reminders() == 1 and JR.run_reminders() == 0
    with Session(engine) as s:
        n = s.exec(select(Notification).where(Notification.user_id == w["lead"], Notification.link.endswith("#complete"))).all()
        assert len(n) == 1 and s.get(Project, w["pr"]).status == "open"           # a prompt, never an automatic completion


def test_example_projects_get_no_reminders(w):
    with Session(engine) as s:
        pr = s.get(Project, w["pr"]); pr.origin = "seed"; s.add(pr)
        s.add(Milestone(project_id=w["pr"], title="Late", due="2020-01-01")); s.commit()
    assert JR.run_reminders() == 0


def test_weekly_summary_for_active_teams(w):
    with Session(engine) as s:
        s.add(TeamTask(project_id=w["pr"], title="Buy sensors", done=True, done_at=datetime.utcnow())); s.commit()
    assert JR.weekly_summary() == 1
    with Session(engine) as s:
        assert "1 checklist item and 0 milestones done this week" in s.exec(select(Notification).where(Notification.user_id == w["bob"], Notification.kind == "teamweek")).first().text


def test_journey_is_for_the_team_and_owner_must_be_on_it(w):
    c = login("bob@x.tw")
    assert "Team journey" in c.get(f"/projects/{w['pr']}").text
    assert "Team journey" not in login("eve@x.tw").get(f"/projects/{w['pr']}").text
    t = tok(c, f"/projects/{w['pr']}")
    c.post(f"/projects/{w['pr']}/milestones", data=dict(csrf=t, title="Field test", due="2027-02-01", owner=w["eve"], back="journey"))
    with Session(engine) as s:
        m = s.exec(select(Milestone).where(Milestone.title == "Field test")).first()
        assert m and m.owner_id == 0                                             # eve is not on the team


def test_claim_is_at_most_once(w):
    with Session(engine) as s:
        m = Milestone(project_id=w["pr"], title="x", due="2020-01-01"); s.add(m); s.commit(); s.refresh(m)
        now = datetime.utcnow()
        assert JR.claim(s, Milestone, m.id, "late_at", now) is True
        assert JR.claim(s, Milestone, m.id, "late_at", now) is False        # a second, overlapping run gets nothing


def test_weekly_summary_not_repeated_within_the_week(w):
    with Session(engine) as s:
        s.add(TeamTask(project_id=w["pr"], title="Buy sensors", done=True, done_at=datetime.utcnow())); s.commit()
    assert JR.weekly_summary() == 1 and JR.weekly_summary() == 0


def test_map_is_cached_briefly(w):
    CM._CACHE.clear()
    with Session(engine) as s:
        a = CM.cached(s); s.add(Application(user_id=w["dina"], role_id=w["env"], status="pending")); s.commit()
        assert CM.cached(s) is a                                            # same object inside the window
    CM._CACHE.clear()
    with Session(engine) as s: assert CM.cached(s)["edges"]


def test_same_event_from_two_sources_is_one_pick():
    from types import SimpleNamespace as N
    from app.potential import same_event
    c = lambda t, d="2026-12-27": N(title=t, deadline=d)
    a = c("2027 TSMC IT CareerHack 第8屆 台積電校園黑客松")
    assert same_event(a, c("2027 𝑻𝑺𝑴𝑪 𝑰𝑻 𝑪𝒂𝒓𝒆𝒆𝒓𝑯𝒂𝒄𝒌 ★第八屆台積電校園黑客松報名開跑啦!"))
    assert not same_event(a, c(a.title, "2027-12-27"))
    assert not same_event(c("2026 全國大專校院程式設計競賽"), c("2026 全國大專校院專題競賽"))
    assert not same_event(c(""), c(""))


def test_closing_words_on_the_last_days():
    from app import foryou as FY
    me = type("M", (), dict(ready=True, interests=["ai"], skills=set()))()
    c = type("C", (), dict(title="AI contest", description="", category="Tech & Data"))()
    say = lambda n, lang="en": FY.competition(me, c, "closing", n, lang)[1][-1]
    assert [say(0), say(1), say(3)] == ["Closes today", "Closes tomorrow", "Closes in 3 days"]
    assert [say(0, "zh"), say(1, "zh")] == ["今天截止", "明天截止"]


def test_safe_next_only_opens_our_own_pages():
    from app.main import safe_next as s
    assert s("/projects/4") == "/projects/4" and s("/discuss?topic=Business&sort=hot") == "/discuss?topic=Business&sort=hot"
    for bad in ("", "https://evil.test", "//evil.test", "/\\evil.test", "javascript:alert(1)", "/login?next=/x", "/logout", "/a\r\nb", "/" + "a" * 400):
        assert s(bad) == ""
