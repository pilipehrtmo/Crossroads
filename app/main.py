import asyncio, hashlib, os, re, secrets, time
from urllib.parse import quote, urlparse
from collections import defaultdict, deque
from contextlib import asynccontextmanager
from datetime import datetime, timedelta
from typing import Optional
from fastapi import FastAPI, Request, Depends, Form, HTTPException, UploadFile, File
from fastapi.responses import RedirectResponse, JSONResponse, Response
from markupsafe import Markup, escape
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from itsdangerous import URLSafeTimedSerializer, BadSignature
from sqlmodel import Session, select, delete, func
from sqlalchemy.exc import IntegrityError
from sqlalchemy import update as sa_update
from starlette.middleware.sessions import SessionMiddleware
from apscheduler.schedulers.background import BackgroundScheduler
from .config import *
from .db import init_db, get_session, engine
from .models import *
from .mail import send_mail, email_enabled
from .security import hash_password, check_password, password_problem, new_token, token_hash, expires_in
from .scraper import run_scrapers
from .seed import seed, seed_starter, seed_examples
from .matching import warm, coverage, explain, order_key, label as cov_text, pct as cov_pct, count as cov_count
from .cv import parse_cv, CVError, MAX_BYTES
from . import validate as V
from .links import CONTACTS, PRO_LINKS, LinkError, clean_contact, clean_handle, clean_link, short
from . import guide
from . import academics as AC
from .photo import make_avatar, PhotoError, MAX_UPLOAD
from .faculty import staff_email, nthu_url, nthu_email, shared_domain, academic_email
STUDENT_EMAIL_RULE = os.getenv("STUDENT_EMAIL_RULE", "any")   # "nthu" = students must sign up with an NTHU address (see faculty.nthu_email)
TITLES = ["Professor", "Distinguished Professor", "Associate Professor", "Assistant Professor", "Adjunct Professor", "Visiting Professor",
          "Emeritus Professor", "Jointly Appointed Faculty", "Lecturer", "Research Fellow", "Postdoctoral Researcher"]   # plus "Other academic appointment" (typed in)
from fastapi.exceptions import RequestValidationError
from starlette.exceptions import HTTPException as StarletteHTTPException

signer = URLSafeTimedSerializer(SECRET, salt="magic")
def ago(d):
    s = int((datetime.utcnow() - d).total_seconds())
    for n, u in ((86400, "d"), (3600, "h"), (60, "m")):
        if s >= n: return f"{s // n}{u} ago"
    return "just now"
templates = Jinja2Templates(directory="app/templates"); templates.env.filters["ago"] = ago
# 中文: the same templates, translated when loaded (see i18n.py); globals and filters are shared with the English set
from jinja2 import Environment
from .i18n import ZhLoader, finalize_zh, keep, pick_lang, LANGS
templates_zh = Jinja2Templates(env=Environment(loader=ZhLoader("app/templates"), autoescape=True, finalize=finalize_zh))
templates_zh.env.globals = templates.env.globals; templates_zh.env.filters = templates.env.filters
templates.env.globals.update(keep=keep, LANGS=LANGS)
from jinja2 import pass_context
from .i18n import t as _t
@pass_context
def tr_filter(ctx, s): return keep(_t(s, ctx.get("lang", "en")))   # translate a value on purpose (e.g. for a script's lookup table)
templates.env.filters["tr"] = tr_filter
def tpl(req): return templates_zh if pick_lang(req) == "zh" else templates

def keep_awake():   # Render's free plan sleeps after 15 min with no visitors; a request to our own public URL every 10 min keeps it up
    try:
        import httpx; httpx.get(BASE_URL.rstrip("/") + "/healthz", timeout=20)
    except Exception as e:
        print(">>> keep-awake ping failed:", type(e).__name__, flush=True)

def purge_logs():
    with Session(engine) as s:
        s.exec(delete(SignupLog).where(SignupLog.at < datetime.utcnow() - timedelta(days=LOG_RETENTION_DAYS))); s.commit()

@asynccontextmanager
async def lifespan(app):
    from urllib.parse import urlparse
    print(">>> startup: connecting to database at", urlparse(DB_URL.replace("+psycopg2", "")).hostname or "sqlite", flush=True)
    try:
        init_db()
    except Exception as e:
        print(">>> DATABASE CONNECTION FAILED:", type(e).__name__, str(e).splitlines()[0][:300], flush=True); raise
    print(">>> startup: database ready, seeding", flush=True)
    seed(); seed_starter(); seed_programs(); name_handles()
    try:   # badges from before document checks keep their badge and get the normal renewal date (once; then a no-op)
        from .studentverify import set_legacy_renewal, fix_old_boundary
        with Session(engine) as s0:   # badges stored before the Taiwan-time boundary: MM-DD 23:59 UTC -> MM-DD 23:59:59 Taipei
            nb = fix_old_boundary(s0); s0.commit()
        if nb: print(">>> startup: expiry moved to 23:59:59 Taiwan time for", nb, "badges", flush=True)
        n = set_legacy_renewal()
        if n: print(">>> startup: renewal date added to", n, "older badges", flush=True)
    except Exception as e: print(">>> startup: renewal dates skipped:", type(e).__name__, str(e)[:200], flush=True)
    from .config import MULTI_SCHOOL
    if MULTI_SCHOOL:   # one-time load of the bilingual directory (no-op once departments exist), see academics.bootstrap
        try:
            from . import academics as AC
            with Session(engine) as s0: r = AC.bootstrap(s0)
            if r: print(">>> startup: directory loaded", r, flush=True)
        except Exception as e: print(">>> startup: directory load skipped:", type(e).__name__, str(e)[:200], flush=True)
        try:   # each school's official website domain (MOE directory) for professor email and page checks: add-missing-only, once
            from . import academics as AC
            with Session(engine) as s0: r = AC.seed_domains(s0)
            if r: print(">>> startup: institution domains", dict(added=r["added"], skipped=len(r["skipped"])), flush=True)
        except Exception as e: print(">>> startup: institution domains skipped:", type(e).__name__, str(e)[:200], flush=True)
        try:   # English department names for an already-filled table: fill-empty-only, once per data version
            from . import academics as AC
            with Session(engine) as s0: r = AC.refresh_units(s0)
            if r: print(">>> startup: department English names", r, flush=True)
        except Exception as e: print(">>> startup: department English names skipped:", type(e).__name__, str(e)[:200], flush=True)
    if not DEMO_DATA: seed_examples()
    if DEMO_DATA:
        from .demo_data import seed_demo; seed_demo(); print(">>> DEMO MODE: sample teams loaded into a separate database. Do not share this server with real users.")
    warm(); sch = BackgroundScheduler()
    sch.add_job(run_scrapers); sch.add_job(run_scrapers, "cron", hour="*/6", minute=17)   # competitions: every 6 hours
    sch.add_job(purge_logs, "cron", hour=4)
    if PUBLIC and os.getenv("KEEP_AWAKE", "1") == "1": sch.add_job(keep_awake, "interval", minutes=10)
    from .notify import send_digests, send_reminders   # 00:00 UTC = 08:00 Taiwan time
    sch.add_job(send_reminders, "cron", hour=0, minute=0); sch.add_job(send_digests, "cron", hour=0, minute=5)
    from .opps import send_deadline_reminders
    sch.add_job(send_deadline_reminders, "cron", hour=0, minute=2)
    from . import fundscan   # opens every funding program's official page: daily at 09:00 Taiwan time, and once soon after start
    sch.add_job(fundscan.run, "cron", hour=1, minute=0)
    from .lifecycle import job as lifecycle_job   # application reminders and expiry, project join-by dates: hourly
    from .alerts import weekly_job   # weekly project alerts: Mondays 01:30 UTC = 09:30 Taiwan time
    sch.add_job(weekly_job, "cron", day_of_week="mon", hour=1, minute=30)
    sch.add_job(lifecycle_job, "cron", minute=23); sch.add_job(lifecycle_job, "date", run_date=datetime.now() + timedelta(minutes=5))
    from .studentverify import daily as verify_daily
    sch.add_job(verify_daily, "cron", hour=3, minute=11)
    from .studentverify import TAIPEI   # badges end at 23:59:59 Taiwan time: expire them right after midnight there
    sch.add_job(verify_daily, "cron", hour=0, minute=0, second=30, timezone=TAIPEI)
    from .autoverify import daily_job as av_daily   # professor re-checks and faculty-directory health: daily 04:41 UTC
    sch.add_job(av_daily, "cron", hour=4, minute=41)   # delete verification documents past retention; expire old badges
    # the free server may be asleep at those times: catch up once soon after every start (both jobs are safe to repeat)
    sch.add_job(verify_daily, "date", run_date=datetime.now() + timedelta(minutes=3))
    sch.add_job(av_daily, "date", run_date=datetime.now() + timedelta(minutes=6))
    sch.add_job(fundscan.run, "date", run_date=datetime.now() + timedelta(minutes=2))   # set KEEP_AWAKE=0 on Render to let it sleep again
    from . import journey as JR   # milestone reminders, overdue notices, completion prompts: daily 00:20 UTC (08:20 Taiwan), and soon after start
    sch.add_job(JR.run_reminders, "cron", hour=0, minute=20); sch.add_job(JR.run_reminders, "date", run_date=datetime.now() + timedelta(minutes=8))
    sch.add_job(JR.weekly_summary, "cron", day_of_week="mon", hour=1, minute=40)   # each active team's week, Mondays 09:40 Taiwan time
    sch.start()
    yield
    sch.shutdown()

def seed_programs():   # add any program from guide.PROGRAMS that is not in the database yet; admins edit them afterwards
    with Session(engine) as s:
        have = {p.key for p in s.exec(select(Program))}
        for d in guide.PROGRAMS:
            if d["key"] not in have: s.add(Program(**d))
        s.commit()

# ---------- CSRF + rate limiting ----------
async def csrf_check(request: Request):
    if request.method == "POST":
        form = await request.form()
        if not secrets.compare_digest(str(form.get("csrf", "")), request.session.get("csrf", "x")):
            raise HTTPException(403, "Security check failed. Reload the page and try again.")

HITS = defaultdict(deque)
def wait_left(key: str, n: int, secs: int) -> int:
    """Seconds until `key` may act again (0 = allowed now). Does not count this call."""
    q = HITS[key]; now = time.time()
    while q and q[0] < now - secs: q.popleft()
    return int(q[0] + secs - now) + 1 if len(q) >= n else 0
def note(key: str): HITS[key].append(time.time())
def wait_text(secs: int) -> str:
    m = (secs + 59) // 60
    return "about a minute" if m <= 1 else f"about {m} minutes"
def hit(key: str, n: int, secs: int):
    w = wait_left(key, n, secs)
    if w: raise HTTPException(429, f"You did that a lot in a short time. Please wait {wait_text(w)} and try again.")
    note(key)
def limited(name: str, n: int, secs: int):
    # Logged-in actions are limited per account, not per IP: a whole class on campus Wi-Fi shares one public IP.
    def dep(request: Request):
        uid = request.session.get("uid")
        hit(f"{name}:u{uid}" if uid else f"{name}:{ip_of(request)}", n, secs)
    return Depends(dep)

if SECRET == "dev-secret-change-me": print("WARNING: set SECRET_KEY before real use.")
app = FastAPI(lifespan=lifespan, dependencies=[Depends(csrf_check)], docs_url=None, redoc_url=None, openapi_url=None)   # no public API explorer
# At most 10 pages are built at once; the rest wait in line without holding a thread.
# The database pool has 12 connections, so a page never waits for one (no pile-up when a whole class logs in).
SLOTS = asyncio.Semaphore(10)
@app.middleware("http")
async def one_queue(request: Request, call_next):
    if request.url.path.startswith("/static"): return await call_next(request)
    async with SLOTS: return await call_next(request)
# Browser security headers on every response
CSP = ("default-src 'self'; script-src 'self' 'unsafe-inline'; style-src 'self' 'unsafe-inline' https://fonts.googleapis.com; "
       "font-src 'self' https://fonts.gstatic.com; img-src 'self' data: blob:; connect-src 'self'; form-action 'self'; "
       "frame-ancestors 'none'; base-uri 'self'; object-src 'none'")
@app.middleware("http")
async def security_headers(request: Request, call_next):
    resp = await call_next(request)
    h = resp.headers
    if request.method == "GET" and resp.status_code == 303 and h.get("location") == "/login" and request.url.path != "/logout":
        h["location"] = "/login?next=" + quote(request.url.path + ("?" + request.url.query if request.url.query else ""), safe="/")   # back to this page after login
    h.setdefault("Content-Security-Policy", CSP)
    h.setdefault("X-Frame-Options", "DENY")                 # no one can put the site inside their page (clickjacking)
    h.setdefault("X-Content-Type-Options", "nosniff")
    h.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
    h.setdefault("Permissions-Policy", "camera=(), microphone=(), geolocation=(), payment=()")
    h.setdefault("Cross-Origin-Opener-Policy", "same-origin")
    if PUBLIC: h.setdefault("Strict-Transport-Security", "max-age=31536000; includeSubDomains")
    if "session" in request.scope and request.session.get("uid") and not request.url.path.startswith(("/static", "/avatar/")):
        h.setdefault("Cache-Control", "private, no-store")   # pages with someone's data are never kept by shared caches
    return resp
# Every /admin page and action needs a confirmed two-step code (mfa.py), checked here before any route runs,
# so no admin route can be reached without it, whatever a page shows or hides. Runs inside SessionMiddleware.
@app.middleware("http")
async def admin_two_step(request: Request, call_next):
    p = request.url.path
    if p == "/admin" or p.startswith("/admin/"):
        from starlette.concurrency import run_in_threadpool
        from .mfa import admin_guard
        r = await run_in_threadpool(admin_guard, request)
        if r is not None: return r
    return await call_next(request)
@app.get("/healthz", include_in_schema=False)
def healthz(): return Response("ok", media_type="text/plain")   # tiny page for the keep-awake ping: no database, no login
app.add_middleware(SessionMiddleware, secret_key=SECRET, max_age=60 * 60 * 24 * 30, https_only=PUBLIC, same_site="lax")
if PUBLIC and SECRET == "dev-secret-change-me": raise SystemExit("Set SECRET_KEY before putting the site online.")
if PUBLIC and not SMTP_HOST: print("WARNING: no SMTP settings, so login emails cannot be sent. Set SMTP_HOST/SMTP_USER/SMTP_PASS/SMTP_FROM.")
app.mount("/static", StaticFiles(directory="app/static"), name="static")

ERR_TITLES = {403: "Security check failed", 404: "Page not found", 429: "Slow down a little"}
@app.exception_handler(StarletteHTTPException)
async def http_error(req: Request, exc):
    if req.url.path.startswith(("/profile/cv", "/profile/photo", "/avatar/", "/static")) and not req.url.path.endswith("/delete"): return JSONResponse({"error": exc.detail}, status_code=exc.status_code)
    msg = exc.detail if exc.status_code != 404 else "That page does not exist, or it was deleted."
    return tpl(req).TemplateResponse(req, "error.html", {"user": None, "lang": pick_lang(req), "csrf": req.session.get("csrf", "") if "session" in req.scope else "",
        "theme": req.cookies.get("theme", "light"), "inbox": 0, "title": ERR_TITLES.get(exc.status_code, "Something went wrong"), "msg": msg}, status_code=exc.status_code)
@app.exception_handler(RequestValidationError)
async def form_error(req: Request, exc):
    return tpl(req).TemplateResponse(req, "error.html", {"user": None, "lang": pick_lang(req), "csrf": req.session.get("csrf", ""), "theme": req.cookies.get("theme", "light"), "inbox": 0,
        "title": "Please check the form", "msg": "A field was missing or had the wrong format (for example letters in a number box). Go back and try again."}, status_code=422)


def me(req: Request, s: Session = Depends(get_session)):
    uid = req.session.get("uid"); u = s.get(User, uid) if uid else None
    if not u or u.banned: return None
    if "pv" not in req.session: req.session["pv"] = pw_stamp(u)   # logged in before this check existed
    elif req.session["pv"] != pw_stamp(u):   # the password changed since this login (or an old cookie): log this device out
        req.session.clear(); return None
    if u.is_admin: admin_lock(req, u)
    return u

