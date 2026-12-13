"""Admin side of autonomous verification: the exception queue (audits, appeals, professor re-checks, failing
integrations, paused universities, fraud), the university verification registry with per-university kill switches,
and the measurement page. Flagged student documents stay in /admin/verification (now with every reason listed).
Every change here needs a fresh two-step code (mfa.py). There is no bulk approval anywhere."""
import json, re
from datetime import datetime, timedelta
from fastapi import Request, Depends, Form, HTTPException
from sqlmodel import Session, select
from .models import User, VerifyCase, VerifyProfile, Institution, StudentVerification as SV, InstitutionDomain, StudentIdRule
from .main import app, render, me, go, limited
from .db import get_session
from . import autoverify as AV

KINDS = {"audit": "Post-approval audit", "appeal": "Appeal", "prof_recheck": "Professor no longer listed", "integration": "Integration failing",
         "paused": "University paused", "duplicate": "Duplicate account", "fraud": "Fraud"}


def admin(user):
    if not (user and user.is_admin): raise HTTPException(404)


def gated(req, user, recent=False):
    from .mfa import gate
    return gate(req, user, recent)


@app.get("/admin/verification/exceptions")
def exceptions(req: Request, kind: str = "", user=Depends(me), s: Session = Depends(get_session)):
    admin(user)
    q = select(VerifyCase).where(VerifyCase.status == "open")
    if kind in KINDS: q = q.where(VerifyCase.kind == kind)
    cases = s.exec(q.order_by(VerifyCase.created)).all()
    flagged = len(s.exec(select(SV.id).where(SV.state == "needs_review")).all())
    people = {u.id: u for u in s.exec(select(User).where(User.id.in_([c.user_id for c in cases if c.user_id] or [-1]))).all()}
    insts = {i.id: i for i in s.exec(select(Institution).where(Institution.id.in_([c.institution_id for c in cases if c.institution_id] or [-1]))).all()}
    reqs = {r.id: r for r in s.exec(select(SV).where(SV.id.in_([c.ref_id for c in cases if c.ref_id] or [-1]))).all()}
    counts = {}
    for c in s.exec(select(VerifyCase).where(VerifyCase.status == "open")).all(): counts[c.kind] = counts.get(c.kind, 0) + 1
    return render(req, "admin_vexceptions.html", user, cases=cases, kinds=KINDS, kind=kind, counts=counts, flagged=flagged, people=people, insts=insts,
                  reqs=reqs, why=lambda c: json.loads(c.reasons or "[]"), n=req.query_params.get("n", ""))


