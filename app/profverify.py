"""Professor verification.

A professor signs up like anyone else and starts as "pending". Three kinds of evidence, all shown to an admin:
  A. email ownership: a 6-digit code sent to the institutional address (or the normal confirmation link);
  B. the official NTHU page they give us: we open it ourselves and look for their email, name, title and department;
  C. an admin's decision (approve, reject, ask for more information, suspend), always with the admin's name and time.

Every university works the same way. Each institution has reviewed email/website domains (InstitutionDomain: the MOE
school directory's official website for all 139, plus domains an admin confirmed from the school's own pages; never a
domain a user typed). The professor's university is the one they chose at sign-up (their Affiliation).

Owning a university address alone never verifies anyone, and neither does the email code. The account is verified
automatically only when ALL of these hold: the email is confirmed (code or link); its domain is a reviewed domain of
the professor's OWN university (not a student-only domain; at NTHU a staff address, not @gapp/@oz/@m…); and our own
fetch of a page on that university's official website (not a personal ~user page) shows that email, their name, and
their title or department. Everything else waits for an admin, who can approve, ask for more information, reject,
suspend or reinstate. Only admins and that automatic check change the status; every change is written to FacultyAudit.
Pages are fetched only on the institution's reviewed domains, only on public addresses, re-checked on every redirect.
"""
import hmac, re, secrets
from collections import Counter
from datetime import datetime, timedelta
from fastapi import Request, Depends, Form, HTTPException
from sqlmodel import Session, select
from .db import get_session
from .models import User, FacultyAudit, AuthToken
from .faculty import fetch_page, email_on_page, name_on_page, title_on_page, dept_on_page, nthu_url, nthu_email, staff_email, shared_domain, academic_email, \
    institution_of_email, official_url, domains_of
from .security import token_hash
from .i18n import pick_lang
from .main import app, render, me, go, limited, templates, TITLES, wait_left, note, wait_text, send_mail, email_enabled, PUBLIC, BREVO_API_KEY

STATUS = {"pending": "Pending verification", "verified": "Verified", "rejected": "Rejected", "more_info": "More information required", "suspended": "Suspended"}

OTHER = "Other academic appointment"
NEEDS_REASON = {"reject", "more_info", "suspend"}
ACTIONS = {"approve": ("verified", "approved"), "reject": ("rejected", "rejected"), "more_info": ("more_info", "more_info"),
           "suspend": ("suspended", "suspended"), "reinstate": ("verified", "reinstated")}
HIST = {"applied": "Signed up", "resubmitted": "Information sent", "email_verified": "Email confirmed", "auto_check": "Automatic page check", "approved": "Approved",
        "rejected": "Rejected", "more_info": "More information requested", "suspended": "Suspended", "reinstated": "Reinstated"}
MATCH = [("email", "Email on page"), ("name", "Name on page"), ("title", "Title on page"), ("dept", "Department on page")]
templates.env.globals.update(PROF_STATUS=STATUS, PROF_TITLES=TITLES, PROF_OTHER=OTHER, PROF_HIST=HIST, PROF_MATCH=MATCH)

def status_of(u):
    return u.faculty_status if u.faculty_status in STATUS else "pending"

def audit(s, u, action, actor=None, frm="", to="", reason=""):
    s.add(FacultyAudit(user_id=u.id, actor_id=actor, action=action, status_from=frm, status_to=to or frm, reason=reason[:500]))

def set_status(s, u, to, action, actor=None, reason=""):
    """The one place a professor's status changes. actor None = the automatic check."""
    frm = u.faculty_status
    u.faculty_status, u.is_faculty = to, to == "verified"
    if to == "verified": u.role = "faculty"
    if to in ("rejected", "more_info", "suspended"): u.faculty_reason = reason[:500]
    elif to == "verified": u.faculty_reason = ""
    if actor is not None and action not in ("applied", "resubmitted"): u.faculty_reviewed_by, u.faculty_reviewed_at = actor, datetime.utcnow()
    elif actor is None and to == "verified": u.faculty_reviewed_by, u.faculty_reviewed_at = None, datetime.utcnow()
    audit(s, u, action, actor, frm, to, reason); s.add(u)

def clean_title(title, other=""):
    if title in TITLES: return title
    if title == OTHER: return re.sub(r"\s+", " ", other).strip()[:60]
    return ""

def home_inst(s, u):
    """The university this professor said they belong to (their current affiliation), or None."""
    from .academics import current
    from .models import Institution
    a = current(s, u)
    return s.get(Institution, a.institution_id) if a else None