def admin_lock(req: Request, u):
    """Admin powers anywhere on the site need the two-step code, not only on /admin pages (where the middleware already
    asks for it). Without a confirmed code in this browser (mfa.fresh), an admin is treated as an ordinary account for
    this request: no deleting other people's content, no applicant contacts, no hidden posts. The flag is set as a loaded
    value (set_committed_value), so it is never written to the database. /admin and /mfa pages keep the real value:
    the middleware guards /admin, and /mfa is where the code is entered. The menu still shows the Admin link."""
    from . import mfa as MFA
    path = req.url.path
    if path.startswith("/admin") or path.startswith("/mfa") or not MFA.required() or MFA.fresh(req, u): return
    from sqlalchemy import inspect as sa_inspect
    from sqlalchemy.orm.attributes import set_committed_value
    sa_inspect(u).info["admin_locked"] = True   # survives a commit: the refresh listener below puts the flag back
    set_committed_value(u, "is_admin", False); req.state.admin_locked = True

from sqlalchemy import event as _sa_event
@_sa_event.listens_for(User, "refresh")
def _keep_admin_lock(target, context, attrs):   # a commit expires attributes; reloading them must not restore admin powers
    from sqlalchemy import inspect as sa_inspect
    if sa_inspect(target).info.get("admin_locked"):
        from sqlalchemy.orm.attributes import set_committed_value
        set_committed_value(target, "is_admin", False)

def tags(text: str):   # canonical skill names (aliases merged, English and Chinese), see skills.py
    from .skills import tags as _sk
    return set(_sk(text or ""))
def days_left(d):   # join-by dates are Taiwan calendar dates: count from today in Taiwan (UTC+8), not from the server's UTC date
    from .opps import today_tw
    try: return (datetime.strptime(d, "%Y-%m-%d").date() - today_tw()).days
    except (ValueError, TypeError): return None
def render(req, name, user=None, **ctx):
    if "csrf" not in req.session: req.session["csrf"] = secrets.token_hex(16)
    theme = req.cookies.get("theme", "light")
    if theme not in ("light", "dark", "system"): theme = "light"
    inbox = bell = 0
    if user:   # applications waiting for this user's decision, shown as a badge on Activity
        with Session(engine) as s:
            from .advisor import attention
            inbox = attention(s, user)["total"]   # the same count the dashboard / Activity page shows
            from .notify import unread
            bell = unread(s, user.id)
            if req.session.get("seasoned") != user.id and has_activity(s, user.id): req.session["seasoned"] = user.id
    newbie = bool(user) and not user.is_admin and req.session.get("seasoned") != user.id   # "How it works" / "Replay the tutorial" only until they've done something
    return tpl(req).TemplateResponse(req, name, {"user": user, "csrf": req.session["csrf"], "theme": theme, "inbox": inbox, "bell": bell, "lang": pick_lang(req), "newbie": newbie, "admin_locked": bool(getattr(req.state, "admin_locked", False)), **ctx})
def has_activity(s, uid):   # applied for a seat or position, posted a project, opening, thread or comment
    for model, col in ((Application, Application.user_id), (Project, Project.owner_id), (OpeningApp, OpeningApp.user_id),
                       (Opening, Opening.owner_id), (Post, Post.author_id), (Comment, Comment.author_id)):
        if s.exec(select(model.id).where(col == uid).limit(1)).first(): return True
    return False
def go(url): return RedirectResponse(url, status_code=303)
def site_flag(s, key) -> bool:   # small admin switches (SiteSetting), e.g. hide_examples
    row = s.get(SiteSetting, key)
    return bool(row and row.value == "1")
templates.env.globals["is_sample"] = lambda p: bool(p) and (getattr(p, "origin", "real") or "real") != "real"
def kind_of(pr):   # older projects have no kind saved: infer it from the competition link
    return pr.kind or ("Competition" if pr.competition_id else "Side project")
templates.env.globals["kind_of"] = kind_of

@__import__('functools').lru_cache(maxsize=None)
def asset(name: str) -> str:   # /static/x?v=<content hash>: browsers fetch a new copy whenever the file changes
    import hashlib
    try: v = hashlib.md5(open(f"app/static/{name}", "rb").read()).hexdigest()[:10]
    except OSError: v = "0"
    return f"/static/{name}?v={v}"
templates.env.globals["asset"] = asset
templates.env.globals.update(CONTACTS=CONTACTS, PRO_LINKS=PRO_LINKS, G=guide)
templates.env.filters["shortlink"] = short

# ---------- names: everyone is shown by full name; the handle is only the web address /u/<handle> ----------
def dn(u): return (u.name or u.handle) if u else "[deleted]"
def initials(u):
    w = re.sub(r"[^\w\s]", " ", dn(u)).split()
    return ((w[0][0] + (w[-1][0] if len(w) > 1 else w[0][1:2])) if w else "?").upper()
def slugify(s, name, uid=None):
    base = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")[:24].strip("-") or "student"
    h, n = base if len(base) >= 3 else base + "-nthu", 1
    while s.exec(select(User).where(User.handle == h, User.id != uid)).first(): n += 1; h = f"{base}-{n}"
    return h
def pic(u, cls="av"):   # profile photo if there is one, otherwise initials
    if u and u.avatar_v:
        return Markup(f'<img class="{cls} pic" src="/avatar/{u.id}?v={u.avatar_v}" alt="" loading="lazy" decoding="async">')
    return Markup(f'<span class="{cls}" aria-hidden="true">{escape(initials(u))}</span>')
def facbadge(u, lang="en"):   # green badge for verified professors/advisors, showing the title they chose at sign-up
    if not (u and u.is_faculty): return ""
    return Markup(f'<span class="pill fac" title="{escape(_t("Verified teaching staff", lang))}">✔ {escape(_t(u.title or "Faculty", lang))}</span>')
VB_T = {   # what a Verified student badge proves, in both site languages (shown when the badge is tapped or hovered)
    "title": {"en": "Verified student", "zh": "已驗證學生"},
    "doc": {"en": "An official university document was checked against this account's name, university and student number.",
            "zh": "已用大學正式文件核對這個帳號的姓名、學校和學號。"},
    "legacy": {"en": "Verified by an admin before document checks existed.", "zh": "在文件檢查功能推出前由管理員驗證。"},
    "until": {"en": "Valid until {d}.", "zh": "有效期限至 {d}。"},
    "not": {"en": "It does not prove skills, grades or anything else on the profile.", "zh": "不代表技能、成績或個人檔案上的其他內容。"},
}
def vbadge(u, lang="en", pill=False):   # Verified student badge that says what it proves (tap, hover or keyboard focus)
    if not (u and u.verified): return ""
    L = "zh" if lang == "zh" else "en"; say = lambda k, **kw: VB_T[k][L].format(**kw)
    lines = [say("doc") if (u.student_status or "") == "verified" else say("legacy")]
    if u.verify_expires_at:   # stored in UTC; the renewal day ends 23:59:59 Taiwan time, so show the Taiwan date
        lines.append(say("until", d=(u.verify_expires_at + timedelta(hours=8)).strftime("%Y-%m-%d")))
    tip = "".join(f"<span>{escape(x)}</span>" for x in lines) + f'<span class="vno">{escape(say("not"))}</span>'
    tid = f"vb{u.id}-{secrets.token_hex(3)}"
    face = f"✔ {escape(say('title'))}" if pill else "✔"
    cls = "pill match vtip" if pill else "vchk vtip"
    return Markup(f'<span class="{cls}" tabindex="0" role="button" aria-expanded="false" aria-label="{escape(say("title"))}" '
                  f'aria-describedby="{tid}">{face}<span class="fywhy" role="tooltip" id="{tid}">{tip}</span></span>')
templates.env.filters["dn"] = dn; templates.env.globals.update(initials=initials, pic=pic, facbadge=facbadge, vbadge=vbadge)
def idtags(u, lang="en", quiet=False, xtag=""):   # university + role, shown next to a person's name everywhere they appear
    d = AC.ident(u, lang)   # quiet: public listings leave out "University not set" (reviewers of applicants still see it)
    if not d: return ""
    inst = f'<span class="idt idt-inst" title="{escape(d["inst"])}">{escape(d["inst"])}</span>' if d["inst"] else ("" if quiet else f'<span class="idt idt-inst idt-none">{escape(d["none_label"])}</span>')
    x = f'<span class="idt xtag">{escape(_t(xtag, lang))}</span>' if xtag else ""   # "Other university" / "Other college" on project cards
    return Markup(f'<span class="idtags">{inst}<span class="idt idt-role idt-{d["role"]}">{escape(d["role_label"])}</span>{x}</span>')
templates.env.globals["idtags"] = idtags
templates.env.globals["base_url"] = BASE_URL.rstrip("/")
templates.env.globals["names_since"] = datetime(2026, 11, 3, 6, 14)   # full names replaced handles (acd03c9, UTC): only older accounts need the notice
templates.env.globals["on_catalog"] = AC.on_catalog
SOURCE_NAMES = {"bhuntr": "獎金獵人 bhuntr.com", "devpost": "Devpost", "curated": "Crossroads team", "admin": "Crossroads team"}
def comp_source(c):   # where a competition was listed, in words people recognise
    src = c.source or ""
    return SOURCE_NAMES.get(src) or (src[5:] if src.startswith("page:") else src or "Unknown")
def scraped(c): return (c.source or "") in ("bhuntr", "devpost") or (c.source or "").startswith("page:")
def comp_excerpt(c, n=120):
    """Text copied from someone else's page is shown only as a short, attributed excerpt; our own text in full."""
    d = (c.description or "").strip()
    if not scraped(c) or len(d) <= n: return d
    cut = d[:n].rsplit(" ", 1)[0] if " " in d[:n] else d[:n]
    return cut.rstrip("，,、；;：: ") + "…"
templates.env.globals.update(comp_source=comp_source, comp_excerpt=comp_excerpt, scraped=scraped)

def name_handles():   # one-time: users who still have a random "student-xxxxxx" address get one made from their name
    with Session(engine) as s:
        for u in s.exec(select(User).where(User.handle.like("student-%"))).all():
            if u.name.strip(): u.handle = slugify(s, u.name, u.id); s.commit()

# ---------- auth ----------
SID = re.compile(r"^\d{9}$")   # NTHU student IDs are exactly 9 digits, e.g. 115006212
HANDLE_RE = re.compile(r"^[a-z0-9._-]{3,30}$")

def verify_required() -> bool:   # only ask people to verify when the server can really send email
    return REQUIRE_VERIFY == "1" or (REQUIRE_VERIFY == "auto" and bool(BREVO_API_KEY))
templates.env.globals["verify_required"] = verify_required
templates.env.globals["CONTACT_EMAIL"] = CONTACT_EMAIL
templates.env.globals["vdata"] = V.client_data
from . import departments as DEP
def my_affiliation(u):
    """For the profile form: the person's current university (read-only there) and linked official unit, if any."""
    from . import academics as AC
    with Session(engine) as s:
        a = AC.current(s, u)
        if not a: return dict(code="", inst_label="", unit_key="", unit_label="")
        i = s.get(Institution, a.institution_id)
        un = AC.find_unit(s, i, a.unit_key) if a.unit_key.startswith("moe:") else None
        lab = (i.name_zh + (" · " + i.name_en if i.name_en else "")) if i else ""
        return dict(code=i.moe_code if i else "", inst_label=lab, unit_key=a.unit_key if un else "",
                    unit_label=(un.name_zh + (" · " + AC.en_of(un) if AC.en_of(un) else "")) if un else "")


templates.env.globals["my_affiliation"] = my_affiliation


@pass_context
def dept_filter(ctx, u): return DEP.display(u, ctx.get("lang", "en")) if u else ""   # linked department in the reader's language, else the text as typed
templates.env.filters["dept"] = dept_filter
@pass_context
def study_filter(ctx, u):   # "Master's · Computer Science"; with multi-university sign-up on, other schools are named too
    if not u: return ""
    return DEP.study(u, ctx.get("lang", "en"))   # the university is shown by idtags() next to the name, not repeated here
templates.env.filters["study"] = study_filter
templates.env.globals.update(DEP=DEP)

set_dept, relink_text = DEP.set_dept, DEP.relink_text

def make_link(s, u, kind, hours):
    t, h = new_token(); s.add(AuthToken(user_id=u.id, kind=kind, token_hash=h, expires=expires_in(hours))); s.commit()
    return f"{BASE_URL}/{'verify' if kind == 'verify' else 'reset'}/{t}"

def use_token(s, t, kinds):
    tok = s.exec(select(AuthToken).where(AuthToken.token_hash == token_hash(t))).first()
    if not tok or tok.used or tok.kind not in kinds or tok.expires < datetime.utcnow(): return None, None
    return tok, s.get(User, tok.user_id)

def send_verify(s, u):
    link = make_link(s, u, "verify", 48)
    send_mail(u.email, "Confirm your email for Crossroads",
              f"Hi {u.name or ''},\n\nConfirm your email to finish creating your Crossroads account:\n{link}\n\nThe link works for 48 hours. If you did not sign up, ignore this email.")

def pw_stamp(u): return hashlib.sha256((u.password_hash or "").encode()).hexdigest()[:12]
def start_session(req, u):
    req.session.pop("pending_uid", None); req.session["uid"] = u.id; req.session["pv"] = pw_stamp(u)
    if u.lang in LANGS: req.session["lang"] = u.lang   # the language chosen on any device follows the account

def ip_of(req):
    """The visitor's real IP, for rate limits. On Render, Cloudflare sets CF-Connecting-IP and overwrites any copy the visitor sends.
    X-Forwarded-For is not used: anyone can put a fake address in it and dodge the limits."""
    cf = req.headers.get("cf-connecting-ip", "").strip()
    if PUBLIC and cf: return cf[:64]
    return req.client.host if req.client else "-"

@app.get("/login")
def login_page(req: Request, n: str = "", next: str = "", user=Depends(me)):
    if user: return go(safe_next(next) or "/")
    ref = urlparse(req.headers.get("referer") or "")   # "Log in" pressed on a project page: come back to that page
    came = ref.path if ref.netloc == req.url.netloc and re.fullmatch(r"/(projects|openings|competitions)/\d+|/research|/funding", ref.path) else ""
    if safe_next(next) or came: req.session["next"] = safe_next(next) or came
    elif not n: req.session.pop("next", None)
    return render(req, "login.html", notice=n, wanted=bool(safe_next(next)))

def safe_next(url):
    """A page of this site to open after login, or "" (never another website, never the login pages themselves)."""
    if not url.startswith("/") or url.startswith("//") or "\\" in url or len(url) > 300 or any(ord(c) < 32 for c in url): return ""
    return "" if re.match(r"/(login|logout|signup|forgot|reset|verify/|static)", url) else url

@app.post("/login")
def login(req: Request, email: str = Form(""), password: str = Form(""), s: Session = Depends(get_session)):
    email = email.strip().lower()
    back = lambda err, **kw: render(req, "login.html", error=err, email=email, **kw)
    # count only failed attempts: 8 per email and 60 per network in 15 minutes
    w = max(wait_left(f"fail:{email}", 8, 900), wait_left(f"failip:{ip_of(req)}", 60, 900))
    if w: return back(f"Too many wrong passwords. Please wait {wait_text(w)}, or use Forgot password.")
    u = s.exec(select(User).where(User.email == email)).first() if email else None
    if u and not u.password_hash:
        return back("This account was made before the site had passwords. Use Forgot password to set one." if email_enabled() and BREVO_API_KEY
                    else "This account was made before the site had passwords. Ask an admin for a password setup link.")
    if not u or not check_password(password, u.password_hash):
        note(f"fail:{email}"); note(f"failip:{ip_of(req)}")
        return back("That email and password do not match. Check both and try again.")
    if u.banned and email not in ADMIN_EMAILS: return back("This account is banned.")
    if verify_required() and not u.email_verified:
        req.session["pending_uid"] = u.id
        return render(req, "notice.html", title="Confirm your email first", pending=True,
                      msg=f"We sent a link to {u.email}. Open it to finish signing up. Check your spam folder too.")
    if email in ADMIN_EMAILS and (not u.is_admin or u.banned): u.is_admin = True; u.banned = False; s.commit()   # listed admins are never locked out
    if not u.lang and req.cookies.get("lang") in LANGS: u.lang = req.cookies["lang"]; s.add(u); s.commit()   # keep the language they were already using
    to = safe_next(req.session.get("next") or "") or "/"
    start_session(req, u); req.session.pop("next", None); return go(to)

@app.get("/signup")
def signup_page(req: Request, user=Depends(me)):
    if user: return go("/")
    return render(req, "signup.html", titles=TITLES, form={}, **school_ctx(req))

def school_ctx(req):
    """Sign-up list of institutions, only while multi-university sign-up is switched on."""
    from .config import MULTI_SCHOOL
    if not MULTI_SCHOOL: return dict(multi_school=False, schools=[])
    from .academics import search_list
    with Session(engine) as s: return dict(multi_school=True, schools=search_list(s))


