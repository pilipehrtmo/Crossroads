"""Automatic collection from other websites: robots.txt, opt-outs, rate limits, resting failing sources,
removing long-closed listings, duplicates, deadlines in Chinese and English, short attributed excerpts."""
from datetime import date, datetime, timedelta
import httpx, pytest
from sqlmodel import Session, select
from app.db import engine, init_db
from app import crawl, scraper, fundscan
from app.models import Competition, SavedItem, Project, User, ScrapeLog, Program

pytestmark = pytest.mark.skipif(not str(engine.url).startswith("sqlite"), reason="needs the test SQLite database")


class R:
    def __init__(self, code=200, text=""): self.status_code, self.text = code, text
    def raise_for_status(self):
        if self.status_code >= 400: raise httpx.HTTPStatusError("x", request=None, response=None)


@pytest.fixture(autouse=True)
def clean():
    crawl.reset(); yield; crawl.reset()


def robots(text, code=200): return lambda u: R(code, text)


def test_robots_disallow_blocks_and_allow_permits():
    g = robots("User-agent: *\nDisallow: /private/\n")
    assert crawl.allowed("https://a.tw/list", get=g)
    assert not crawl.allowed("https://a.tw/private/x", get=g)


def test_robots_naming_us_blocks_us_only():
    g = robots("User-agent: Crossroads\nDisallow: /\n\nUser-agent: *\nAllow: /\n")
    assert not crawl.allowed("https://b.tw/", get=g)


def test_no_robots_means_allowed_server_error_means_not_now():
    assert crawl.allowed("https://c.tw/x", get=robots("", 404))
    assert not crawl.allowed("https://d.tw/x", get=robots("", 503))


def test_unreachable_site_is_refused_not_guessed():
    def boom(u): raise httpx.ConnectError("down")
    with pytest.raises(crawl.Refused): crawl.allowed("https://e.tw/x", get=boom)


def test_opt_out_host_and_subdomains(monkeypatch):
    monkeypatch.setattr(crawl, "OPTOUT", {"stopme.tw"})
    assert crawl.opted_out("https://stopme.tw/a") and crawl.opted_out("https://www.stopme.tw/a")
    assert not crawl.allowed("https://www.stopme.tw/a", get=robots("User-agent: *\nAllow: /\n"))
    assert not crawl.opted_out("https://notstopme.tw/a")


def test_429_rests_the_site(monkeypatch):
    crawl._robots["https://f.tw"] = (datetime.utcnow(), True)
    monkeypatch.setattr(crawl.httpx, "get", lambda *a, **k: R(429))
    with pytest.raises(crawl.Refused): crawl.fetch("https://f.tw/p")
    assert not crawl.allowed("https://f.tw/other")      # left alone for the rest of the hour


def test_fetch_checks_robots_on_every_url(monkeypatch):
    crawl._robots["https://g.tw"] = (datetime.utcnow(), robots_parser("User-agent: *\nDisallow: /post/\n"))
    called = []
    monkeypatch.setattr(crawl.httpx, "get", lambda u, **k: called.append(u) or R(200, "ok"))
    assert crawl.fetch("https://g.tw/list").text == "ok"
    with pytest.raises(crawl.Refused): crawl.fetch("https://g.tw/post/1")
    assert called == ["https://g.tw/list"]


def robots_parser(text):
    import urllib.robotparser as rp
    p = rp.RobotFileParser(); p.parse(text.splitlines()); return p


def test_crawl_delay_from_robots_is_respected():
    crawl._robots["https://h.tw"] = (datetime.utcnow(), robots_parser("User-agent: *\nCrawl-delay: 5\n"))
    assert crawl.crawl_delay("https://h.tw/x") == 5
    assert crawl.crawl_delay("https://unknown.tw/x") == 1.0


class L:
    def __init__(self, err, at): self.error, self.at = err, at


def test_source_rests_after_three_failed_runs_then_tries_again():
    now = datetime.utcnow()
    bad = [L("x", now - timedelta(hours=1)), L("x", now - timedelta(hours=7)), L("x", now - timedelta(hours=13))]
    assert crawl.resting("s", bad, now)
    assert not crawl.resting("s", bad, now + timedelta(hours=25))           # a day later it is tried again
    assert not crawl.resting("s", [L("", now)] + bad[:2], now)               # one success resets it
    assert not crawl.resting("s", bad[:2], now)