def email_fit(s, u, inst=None):
    """How the email relates to their university: ok (a reviewed staff/shared domain of it), student (a student-only
    domain), other (a reviewed domain of ANOTHER university), unknown (no reviewed domain), none (no university)."""
    inst = inst or home_inst(s, u)
    if not inst: return "none"
    ei, dom, aud = institution_of_email(s, u.email)
    if not ei: return "unknown"
    if ei.id != inst.id: return "other"
    if aud == "student": return "student"
    from .academics import NTHU
    if inst.moe_code == NTHU and not (staff_email(u.email) and not shared_domain(u.email)): return "student"   # @gapp/@oz/@m…: students hold them too
    return "ok"

def auto_ok(s, u, found):
    """Strong enough to verify without a person: see the module docstring."""
    inst = home_inst(s, u)
    return bool(inst and u.email_verified and email_fit(s, u, inst) == "ok" and (not u.faculty_url or official_url(s, u.faculty_url, inst.id))
                and "~" not in (u.faculty_url or "") and "email" in found and "name" in found and ("title" in found or "dept" in found))

def run_check(s, u):
    """Open their official page and record what is on it. May verify a pending account (never touches other statuses)."""
    """Sources (autoverify.prof_sources): their own official page first, then the university's REVIEWED faculty
    directories, so the check never depends only on a link the user typed. The source that matched is recorded."""
    from .autoverify import prof_sources, profile
    found = []; inst = home_inst(s, u); src = ""
    srcs = prof_sources(s, u, inst) if inst else []
    if not inst: note_ = "No university on record, so the page can't be checked. An admin will review it."
    elif u.faculty_url and not official_url(s, u.faculty_url, inst.id) and not srcs: note_ = "The page is not on your university's official website, so it was not opened."
    elif not srcs: note_ = "No official university page given yet."
    else:
        note_ = ""; errs = []
        for url, where in srcs:
            text, final, err = fetch_page(url, allowed=lambda x, i=inst.id: official_url(s, x, i))
            if err: errs.append(err); continue
            f = [k for k, ok in (("email", email_on_page(u.email, text)), ("name", name_on_page(u.name, text)),
                                 ("title", bool(u.title) and title_on_page(u.title, text)), ("dept", bool(u.faculty) and dept_on_page(u.faculty, text))) if ok]
            if len(f) > len(found): found, src = f, where
            if "email" in f and "name" in f and ("title" in f or "dept" in f): break
        if found:
            note_ = ("Found on " + src + ": " + ", ".join({"email": "your email", "name": "your name", "title": "your title", "dept": "your department"}[k] for k in found) + ".")
        else:
            note_ = errs[0] if errs and len(errs) == len(srcs) else "Your email and name were not found on the university's official pages."
    u.faculty_note, u.faculty_match = note_[:300], ",".join(found)
    st = status_of(u)
    paused = bool(inst) and not profile(s, inst.id).auto_prof
    if st == "pending" and auto_ok(s, u, found) and not paused:
        set_status(s, u, "verified", "auto_check", None, f"Email confirmed, and {src} (official university website) lists this email, name and title or department.")
        u.faculty_checked_at = datetime.utcnow()
    else:
        audit(s, u, "auto_check", None, u.faculty_status, u.faculty_status, note_)
    s.add(u); s.commit()

def on_email_verified(s, u, how):
    if u.role != "faculty":   # a student document sent at sign-up waits for the confirmed email: decide it now (autoverify.py)
        from .studentverify import start_check, state
        from .models import StudentVerification
        r = s.exec(select(StudentVerification).where(StudentVerification.user_id == u.id, StudentVerification.state == "needs_review")
                   .order_by(StudentVerification.id.desc())).first()
        if r and state(u) == "needs_review": start_check(r.id)
    if u.role == "faculty" and status_of(u) in ("pending", "more_info"):
        audit(s, u, "email_verified", u.id, u.faculty_status, u.faculty_status, how); s.commit()
        run_check(s, u)

def new_application(s, u):
    u.faculty_status, u.faculty_applied_at = "pending", datetime.utcnow()
    audit(s, u, "applied", u.id, "", "pending"); s.add(u); s.commit()
    run_check(s, u)


# ---------- the professor's own page ----------
def history(s, uid):
    return s.exec(select(FacultyAudit).where(FacultyAudit.user_id == uid).order_by(FacultyAudit.created.desc(), FacultyAudit.id.desc())).all()