@app.post("/admin/vcase/{cid}/{action}", dependencies=[limited("vcase", 300, 3600)])
def case_action(req: Request, cid: int, action: str, note: str = Form(""), user=Depends(me), s: Session = Depends(get_session)):
    """audit: confirm / overturn · appeal: uphold / overturn · prof_recheck: keep / suspend · others: resolve · paused: resume."""
    admin(user)
    g = gated(req, user)
    if g: return g
    c = s.get(VerifyCase, cid)
    if not c or c.status != "open": return go("/admin/verification/exceptions")
    note = " ".join(note.split())[:300]; now = datetime.utcnow()
    ok = {"audit": ("confirm", "overturn"), "appeal": ("uphold", "overturn"), "prof_recheck": ("keep", "suspend"),
          "paused": ("resume", "resolve")}.get(c.kind, ("resolve",))
    if action not in ok: raise HTTPException(400)
    if action in ("overturn", "suspend") and len(note) < 5: return go("/admin/verification/exceptions?n=reason")
    from .studentverify import approve, log, state
    from .notify import notify
    u = s.get(User, c.user_id) if c.user_id else None
    r = s.get(SV, c.ref_id) if c.ref_id else None
    outcome = {"confirm": "confirmed", "overturn": "overturned", "uphold": "upheld", "keep": "resolved", "suspend": "suspended", "resume": "resolved", "resolve": "resolved"}[action]
    if c.kind == "audit" and action == "overturn" and u and state(u) == "verified":
        if r and r.state == "verified": r.state, r.reason = "revoked", note
        u.student_status, u.verified, u.open_to_join = "revoked", False, False
        log(s, u.id, "revoked", user.id, r.id if r else None, "audit: " + note)
        notify(s, [u.id], "verification", "Your Verified student badge was withdrawn after a review. Open the page to see why.", "/verify-student", None, user.id)
    if c.kind == "appeal" and action == "overturn" and u and r and r.state == "rejected":
        approve(s, r, u, user.id, "appeal upheld for the student: " + note)
    if c.kind == "appeal" and action == "uphold" and u:
        notify(s, [u.id], "verification", "Your appeal was reviewed and the decision stays. You can upload a different document.", "/verify-student", None, user.id)
    if c.kind == "prof_recheck" and action == "suspend" and u:
        from .profverify import set_status
        set_status(s, u, "suspended", "suspended", user.id, note)
    if c.kind == "paused" and action == "resume" and c.institution_id:
        p = s.get(VerifyProfile, c.institution_id)
        if p: p.auto_student, p.paused_reason, p.paused_at = True, "", now; s.add(p)   # paused_at now marks the switch-on: older overturns no longer count
    c.status, c.outcome, c.note, c.closed_at, c.closed_by = "closed", outcome, note, now, user.id
    s.add(c); s.commit()
    if c.kind == "audit" and action == "overturn": AV.overturned(s, c.institution_id, "audit overturned", user.id)
    return go("/admin/verification/exceptions?n=done")


@app.post("/admin/vcases/bulk/resolve", dependencies=[limited("vcasebulk", 30, 3600)])
async def bulk_resolve(req: Request, user=Depends(me), s: Session = Depends(get_session)):
    """Maintenance only: close several integration cases at once. Never approves anyone (no bulk approval exists)."""
    admin(user)
    g = gated(req, user)
    if g: return g
    form = await req.form(); ids = [int(x) for x in form.getlist("ids") if str(x).isdigit()][:200]
    for c in s.exec(select(VerifyCase).where(VerifyCase.id.in_(ids or [-1]), VerifyCase.status == "open", VerifyCase.kind == "integration")).all():
        c.status, c.outcome, c.closed_at, c.closed_by, c.note = "closed", "resolved", datetime.utcnow(), user.id, "bulk: resolved"
        s.add(c)
    s.commit()
    return go("/admin/verification/exceptions?n=done")


# ---------- registry ----------
@app.get("/admin/verification/profiles")
def profiles(req: Request, q: str = "", user=Depends(me), s: Session = Depends(get_session)):
    admin(user)
    insts = s.exec(select(Institution).where(Institution.active == True).order_by(Institution.moe_code)).all()
    ql = q.strip().lower()
    if ql: insts = [i for i in insts if ql in (i.name_en or "").lower() or ql in i.name_zh or ql == i.moe_code]
    profs = {p.institution_id: p for p in s.exec(select(VerifyProfile)).all()}
    doms = {}
    for d in s.exec(select(InstitutionDomain).where(InstitutionDomain.active == True)).all(): doms.setdefault(d.institution_id, []).append(d)
    rules = {}
    for r in s.exec(select(StudentIdRule)).all(): rules.setdefault(r.institution_id, []).append(r)
    one = insts[0] if len(insts) == 1 else None
    return render(req, "admin_vprofiles.html", user, insts=insts[:60], total=len(insts), q=q, profs=profs, doms=doms, rules=rules, one=one,
                  P=lambda i: profs.get(i) or AV.profile(s, i), methods=AV.METHODS, n=req.query_params.get("n", ""), err=req.query_params.get("e", ""),
                  paused=sum(1 for p in profs.values() if not p.auto_student or not p.auto_prof))