@pytest.fixture()
def db():
    init_db()
    with Session(engine) as s:
        for t in (SavedItem, Project, Competition, ScrapeLog):
            for r in s.exec(select(t)).all(): s.delete(r)
        s.commit()
    yield


def test_prune_expired_keeps_what_people_use(db):
    today = date(2026, 12, 20); old = "2026-09-01"; recent = "2026-12-01"
    with Session(engine) as s:
        u = s.exec(select(User)).first() or User(email="p@x.tw", handle="p", name="P", password_hash="x")
        s.add(u); s.commit(); s.refresh(u)
        rows = dict(gone=Competition(title="Old contest", url="https://a/1", source="bhuntr", deadline=old),
                    saved=Competition(title="Saved contest", url="https://a/2", source="bhuntr", deadline=old),
                    linked=Competition(title="Linked contest", url="https://a/3", source="page:x.tw", deadline=old),
                    curated=Competition(title="Curated contest", url="https://a/4", source="curated", deadline=old),
                    recent=Competition(title="Recent contest", url="https://a/5", source="devpost", deadline=recent),
                    nodate=Competition(title="No date contest", url="https://a/6", source="bhuntr", deadline=""))
        for c in rows.values(): s.add(c)
        s.commit()
        s.add(SavedItem(user_id=u.id, kind="competition", item_id=rows["saved"].id))
        s.add(Project(owner_id=u.id, title="Team", competition_id=rows["linked"].id)); s.commit()
        ids = {k: c.id for k, c in rows.items()}
    assert scraper.prune_expired(today) == 1
    with Session(engine) as s:
        left = {c.id for c in s.exec(select(Competition)).all()}
    assert ids["gone"] not in left and {ids[k] for k in ("saved", "linked", "curated", "recent", "nodate")} <= left


def test_same_competition_from_two_sources_is_listed_once(db):
    assert scraper._save("bhuntr", [dict(title="2027 黑客松 Hackathon!", url="https://bhuntr.com/x", deadline="")]) == 1
    assert scraper._save("page:nthu", [dict(title="2027黑客松 hackathon", url="https://nthu.edu.tw/y", deadline="")]) == 0
    assert scraper._save("bhuntr", [dict(title="2027 黑客松 Hackathon!", url="https://bhuntr.com/x", deadline="")]) == 0


def test_failing_source_is_logged_and_does_not_stop_others(db, monkeypatch):
    def broken(): raise RuntimeError("layout changed")
    def fine(): yield dict(title="Design contest 設計競賽", url="https://ok.tw/1", deadline="")
    monkeypatch.setattr(scraper, "SOURCES", {"broken": broken, "fine": fine})
    monkeypatch.setattr(scraper, "pages", lambda: [])
    scraper.run_scrapers()
    with Session(engine) as s:
        logs = {l.source: l for l in s.exec(select(ScrapeLog)).all()}
        assert "layout changed" in logs["broken"].error and logs["fine"].count == 1
        assert s.exec(select(Competition).where(Competition.url == "https://ok.tw/1")).first()


def test_refused_source_is_skipped_quietly(db, monkeypatch):
    def polite(): raise crawl.Refused("robots.txt says no")
    monkeypatch.setattr(scraper, "SOURCES", {"polite": polite}); monkeypatch.setattr(scraper, "pages", lambda: [])
    scraper.run_scrapers()
    with Session(engine) as s:
        assert s.exec(select(ScrapeLog).where(ScrapeLog.source == "polite")).first().error.startswith("skipped")


def test_rested_source_is_not_called(db, monkeypatch):
    calls = []
    def src(): calls.append(1); return iter(())
    monkeypatch.setattr(scraper, "SOURCES", {"flaky": src}); monkeypatch.setattr(scraper, "pages", lambda: [])
    with Session(engine) as s:
        for h in (1, 2, 3): s.add(ScrapeLog(source="flaky", error="boom", at=datetime.utcnow() - timedelta(hours=h)))
        s.commit()
    scraper.run_scrapers()
    assert calls == []