def can_mail():
    return bool(BREVO_API_KEY) or email_enabled() or not PUBLIC

@app.get("/verification")
def verification_page(req: Request, n: str = "", user=Depends(me), s: Session = Depends(get_session)):
    if not user: return go("/login")
    if user.role != "faculty": return go("/profile")
    inst = home_inst(s, user)
    from .academics import inst_name
    return render(req, "verification.html", user, st=status_of(user), hist=history(s, user.id), n=n, err=req.session.pop("verr", ""),
                  can_mail=can_mail(), titles=TITLES, fit=email_fit(s, user, inst), inst_label=inst_name(inst.id, pick_lang(req)) if inst else "",
                  doms=[d for d, a in domains_of(s, inst.id) if a != "student"] if inst else [])

def _back(req, err="", n=""):
    if err: req.session["verr"] = err
    return go("/verification" + (f"?n={n}" if n else "") + "#steps")

@app.post("/verification", dependencies=[limited("facsubmit", 8, 3600)])
def verification_submit(req: Request, page: str = Form(""), title: str = Form(""), title_other: str = Form(""), dept: str = Form(""),
                        evidence: str = Form(""), user=Depends(me), s: Session = Depends(get_session)):
    """Send or update their information. Only while pending or when an admin asked for more; never changes the status upward."""
    if not user: return go("/login")
    if user.role != "faculty": return go("/profile")
    st = status_of(user)
    if st not in ("pending", "more_info"): return _back(req, "Your information can't be changed at this stage. Contact the admins if something is wrong.")
    page = page.strip()[:300]; dept = re.sub(r"\s+", " ", dept).strip()[:60]; t = clean_title(title, title_other)
    inst = home_inst(s, user)
    if page and not (inst and official_url(s, page, inst.id)):
        return _back(req, "The link must be a page on your university's official website, such as your department's faculty list.")
    if not t: return _back(req, "Choose your academic title, or write it in the box under Other.")
    if len(dept) < 2: return _back(req, "Enter your department.")
    user.faculty_url, user.title = page, t
    from .departments import relink_text
    relink_text(user, dept)   # the typed text is stored as it is; an exact official name is linked, anything else goes to the admin's department queue
    user.faculty_evidence = evidence.replace("\r", "").strip()[:1000]
    if st == "more_info": set_status(s, user, "pending", "resubmitted", user.id, "Sent the information again.")
    else: audit(s, user, "resubmitted", user.id, "pending", "pending", "Updated the information.")
    s.add(user); s.commit()
    run_check(s, user)
    return _back(req, n="sent")

@app.post("/verification/code/send", dependencies=[limited("faccodesend", 5, 3600)])
def code_send(req: Request, user=Depends(me), s: Session = Depends(get_session)):
    if not user: return go("/login")
    if user.role != "faculty" or user.email_verified: return _back(req)
    w = wait_left(f"faccode:{user.id}", 3, 3600)
    if w: return _back(req, f"We already sent 3 codes this hour. Please wait {wait_text(w)}, and check your spam folder.")
    note(f"faccode:{user.id}")
    for x in s.exec(select(AuthToken).where(AuthToken.user_id == user.id, AuthToken.kind == "faccode", AuthToken.used == False)).all(): x.used = True
    code = f"{secrets.randbelow(10**6):06d}"
    tok = AuthToken(user_id=user.id, kind="faccode", token_hash=secrets.token_hex(24), expires=datetime.utcnow() + timedelta(minutes=15))
    s.add(tok); s.flush()
    tok.token_hash = token_hash(f"faccode:{tok.id}:{code}"); s.commit()   # the id keeps the hash unique; the code itself is never stored
    try: send_mail(user.email, "Your Crossroads verification code",
                   f"Hi {user.name or ''},\n\nYour verification code is {code}\n\nIt works for 15 minutes. If you did not ask for it, ignore this email.")
    except Exception as e:
        print(">>> CODE EMAIL FAILED", user.email, type(e).__name__, e)
        return _back(req, "We could not send the email just now. Try again in a minute; an admin can also verify you without it.")
    return _back(req, n="code")