@app.post("/admin/vreg/{iid}/save", dependencies=[limited("vprofile", 120, 3600)])
async def profile_save(req: Request, iid: int, user=Depends(me), s: Session = Depends(get_session)):
    """Save one university's profile. Faculty directories must be on its reviewed domains; QR hosts under them."""
    admin(user)
    g = gated(req, user, recent=True)   # changes verification rules: a code from the last 10 minutes
    if g: return g
    inst = s.get(Institution, iid)
    if not inst: raise HTTPException(404)
    f = await req.form()
    from .faculty import official_url, under, clean_domain, domains_of
    back = lambda e: go(f"/admin/verification/profiles?q={inst.moe_code}&e={e}")
    dirs = [x.strip() for x in str(f.get("faculty_dirs", "")).splitlines() if x.strip()][:20]
    if any(not (x.startswith("https://") or x.startswith("http://")) or not official_url(s, x, iid) for x in dirs): return back("dirs")
    hosts = [clean_domain(x) for x in str(f.get("qr_hosts", "")).splitlines() if x.strip()][:10]
    if any(not h or not any(under(h, d) for d, _ in domains_of(s, iid)) for h in hosts): return back("qr")
    kw = {}
    for k in ("student_card", "enrollment_certificate"):
        words = [w.strip() for w in str(f.get("kw_" + k, "")).split(",") if w.strip()][:8]
        if words: kw[k] = words
    meth = [m for m in f.getlist("methods") if m in AV.METHODS and m not in ("qr", "sso")] or ["document"]   # qr / sso only after a tested integration
    try: rate = max(0, min(100, int(f.get("audit_rate", "10"))))
    except ValueError: return back("rate")
    sources = str(f.get("sources", "")).strip()[:1000]
    if (dirs or hosts or kw) and "https://" not in sources: return back("sources")
    p = s.get(VerifyProfile, iid) or VerifyProfile(institution_id=iid)
    was = (p.auto_student, p.auto_prof)
    p.faculty_dirs, p.qr_hosts, p.doc_keywords = "\n".join(dirs), "\n".join(hosts), json.dumps(kw, ensure_ascii=False) if kw else ""
    p.student_methods, p.audit_rate, p.sources = ",".join(meth), rate, sources
    p.auto_student, p.auto_prof = f.get("auto_student") == "1", f.get("auto_prof") == "1"
    if (p.auto_student, p.auto_prof) != was:
        p.paused_reason = "" if p.auto_student and p.auto_prof else (p.paused_reason or f"switched off by {user.name or 'an admin'}")
        p.paused_at = datetime.utcnow()   # either way: the moment of the last switch (overturns before a switch-on no longer count)
        if p.auto_student and not was[0]:
            for c in s.exec(select(VerifyCase).where(VerifyCase.kind == "paused", VerifyCase.institution_id == iid, VerifyCase.status == "open")).all():
                c.status, c.outcome, c.closed_at, c.closed_by, c.note = "closed", "resolved", datetime.utcnow(), user.id, "switched back on in the registry"; s.add(c)
    p.validated_at, p.updated_by = datetime.utcnow(), user.id
    s.add(p); s.commit()
    return go(f"/admin/verification/profiles?q={inst.moe_code}&n=saved")


@app.get("/admin/verification/metrics")
def metrics_page(req: Request, days: int = 90, user=Depends(me), s: Session = Depends(get_session)):
    admin(user)
    days = days if days in (30, 90, 365, 3650) else 90
    m = AV.metrics(s, datetime.utcnow() - timedelta(days=days))
    from . import idocr
    return render(req, "admin_vmetrics.html", user, m=m, days=days, ocr=idocr.status(), kinds=KINDS)


from .main import templates as _t
_t.env.filters["fromjson"] = lambda v: json.loads(v or "{}") if isinstance(v, str) else (v or {})
_t.env.filters["vreasons"] = lambda raw: AV.explain(raw)