@app.get("/api/units/{code}")
def api_units(code: str, req: Request, s: Session = Depends(get_session)):
    """Official departments of ONE university for the department search (public directory data, no personal data).
    NTHU answers catalog="nthu": its reviewed department picker is used instead."""
    from fastapi.responses import JSONResponse
    from . import academics as AC
    if not re.fullmatch(r"[0-9A-Z]{4}", code or ""): raise HTTPException(404)
    inst = s.exec(select(Institution).where(Institution.moe_code == code, Institution.active == True)).first()
    if not inst: raise HTTPException(404)
    body = dict(code=code, catalog=inst.catalog or "", units=[] if inst.catalog == "nthu" else AC.units_of(s, inst))
    return JSONResponse(body, headers={"Cache-Control": "public, max-age=600"})

@app.post("/signup")
def signup(req: Request, email: str = Form(""), name: str = Form(""), student_id: str = Form(""), agree: str = Form(""), password: str = Form(""),
           password2: str = Form(""), role: str = Form("student"), dept: str = Form(""), page: str = Form(""), title: str = Form(""), title_other: str = Form(""),
           evidence: str = Form(""), dept_sel: str = Form(""), dept_track: str = Form(""), dept_other: str = Form(""), degree: str = Form(""),
           institution: str = Form(""), inst_field: str = Form(""), unit_text: str = Form(""), unit_key: str = Form(""), vmode: str = Form(""), doc_type: str = Form(""),
           consent: str = Form(""), vdoc: UploadFile = File(None), s: Session = Depends(get_session)):
    email = email.strip().lower(); name = " ".join(name.split())[:60]; sid = re.sub(r"\s+", "", student_id)
    role = "faculty" if role == "faculty" else "student"; dept = dept.strip()[:60]; page = page.strip()[:300]
    back = lambda err, field="": render(req, "signup.html", error=err, err_field=field, titles=TITLES, form=dict(email=email, name=name, sid=sid, role=role, dept=dept, page=page, title=title, title_other=title_other, evidence=evidence, agree=agree,
                                                                                 dept_sel=dept_sel, dept_track=dept_track, dept_other=dept_other, degree=degree,
                                                                                 institution=institution, unit_text=unit_text, unit_key=unit_key, vmode=vmode, doc_type=doc_type,
                                                                                 had_file=bool(doc)), **school_ctx(req))
    doc = b""
    if vdoc is not None and getattr(vdoc, "filename", "") and role != "faculty" and vmode != "skip":
        from .studentverify import MAX_BYTES
        doc = vdoc.file.read(MAX_BYTES + 1)
    # 200 new accounts per network per hour: a whole class on campus Wi-Fi shares one address
    w = wait_left(f"signup:{ip_of(req)}", 200, 3600)
    if w: return back(f"Many accounts were just created from this network. Please wait {wait_text(w)} and try again.")
    if not V.email_ok(email): return back("Please enter a valid email address, for example name@gmail.com.", "#e")
    np_ = V.name_problem(name)
    if np_: return back(np_, "#n")
    if s.exec(select(User).where(func.lower(User.email) == email)).first(): return back("An account with this email already exists. Log in instead, or use Forgot password.", "#e")
    from .config import MULTI_SCHOOL
    from . import academics as AC
    inst = None   # another institution than NTHU (multi-university sign-up); None = the NTHU path, unchanged
    if MULTI_SCHOOL and inst_field and not institution: return back("Choose your university or college.", "#inst-q")   # cleared in the form (no field at all = the NTHU path, as before)
    if MULTI_SCHOOL and institution and institution != AC.NTHU:
        inst = s.exec(select(Institution).where(Institution.moe_code == institution, Institution.active == True)).first()
        if not inst: return back("Choose your university or college from the list.", "#inst")
    sid_review = ""; unit = None
    if inst and role != "faculty":   # a student of another institution: its own ID rule (or manual review), its own uniqueness
        if STUDENT_EMAIL_RULE == "nthu" and not academic_email(email) and email not in ADMIN_EMAILS:
            return back("Use your university email address to sign up.", "#e")
        verdict, msg = AC.check_sid(s, inst, degree, sid)
        if verdict == "bad": return back(msg, "#s")
        if AC.sid_taken(s, inst.id, sid): return back("That student ID already has an account. Log in instead, or use Forgot password.", "#s")
        unit = None
        if unit_key:   # picked from this school's official list: it must belong to the chosen school
            unit = AC.find_unit(s, inst, unit_key)
            if not unit: return back("That department is not in the list for the university you chose. Pick it again, or type it.", "#ut")
            unit_text = unit.name_zh
        unit_text = " ".join(unit_text.split())[:80]
        if len(unit_text) < 2: return back("Enter your department or program.", "#ut")
        if degree not in DEP.DEGREES: return back("Choose your degree: Bachelor's, Master's or PhD.", "#dg")
        sid_review = "id_format" if verdict == "review" else ""
    elif role == "faculty":
        from .faculty import institution_of_email
        if not (nthu_email(email) or academic_email(email) or institution_of_email(s, email)[0]):
            return back("Use your university or institute email address, for example name@cs.nthu.edu.tw at NTHU.", "#e")
        if title not in TITLES and not (title == "Other academic appointment" and title_other.strip()): return back("Choose your academic title, or write it in the box under Other.", "#ti")
        if len(dept) < 2: return back("Enter your department.", "#dp")
        from .faculty import official_url
        home_ = inst or AC.nthu(s)
        if page and not (home_ and official_url(s, page, home_.id)) and not (not home_ and nthu_url(page)):
            return back("The link must be a page on your university's official website, such as your department's faculty list. Leave it empty if you don't have one yet.", "#pg")
        if s.exec(select(User).where(User.role == "faculty", User.faculty_status != "rejected", func.lower(User.name) == name.lower(), func.lower(User.faculty) == dept.lower())).first():
            return back("A professor account with this name and department already exists. If it's yours, log in or use Forgot password; otherwise contact an admin.", "#n")
        sid = ""
    else:
        if STUDENT_EMAIL_RULE == "nthu" and not nthu_email(email) and email not in ADMIN_EMAILS:
            return back("Use your university email to sign up, for example s114123456@m114.nthu.edu.tw at NTHU.", "#e")
        if not SID.match(sid): return back("Your student ID must be exactly 9 digits, for example 115006212.", "#s")
        if s.exec(select(User).where(func.upper(func.trim(User.student_id)) == sid)).first(): return back("That student ID already has an account. Log in instead, or use Forgot password.", "#s")
        dept_fields, derr = DEP.choose(dept_sel, dept_track, dept_other)
        if derr: return back(derr, "#dpw")
        if degree not in DEP.DEGREES: return back("Choose your degree: Bachelor's, Master's or PhD.", "#dg")
    err = password_problem(password, email, name)
    if err: return back(err, "#pw")
    if password != password2: return back("The two passwords are not the same.", "#pw2")
    vclean = None   # the student-status document, checked now so a bad file never leaves a half-made account
    if doc and role != "faculty":
        from .studentverify import check_doc, DocError, DOC_TYPES
        if doc_type not in DOC_TYPES: return back("Choose what kind of document you're sending, then choose the file again.", "#vdt")
        if consent != "1": return back("Tick the box to agree to how your document is reviewed and deleted, then choose the file again.", "#vcons")
        try: vclean = check_doc(doc)
        except DocError as e: return back(str(e), "#vf")
    if not agree: return back("Please agree to the privacy notice to create an account.", "#lf .chk")
    u = User(email=email, name=name, student_id="" if inst else sid, handle=slugify(s, name), is_admin=email in ADMIN_EMAILS, password_hash=hash_password(password))
    u.lang = pick_lang(req)
    if role == "faculty":
        u.role, u.faculty, u.faculty_url = "faculty", dept, page
        u.title = title if title in TITLES else re.sub(r"\s+", " ", title_other).strip()[:60]
        u.faculty_evidence = evidence.replace("\r", "").strip()[:1000]
        relink_text(u, dept)
    elif inst:
        u.degree, u.faculty = degree, unit_text   # typed department: shown as typed, never linked to an NTHU unit
    else:
        u.degree = degree
        if dept_fields: set_dept(u, dept_fields)   # department from the list (or Other, which waits for an admin)
    s.add(u); s.add(SignupLog(email=email, ip="-", allowed=True))
    try: s.commit()
    except IntegrityError:   # two sign-ups with the same email or student ID at the same moment: the database keeps only one
        s.rollback(); return back("That email or student ID already has an account. Log in instead, or use Forgot password.")
    s.refresh(u)
    home = inst or AC.nthu(s)   # NTHU sign-ups also get an affiliation once the institution table exists (dual-write)
    if home:
        fac = role == "faculty"
        picked = inst and not fac and unit is not None   # an official unit of the chosen school (MOE list)
        AC.attach(s, u, home, degree="" if fac else degree, sid="" if fac else sid,
                  unit_key=("moe:" + unit.unit_code if picked else "") if inst else (u.dept_id or ""),
                  unit_text=(dept if fac else unit_text) if inst else ("" if u.dept_id else (u.faculty or "")), kind="professor" if fac else "student",
                  review=",".join(x for x in (sid_review, "unit" if inst and not fac and not picked else "") if x))
        try: s.commit()
        except IntegrityError:   # the same student ID at the same school was just taken by another sign-up
            s.rollback(); s.delete(s.get(User, u.id)); s.commit()
            return back("That student ID already has an account. Log in instead, or use Forgot password.", "#s")
    note(f"signup:{ip_of(req)}")
    vsent = ""   # "" skipped / "sent" stored for review / "failed" could not be stored (the account is fine; upload later)
    if vclean is not None:
        from .studentverify import submit_clean
        from .autoverify import meta_signals
        vsent = "sent" if submit_clean(s, u, doc_type, vclean, "at sign-up", meta=meta_signals(doc)) else "failed"
    req.session["signup_doc"] = vsent or ("skip" if role != "faculty" else "")
    if role == "faculty":
        from .profverify import new_application
        new_application(s, u)
    if verify_required():
        req.session["pending_uid"] = u.id
        try: send_verify(s, u)
        except Exception as e:
            print(">>> VERIFY EMAIL FAILED", email, type(e).__name__, e)
            return render(req, "notice.html", title="Account created", pending=True, msg="We could not send the confirmation email just now. Press Send again in a minute.")
        return render(req, "notice.html", title="Check your inbox", pending=True, vdoc=vsent or ("skip" if role != "faculty" else ""),
                      msg=f"We sent a link to {email}. Open it to finish signing up. It can take a minute, and may land in spam.")
    start_session(req, u); return go("/verification" if role == "faculty" else "/profile")

@app.get("/verify/{t}")
def verify(req: Request, t: str, s: Session = Depends(get_session)):
    tok, u = use_token(s, t, ("verify",))
    if not u: return render(req, "notice.html", title="Link not valid", msg="This confirmation link is wrong, expired or already used. Log in to get a new one.", show_login=True)
    tok.used = True; u.email_verified = True; s.commit()
    from .profverify import on_email_verified
    on_email_verified(s, u, "Confirmation link in the email was opened.")
    start_session(req, u); return go("/verification" if u.role == "faculty" else "/profile")

@app.post("/verify/resend")
def verify_resend(req: Request, s: Session = Depends(get_session)):
    uid = req.session.get("pending_uid") or req.session.get("uid"); u = s.get(User, uid) if uid else None
    if not u or u.email_verified: return go("/login")
    w = wait_left(f"verify:{u.id}", 3, 3600)
    if w: return render(req, "notice.html", title="Please wait", pending=True, msg=f"We already sent 3 links this hour. Please wait {wait_text(w)}, and check your spam folder.")
    note(f"verify:{u.id}")
    try: send_verify(s, u)
    except Exception as e:
        print(">>> VERIFY EMAIL FAILED", u.email, type(e).__name__, e)
        return render(req, "notice.html", title="Could not send", pending=True, msg="We could not send the email just now. Try again in a minute.")
    return render(req, "notice.html", title="Sent again", pending=True, msg=f"A new link is on its way to {u.email}.")

@app.get("/forgot")
def forgot_page(req: Request): return render(req, "forgot.html", can_email=bool(BREVO_API_KEY) or not PUBLIC)

@app.post("/forgot")
def forgot(req: Request, email: str = Form(""), s: Session = Depends(get_session)):
    email = email.strip().lower(); can = bool(BREVO_API_KEY) or not PUBLIC
    if not can: return render(req, "forgot.html", can_email=False)
    w = max(wait_left(f"forgot:{email}", 3, 3600), wait_left(f"forgotip:{ip_of(req)}", 30, 3600))
    if w: return render(req, "forgot.html", can_email=True, error=f"Too many reset emails. Please wait {wait_text(w)}.", email=email)
    note(f"forgot:{email}"); note(f"forgotip:{ip_of(req)}")
    u = s.exec(select(User).where(User.email == email)).first()
    if u and not u.banned:
        link = make_link(s, u, "reset", 1)
        try: send_mail(u.email, "Set your Crossroads password", f"Hi {u.name or ''},\n\nSet a new password here (the link works for 1 hour):\n{link}\n\nIf you did not ask for this, ignore this email.")
        except Exception as e:
            print(">>> RESET EMAIL FAILED", email, type(e).__name__, e)
            return render(req, "forgot.html", can_email=True, error="We could not send the email just now. Try again in a minute.", email=email)
    # same answer whether or not the account exists, so nobody can test which emails have accounts
    return render(req, "notice.html", title="Check your inbox", msg="If an account uses that email, we sent it a link to set a new password. It works for 1 hour; check spam too.", show_login=True)

@app.get("/reset/{t}")
def reset_page(req: Request, t: str, s: Session = Depends(get_session)):
    tok, u = use_token(s, t, ("reset", "setup"))
    if not u: return render(req, "notice.html", title="Link not valid", msg="This password link is wrong, expired or already used. Ask for a new one.", show_login=True)
    return render(req, "reset.html", t=t, who=u)

@app.post("/reset/{t}")
def reset(req: Request, t: str, password: str = Form(""), password2: str = Form(""), s: Session = Depends(get_session)):
    tok, u = use_token(s, t, ("reset", "setup"))
    if not u: return render(req, "notice.html", title="Link not valid", msg="This password link is wrong, expired or already used. Ask for a new one.", show_login=True)
    err = password_problem(password, u.email, u.name) or ("The two passwords are not the same." if password != password2 else "")
    if err: return render(req, "reset.html", t=t, who=u, error=err)
    u.password_hash = hash_password(password)
    newly = tok.kind == "reset" and not u.email_verified
    if tok.kind == "reset": u.email_verified = True   # the link came by email, so they own the address
    for x in s.exec(select(AuthToken).where(AuthToken.user_id == u.id, AuthToken.kind.in_(["reset", "setup"]), AuthToken.used == False)).all(): x.used = True
    s.commit()
    if newly:
        from .profverify import on_email_verified
        on_email_verified(s, u, "Password reset link in the email was opened.")
    if u.banned and u.email not in ADMIN_EMAILS: return render(req, "notice.html", title="Account banned", msg="This account is banned.")
    if u.email in ADMIN_EMAILS and not u.is_admin: u.is_admin = True; s.commit()
    start_session(req, u); return go("/?n=pw")

@app.post("/profile/password", dependencies=[limited("pwchange", 10, 3600)])
def change_password(req: Request, current: str = Form(""), password: str = Form(""), password2: str = Form(""), user=Depends(me), s: Session = Depends(get_session)):
    if not user: return go("/login")
    err = ""
    if user.password_hash and not check_password(current, user.password_hash): err = "Your current password is not right."
    err = err or password_problem(password, user.email, user.name) or ("The two new passwords are not the same." if password != password2 else "")
    if err: return render(req, "profile.html", user, pw_error=err)
    user.password_hash = hash_password(password); s.add(user); s.commit()
    req.session["pv"] = pw_stamp(user)   # stay logged in here; every other device is logged out
    return render(req, "profile.html", user, pw_ok=True)

def run_faculty_check(s, u):   # kept for older callers; the rules live in profverify
    from .profverify import run_check
    run_check(s, u)


@app.post("/logout")
def logout(req: Request): req.session.clear(); return go("/")

@app.get("/lang/{code}")
def set_lang(req: Request, code: str, next: str = "/", s: Session = Depends(get_session)):
    if code not in LANGS: code = "en"
    uid = req.session.get("uid"); u = s.get(User, uid) if uid else None
    if u: u.lang = code; s.add(u); s.commit()
    req.session["lang"] = code
    back = next if next.startswith("/") and not next.startswith("//") and "\\" not in next else "/"
    r = go(back); r.set_cookie("lang", code, max_age=31536000, samesite="lax", secure=PUBLIC); return r

@app.get("/help")
def help_page(req: Request, user=Depends(me)): return render(req, "help.html", user)