@app.post("/verification/code/check", dependencies=[limited("faccodecheck", 20, 3600)])
def code_check(req: Request, code: str = Form(""), user=Depends(me), s: Session = Depends(get_session)):
    if not user: return go("/login")
    if user.role != "faculty" or user.email_verified: return _back(req)
    w = wait_left(f"faccodebad:{user.id}", 5, 900)
    if w: return _back(req, f"Too many wrong codes. Please wait {wait_text(w)} and ask for a new one.")
    code = re.sub(r"\D", "", code)[:6]
    tok = s.exec(select(AuthToken).where(AuthToken.user_id == user.id, AuthToken.kind == "faccode", AuthToken.used == False)).first()
    if not tok or tok.expires < datetime.utcnow() or not hmac.compare_digest(tok.token_hash, token_hash(f"faccode:{tok.id}:{code}")):
        note(f"faccodebad:{user.id}")
        return _back(req, "That code is wrong or has expired. Check the latest email, or ask for a new code.")
    tok.used = True; user.email_verified = True; s.add(user); s.commit()
    on_email_verified(s, user, "Code sent to the email was entered.")
    return _back(req, n="email")


# ---------- admin queue ----------
def queue(s, show="open"):
    want = ["pending", "more_info"] if show == "open" else list(STATUS)
    us = s.exec(select(User).where(User.role == "faculty")).all()
    us = [u for u in us if status_of(u) in want]
    allp = s.exec(select(User).where(User.role == "faculty")).all()
    from .academics import inst_name
    names = Counter(" ".join(sorted(u.name.lower().split())) for u in allp)
    pages = Counter(u.faculty_url.rstrip("/") for u in allp if u.faculty_url)
    rows = []
    for u in sorted(us, key=lambda u: (status_of(u) != "pending", u.faculty_applied_at or u.created)):
        flags = []; inst = home_inst(s, u); fit = email_fit(s, u, inst)
        if not u.email_verified: flags.append("Email not confirmed")
        if fit == "none": flags.append("No university on record")
        elif fit == "student": flags.append("Student or shared address at their university (students hold these too)")
        elif fit == "other": flags.append("Email belongs to another university (joint or visiting appointment?)")
        elif fit == "unknown": flags.append("Email domain is not a reviewed domain of any university" + (" (looks academic)" if academic_email(u.email) else ""))
        if u.faculty_url and inst and not official_url(s, u.faculty_url, inst.id): flags.append("Page is not on their university's official website")
        if names[" ".join(sorted(u.name.lower().split()))] > 1: flags.append("Another professor account has the same name")
        if u.faculty_url and pages[u.faculty_url.rstrip("/")] > 1 and "~" not in u.faculty_url: flags.append("Same page as another account (normal for a department list)")
        if "~" in (u.faculty_url or ""): flags.append("Personal ~user page, not an official listing")
        rows.append(dict(u=u, st=status_of(u), flags=flags, inst=inst_name(inst.id) if inst else "", found=set(filter(None, (u.faculty_match or "").split(","))), hist=history(s, u.id)[:8]))
    return rows

@app.post("/admin/prof/{uid}/{action}")
def admin_prof(req: Request, uid: int, action: str, reason: str = Form(""), user=Depends(me), s: Session = Depends(get_session)):
    if not (user and user.is_admin): raise HTTPException(404)
    from .mfa import gate
    g = gate(req, user)
    if g: return g
    u = s.get(User, uid)
    if not u or (u.role != "faculty" and action != "approve") or action not in (*ACTIONS, "recheck"): raise HTTPException(404)
    if u.id == user.id: return go("/admin?perr=self#faculty")   # nobody decides on their own application
    reason = reason.replace("\r", "").strip()[:500]
    back = f"/admin#prof{uid}"
    if action == "recheck": run_check(s, u); return go(back)
    if action in NEEDS_REASON and len(reason) < 5: return go(f"/admin?perr=reason&pu={uid}#prof{uid}")
    st = status_of(u)
    allowed = {"approve": {"pending", "more_info", "rejected"}, "reject": {"pending", "more_info"}, "more_info": {"pending"},
               "suspend": {"verified"}, "reinstate": {"suspended"}}[action]
    if u.role == "faculty" and st not in allowed: return go(back)
    to, act = ACTIONS[action]
    if u.role != "faculty": u.role, u.faculty_applied_at = "faculty", datetime.utcnow()   # an admin can mark a student account as a professor
    set_status(s, u, to, act, user.id, reason); s.commit()
    from .notify import notify
    msg = {"verified": "Your professor account is verified. Supervision and research positions are now open to you.",
           "rejected": "Your professor verification was not approved. See the reason on your verification page.",
           "more_info": "An admin needs more information to verify your professor account.",
           "suspended": "Your professor verification was suspended. See the reason on your verification page."}[to]
    notify(s, [u.id], "faculty_status", msg, "/verification", None, user.id)
    return go(back)