def test_deadlines_in_chinese_and_english_and_never_guessed():
    today = date(2026, 12, 20)
    assert fundscan.find_deadline("報名截止：2027/01/15 下午五點", today) == date(2027, 1, 15)
    assert fundscan.find_deadline("Applications close on 2027-02-01.", today) == date(2027, 2, 1)
    assert fundscan.find_deadline("活動日期 2027/03/01，歡迎參加", today) is None     # a date that isn't a deadline
    assert fundscan.find_deadline("報名截止：2026/11/01", today) is None              # already passed


def test_funding_page_that_blocks_us_is_not_opened():
    seen = []
    def handler(req):
        seen.append(req.url.path)
        if req.url.path == "/robots.txt": return httpx.Response(200, text="User-agent: *\nDisallow: /\n")
        return httpx.Response(200, text="報名截止：2027/01/15")
    p = Program(key="t", name="T", url="https://fund.tw/apply")
    with httpx.Client(transport=httpx.MockTransport(handler)) as c:
        assert fundscan.check_program(p, c) == "skipped"
    assert seen == ["/robots.txt"] and p.check_status == "skipped" and not p.next_deadline


def test_scraped_text_is_shown_as_short_attributed_excerpt():
    from app.main import comp_excerpt, comp_source, scraped
    long = "這是一段很長的比賽介紹 " * 30
    c = Competition(title="t", url="u", source="bhuntr", description=long)
    assert scraped(c) and len(comp_excerpt(c)) <= 121 and comp_excerpt(c).endswith("…")
    assert comp_source(c) == "獎金獵人 bhuntr.com"
    own = Competition(title="t", url="u", source="curated", description=long)
    assert not scraped(own) and comp_excerpt(own) == long.strip()


class RR(R):
    def __init__(self, code=200, text="", loc=None):
        super().__init__(code, text); self.headers = {"location": loc} if loc else {}


def test_redirect_to_a_blocked_site_is_not_followed(monkeypatch):
    crawl._robots["https://a.tw"] = (datetime.utcnow(), True)
    crawl._robots["https://b.tw"] = (datetime.utcnow(), robots_parser("User-agent: *\nDisallow: /\n"))
    seen = []
    def get(u, **k):
        seen.append(u); assert k["follow_redirects"] is False
        return RR(302, loc="https://b.tw/x") if "a.tw" in u else RR(200, "secret")
    monkeypatch.setattr(crawl.httpx, "get", get)
    with pytest.raises(crawl.Refused): crawl.fetch("https://a.tw/start")
    assert seen == ["https://a.tw/start"]                      # b.tw was never opened


def test_allowed_redirect_is_followed_and_loops_stop(monkeypatch):
    crawl._robots["https://a.tw"] = (datetime.utcnow(), True)
    monkeypatch.setattr(crawl.httpx, "get", lambda u, **k: RR(301, loc="/next") if u.endswith("/start") else RR(200, "ok"))
    assert crawl.fetch("https://a.tw/start").text == "ok"
    monkeypatch.setattr(crawl.httpx, "get", lambda u, **k: RR(302, loc="/loop"))
    with pytest.raises(crawl.Refused): crawl.fetch("https://a.tw/loop")


def test_only_web_links_are_saved(db):
    assert scraper._save("page:x", [dict(title="Bad link contest", url="javascript:alert(1)", deadline=""),
                                    dict(title="Mail contest", url="mailto:a@b.tw", deadline="")]) == 0


def test_prune_never_touches_free_text_dates(db):
    with Session(engine) as s:
        s.add(Competition(title="Devpost thing", url="https://d/1", source="devpost", deadline="Dec 01 - Jan 15, 2027")); s.commit()
    assert scraper.prune_expired(date(2027, 6, 1)) == 0


def test_funding_site_that_is_down_is_unreachable_not_skipped():
    def handler(req): raise httpx.ConnectError("down")
    p = Program(key="t2", name="T2", url="https://down.tw/apply")
    with httpx.Client(transport=httpx.MockTransport(handler)) as c:
        assert fundscan.check_program(p, c) == "unreachable"
