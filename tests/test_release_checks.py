"""Fixes from the 21 December 2026 full test pass:
one application row per person per seat (enforced by the database), and the student tour pointing at a card
the person can actually apply to (not an example project, not their own)."""
import re
import pytest
from fastapi.testclient import TestClient
from sqlalchemy.exc import IntegrityError
from sqlmodel import Session, select
from app.main import app
from app.db import engine, init_db
from app.models import User, Project, Role, Application, Notification
from app.security import hash_password
from app import tour

PW = "Tr0ub4dor&3xyz"
pytestmark = pytest.mark.skipif(not str(engine.url).startswith("sqlite"), reason="needs the test SQLite database")


def mk(s, h, **kw):
    d = dict(email=f"{h}@rc.tw", handle=h, name=h.title(), password_hash=hash_password(PW), email_verified=True, verified=True, skills="figma")
    d.update(kw); u = User(**d); s.add(u); s.commit(); s.refresh(u); return u


@pytest.fixture()
def w():
    init_db()
    from app.main import HITS; HITS.clear()
    with Session(engine) as s:
        for t in (Notification, Application, Role, Project, User):
            for row in s.exec(select(t)).all(): s.delete(row)
        s.commit()
        lead, amy = mk(s, "rclead"), mk(s, "rcamy")
        seed_owner = mk(s, "rcseed", origin="seed")
        real = Project(owner_id=lead.id, title="Real campus app", description="A real project", origin="real")
        ex = Project(owner_id=seed_owner.id, title="[Example] Sample project", description="An example", origin="seed")
        own = Project(owner_id=amy.id, title="Amy's own project", description="Hers", origin="real")
        for p in (real, ex, own): s.add(p)
        s.commit()
        for p in (real, ex, own): s.refresh(p); s.add(Role(project_id=p.id, name="Designer", skills="figma"))
        s.commit()
        rid = s.exec(select(Role.id).where(Role.project_id == real.id)).first()
        return dict(lead=lead.id, amy=amy.id, real=real.id, ex=ex.id, own=own.id, rid=rid)


def login(email):
    c = TestClient(app); t = re.search(r'name="csrf" value="([^"]+)"', c.get("/login").text)[1]
    c.post("/login", data=dict(csrf=t, email=email, password=PW)); return c


def test_database_refuses_a_second_application_row_for_the_same_seat_and_person(w):
    with Session(engine) as s:
        s.add(Application(role_id=w["rid"], user_id=w["amy"], message="First note, long enough.")); s.commit()
        s.add(Application(role_id=w["rid"], user_id=w["amy"], message="Second note, long enough."))
        with pytest.raises(IntegrityError): s.commit()


def test_applying_twice_keeps_one_application_and_one_notice(w):
    c = login("rcamy@rc.tw")
    for _ in range(2):
        t = re.search(r'name="csrf" value="([^"]+)"', c.get(f"/projects/{w['real']}").text)[1]
        c.post(f"/roles/{w['rid']}/apply", data=dict(csrf=t, message="I would like to join this team."))
    with Session(engine) as s:
        assert len(s.exec(select(Application).where(Application.role_id == w["rid"], Application.user_id == w["amy"])).all()) == 1
        assert len(s.exec(select(Notification).where(Notification.user_id == w["lead"], Notification.kind == "application")).all()) == 1


def test_cards_the_person_cannot_apply_to_are_marked_for_the_tour(w):
    page = login("rcamy@rc.tw").get("/").text
    cards = re.findall(r'<article class="card link pcard([^"]*)".*?<h2[^>]*>.*?href="/projects/(\d+)"', page, re.S)
    marks = {int(pid): "noapply" in cls for cls, pid in cards}
    assert marks[w["real"]] is False      # a real project of someone else: the tour may point here
    assert marks[w["ex"]] is True         # example project: a real account cannot apply
    assert marks[w["own"]] is True        # your own project


def test_student_tour_prefers_cards_you_can_apply_to():
    steps = {s["key"]: s for s in tour.STUDENT}
    for k in ("pick", "d_open"):
        first = steps[k]["sel"].split("|")[0]
        assert ":not(.noapply)" in first, k
    assert "[data-schoolpick]" in steps["school"]["need"]   # no school picker on the page: the step is skipped, not pointed at nothing