# ---------- reviewed university email domains (admins only) ----------
from .models import Institution, InstitutionDomain, DomainEvent
AUDIENCES = {"staff": "Staff", "both": "Staff and students", "student": "Students only"}

@app.get("/admin/domains")
def admin_domains(req: Request, q: str = "", n: str = "", user=Depends(me), s: Session = Depends(get_session)):
    if not (user and user.is_admin): raise HTTPException(404)
    insts = s.exec(select(Institution).where(Institution.active == True).order_by(Institution.moe_code)).all()
    doms = {}
    for d in s.exec(select(InstitutionDomain).order_by(InstitutionDomain.domain)).all(): doms.setdefault(d.institution_id, []).append(d)
    ql = q.strip().lower()
    if ql: insts = [i for i in insts if ql in (i.name_en or "").lower() or ql in i.name_zh or ql in i.moe_code or any(ql in d.domain for d in doms.get(i.id, []))]
    events = s.exec(select(DomainEvent).order_by(DomainEvent.created.desc()).limit(30)).all()
    names = {u.id: u.name for u in s.exec(select(User).where(User.is_admin == True)).all()}
    return render(req, "admin_domains.html", user, insts=insts, doms=doms, q=q, n=n, err=req.session.pop("derr", ""), events=events,
                  aud=AUDIENCES, names=names, inst_by_id={i.id: i for i in s.exec(select(Institution)).all()},
                  missing=sum(1 for i in s.exec(select(Institution).where(Institution.active == True)).all() if not any(d.active for d in doms.get(i.id, []))))

@app.post("/admin/domain-add", dependencies=[limited("domadd", 60, 3600)])
def admin_domain_add(req: Request, inst: str = Form(""), domain: str = Form(""), audience: str = Form("both"), source: str = Form(""), note_text: str = Form(""),
                     user=Depends(me), s: Session = Depends(get_session)):
    if not (user and user.is_admin): raise HTTPException(404)
    from .mfa import gate
    g = gate(req, user, recent=True)   # changes the reviewed domains: a recent code
    if g: return g
    from .faculty import clean_domain
    i = s.exec(select(Institution).where(Institution.moe_code == inst.strip())).first()
    d = clean_domain(domain); source = source.strip()[:300]
    def bad(msg): req.session["derr"] = msg; return go("/admin/domains" + (f"?q={i.moe_code}" if i else ""))
    if not i: return bad("Choose a university by its MOE code.")
    if not d: return bad("That is not a usable domain (a bare host such as ntu.edu.tw; public email services and suffixes like edu.tw are refused).")
    if audience not in AUDIENCES: return bad("Choose who uses this domain.")
    if not source.startswith("https://"): return bad("Give the https link of the university's own page that shows this domain.")
    other = s.exec(select(InstitutionDomain).where(InstitutionDomain.domain == d)).first()
    if other and other.institution_id != i.id: return bad("That domain already belongs to another university.")
    if other: return bad("That domain is already listed for this university.")
    s.add(InstitutionDomain(institution_id=i.id, domain=d, audience=audience, source_url=source, added_by=user.id, note=note_text.strip()[:200]))
    s.add(DomainEvent(institution_id=i.id, domain=d, action="added", actor_id=user.id, note=f"{audience} · {source}"[:300])); s.commit()
    return go(f"/admin/domains?q={i.moe_code}&n=added")

@app.post("/admin/domains/{did}/{action}", dependencies=[limited("domedit", 120, 3600)])
def admin_domain_edit(req: Request, did: int, action: str, audience: str = Form(""), user=Depends(me), s: Session = Depends(get_session)):
    if not (user and user.is_admin): raise HTTPException(404)
    from .mfa import gate
    g = gate(req, user, recent=True)   # changes the reviewed domains: a recent code
    if g: return g
    d = s.get(InstitutionDomain, did)
    if not d or action not in ("disable", "enable", "audience"): raise HTTPException(404)
    i = s.get(Institution, d.institution_id)
    if action == "audience":
        if audience not in AUDIENCES: raise HTTPException(400)
        d.audience, act = audience, "audience"
    else: d.active, act = action == "enable", action + "d"
    s.add(d); s.add(DomainEvent(institution_id=d.institution_id, domain=d.domain, action=act, actor_id=user.id, note=audience if action == "audience" else "")); s.commit()
    return go(f"/admin/domains?q={i.moe_code if i else ''}&n=saved")