@app.get("/privacy")
def privacy(req: Request, user=Depends(me)): return render(req, "privacy.html", user)

@app.get("/impact")
def impact(req: Request, user=Depends(me), s: Session = Depends(get_session)):
    from .impact import cached
    from .academics import institution_of_factory
    multi = s.exec(select(Affiliation.id).where(Affiliation.current == True)).first() is not None   # cross-university needs affiliations
    return render(req, "impact.html", user, m=cached(s, institution_of_factory(s) if multi else None))

# ---------- profile ----------
@app.get("/profile")
def profile(req: Request, user=Depends(me)):
    return render(req, "profile.html", user) if user else go("/login")

def _strip_old(v): return (v or "").strip().lstrip("@~").lower()

def name_locked(u) -> bool:
    """A verified student's or professor's name was matched against their document or official page."""
    return bool(u) and not u.is_admin and (u.verified or u.student_status == "verified" or u.faculty_status == "verified")
templates.env.globals["name_locked"] = name_locked

@app.post("/profile")
async def profile_save(req: Request, name: str = Form(...), bio: str = Form(""), skills: str = Form(""),
                 contact: str = Form(""), faculty: str = Form(""), hours: int = Form(4), dept_sel: str = Form(""), dept_track: str = Form(""),
                 dept_other: str = Form(""), user=Depends(me), s: Session = Depends(get_session)):
    if not user: return go("/login")
    form = await req.form()
    name = " ".join(name.split())
    bio = V.normalize_text(bio)
    skill_list = V.split_skills(skills)
    handles, errs = {}, []
    if name != user.name: errs.append(V.name_problem(name))   # an older name that breaks today's rules can still be kept as it is
    if name != user.name and name_locked(user):   # the badge was given to this name: a new one would carry it to someone else
        errs.append("Your name was checked when you were verified, so only an admin can change it. Ask an admin from their profile page.")
    errs.append(V.length_problem(bio, 0, V.BIO_MAX, "Your bio"))
    errs.append(V.skills_problem(skill_list))
    interest_list, role_list = V.split_skills(str(form.get("interests", ""))), V.split_skills(str(form.get("roles_wanted", "")))
    errs.append(V.list_problem(interest_list, V.MAX_INTERESTS, "Interests"))
    errs.append(V.list_problem(role_list, V.MAX_ROLES, "Roles you want"))
    for f in ("instagram", "line", "discord"):
        clean, problem = V.handle_problem(f, str(form.get(f, "")))
        handles[f] = clean
        if problem and clean.lower() != _strip_old(getattr(user, f)): errs.append(problem)   # an older handle left unchanged is kept
    try: links = {f: clean_link(f, str(form.get(f, ""))) for f, *_ in PRO_LINKS}
    except LinkError as e: errs.append(str(e)); links = {}
    dept_fields = None
    unit_text = None   # students of a university without a department catalog type their department
    if user.role != "faculty" and AC.on_catalog(user):
        dept_fields, derr = DEP.choose(dept_sel, dept_track, dept_other)
        errs.append(derr)
    elif user.role != "faculty":
        unit_text = " ".join(str(form.get("unit_text", "")).split())[:80]
        ukey = str(form.get("unit_key", "")).strip()
        a0 = AC.current(s, user)
        unit = AC.find_unit(s, s.get(Institution, a0.institution_id), ukey) if (a0 and ukey) else None   # only a unit of the person's own school
        if ukey and not unit: errs.append("That department is not in your university's list. Pick it again, or type it.")
        if unit: unit_text = unit.name_zh
        if len(unit_text) < 2: errs.append("Enter your department or program.")
    degree = str(form.get("degree", "")).strip()
    if user.role != "faculty" and degree and degree not in DEP.DEGREES: errs.append("Choose your degree: Bachelor's, Master's or PhD.")
    errs = [e for e in errs if e]
    if errs:   # show the form again with what they typed (nothing is saved)
        for f in ("instagram", "line", "discord"): setattr(user, f, str(form.get(f, "")).strip()[:100])
        user.name, user.bio, user.skills = name, bio, ", ".join(skill_list)
        user.interests, user.roles_wanted = ", ".join(interest_list), ", ".join(role_list)
        user.contact = contact
        if user.role == "faculty": user.faculty = faculty
        elif degree in DEP.DEGREES: user.degree = degree
        for f in ("competitions", "past_projects", "awards"): setattr(user, f, str(form.get(f, "")))
        s.expunge(user)
        return render(req, "profile.html", user, error=errs[0], errors=errs, dform=dict(sel=dept_sel, track=dept_track, other=dept_other))
    for f, v in handles.items(): setattr(user, f, v)
    for f, v in links.items(): setattr(user, f, v)
    if user.role != "faculty": user.open_to_join = form.get("open_to_join") == "1"   # listed in Find teammates (only once verified)
    if name != user.name: user.handle = slugify(s, name, user.id)   # the web address follows the name
    user.name, user.bio, user.contact = name, bio, clean_contact(contact, 100)
    if user.role == "faculty":
        if user.faculty_status not in ("verified", "suspended"): relink_text(user, faculty.strip()[:60])   # a verified department changes only through an admin
    else:
        if dept_fields: set_dept(user, dept_fields)   # nothing chosen = the department stays as it is
        if unit_text:   # another university: an official unit of their school (MOE list) or the department as typed
            user.faculty, user.dept_id, user.dept_track, user.dept_status, user.dept_src = unit_text, "", "", "", "moe" if unit else "user"
            a = AC.current(s, user)
            if a:   # the university itself never changes here; only the department and whether an admin should look at it
                newkey = "moe:" + unit.unit_code if unit else ""
                if a.unit_key != newkey or a.unit_text != unit_text:
                    a.unit_key, a.unit_text = newkey, unit_text
                    flags = [x for x in (a.review or "").split(",") if x and x != "unit"]
                    if not unit: flags.append("unit")
                    a.review = ",".join(flags); s.add(a); AC.forget_ident()
        if degree in DEP.DEGREES: user.degree = degree   # nothing chosen = stays as it is
    user.hours = max(1, min(hours, 60))
    user.skills = ",".join(sorted({t.lower() for t in skill_list}))
    user.interests = ",".join(dict.fromkeys(t.lower() for t in interest_list))   # keeps their order, no duplicates
    user.roles_wanted = ",".join(dict.fromkeys(t.lower() for t in role_list))
    for f in ("competitions", "past_projects", "awards"):   # one item per line, at most 10 lines of 200 characters
        lines = [re.sub(r"\s+", " ", l).strip(" -•*")[:200] for l in str(form.get(f, "")).splitlines()]
        setattr(user, f, "\n".join([l for l in lines if l][:10]))
    s.add(user); s.commit()
    return go("/")

@app.post("/profile/cv", dependencies=[limited("cv", 30, 3600)])
def profile_cv(file: UploadFile = File(...), user=Depends(me), s: Session = Depends(get_session)):
    """Read an uploaded CV and return suggested profile fields. The file is not saved."""
    if not user: return JSONResponse({"error": "Please log in again."}, status_code=401)
    data = file.file.read(MAX_BYTES + 1)
    known = set()
    for sk in s.exec(select(Role.skills)).all(): known |= tags(sk or "")
    try:
        out = parse_cv(file.filename or "", data, known)
        out["skills"] = [t for t in out.get("skills", []) if len(t) <= V.MAX_SKILL_LEN][:V.MAX_SKILLS]   # the profile accepts at most 20
        out["dept_id"] = DEP.guess(out.get("faculty", ""))   # only an exact official name; otherwise the picker is left alone
        return out
    except CVError as e: return JSONResponse({"error": str(e)}, status_code=400)
    finally: del data

@app.post("/profile/faculty")   # old form on the profile page: verification has its own page now
def faculty_recheck(): return go("/verification")

@app.post("/profile/photo", dependencies=[limited("photo", 30, 3600)])
def profile_photo(file: UploadFile = File(...), user=Depends(me), s: Session = Depends(get_session)):
    if not user: return JSONResponse({"error": "Please log in again."}, status_code=401)
    try: data = make_avatar(file.file.read(MAX_UPLOAD + 1))
    except PhotoError as e: return JSONResponse({"error": str(e)}, status_code=400)
    a = s.get(Avatar, user.id)
    if a: a.data = data
    else: s.add(Avatar(user_id=user.id, data=data))
    user.avatar_v = (user.avatar_v or 0) + 1; s.add(user); s.commit()
    return {"url": f"/avatar/{user.id}?v={user.avatar_v}"}

@app.post("/profile/photo/delete")
def profile_photo_delete(user=Depends(me), s: Session = Depends(get_session)):
    if user:
        s.exec(delete(Avatar).where(Avatar.user_id == user.id)); user.avatar_v = 0; s.add(user); s.commit()
    return go("/profile")

@app.get("/avatar/{uid}")
def avatar(uid: int, s: Session = Depends(get_session)):
    u = s.get(User, uid); a = s.get(Avatar, uid) if u and u.avatar_v and not u.banned else None
    if not a: raise HTTPException(404)
    # the address changes on every upload (?v=), so browsers can keep it for a long time
    return Response(a.data, media_type="image/webp", headers={"Cache-Control": "public, max-age=31536000, immutable", "X-Content-Type-Options": "nosniff"})

FORMER = "former-member@deleted.invalid"
def former_member(s):
    """One shared placeholder account that deleted people's kept feedback points to. It can never log in."""
    u = s.exec(select(User).where(User.email == FORMER)).first()
    if not u:
        u = User(email=FORMER, handle="former-member", name="Former member", banned=True, email_verified=False, password_hash="")
        s.add(u); s.flush()
    return u

@app.post("/profile/delete")
def delete_account(req: Request, confirm: str = Form(""), user=Depends(me), s: Session = Depends(get_session)):
    from .docs import purge_project_docs, purge_private_docs_of
    if user and confirm.strip() == "DELETE":
        email = user.email
        for p in s.exec(select(Post).where(Post.author_id == user.id)).all(): purge_post(s, p.id)
        for c in s.exec(select(Comment).where(Comment.author_id == user.id)).all(): c.body = "[deleted]"
        s.exec(delete(Vote).where(Vote.user_id == user.id))
        for pid in [p.id for p in s.exec(select(Project).where(Project.owner_id == user.id))]:
            for r in s.exec(select(Role).where(Role.project_id == pid)):
                for a in s.exec(select(Application).where(Application.role_id == r.id)): s.delete(a)
                s.delete(r)
            purge_project_docs(s, pid)
            from .models import Invitation as _Inv, Endorsement as _End, Contribution as _Con, TeamTask as _TT, CandidateDismiss as _CD
            for _t in (_Inv, _End, _Con, _TT, _CD): s.exec(delete(_t).where(_t.project_id == pid))   # rows that point at the project (Postgres refuses otherwise)
            s.exec(delete(Remark).where(Remark.project_id == pid)); s.exec(delete(Milestone).where(Milestone.project_id == pid)); s.delete(s.get(Project, pid))
        for a in s.exec(select(Application).where(Application.user_id == user.id)): s.delete(a)
        # Feedback, replies and document versions on other people's projects stay, credited to "Former member",
        # so a team does not lose its advisor's comments or its own files (see the privacy notice).
        purge_private_docs_of(s, user.id)
        gone = former_member(s).id
        for x in s.exec(select(Remark).where(Remark.author_id == user.id)).all(): x.author_id = gone; s.add(x)
        for x in s.exec(select(Remark).where(Remark.last_by == user.id)).all(): x.last_by = gone; s.add(x)
        for x in s.exec(select(Remark).where(Remark.resolved_by == user.id)).all(): x.resolved_by = gone; s.add(x)
        for x in s.exec(select(RemarkEvent).where(RemarkEvent.actor_id == user.id)).all(): x.actor_id = gone; s.add(x)
        for x in s.exec(select(DocVersion).where(DocVersion.uploaded_by == user.id)).all(): x.uploaded_by = gone; s.add(x)
        for x in s.exec(select(ResearchDoc).where(ResearchDoc.created_by == user.id)).all(): x.created_by = gone; s.add(x)
        for x in s.exec(select(ReviewRequest).where(ReviewRequest.requested_by == user.id)).all(): x.requested_by = gone; s.add(x)
        for x in s.exec(select(ReviewRequest).where(ReviewRequest.done_by == user.id)).all(): x.done_by = gone; s.add(x)
        for x in s.exec(select(Milestone).where(Milestone.created_by == user.id)).all(): x.created_by = gone; s.add(x)
        s.exec(delete(Notification).where(Notification.user_id == user.id))
        for o in s.exec(select(Opening).where(Opening.owner_id == user.id)).all():
            s.exec(delete(OpeningApp).where(OpeningApp.opening_id == o.id)); s.delete(o)
        s.exec(delete(OpeningApp).where(OpeningApp.user_id == user.id))
        s.exec(delete(Avatar).where(Avatar.user_id == user.id))
        # Every row that points at the account (Postgres refuses to delete it otherwise):
        # verification documents: the file goes at the next daily run; the row stays, credited to "Former member", without the file,
        # so a reused file is still caught (autoverify never rejects because of a former member's document: a person decides)
        from .models import StudentVerification as _SV, AuthToken as _AT, Affiliation as _Aff, Block as _Bl, Invitation as _Inv, \
            Endorsement as _End, Contribution as _Con
        for r in s.exec(select(_SV).where(_SV.user_id == user.id)).all():
            if not r.deleted_at: r.delete_after = datetime.utcnow()
            r.user_id = gone; s.add(r)
        s.exec(delete(_AT).where(_AT.user_id == user.id))   # one-time links and codes are useless without the account
        s.exec(delete(_Aff).where(_Aff.user_id == user.id))
        s.exec(delete(_Bl).where((_Bl.blocker_id == user.id) | (_Bl.blocked_id == user.id)))
        s.exec(delete(_Inv).where((_Inv.user_id == user.id) | (_Inv.from_id == user.id)))
        from .models import CandidateDismiss as _CD
        s.exec(delete(_CD).where((_CD.user_id == user.id) | (_CD.by_id == user.id)))
        s.exec(delete(_End).where((_End.from_id == user.id) | (_End.to_id == user.id)))
        for x in s.exec(select(_Con).where(_Con.user_id == user.id)).all(): s.delete(x)
        for x in s.exec(select(Comment).where(Comment.author_id == user.id)).all(): x.author_id = gone; s.add(x)   # already "[deleted]"
        s.exec(delete(SignupLog).where(SignupLog.email == email)); s.delete(user); s.commit(); req.session.clear()
    return go("/")

@app.get("/u/{handle}")
def public_profile(req: Request, handle: str, reported: str = "", user=Depends(me), s: Session = Depends(get_session)):
    p = s.exec(select(User).where(User.handle == handle)).first()
    if not p or p.banned: raise HTTPException(404)
    # every project this person leads or has joined, with their role in it
    rows = [(pr, "Founder" if kind_of(pr) == "Startup" else "Project lead", False)
            for pr in s.exec(select(Project).where(Project.owner_id == p.id).order_by(Project.created.desc())).all()]
    for a, r, pr in s.exec(select(Application, Role, Project).join(Role, Role.id == Application.role_id).join(Project, Project.id == Role.project_id)
                           .where(Application.user_id == p.id, Application.status == "accepted").order_by(Application.at.desc())).all():
        rows.append((pr, r.name, r.advisor))
    ids = [pr.id for pr, _, _ in rows] or [-1]
    size, open_seats = defaultdict(lambda: 1), defaultdict(int)   # team size counts the lead
    for r in s.exec(select(Role).where(Role.project_id.in_(ids))).all():
        if r.filled and not r.advisor: size[r.project_id] += 1
        if not r.filled: open_seats[r.project_id] += 1
    projects = [dict(p=pr, role=role, advisor=adv, size=size[pr.id], open=open_seats[pr.id], days=days_left(pr.deadline)) for pr, role, adv in rows]
    openings = []
    if p.is_faculty:
        from .advisor import opening_state
        for o in s.exec(select(Opening).where(Opening.owner_id == p.id, Opening.status == "open").order_by(Opening.created.desc())).all():
            st = opening_state(s, o)
            if st["taking"]: openings.append(dict(o=o, **st))
    from .reputation import record
    blocked_by_me = bool(user) and s.exec(select(Block.id).where(Block.blocker_id == user.id, Block.blocked_id == p.id)).first() is not None
    return render(req, "public.html", user, blocked_by_me=blocked_by_me, p=p, track=record(s, p) if not p.is_admin else None, interests=[t for t in p.interests.split(",") if t.strip()], roles_wanted=[t for t in p.roles_wanted.split(",") if t.strip()], skills=sorted(tags(p.skills)), reported=bool(reported), projects=projects, openings=openings,
                  research=[t.strip() for t in p.research.split(",") if t.strip()])

