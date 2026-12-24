"""Complementary talent: people who bring what a team is missing, not people who look like the team.

Everything is computed when the page is opened, from the live data, so it is always current without any job or
admin: a member joining or leaving, a seat's skills being edited, someone changing their profile or turning
"open to join" off all change the list the next time the lead looks. Nothing is stored except the lead's own
"not now" choices (CandidateDismiss), which keep a dismissed person off this project's list.

Ranking (largest first), using the same skill dictionary and coverage rule as every other match on the site:
  1. how many of the team's missing must-have skills the person brings
  2. how many missing nice-to-have skills they bring
  3. how well they cover the open seat they fit best (must-have share; the seat's percentage)
  4. MiniLM profile fit, only when the model is running (a tie-break, never a reason on its own)
Someone who adds nothing the team lacks is not listed, however similar their profile is.
"""
from sqlmodel import Session, select, or_
from .models import User, Role, Application, Invitation, Block, CandidateDismiss
from .matching import coverage, pct, count as cov_count
from . import skills as SK, semantic as SEM

SHOW = 5


def eligible_people(s: Session, pr, role=None):
    """Verified students who said they are open to join, minus the team, blocked pairs, the other world (demo vs real),
    and, for professor-led research, students of other universities. Yields (user, institution_id)."""
    from .invites import _same_world
    from .eligibility import project_inst
    from .academics import institution_of_factory
    acc = s.exec(select(Application.user_id).join(Role, Role.id == Application.role_id)
                 .where(Role.project_id == pr.id, Application.status == "accepted")).all()
    team = {pr.owner_id, *acc}
    blocks = s.exec(select(Block).where(or_(Block.blocker_id == pr.owner_id, Block.blocked_id == pr.owner_id))).all()
    blocked = {b.blocked_id for b in blocks} | {b.blocker_id for b in blocks}
    inst_of = institution_of_factory(s)
    only = project_inst(pr, role)
    for u in s.exec(select(User).where(User.open_to_join == True, User.verified == True, User.banned == False,
                                       User.is_admin == False, User.is_faculty == False)).all():
        if u.id in team or u.id in blocked or not _same_world(pr, u): continue
        ui = inst_of(u)
        if only is not None and ui != only: continue
        yield u, ui


def complements(s: Session, pr, gap, limit=SHOW, lang="en"):
    """People who fill the team's missing skills, best first. gap: team_info()["gap"]."""
    from .academics import institution_of_factory
    from . import departments as DEP
    missing_must, missing_nice = list(gap.get("must_missing") or []), list(gap.get("nice_missing") or [])
    if pr.status != "open" or not (missing_must or missing_nice): return []
    seats = [r for r in s.exec(select(Role).where(Role.project_id == pr.id)).all() if not r.filled and not r.advisor]
    if not seats: return []
    dismissed = set(s.exec(select(CandidateDismiss.user_id).where(CandidateDismiss.project_id == pr.id)).all())
    applied = set(s.exec(select(Application.user_id).join(Role, Role.id == Application.role_id)
                         .where(Role.project_id == pr.id, Application.status == "pending")).all())   # already under a seat, waiting for the lead
    invited = {(i.role_id, i.user_id): i for i in s.exec(select(Invitation).where(Invitation.project_id == pr.id)).all()}
    owner = s.get(User, pr.owner_id)
    lead_inst = institution_of_factory(s)(owner)
    lead_cols = DEP.colleges_of(getattr(owner, "dept_id", "") or "")
    team_have = gap.get("have") or []
    out = []
    for u, ui in eligible_people(s, pr):
        if u.id in dismissed or u.id in applied: continue
        mine = SEM.Skills(SK.tags(u.skills or ""))
        fills_must = [t for t in missing_must if t in mine]
        fills_nice = [t for t in missing_nice if t in mine]
        if not (fills_must or fills_nice): continue
        best = None
        for r in seats:   # the open seat this person fits best (invitations are per seat)
            c = coverage(u.skills, r, team_have, person=u)
            if not (c["must_have"] or c["nice_have"]): continue
            k = (c["rank"] if c["rank"] is not None else len(c["nice_have"]), c.get("fit") or 0.0)
            if best is None or k > best[0]: best = (k, r, c)
        if best is None: continue
        _, seat, c = best
        cols = DEP.colleges_of(u.dept_id or "")
        other_uni = bool(lead_inst and ui and ui != lead_inst)
        other_col = bool(lead_cols and cols and not (lead_cols & cols))
        inv = invited.get((seat.id, u.id))
        out.append(dict(u=u, seat=seat, cov=c, fills_must=fills_must, fills_nice=fills_nice,
                        pct=pct(c), count=cov_count(c, lang), other_uni=other_uni, other_col=other_col,
                        invited=inv, hours_ok=(u.hours or 0) >= (pr.hours_per_week or 0),
                        why=reasons(fills_must, fills_nice, seat, c, other_uni, lang),
                        strengths=[t for t in SK.tags(u.skills or "")][:6]))
    out.sort(key=lambda x: (-len(x["fills_must"]), -len(x["fills_nice"]),
                            -(x["cov"]["rank"] if x["cov"]["rank"] is not None else -1),
                            -(x["cov"].get("fit") or 0.0), x["u"].id))
    return out[:limit]


T = {
    "must": {"en": "Brings {x}: no one on your team has it yet", "zh": "帶來團隊目前沒有的必備技能：{x}"},
    "musts": {"en": "Brings {x}: no one on your team has them yet", "zh": "帶來團隊目前沒有的必備技能：{x}"},
    "nice": {"en": "Also adds {x} (nice to have)", "zh": "另外帶來加分技能：{x}"},
    "seat": {"en": "Fits your {seat} seat: {n} of {m} must-have skills", "zh": "適合「{seat}」職位：符合 {m} 項必備技能中的 {n} 項"},
    "uni": {"en": "From another university", "zh": "來自其他大學"},
}
def _t(k, lang, **kw): return T[k]["zh" if lang == "zh" else "en"].format(**kw)


def reasons(fills_must, fills_nice, seat, c, other_uni, lang="en"):
    """Plain sentences built only from the data above."""
    out = []
    if fills_must: out.append(_t("must" if len(fills_must) == 1 else "musts", lang, x=", ".join(fills_must)))
    if fills_nice: out.append(_t("nice", lang, x=", ".join(fills_nice)))
    if c["must"]: out.append(_t("seat", lang, seat=seat.name, n=len(c["must_have"]), m=len(c["must"])))
    if other_uni: out.append(_t("uni", lang))
    return out