# ---------- board ----------
@app.get("/")
def board(req: Request, q: str = "", cat: str = "", kind: str = "", user=Depends(me), s: Session = Depends(get_session)):
    rows = []
    projs = s.exec(select(Project).where(Project.status == "open").order_by(Project.created.desc())).all()
    if site_flag(s, "hide_examples"): projs = [p for p in projs if (p.origin or "real") == "real"]   # an admin hid the [Example] projects
    ids = [p.id for p in projs] or [-1]
    roles_of = defaultdict(list)   # 3 queries for the whole page instead of 2 per project
    for r in s.exec(select(Role).where(Role.project_id.in_(ids))): roles_of[r.project_id].append(r)
    owners = {u.id: u for u in s.exec(select(User).where(User.id.in_({p.owner_id for p in projs} or {-1})))}
    from . import foryou as FY
    lang = pick_lang(req); me_ = FY.Me(user)
    from .academics import institution_of_factory
    inst_of = institution_of_factory(s); my_inst = inst_of(user) if user else None   # "Other university" tag and filter
    touched = set()   # projects this person already applied to or joined: never recommended back
    if user:
        touched = set(s.exec(select(Role.project_id).join(Application, Application.role_id == Role.id)
                             .where(Application.user_id == user.id, Application.status != "withdrawn")).all())
    for pr in projs:
        allr = roles_of[pr.id]
        roles = [r for r in allr if not r.filled]
        days = days_left(pr.deadline)
        if not roles or (days is not None and days < 0): continue   # full or past its join-by date
        # filtering and sorting happen in the browser (instant, no reload); the page holds every open project
        owner = owners.get(pr.owner_id)
        # no match score on your own project
        best, reason, cov_label, best_pct, bc, cnt = None, "", None, None, None, None
        if user and user.id != pr.owner_id and user.skills.strip():   # no skills yet: no score (a row of 0% helps nobody)
            covs = [(coverage(user.skills, r, person=user), r) for r in roles if not r.advisor or user.is_faculty]
            covs = [(c, r) for c, r in covs if c["rank"] is not None]   # seats with no must-have skills make no claim
            if covs:
                bc, br = max(covs, key=lambda x: order_key(x[0])); best = bc["rank"]   # coverage first; MiniLM fit only breaks ties
                cov_label = cov_text(bc, lang); best_pct = cov_pct(bc); cnt = cov_count(bc, lang); reason = f"{br.name}: " + " · ".join(explain(bc, lang))
        fy, fy_why, other = False, [], ""
        if user and user.id != pr.owner_id and pr.id not in touched:
            fy, fy_why, other = FY.project(me_, pr, [r for r in roles if not r.advisor or user.is_faculty], owner, lang)
            if fy and bc is not None:   # the must-have details live in the For you explanation, not on the badge
                fy_why = fy_why + [f"{br.name}: {w}" if i == 0 else w for i, w in enumerate(explain(bc, lang)[:2]) if w not in fy_why]
        fit = max((f for f in (FY.fit_of(me_, r) for r in roles if not r.advisor or user.is_faculty) if f is not None), default=0.0) if user and (fy or bc is not None) else 0.0
        oi = inst_of(owner) if owner else None
        other_uni = bool(user and user.id != pr.owner_id and my_inst and oi and oi != my_inst)   # both known and different: never a guess
        rows.append(dict(p=pr, roles=roles, owner=owner, score=best, pct=best_pct, cov_label=cov_label, cov_count=cnt, total=len(allr), days=days, reason=reason, fy=fy, fy_why=fy_why, other=other, other_uni=other_uni,
                         syn=bc["syn"] if bc else 0, fit=fit))
    rows.sort(key=lambda r: (not r["fy"], -(r["score"] or 0), r["syn"], -r["fit"]))   # "For you" first, then the match score; MiniLM fit only breaks ties
    soon = {}   # nearest program deadline within 30 days, per project kind
    for prog in s.exec(select(Program).where(Program.active == True)).all():
        d = days_left(prog.next_deadline)
        if d is not None and 0 <= d <= 30 and (prog.for_kind not in soon or d < soon[prog.for_kind][1]): soon[prog.for_kind] = (short_name(prog.name), d)
    allc = s.exec(select(Competition).order_by(Competition.needs_review, Competition.id.desc())).all()
    cats = sorted({c.category for c in allc}, key=lambda c: (c == "Other", c))   # "Other" always last
    from .opps import comp_status, saved_ids
    rank = {"closing": 0, "open": 1, "unknown": 2, "past": 3}
    comps = sorted(allc[:300], key=lambda c: (rank[comp_status(c)[0]], comp_status(c)[2] if comp_status(c)[2] is not None else 9999, -c.id))
    comp_fy = {}
    for c in comps:
        st = comp_status(c); ok, why_c = FY.competition(me_, c, st[0], st[2], lang)
        if ok: comp_fy[c.id] = why_c
    start = None   # "Getting started" steps for a new student, worked out from what they have really done
    if user and not user.is_faculty:
        applied = s.exec(select(Application.id).where(Application.user_id == user.id, Application.status != "withdrawn")).first() is not None
        posted = s.exec(select(Project.id).where(Project.owner_id == user.id)).first() is not None
        joined = s.exec(select(Application.id).join(Role, Role.id == Application.role_id).join(Project, Project.id == Role.project_id)
                        .where(Application.status == "accepted", (Application.user_id == user.id) | (Project.owner_id == user.id))).first() is not None
        start = dict(skills=bool(user.skills.strip()), act=applied or posted, joined=joined)
        if all(start.values()): start = None
    fyhint = me_.missing() if user and not user.is_faculty and not user.is_admin else []
    from .potential import discover as _disc
    disc = _disc(s, user, lang, limit=2) if user and not user.is_faculty else []
    return render(req, "board.html", user, disc=disc, has_inst=bool(my_inst), start=start, fyhint=fyhint, comp_fy=comp_fy, depts=sorted({DEP.display(r["owner"], pick_lang(req)) for r in rows if r["owner"] and DEP.display(r["owner"], pick_lang(req))}), degs=[k for k in DEP.DEGREES if any(r["owner"] and r["owner"].degree == k for r in rows)], rows=rows, comps=comps, saved_c=saved_ids(s, user, "competition"), comp_cat={c.id: c.category for c in allc}, q=q, cat=cat, cats=cats, kind=kind, kinds=PROJECT_KINDS, soon=soon)

RESEARCH_PLAN = [("objectives", 800), ("methodology", 800), ("outcomes", 600)]
PITCH_FIELDS = [("tagline", 140), ("problem", 600), ("audience", 400), ("solution", 600), ("progress", 600), ("needs", 300), ("metrics", 200)]
def metric_rows(text):   # "12 | stall owners interviewed" -> ("12", "stall owners interviewed"), at most 3
    rows = [tuple(x.strip() for x in line.split("|", 1)) for line in text.splitlines() if "|" in line]
    return [(v[:12], l[:60]) for v, l in rows if v and l][:3]
templates.env.globals["metric_rows"] = metric_rows
from .skills import tags as _skill_tags
templates.env.globals["skill_tags"] = _skill_tags

def short_name(name):   # "U-start Innovation & Startup Program" -> "U-start", for small badges
    n = name.split(" (")[0]
    return n if len(n) <= 16 else n.split()[0]

def team_info(s, pr):
    """Accepted members, advisors and open seats of a project, plus its funding readiness checks."""
    roles = s.exec(select(Role).where(Role.project_id == pr.id).order_by(Role.id)).all()
    acc = s.exec(select(Application, Role).join(Role, Role.id == Application.role_id).where(Role.project_id == pr.id, Application.status == "accepted")).all()
    people = {u.id: u for u in s.exec(select(User).where(User.id.in_([a.user_id for a, _ in acc] or [-1])))}
    members = [(people[a.user_id], r.name) for a, r in acc if not r.advisor and a.user_id in people]
    advisors = [(people[a.user_id], r.name) for a, r in acc if r.advisor and a.user_id in people]
    students = 1 + len([u for u, _ in members if not u.is_faculty])
    k = kind_of(pr); checks = []
    if k in ("Startup", "Research"):
        for prog in s.exec(select(Program).where(Program.active == True, Program.for_kind.in_([k, "Any"])).order_by(Program.sort)).all():
            items = guide.readiness(prog, pr, 1 + len(members), students, len(advisors))
            checks.append(dict(p=prog, lines=items, ready=not any(st == "miss" for st, _, _ in items), days=days_left(prog.next_deadline)))
    from .matching import team_gap
    gap = team_gap([s.get(User, pr.owner_id)] + [u for u, _ in members], [r for r in roles if not r.advisor])
    from .skills import tags as _tags
    gap["seat_for"] = {}   # missing must-have skill -> the first open seat that asks for it (the lead's "Find teammates" link)
    for r in roles:
        if r.advisor or r.filled: continue
        for k in _tags(r.skills): gap["seat_for"].setdefault(k, r.id)
    return dict(members=members, advisors=advisors, open=[r for r in roles if not r.filled], checks=checks, gap=gap)

def project_form(req, user, s, pr=None, seats=None, error="", **kw):
    kind = kw.get("kind", pr.kind if pr else "")
    sel = kw.get("sel", ("other" if pr.event_name and pr.kind == "Competition" else str(pr.competition_id or "")) if pr else "")
    comps = s.exec(select(Competition).order_by(Competition.title)).all()
    groups = {}   # competitions grouped by category, open ones first within each group
    for c in sorted(comps, key=lambda c: (days_left(c.deadline) is not None and days_left(c.deadline) < 0, c.title.lower())):
        groups.setdefault(c.category or "Other", []).append(c)
    clubs = sorted({n for n in s.exec(select(Project.event_name).where(Project.kind == "Club or event")).all() if n}, key=str.lower)[:200]
    from .docs import uploads_on
    from .eligibility import own_institutions
    lang = pick_lang(req)
    rinsts = [(i, AC.inst_name(i, lang)) for i in own_institutions(s, user)] if user and user.is_faculty else []
    return render(req, "new.html", user, rinsts=rinsts, pr=pr, seats=seats or [], error=error, filled=kw.get("filled", []), dup=kw.get("dup"), uploads_on=uploads_on(), kind=kind, kinds=PROJECT_KINDS, sel=sel,
                  today=datetime.utcnow().date().isoformat(), comps=comps, cgroups=sorted(groups.items(), key=lambda g: (g[0] == "Other", g[0])), clubs=clubs, days_left=days_left)

SEAT_FIELDS = ("name", "skills", "nice_skills", "about", "must", "nice", "years", "years_in", "beginner")
def _lines(v, n=8, w=160): return "\n".join([re.sub(r"\s+", " ", l).strip(" -•*")[:w] for l in str(v or "").splitlines() if l.strip()][:n])
def clean_seat(d):
    try: years = max(0, min(int(d.get("years") or 0), 20))
    except (TypeError, ValueError): years = 0
    try: rid = int(d.get("id") or 0) or None
    except (TypeError, ValueError): rid = None
    return dict(id=rid, adv=bool(d.get("adv")), name=re.sub(r"\s+", " ", str(d.get("name", ""))).strip()[:60],
                skills=",".join(V.split_skills(str(d.get("skills", "")))),
                nice_skills=",".join(V.split_skills(str(d.get("nice_skills", ""))))[:400], beginner=bool(d.get("beginner")) and not d.get("adv"),
                about=str(d.get("about", "")).strip()[:600], must=_lines(d.get("must")), nice=_lines(d.get("nice")),
                years=years, years_in=re.sub(r"\s+", " ", str(d.get("years_in", ""))).strip()[:40] if years else "")

def parse_seats(js, legacy=""):
    """Seats come from the form as JSON; the old one-line-per-seat text ("UI designer: figma") still works."""
    import json
    try: raw = json.loads(js) if js.strip() else None
    except ValueError: raw = None
    if not isinstance(raw, list):
        raw = []
        for line in legacy.splitlines():
            m = re.match(r"#(\d+) (.*)", line); rid = int(m.group(1)) if m else None; line = m.group(2) if m else line
            adv = line.startswith("@"); name, _, sk = (line[1:] if adv else line).partition(":")
            raw.append(dict(id=rid, adv=adv, name=name, skills=sk))
    return [x for x in (clean_seat(d) for d in raw[:13] if isinstance(d, dict)) if x["name"]]

def parse_tags(v):
    out = []
    for part in str(v or "").split(","):
        name, _, color = part.partition(":"); name = re.sub(r"\s+", " ", name).strip()[:24]
        if name and name.lower() not in [n.lower() for n, _ in out]:
            out.append((name, color if color in guide.TAG_COLORS else "slate"))
    return out[:6]
def tags_str(v): return ",".join(f"{n}:{c}" for n, c in parse_tags(v))

def parse_links(v):
    import json
    try: raw = json.loads(v) if isinstance(v, str) and v.strip() else (v or [])
    except ValueError: raw = []
    out = []
    for d in raw if isinstance(raw, list) else []:
        if not isinstance(d, dict): continue
        url = str(d.get("url", "")).strip()[:300]
        if url and not re.match(r"^https?://", url, re.I): url = "https://" + url
        if not re.match(r"^https?://[^\s/$.?#][^\s]*\.[^\s]+$", url, re.I): continue
        label = re.sub(r"\s+", " ", str(d.get("label", ""))).strip()[:30] or link_label(url)
        out.append(dict(label=label, url=url, team=bool(d.get("team"))))
    return out[:6]
def link_label(url):
    for label, host in guide.LINK_KINDS:
        if host and host in url.lower(): return label
    return "Link"
def link_icon(url):
    u = url.lower()
    for key in ("github", "trello", "notion", "figma", "google", "gitlab", "miro", "canva", "youtube"):
        if key in u: return key
    return "link"
templates.env.globals.update(parse_tags=parse_tags, parse_links=parse_links, link_icon=link_icon)

def seat_dict(r): return dict(id=r.id, adv=r.advisor, **{k: getattr(r, k) for k in SEAT_FIELDS})

def seats_problem(seats, stored=None):
    """Every open seat needs at least one skill (advisor seats are for professors and are exempt).
    An older seat saved without skills may be kept as it is; it only needs skills once its skills are changed."""
    stored = stored or {}
    for x in seats:
        items = V.split_skills(x["skills"])
        if not x["adv"] and not items and not (x["id"] in stored and not stored[x["id"]].strip()):
            return f"Add at least one skill to the “{x['name']}” seat. If beginners are welcome, also tick “No prior experience required”."
        p = V.skills_problem(items)
        if p: return f"“{x['name']}”: {p}"
    return ""

def read_research_mode(s, form, kind, user, pr=None):
    """(research_mode, institution_id, error). Who leads a Research project comes from the account, not from a choice
    on the form: a verified professor publishes professor-led research (only students of one of their universities may
    join), everyone else student-led research (open to students of every university). A posted research_mode is ignored,
    so it can't be forged."""
    if kind != "Research": return "", None, ""
    from .eligibility import own_institutions
    if not (user and user.is_faculty): return "student", None, ""
    mine = own_institutions(s, user) if s is not None else []
    v = str(form.get("research_inst", "")).strip()
    iid = int(v) if v.isdigit() else (mine[0] if len(mine) == 1 else None)
    if iid is not None and (iid in mine or (pr is not None and iid == pr.institution_id)): return "advisor", iid, ""
    if not mine: return "advisor", None, "Your account has no university on record yet, so your research can't say whose students may join. Ask an admin to add your affiliation."
    return "advisor", None, "Choose the university this research belongs to. Only its students will be able to join."

def read_project_form(form, pr=None, stored_seats=None, user=None, s=None):
    """Check the project form. Returns (fields, seat lines, error)."""
    f = {k: str(form.get(k, "")).strip() for k in ("title", "description", "competition_id", "hours", "deadline", "roles", "kind", "category", "stage")}
    f["description"] = V.normalize_text(f["description"])
    legacy_desc = bool(pr) and V.normalize_text(pr.description or "") == f["description"]   # an older short description can be kept unchanged
    import json
    pitch = {k: str(form.get(k, "")).replace("\r", "").strip()[:n] for k, n in PITCH_FIELDS}
    kind = f["kind"] if f["kind"] in PROJECT_KINDS else "Other"
    seats = parse_seats(str(form.get("roles_json", "")), f["roles"])
    try: hours = int(f["hours"] or 4)
    except ValueError: hours = 0
    err = ""
    if len(f["title"]) < 3: err = "Give the project a title (at least 3 characters)."
    elif not legacy_desc and V.length_problem(f["description"], V.DESC_MIN, V.DESC_MAX, "The description"): err = V.length_problem(f["description"], V.DESC_MIN, V.DESC_MAX, "The description")
    elif len(f["description"]) > V.DESC_MAX: err = V.length_problem(f["description"], 0, V.DESC_MAX, "The description")
    elif not 1 <= hours <= 60: err = "Hours per week must be a number from 1 to 60."
    elif f["deadline"] and days_left(f["deadline"]) is None: err = "The join-by date is not a valid date."
    elif f["deadline"] and days_left(f["deadline"]) < 0 and not (pr and pr.deadline == f["deadline"]): err = "The join-by date is in the past. Pick a future date or leave it empty."
    elif len(seats) > 12: err = "A project can have at most 12 seats."
    if not err: err = seats_problem(seats, stored_seats)
    other = kind == "Competition" and f["competition_id"] == "other"
    event = re.sub(r"\s+", " ", str(form.get("event_name", ""))).strip()[:120] if other or kind == "Club or event" else ""
    if not err and other and len(event) < 3: err = "You picked Other: type the competition's name."
    cats = guide.STARTUP_CATEGORIES if kind == "Startup" else guide.RESEARCH_FIELDS if kind == "Research" else []
    out = dict(title=f["title"][:120], description=f["description"], kind=kind, hours_per_week=hours if 1 <= hours <= 60 else 4,
               deadline=f["deadline"][:10], category=f["category"] if f["category"] in cats else "",
               stage=f["stage"] if kind == "Startup" and f["stage"] in [n for n, _ in guide.STARTUP_STAGES] else "",
               competition_id=int(f["competition_id"]) if f["competition_id"].isdigit() and kind == "Competition" else None, event_name=event)
    for k, _ in PITCH_FIELDS: out[k] = pitch[k] if kind == "Startup" else ""
    for k, n in RESEARCH_PLAN: out[k] = str(form.get(k, "")).replace("\r", "").strip()[:n] if kind == "Research" else ""
    out["research_mode"], out["institution_id"], rerr = read_research_mode(s, form, kind, user, pr)
    if not err: err = rerr
    out["tags"] = tags_str(form.get("tags", ""))
    out["links"] = json.dumps(parse_links(str(form.get("links_json", ""))), ensure_ascii=False)
    return out, seats, err

def can_publish(u) -> bool:
    """Verified students, professors and admins publish projects; students waiting for verification can only apply."""
    return bool(u) and (u.is_admin or u.role == "faculty" or bool(u.verified))
templates.env.globals["can_publish"] = can_publish

@app.get("/projects/new")
def new_project(req: Request, comp: str = "", kind: str = "", user=Depends(me), s: Session = Depends(get_session)):
    if not user: return go("/login")
    kind = kind if kind in PROJECT_KINDS else ("Competition" if comp else "")
    return project_form(req, user, s, kind=kind, sel=comp)

@app.post("/projects/new", dependencies=[limited("newproj", 20, 3600)])
async def create_project(req: Request, user=Depends(me), s: Session = Depends(get_session)):
    if not user: return go("/login")
    form = await req.form()
    f, seats, err = read_project_form(form, user=user, s=s)
    if not seats and not err: err = "Add at least one open seat, so people know who you need."
    if not can_publish(user): err = "Publishing a project needs a verified account. Send your student verification document first; you can apply for seats meanwhile."
    if err:
        draft = Project(owner_id=user.id, **f)
        return project_form(req, user, s, pr=draft, seats=seats, error=err, kind=f["kind"], sel=str(form.get("competition_id", "")) if f["kind"] == "Competition" else "")
    if f.get("competition_id") and not form.get("again"):   # one click too many should not make two teams for the same competition
        dup = s.exec(select(Project).where(Project.owner_id == user.id, Project.competition_id == f["competition_id"])).first()
        if dup:
            draft = Project(owner_id=user.id, **f)
            return project_form(req, user, s, pr=draft, seats=seats, kind=f["kind"], sel=str(f["competition_id"]), dup=dup,
                                error=f"You already lead a team for this competition: {dup.title}. Open it, or press Publish again to make a second team.")
    pr = Project(owner_id=user.id, **f); s.add(pr); s.commit(); s.refresh(pr)
    for x in seats: s.add(Role(project_id=pr.id, advisor=x["adv"], **{k: x[k] for k in SEAT_FIELDS}))
    s.commit()
    from .alerts import on_publish
    on_publish(pr.id)   # students whose skills cover a seat's must-haves (their setting: instant now, weekly later)
    up = form.get("first_file")   # optional first research document, uploaded with the project
    if pr.kind == "Research" and getattr(up, "filename", ""):
        from .docs import first_upload
        problem = await first_upload(s, pr, user, up, str(form.get("first_title", "")), str(form.get("first_kind", "Proposal")), str(form.get("first_vis", "team")))
        if problem:
            from urllib.parse import quote
            return go(f"/projects/{pr.id}?err={quote('Project published, but the document was not uploaded: ' + problem)}#docs")
    return go(f"/projects/{pr.id}")

@app.get("/projects/{pid}/edit")
def edit_project(req: Request, pid: int, user=Depends(me), s: Session = Depends(get_session)):
    pr = s.get(Project, pid)
    if not pr: raise HTTPException(404)
    if not user or user.id != pr.owner_id: return go(f"/projects/{pid}")
    roles = s.exec(select(Role).where(Role.project_id == pid).order_by(Role.id)).all()
    return project_form(req, user, s, pr=pr, seats=[seat_dict(r) for r in roles if not r.filled], filled=[r for r in roles if r.filled])

@app.post("/projects/{pid}/edit", dependencies=[limited("editproj", 30, 3600)])
async def save_project(req: Request, pid: int, user=Depends(me), s: Session = Depends(get_session)):
    pr = s.get(Project, pid)
    if not pr: raise HTTPException(404)
    if not user or user.id != pr.owner_id: return go(f"/projects/{pid}")
    roles = s.exec(select(Role).where(Role.project_id == pid).order_by(Role.id)).all()
    f, seats, err = read_project_form(await req.form(), pr, {r.id: r.skills or "" for r in roles}, user=user, s=s)
    open_roles = [r for r in roles if not r.filled]
    if err:
        for k, v in f.items(): setattr(pr, k, v)
        s.expunge(pr)   # show what they typed without saving it
        return project_form(req, user, s, pr=pr, seats=seats, error=err)
    if not seats and not any(r.filled for r in roles): return project_form(req, user, s, pr=pr, seats=seats, error="Keep at least one seat.")
    for k, v in f.items(): setattr(pr, k, v)
    keep = {x["id"]: x for x in seats if x["id"]}
    for r in open_roles:   # edited seats keep their applicants; removed seats take their applications with them
        if r.id in keep:
            for k in SEAT_FIELDS: setattr(r, k, keep[r.id][k])
            r.advisor = keep[r.id]["adv"]
        else:
            for a in s.exec(select(Application).where(Application.role_id == r.id)).all(): s.delete(a)
            s.delete(r)
    ids = {r.id for r in open_roles}
    for x in seats:
        if x["id"] not in ids: s.add(Role(project_id=pid, advisor=x["adv"], **{k: x[k] for k in SEAT_FIELDS}))
    s.commit(); return go(f"/projects/{pid}")

@app.post("/projects/{pid}/status")
def project_status(pid: int, status: str = Form(...), user=Depends(me), s: Session = Depends(get_session)):
    pr = s.get(Project, pid)
    if pr and user and user.id == pr.owner_id and pr.status != "completed" and status in ("open", "closed"): pr.status = status; s.commit()
    return go(f"/projects/{pid}")

@app.get("/projects/{pid}")
def project(req: Request, pid: int, user=Depends(me), s: Session = Depends(get_session)):
    pr = s.get(Project, pid)
    if not pr: raise HTTPException(404)
    owner = s.get(User, pr.owner_id); is_owner = bool(user and user.id == owner.id); out = []
    ti = team_info(s, pr); team_have = ti["gap"]["have"]
    from . import lifecycle as LC
    lc_start = LC.started(s) if is_owner or (user and user.is_admin) else None; now_ = datetime.utcnow()
    for r in s.exec(select(Role).where(Role.project_id == pid).order_by(Role.id)):
        apps = []
        for a in s.exec(select(Application).where(Application.role_id == r.id)):
            # application notes are private: only the project lead, the applicant and admins see them
            if is_owner or (user and (a.user_id == user.id or user.is_admin)): apps.append((a, s.get(User, a.user_id)))
        cov = coverage(user.skills, r, team_have, person=user) if user and user.skills.strip() and not r.filled and not is_owner and not r.advisor else None
        lang = pick_lang(req)
        out.append(dict(r=r, apps=apps, mine=any(u.id == (user.id if user else 0) for _, u in apps),
                        cov=cov, cov_label=cov_text(cov, lang) if cov and cov_pct(cov) else None, cov_count=cov_count(cov, lang) if cov and cov_pct(cov) else None, why=explain(cov, lang) if cov else [],   # no "0% match" pill: it helps nobody
                        app_cov={a.id: (cov_text(coverage(u.skills, r), lang), cov_count(coverage(u.skills, r), lang)) for a, u in apps if u and not r.advisor and (is_owner or (user and user.is_admin))},
                        wait={a.id: (LC.waiting_days(a, now_), max(0, (LC.expires_at(a, lc_start) - now_).days)) for a, _ in apps if a.status == "pending" and lc_start},
                        inv_pending=len(s.exec(select(Invitation.id).where(Invitation.role_id == r.id, Invitation.status == "pending")).all()) if is_owner else 0))
    from .eligibility import for_project, project_inst, reason_text, team_universities
    lang = pick_lang(req)
    only = project_inst(pr)   # professor-led research: the university its student seats are for
    elig = for_project(s, user, pr) if user and only is not None and not is_owner else (True, "")
    elig_msg = reason_text(s, user, only, elig[1], lang) if not elig[0] else ""
    unis = team_universities(s, [pr.owner_id] + [u.id for u, _ in ti["members"]])
    reveal = bool(user and any(a.status == "accepted" and u.id == user.id for r in out for a, u in r["apps"]))
    days = days_left(pr.deadline)
    accepting = pr.status == "open" and not (days is not None and days < 0)
    if (pr.origin or "real") != "real" and not (user and (user.origin or "real") != "real"): accepting = False   # [Example] projects take no real applications
    checks = ti["checks"]
    my_adv = bool(user and user.is_faculty and any(x["r"].advisor and a.status == "accepted" and u.id == user.id for x in out for a, u in x["apps"]))
    insider = bool(user and (is_owner or user.is_admin or reveal or my_adv))
    from .advisor import people, supervision, supervised
    sup = supervision(s, pr, user, people(s, pr))
    sup["show"] = supervised(pr, [x["r"] for x in out]) and (sup["sv"]["insider"] or bool(sup["threads"]))
    from .docs import project_docs
    docsec = project_docs(s, pr, user, people(s, pr)) if user and supervised(pr, [x["r"] for x in out]) else None
    if docsec and not docsec["rows"] and not docsec["can_upload"]: docsec = None
    from .opps import saved_ids
    talks = s.exec(select(Post).where(Post.project_id == pid, Post.hidden == False).order_by(Post.created.desc()).limit(5)).all() if user else []
    from .reputation import panel
    from .lifecycle import response_record
    from . import share as SH
    shr = dict(ok=SH.shareable(s, pr), url=SH.public_url(pr.id), summary=SH.summary(pr),
               seats=[x["r"].name for x in out if not x["r"].filled and not x["r"].advisor][:4],
               inst=(AC.ident(owner, lang) or {}).get("inst", "") if owner else "")
    shr["msg"] = SH.message(pr, shr["seats"], shr["url"], lang)
    from .workspace import tasks_for
    tasks = tasks_for(s, pr, user)
    from .complement import complements
    comps_people = complements(s, pr, ti["gap"], lang=lang) if is_owner else []
    from .invites import can_invite
    from .journey import journey
    jr = journey(s, pr, user, ti, tasks) if insider else None
    return render(req, "project.html", user, tasks=tasks, comps_people=comps_people, can_inv=bool(user and can_invite(user)), jr=jr, resp=response_record(s, pr.owner_id), share=shr, members=ti["members"], advisors=ti["advisors"], only_inst=AC.inst_name(only, lang) if only and only > 0 else "", elig_ok=elig[0], elig_msg=elig_msg, n_unis=len(unis), comp_panel=panel(s, pr, user), talks=talks, checks=checks, sup=sup, docsec=docsec, saved=pid in saved_ids(s, user, "project"), err=req.query_params.get("err", "")[:200], insider=insider, accepting=accepting, notice=req.query_params.get("n", ""), pr=pr, owner=owner, is_owner=is_owner, roles=out, gap=ti["gap"], reveal=reveal, mytags=tags(user.skills) if user else set(), days=days,
                  comp=s.get(Competition, pr.competition_id) if pr.competition_id else None)

@app.get("/projects/{pid}/onepager")
def onepager(req: Request, pid: int, user=Depends(me), s: Session = Depends(get_session)):
    """Printable one-page summary of a startup, for the team to save as PDF and share."""
    pr = s.get(Project, pid)
    if not pr or kind_of(pr) != "Startup": raise HTTPException(404)
    if not user: return go("/login")
    info = team_info(s, pr)
    if not (user.id == pr.owner_id or user.is_admin or any(u.id == user.id for u, _ in info["members"] + info["advisors"])):
        return go(f"/projects/{pid}")   # only the team can make the one-pager: it lists who is in the team
    import io, qrcode, qrcode.image.svg
    link = f"{BASE_URL}/projects/{pid}"; buf = io.BytesIO()
    qrcode.make(link, image_factory=qrcode.image.svg.SvgPathImage, box_size=10, border=1).save(buf)
    svg = buf.getvalue().decode(); svg = svg[svg.index("<svg"):]
    return tpl(req).TemplateResponse(req, "onepager.html", dict(lang=pick_lang(req), pr=pr, owner=s.get(User, pr.owner_id), link=link, qr=Markup(svg),
                                      today=datetime.utcnow().strftime("%-d %b %Y"), **info))

@app.post("/projects/{pid}/delete")
def delete_project(pid: int, user=Depends(me), s: Session = Depends(get_session)):
    pr = s.get(Project, pid)
    if user and pr and pr.status == "completed" and not user.is_admin: return go(f"/projects/{pid}?n=nodelete#complete")   # its record belongs to the whole team
    if user and pr and (pr.owner_id == user.id or user.is_admin):
        from .models import Contribution, Endorsement
        s.exec(delete(Endorsement).where(Endorsement.project_id == pid)); s.exec(delete(Contribution).where(Contribution.project_id == pid))
        for r in s.exec(select(Role).where(Role.project_id == pid)).all():
            for a in s.exec(select(Application).where(Application.role_id == r.id)).all(): s.delete(a)
            s.delete(r)
        from .docs import purge_project_docs
        purge_project_docs(s, pid)   # files in storage, versions, review requests, history, notifications
        from .models import CandidateDismiss as _CD
        s.exec(delete(_CD).where(_CD.project_id == pid))
        s.exec(delete(Remark).where(Remark.project_id == pid)); s.exec(delete(Milestone).where(Milestone.project_id == pid)); s.delete(pr); s.commit()
    return go("/")

@app.post("/roles/{rid}/apply", dependencies=[limited("apply", 60, 3600)])
def apply(rid: int, message: str = Form(""), user=Depends(me), s: Session = Depends(get_session)):
    if not user: return go("/login")
    r = s.get(Role, rid); pr = s.get(Project, r.project_id) if r else None
    if not pr: raise HTTPException(404)
    d = days_left(pr.deadline)
    if r.filled or pr.status != "open" or (d is not None and d < 0): return go(f"/projects/{pr.id}?n=closed")
    if pr.owner_id == user.id: return go(f"/projects/{pr.id}")
    if ((pr.origin or "real") == "real") != ((user.origin or "real") == "real") and not user.is_admin: return go(f"/projects/{pr.id}?n=sample")   # [Example] projects take no real applications
    if r.advisor and not user.is_faculty: return go(f"/projects/{pr.id}?n=facultyonly")
    from .eligibility import for_project
    if not for_project(s, user, pr, r)[0]: return go(f"/projects/{pr.id}?n=notelig#seat-{rid}")   # professor-led research: same university only
    from .invites import blocked
    if blocked(s, pr.owner_id, user.id): return go(f"/projects/{pr.id}?n=closed")
    dup = s.exec(select(Application).where(Application.role_id == rid, Application.user_id == user.id)).first()
    if dup and dup.status not in ("withdrawn", "expired"): return go(f"/projects/{pr.id}?n=sent")   # expired (no answer in 14 days) may apply again   # already applied: no duplicate application or notification
    if not user.verified and not user.is_faculty and not user.is_admin:   # not verified yet: at most 3 open applications at a time
        if len(s.exec(select(Application.id).where(Application.user_id == user.id, Application.status == "pending")).all()) >= 3:
            return go(f"/projects/{pr.id}?n=limit3#seat-{rid}")
    message = V.normalize_text(message)
    if len(message) < V.NOTE_MIN: return go(f"/projects/{pr.id}?n=short#seat-{rid}")
    if len(message) > V.NOTE_MAX: return go(f"/projects/{pr.id}?n=long#seat-{rid}")
    if dup:
        dup.status, dup.message, dup.at = "pending", message, datetime.utcnow()
        dup.reminded_at = dup.warned_at = dup.expired_at = dup.decided_at = None   # a fresh 14-day clock
        s.commit()
    else:
        s.add(Application(role_id=rid, user_id=user.id, message=message))
        try: s.commit()
        except IntegrityError:   # the unique (seat, person) index: a second click or tab got there first, so no second notice
            s.rollback(); return go(f"/projects/{pr.id}?n=sent")
    from .notify import notify
    notify(s, [pr.owner_id], "application", f"{user.name or user.handle} applied for the {r.name} seat on {pr.title}", f"/projects/{pr.id}#seats", pr.id, user.id)
    return go(f"/projects/{pr.id}?n=sent")

@app.post("/applications/{aid}/edit", dependencies=[limited("appedit", 60, 3600)])
def edit_application(aid: int, message: str = Form(""), next: str = Form("/activity"), user=Depends(me), s: Session = Depends(get_session)):
    a = s.get(Application, aid)
    if not a: raise HTTPException(404)
    back = next if next.startswith(("/activity", "/projects/")) else "/activity"
    message = V.normalize_text(message)
    if not V.NOTE_MIN <= len(message) <= V.NOTE_MAX: return go(back + ("?n=short" if len(message) < V.NOTE_MIN else "?n=long"))
    if user and a.user_id == user.id and a.status == "pending": a.message = message; s.commit()
    return go(back + "?n=edited")

def take_seat(s, role_id) -> bool:
    """Mark a seat filled in ONE statement that only succeeds while it is still empty. Two accepts at the same moment:
    the database lets exactly one through (the other waits for the row, sees filled = true and changes nothing)."""
    res = s.execute(sa_update(Role).where(Role.id == role_id, Role.filled == False).values(filled=True))
    if res.rowcount == 1: s.expire_all(); return True   # the copies in this session must not overwrite filled later
    return False

@app.post("/applications/{aid}/{decision}")
def decide(aid: int, decision: str, next: str = Form(""), user=Depends(me), s: Session = Depends(get_session)):
    a = s.get(Application, aid); r = s.get(Role, a.role_id) if a else None; pr = s.get(Project, r.project_id) if r else None
    if not pr: raise HTTPException(404)
    if not user: return go("/login")
    if decision == "withdrawn" and a.user_id == user.id and a.status == "pending":
        a.status = "withdrawn"; s.commit()
        return go("/activity?n=withdrawn" if next == "/activity" else f"/projects/{pr.id}?n=withdrawn")
    if user.id == pr.owner_id and a.status == "accepted" and decision == "removed" and a.user_id != user.id and pr.status != "completed":   # the lead removes a member or advisor
        a.status = "removed"; r.filled = False; s.commit()
        from .notify import notify
        notify(s, [a.user_id], "removed", f"You were removed from the {r.name} seat of {pr.title}", f"/projects/{pr.id}", pr.id, user.id)
        return go(f"/projects/{pr.id}?n=removed#seats")
    if user.id == pr.owner_id and a.status == "pending" and decision in ("accepted", "rejected") and not r.filled:
        from .eligibility import for_project
        if decision == "accepted" and not for_project(s, s.get(User, a.user_id), pr, r)[0]:   # checked again at acceptance
            return go(f"/projects/{pr.id}?n=notelig_member#seats")
        if decision == "accepted" and not take_seat(s, r.id):   # someone else got the seat a moment ago (two tabs, two clicks)
            s.rollback(); s.refresh(a)   # a double click on the same Accept: the first click already did it
            return go(f"/projects/{pr.id}" if a.status == "accepted" else f"/projects/{pr.id}?n=seatfull#seats")
        a.status, a.decided_at = decision, datetime.utcnow()
        from .notify import notify
        notify(s, [a.user_id], "app_decision", f"{'You joined' if decision == 'accepted' else 'Your application was not accepted for'} {pr.title}{' as ' + r.name if decision == 'accepted' else ''}", f"/projects/{pr.id}", pr.id, user.id)
        if decision == "accepted":   # the seat is taken (take_seat above): close the other applications for it
            for o in s.exec(select(Application).where(Application.role_id == r.id, Application.id != a.id, Application.status == "pending")).all(): o.status = "closed"
        s.commit()
    return go(f"/projects/{pr.id}")

@app.get("/activity")
def activity(req: Request, user=Depends(me), s: Session = Depends(get_session)):
    if not user: return go("/login")
    mine = s.exec(select(Project).where(Project.owner_id == user.id).order_by(Project.created.desc())).all()
    roles = {r.id: r for r in s.exec(select(Role).where(Role.project_id.in_([p.id for p in mine] or [-1])))}
    pend = defaultdict(int); seats = defaultdict(lambda: [0, 0])
    for r in roles.values(): seats[r.project_id][0] += 1; seats[r.project_id][1] += int(r.filled)
    for a in s.exec(select(Application).where(Application.role_id.in_(list(roles) or [-1]), Application.status == "pending")): pend[roles[a.role_id].project_id] += 1
    apps = s.exec(select(Application).where(Application.user_id == user.id).order_by(Application.at.desc())).all()
    aroles = {r.id: r for r in s.exec(select(Role).where(Role.id.in_([a.role_id for a in apps] or [-1])))}
    aprojs = {p.id: p for p in s.exec(select(Project).where(Project.id.in_([r.project_id for r in aroles.values()] or [-1])))}
    sent = [(a, aroles[a.role_id], aprojs[aroles[a.role_id].project_id]) for a in apps if a.role_id in aroles and aroles[a.role_id].project_id in aprojs]
    from .advisor import waiting_team
    oapps = s.exec(select(OpeningApp, Opening).join(Opening, Opening.id == OpeningApp.opening_id).where(OpeningApp.user_id == user.id).order_by(OpeningApp.at.desc())).all()
    profs = {u.id: u for u in s.exec(select(User).where(User.id.in_({o.owner_id for _, o in oapps} or {-1})))}
    fb = waiting_team(s, user.id)
    fbp = {p.id: p for p in s.exec(select(Project).where(Project.id.in_({t.project_id for t in fb} or {-1})))}
    from .opps import saved_for
    feed = s.exec(select(Notification).where(Notification.user_id == user.id).order_by(Notification.created.desc()).limit(8)).all()
    from .invites import for_activity
    return render(req, "activity.html", user, inv=for_activity(s, user), feed=feed, saved=saved_for(s, user), mine=mine, pend=pend, seats=seats, sent=sent, days_left=days_left, oapps=oapps, profs=profs, fb=fb, fbp=fbp)

# /funding lives in opps.py (programs + competitions, saved items, tracking)

@app.post("/report/{uid}", dependencies=[limited("report", 10, 3600)])
def report(uid: int, reason: str = Form(...), user=Depends(me), s: Session = Depends(get_session)):
    target = s.get(User, uid)
    if not target: raise HTTPException(404)
    if user and user.id != uid and reason.strip() and not s.exec(select(Report).where(Report.reporter_id == user.id, Report.kind == "user", Report.target_user_id == uid, Report.resolved == False)).first():
        s.add(Report(reporter_id=user.id, target_user_id=uid, reason=reason.strip()[:500])); s.commit()
    return go(f"/u/{target.handle}?reported=1")

# ---------- discuss (Reddit-style forum) ----------
TOPICS = ["General", "Find a team", "Business", "Design & Arts", "Law & Policy", "Science & Health", "Social Impact", "Tech & Data"]

def votes_for(s, kind, ids, user):
    tot, mine = defaultdict(int), {}
    if ids:
        for v in s.exec(select(Vote).where(Vote.kind == kind, Vote.target_id.in_(ids))).all():
            tot[v.target_id] += v.value
            if user and v.user_id == user.id: mine[v.target_id] = v.value
    return tot, mine

def purge_post(s, pid):
    for c in s.exec(select(Comment).where(Comment.post_id == pid)).all():
        s.exec(delete(Vote).where(Vote.kind == "comment", Vote.target_id == c.id)); s.delete(c)
    s.exec(delete(Vote).where(Vote.kind == "post", Vote.target_id == pid))
    p = s.get(Post, pid)
    if p: s.delete(p)

@app.get("/discuss")
def discuss(req: Request, topic: str = "", sort: str = "hot", q: str = "", show: str = "", user=Depends(me), s: Session = Depends(get_session)):
    if not user: return go("/login")
    qtext = " ".join(q.split())[:80]
    q = select(Post)
    if topic: q = q.where(Post.topic == topic)
    for w in qtext.split()[:6]:   # every word must appear in the title or the text (parameterised, no SQL built from input)
        like = "%" + w.replace("%", "").replace("_", "") + "%"
        q = q.where((Post.title.ilike(like)) | (Post.body.ilike(like)))
    if show == "mine": q = q.where(Post.author_id == user.id)
    elif show == "projects": q = q.where(Post.project_id != None)
    if not user.is_admin: q = q.where(Post.hidden == False)
    posts = s.exec(q).all(); ids = [p.id for p in posts]
    tot, mine = votes_for(s, "post", ids, user); cc = defaultdict(int)
    if ids:
        for c in s.exec(select(Comment).where(Comment.post_id.in_(ids))).all(): cc[c.post_id] += 1
    now = datetime.utcnow()
    hot = lambda p: (tot[p.id] + 1) / (((now - p.created).total_seconds() / 3600 + 2) ** 1.5)
    key = {"new": lambda p: p.created, "top": lambda p: tot[p.id]}.get(sort, hot)
    posts.sort(key=key, reverse=True)
    authors = {u.id: u for u in s.exec(select(User).where(User.id.in_([p.author_id for p in posts] or [0]))).all()}
    projs = {p.id: p for p in s.exec(select(Project).where(Project.id.in_({p.project_id for p in posts if p.project_id} or {-1}))).all()}
    return render(req, "discuss.html", user, posts=posts[:100], tot=tot, mine=mine, cc=cc, authors=authors, topic=topic, sort=sort, topics=TOPICS, q=qtext, show=show, projs=projs)

@app.get("/discuss/new")
def new_post(req: Request, topic: str = "", project: str = "", user=Depends(me), s: Session = Depends(get_session)):
    if not user: return go("/login")
    pr = s.get(Project, int(project)) if project.isdigit() else None
    return render(req, "newpost.html", user, topics=TOPICS, sel=topic, pr=pr)

@app.post("/discuss/new", dependencies=[limited("post", 20, 3600)])
def create_post(req: Request, title: str = Form(...), body: str = Form(""), topic: str = Form("General"), project_id: str = Form(""), user=Depends(me), s: Session = Depends(get_session)):
    if not user: return go("/login")
    if not title.strip(): return go("/discuss/new")
    pr = s.get(Project, int(project_id)) if project_id.isdigit() else None   # project pages are public, so a public discussion about one is fine
    if len(re.findall(r"https?://", title + body)) > 2:
        return render(req, "newpost.html", user, topics=TOPICS, sel=topic, error="Posts can contain at most 2 links.")
    p = Post(author_id=user.id, title=title.strip()[:150], body=body.strip()[:3000], topic=topic if topic in TOPICS else "General", project_id=pr.id if pr else None)
    s.add(p); s.commit(); s.refresh(p); return go(f"/discuss/{p.id}")

@app.get("/discuss/{pid}")
def thread(req: Request, pid: int, user=Depends(me), s: Session = Depends(get_session)):
    if not user: return go("/login")
    p = s.get(Post, pid)
    if not p or (p.hidden and not user.is_admin): return go("/discuss")
    cs = s.exec(select(Comment).where(Comment.post_id == pid)).all()
    ptot, pmine = votes_for(s, "post", [pid], user); ctot, cmine = votes_for(s, "comment", [c.id for c in cs], user)
    kids = defaultdict(list)
    for c in sorted(cs, key=lambda c: (-ctot[c.id], c.created)): kids[c.parent_id].append(c)
    flat = []
    def walk(parent, d):
        for c in kids.get(parent, []): flat.append((c, d)); walk(c.id, d + 1)
    walk(None, 0)
    ids = {p.author_id} | {c.author_id for c in cs}
    authors = {u.id: u for u in s.exec(select(User).where(User.id.in_(list(ids)))).all()}
    return render(req, "thread.html", user, p=p, flat=flat, ptot=ptot, pmine=pmine, ctot=ctot, cmine=cmine, authors=authors, ncom=len(cs),
                  about=s.get(Project, p.project_id) if p.project_id else None)

@app.post("/discuss/{pid}/comment", dependencies=[limited("comment", 60, 3600)])
def add_comment(pid: int, body: str = Form(...), parent_id: str = Form(""), user=Depends(me), s: Session = Depends(get_session)):
    if not user: return go("/login")
    if len(re.findall(r"https?://", body)) > 2: raise HTTPException(400, "Comments can contain at most 2 links.")
    par = s.get(Comment, int(parent_id)) if parent_id.isdigit() else None
    post = s.get(Post, pid)
    if body.strip() and post and (not post.hidden or user.is_admin):
        par = par if par and par.post_id == pid else None
        s.add(Comment(post_id=pid, author_id=user.id, parent_id=par.id if par else None, body=body.strip()[:2000])); s.commit()
        from .notify import notify   # the post's author and the person replied to (never yourself; merged within 10 minutes)
        name = user.name or user.handle
        if par: notify(s, [par.author_id], "discuss_reply", f"{name} replied to your comment on “{post.title[:60]}”", f"/discuss/{pid}", None, user.id)
        notify(s, [post.author_id] if not par or par.author_id != post.author_id else [], "discuss_comment", f"{name} commented on your post “{post.title[:60]}”", f"/discuss/{pid}", None, user.id)
    return go(f"/discuss/{pid}")

@app.post("/vote/{kind}/{oid}", dependencies=[limited("vote", 300, 3600)])
def vote(kind: str, oid: int, v: int = Form(...), next: str = Form("/discuss"), user=Depends(me), s: Session = Depends(get_session)):
    if not user: return go("/login")
    if kind in ("post", "comment") and v in (1, -1):
        ex = s.exec(select(Vote).where(Vote.user_id == user.id, Vote.kind == kind, Vote.target_id == oid)).first()
        if ex and ex.value == v: s.delete(ex)
        elif ex: ex.value = v
        else: s.add(Vote(user_id=user.id, kind=kind, target_id=oid, value=v))
        s.commit()
    return go(next if next.startswith("/discuss") else "/discuss")

@app.post("/flag/{kind}/{oid}", dependencies=[limited("flag", 30, 3600)])
def flag(kind: str, oid: int, reason: str = Form(...), next: str = Form("/discuss"), user=Depends(me), s: Session = Depends(get_session)):
    if not user: return go("/login")
    obj = s.get(Post, oid) if kind == "post" else s.get(Comment, oid) if kind == "comment" else None
    if obj and obj.author_id != user.id and reason.strip() and not s.exec(select(Report).where(Report.reporter_id == user.id, Report.kind == kind, Report.target_id == oid)).first():
        s.add(Report(reporter_id=user.id, target_user_id=obj.author_id, kind=kind, target_id=oid, reason=reason.strip()[:300])); s.commit()
        if len(s.exec(select(Report).where(Report.kind == kind, Report.target_id == oid, Report.resolved == False)).all()) >= 3:
            obj.hidden = True; s.commit()    # auto-hide after 3 reports, until an admin reviews it
    return go(next if next.startswith("/discuss") else "/discuss")

@app.post("/delete/{kind}/{oid}")
def delete_item(kind: str, oid: int, user=Depends(me), s: Session = Depends(get_session)):
    if not user: return go("/login")
    if kind == "post":
        p = s.get(Post, oid)
        if p and (p.author_id == user.id or user.is_admin): purge_post(s, oid); s.commit()
        return go("/discuss")
    c = s.get(Comment, oid)
    if not c: return go("/discuss")
    if c.author_id == user.id or user.is_admin: c.body = "[deleted]"; s.commit()
    return go(f"/discuss/{c.post_id}")

# ---------- admin ----------
def extra_admin(s):
    reps = s.exec(select(Report).where(Report.resolved == False)).all(); info = {}
    for r in reps:
        if r.kind == "post": p = s.get(Post, r.target_id); info[r.id] = f"{p.title}: {p.body}"[:200] if p else "[gone]"
        elif r.kind == "comment": c = s.get(Comment, r.target_id); info[r.id] = c.body[:200] if c else "[gone]"
        elif r.kind == "invitation":
            i = s.get(Invitation, r.target_id); pr_ = s.get(Project, i.project_id) if i else None
            info[r.id] = (f"Invitation to {pr_.title if pr_ else '?'}: {i.message or '(no note)'}")[:200] if i else "[gone]"
        else: info[r.id] = ""
    allu = s.exec(select(User)).all()
    stats = dict(users=len(allu), unverified=sum(1 for u in allu if not u.verified and not u.banned and not u.is_admin), reports=len(reps),
                 review=len(s.exec(select(Competition).where(Competition.needs_review == True)).all()))
    return dict(stats=stats, admin_ids={u.id for u in allu if u.is_admin}, reports=reps, info=info, pages=s.exec(select(SourcePage)).all(),
                slogs=s.exec(select(ScrapeLog).order_by(ScrapeLog.at.desc()).limit(20)).all())

@app.post("/admin/dept/{uid}")
def admin_dept(req: Request, uid: int, choice: str = Form(""), action: str = Form("link"), user=Depends(me), s: Session = Depends(get_session)):
    """Department review queue: link the profile to a department, or leave it as typed. The typed text is never changed."""
    if not (user and user.is_admin): raise HTTPException(403)
    u = s.get(User, uid)
    if not u: raise HTTPException(404)
    who = u.name or u.handle
    if action == "keep":
        u.dept_status, u.dept_src = "kept", "admin"
        req.session["dflash"] = ["ok", f"{who}: left as typed, without a department."]
    else:
        picked = DEP.admin_choice(choice)
        if not picked:
            req.session["dflash"] = ["err", f"{who}: choose a department from the list first."]
            return go("/admin#depts")
        if not (u.faculty_orig or "").strip() and (u.faculty or "").strip(): u.faculty_orig = u.faculty
        u.dept_id, u.dept_track = picked
        u.dept_status, u.dept_src = "ok", "admin"
        req.session["dflash"] = ["ok", f"{who}: linked to {DEP.label(*picked)}."]
    print(f">>> DEPT REVIEW by admin {user.id}: user {u.id} {action} {choice}".strip())
    s.add(u); s.commit()
    return go("/admin#depts")

def classify_research(s):
    """Older Research projects that nobody classified get their leader from the owner's account, the same rule as new
    ones: a verified professor with a university on record -> professor-led under that university; anyone who is not
    a professor -> student-led. Only a professor with no university on record is left for an admin. Returns how many
    were classified."""
    n = 0
    for pr in s.exec(select(Project).where(Project.kind == "Research", Project.research_mode.not_in(["student", "advisor"]))).all():
        owner = s.get(User, pr.owner_id)
        if owner and owner.is_faculty:
            iid = AC.institution_id_of(s, owner)
            if not iid: continue
            pr.research_mode, pr.institution_id = "advisor", iid
        else: pr.research_mode, pr.institution_id = "student", None
        s.add(pr); n += 1
    if n: s.commit()
    return n

@app.post("/admin/research-all/student")
def admin_research_all_student(user=Depends(me), s: Session = Depends(get_session)):
    """Everything still waiting in Research to classify becomes student-led (open to every university)."""
    if not (user and user.is_admin): raise HTTPException(403)
    for pr in s.exec(select(Project).where(Project.kind == "Research", Project.research_mode.not_in(["student", "advisor"]))).all():
        pr.research_mode, pr.institution_id = "student", None; s.add(pr)
    s.commit(); return go("/admin?rn=done#research")

@app.post("/admin/research/{pid}/{mode}")
def admin_research_mode(pid: int, mode: str, user=Depends(me), s: Session = Depends(get_session)):
    """An admin classifies an older Research project that nobody classified: student-led, or professor-led under the
    owner's university (only when the owner is a verified professor with a university on record)."""
    if not (user and user.is_admin): raise HTTPException(403)
    pr = s.get(Project, pid)
    if not pr or pr.kind != "Research" or mode not in ("student", "advisor"): raise HTTPException(404)
    if mode == "advisor":
        owner = s.get(User, pr.owner_id); iid = AC.institution_id_of(s, owner) if owner else None
        if not (owner and owner.is_faculty and iid): return go("/admin?rn=noprof#research")
        pr.research_mode, pr.institution_id = "advisor", iid
    else: pr.research_mode, pr.institution_id = "student", None
    s.add(pr); s.commit(); return go("/admin?rn=done#research")

@app.get("/admin")
def admin(req: Request, user=Depends(me), s: Session = Depends(get_session)):
    if not (user and user.is_admin): return go("/")
    from .reputation import admin_queue
    from .models import StudentVerification
    vwaiting = len(s.exec(select(StudentVerification.id).where(StudentVerification.state == "needs_review")).all())
    _vq = s.exec(select(StudentVerification).where(StudentVerification.state == "needs_review").order_by(StudentVerification.submitted_at)).all()[:8]
    _vu = {u.id: u for u in s.exec(select(User).where(User.id.in_([r.user_id for r in _vq] or [-1]))).all()}
    vqueue = [(r, _vu[r.user_id]) for r in _vq if r.user_id in _vu]
    classify_research(s)
    rreview = [(p, s.get(User, p.owner_id)) for p in s.exec(select(Project).where(Project.kind == "Research", Project.research_mode.not_in(["student", "advisor"])).order_by(Project.id)).all()]
    from .models import Opening
    onoinst = [(o, s.get(User, o.owner_id)) for o in s.exec(select(Opening).where(Opening.institution_id == None).order_by(Opening.id)).all()]
    return render(req, "admin.html", user, vqueue=vqueue, rreview=rreview, onoinst=onoinst, rnotice=req.query_params.get("rn", ""), vwaiting=vwaiting, trackq=admin_queue(s), users=s.exec(select(User)).all(), staff_email=staff_email, flash_link=req.session.pop("flash_link", None), cflash=req.session.pop("cflash", None),
        profq=profverify.queue(s, req.query_params.get("profs", "open")), profs_all=req.query_params.get("profs") == "all",
        deptq=s.exec(select(User).where(User.dept_status.in_(DEP.REVIEW_STATES)).order_by(User.id)).all(), dflash=req.session.pop("dflash", None),
        perr=req.query_params.get("perr", ""), names_by_id={u.id: u.name or u.handle for u in s.exec(select(User).where(User.is_admin == True)).all()}, programs=s.exec(select(Program).order_by(Program.sort)).all(),
        logs=s.exec(select(SignupLog).order_by(SignupLog.at.desc()).limit(100)).all(),
        review=s.exec(select(Competition).where(Competition.needs_review == True)).all(), storage=storage_info(s), hide_examples=site_flag(s, "hide_examples"),
        n_examples=len(s.exec(select(Project.id).where(Project.origin != "real", Project.status == "open")).all()),
        n_real_open=len(s.exec(select(Project.id).where(Project.origin == "real", Project.status == "open")).all()), **extra_admin(s))

def storage_info(s):
    from .docs import site_bytes, SITE_CAP
    from .storage import backend
    b = backend()
    return dict(used=site_bytes(s), cap=SITE_CAP, where=b.name if b else "not connected (uploads are off)",
                docs=len(s.exec(select(ResearchDoc.id)).all()), versions=len(s.exec(select(DocVersion.id).where(DocVersion.deleted_at == None)).all()),
                by_project=s.exec(select(Project.id, Project.title, func.count(DocVersion.id), func.coalesce(func.sum(DocVersion.size_bytes), 0))
                                  .join(ResearchDoc, ResearchDoc.project_id == Project.id).join(DocVersion, DocVersion.doc_id == ResearchDoc.id)
                                  .where(DocVersion.deleted_at == None).group_by(Project.id, Project.title).order_by(func.sum(DocVersion.size_bytes).desc()).limit(30)).all(),
                deleted=len(s.exec(select(DocVersion.id).where(DocVersion.deleted_at != None)).all()))

@app.post("/admin/source")
def add_source(url: str = Form(...), user=Depends(me), s: Session = Depends(get_session)):
    if user and user.is_admin and url.strip().startswith("http") and not s.exec(select(SourcePage).where(SourcePage.url == url.strip())).first():
        s.add(SourcePage(url=url.strip()[:500])); s.commit()
    return go("/admin")

@app.post("/admin/competition")
def add_competition(req: Request, title: str = Form(""), url: str = Form(""), category: str = Form("Other"), deadline: str = Form(""), ended: str = Form(""),
                    description: str = Form(""), online: str = Form(""), user=Depends(me), s: Session = Depends(get_session)):
    if not (user and user.is_admin): return go("/")
    from .fundscan import today_tw
    title, url = " ".join(title.split()), url.strip()
    when = V.parse_date(deadline)
    err = ("Give the competition a title (at least 3 characters)." if len(title) < 3 else V.https_url_problem(url)
           or ("Pick the deadline from the calendar." if not when else "")
           or ("That deadline has already passed. Tick “This competition has already ended” to add it as a past competition." if when < today_tw() and not ended else "")
           or ("“Already ended” is ticked, but the deadline is in the future." if ended and when >= today_tw() else "")
           or ("This link is already on the competition list." if s.exec(select(Competition).where(Competition.url == url)).first() else ""))
    if err: req.session["cflash"] = ["err", err]; return go("/admin#competitions")
    s.add(Competition(title=title[:150], url=url, category=category, deadline=when.isoformat(), description=description.strip()[:300],
                      source="admin", needs_review=False, online=bool(online), online_checked=True)); s.commit()
    req.session["cflash"] = ["ok", "Competition added."]; return go("/admin#competitions")

@app.post("/admin/program")
async def save_program(req: Request, user=Depends(me), s: Session = Depends(get_session)):
    if not (user and user.is_admin): return go("/")
    f = {k: str(v).strip() for k, v in (await req.form()).items()}
    p = s.get(Program, int(f["id"])) if f.get("id", "").isdigit() else None
    if not p:
        if not f.get("name"): return go("/admin#programs")
        p = Program(key="custom-" + secrets.token_hex(4), name="", sort=99); s.add(p)
    if f.get("next_deadline") and days_left(f["next_deadline"]) is None: f["next_deadline"] = ""
    if "next_deadline" in f and f["next_deadline"] != (p.next_deadline or ""):
        p.deadline_source = "admin" if f["next_deadline"] else ""   # a date typed by an admin wins over the daily check
    for k in ("name", "org", "url", "amount", "who", "next_deadline", "deadline_note"):
        if k in f and (f[k] or k in ("next_deadline", "deadline_note")): setattr(p, k, f[k][:300])
    if f.get("for_kind") in ("Startup", "Research", "Any"): p.for_kind = f["for_kind"]
    if "url" in f and f["url"] and not f["url"].startswith("http"): p.url = ""
    p.active = f.get("active") == "on"
    s.commit(); return go("/admin#programs")

# ---------- admin: affiliations to check (departments typed by students of other universities, unknown ID formats) ----------
@app.get("/admin/matching")
def admin_matching(req: Request, user=Depends(me)):
    """Read-only state of the MiniLM matching layer (the free plan's logs are hard to read). Admins only; no personal data."""
    if not (user and user.is_admin): raise HTTPException(403)
    from . import semantic as SEM
    return render(req, "admin_matching.html", user, m=SEM.status())


@app.get("/admin/affiliations")
def admin_affiliations(req: Request, user=Depends(me), s: Session = Depends(get_session)):
    if not user or not user.is_admin: raise HTTPException(403)
    from .models import Affiliation
    rows = s.exec(select(Affiliation).where(Affiliation.current == True, Affiliation.review != "").order_by(Affiliation.created.desc()).limit(200)).all()
    people = {u.id: u for u in s.exec(select(User).where(User.id.in_([a.user_id for a in rows] or [-1]))).all()}
    insts = {i.id: i for i in s.exec(select(Institution).where(Institution.id.in_({a.institution_id for a in rows} or {-1}))).all()}
    return render(req, "admin_affil.html", user, rows=rows, people=people, insts=insts, notice=req.query_params.get("n", ""))


@app.post("/admin/affiliations/{aid}", dependencies=[limited("affilfix", 300, 3600)])
def admin_affiliation_fix(req: Request, aid: int, action: str = Form(""), unit_key: str = Form(""), unit_text: str = Form(""), user=Depends(me), s: Session = Depends(get_session)):
    """Link a typed department to the school's official unit, or confirm it as typed. The university, the student ID and
    the person's account never change here; every decision is logged."""
    if not user or not user.is_admin: raise HTTPException(403)
    from .mfa import gate
    g = gate(req, user)
    if g: return g
    from .models import Affiliation, VerificationEvent
    from . import academics as AC
    a = s.get(Affiliation, aid)
    if not a or not a.current: raise HTTPException(404)
    inst = s.get(Institution, a.institution_id); u = s.get(User, a.user_id)
    flags = [x for x in (a.review or "").split(",") if x]
    before = f"{a.unit_key or '-'} {a.unit_text}"
    if action == "link":
        un = AC.find_unit(s, inst, unit_key)
        if not un: return go("/admin/affiliations?n=nounit")
        a.unit_key, a.unit_text = "moe:" + un.unit_code, un.name_zh
        if u and u.role != "faculty": u.faculty, u.dept_src = un.name_zh, "moe"; s.add(u)
        flags = [x for x in flags if x != "unit"]
    elif action == "keep":   # the typed name is right (or the list has no such unit): confirm it as typed
        flags = [x for x in flags if x != "unit"]
    elif action == "id_ok":   # an admin checked the student ID against the document
        flags = [x for x in flags if x != "id_format"]
    else: return go("/admin/affiliations")
    a.review = ",".join(flags); s.add(a)
    s.add(VerificationEvent(user_id=a.user_id, actor_id=user.id, action="affiliation_" + action, note=f"{before} -> {a.unit_key or '-'} {a.unit_text}"[:300]))
    s.commit(); AC.forget_ident()
    return go("/admin/affiliations?n=done")


@app.post("/admin/{action}/{oid}")
def admin_act(req: Request, action: str, oid: int, user=Depends(me), s: Session = Depends(get_session)):
    if not (user and user.is_admin): return go("/")
    if action == "ban":
        u = s.get(User, oid)
        if u and not u.is_admin: u.banned = True      # admins cannot be banned
    elif action == "unban":
        u = s.get(User, oid)
        if u: u.banned = False
    elif action in ("verify_all", "verify"):
        return go("/admin/verification")   # student badges now need an approved document (studentverify.py)
    elif action == "approve_all":
        for c in s.exec(select(Competition).where(Competition.needs_review == True)).all(): c.needs_review = False
    elif action in ("approve", "reject", "resolve", "verify"):
        obj = s.get({"approve": Competition, "reject": Competition, "resolve": Report, "verify": User}[action], oid)
        if not obj: return go("/admin")
        if action == "approve": obj.needs_review = False
        elif action == "reject": s.delete(obj)
        elif action == "resolve": obj.resolved = True
        else: obj.verified = True
    elif action == "rmsource":
        sp = s.get(SourcePage, oid)
        if sp: s.delete(sp)
    elif action in ("restore", "remove"):
        r = s.get(Report, oid)
        if r and r.kind in ("post", "comment"):
            if action == "remove":
                if r.kind == "post": purge_post(s, r.target_id)
                else:
                    c = s.get(Comment, r.target_id)
                    if c: c.body = "[deleted]"; c.hidden = False
            else:
                obj = s.get(Post if r.kind == "post" else Comment, r.target_id)
                if obj: obj.hidden = False
            for x in s.exec(select(Report).where(Report.kind == r.kind, Report.target_id == r.target_id)).all(): x.resolved = True
    elif action == "pwlink":   # one-time link the admin copies and sends to someone who cannot log in
        u = s.get(User, oid)
        if u: req.session["flash_link"] = (u.name or u.email, make_link(s, u, "setup", 48)); s.commit(); return go("/admin#users")
    elif action == "rmphoto":   # remove an inappropriate profile photo
        u = s.get(User, oid)
        if u: s.exec(delete(Avatar).where(Avatar.user_id == oid)); u.avatar_v = 0
    elif action == "scrape": run_scrapers()
    s.commit(); return go("/admin")

from . import advisor   # noqa: E402,F401  research supervision, professor dashboard, research positions (registers its routes on app)
from . import notify, docs, opps, profverify, tour, onboard, whatsnew, reputation, invites, studentverify, alerts, analytics, share, workspace, mfa, verifyadmin, explore   # notifications, research documents, competitions and saved items (after advisor: they use its rules)

