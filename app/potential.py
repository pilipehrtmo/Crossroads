"""Discover your potential: the other direction of matching. Instead of a team looking for people, a student sees
where their skills are missing right now.

A seat is shown only when the student has at least one of its must-have skills, and it ranks higher when that
skill is one the team does not have yet (the student would fill a real gap, not duplicate someone). Interests,
roles wanted, weekly hours, the seat's experience note and the project's university rule all count; skills alone
never decide. Projects the student posted, joined, applied to or was invited to, full seats, closed projects and
projects past their join-by date are left out. Competitions come from the automatic collection (scraper.py)
through the same For you rules as the home page. Computed when the page is opened, so profile changes, new
projects and closed seats show up at once; nothing is curated by hand.
"""
import unicodedata
from collections import defaultdict
from sqlmodel import Session, select
from .models import Project, Role, Application, Invitation, User, Competition
from . import skills as SK, semantic as SEM
from . import foryou as FY

T = {
    "fill": {"en": "Your {x} is a skill this team doesn't have yet", "zh": "你的「{x}」是這個團隊目前沒有的技能"},
    "fills": {"en": "Your {x} are skills this team doesn't have yet", "zh": "你的「{x}」是這個團隊目前沒有的技能"},
    "have": {"en": "Uses your {x}", "zh": "用得到你的 {x}"},
    "role": {"en": "A role you said you want", "zh": "是你想擔任的角色"},
    "interest": {"en": "Related to your interest in {x}", "zh": "和你感興趣的「{x}」相關"},
    "hours": {"en": "{n} h/week fits your {m} h/week", "zh": "每週 {n} 小時，符合你的 {m} 小時"},
    "beginner": {"en": "No prior experience required", "zh": "不需要相關經驗"},
    "years": {"en": "Asks for about {n} year(s) of experience", "zh": "希望有約 {n} 年經驗"},
    "grow": {"en": "You could grow: {x}", "zh": "你可以學到：{x}"},
    "open_all": {"en": "Open to students from every university", "zh": "開放所有大學的學生"},
    "open_mine": {"en": "Open to {x} students: yours qualifies", "zh": "限 {x} 學生：你符合資格"},
}
def _t(k, lang, **kw): return T[k]["zh" if lang == "zh" else "en"].format(**kw)


def discover(s: Session, user, lang="en", limit=12):
    """Seats where this person's skills are needed, best first: [dict(p, r, owner, fills, has, why, grow, elig, score)]."""
    if not user or user.is_faculty or not (user.skills or "").strip(): return []
    from .main import days_left
    from .eligibility import for_project, project_inst
    from .academics import inst_name
    me = FY.Me(user); mine = SEM.Skills(SK.tags(user.skills or ""))
    touched = set(s.exec(select(Role.project_id).join(Application, Application.role_id == Role.id)
                         .where(Application.user_id == user.id, Application.status != "withdrawn")).all())
    touched |= set(s.exec(select(Invitation.project_id).where(Invitation.user_id == user.id, Invitation.status.in_(["pending", "accepted"]))).all())
    world = (user.origin or "real") == "real"
    projs = [p for p in s.exec(select(Project).where(Project.status == "open")).all()
             if p.owner_id != user.id and p.id not in touched and ((p.origin or "real") == "real") == world]
    ids = [p.id for p in projs] or [-1]
    seats = defaultdict(list)
    for r in s.exec(select(Role).where(Role.project_id.in_(ids))).all(): seats[r.project_id].append(r)
    acc = defaultdict(list)
    for pid, uid in s.exec(select(Role.project_id, Application.user_id).join(Application, Application.role_id == Role.id)
                           .where(Role.project_id.in_(ids), Application.status == "accepted", Role.advisor == False)).all():
        acc[pid].append(uid)
    people = {u.id: u for u in s.exec(select(User).where(User.id.in_({p.owner_id for p in projs} | {u for v in acc.values() for u in v} or {-1}))).all()}
    from .invites import blocked
    out = []
    for p in projs:
        d = days_left(p.deadline)
        if d is not None and d < 0: continue
        open_seats = [r for r in seats[p.id] if not r.filled and not r.advisor]
        if not open_seats: continue
        if blocked(s, p.owner_id, user.id): continue
        ok, _ = for_project(s, user, p)
        if not ok: continue
        team_have = set()
        for uid in [p.owner_id] + acc[p.id]:
            team_have |= set(SK.tags(getattr(people.get(uid), "skills", "") or ""))
        team_have = SEM.Skills(team_have)
        text = " ".join([p.title, p.description or "", p.category or "", p.kind or "", (p.tags or "").replace(":", " "), p.needs or ""]).lower()
        ints = [x for x in me.interests if FY.hit(x, text)][:2]
        hours_ok = not me.hours or (p.hours_per_week or 0) <= me.hours + 1
        if not hours_ok: continue
        best = None
        for r in open_seats:
            must = SK.tags(r.skills); nice = [t for t in SK.tags(r.nice_skills or "") if t not in must]
            has = [t for t in must if t in mine]
            if not has: continue                                   # must-have skills first: nothing else makes a pick
            fills = [t for t in has if t not in team_have]          # what they'd add that the team lacks
            rw = FY._words(r.name)
            role = any(FY._words(x) & rw or FY.hit(x, r.name.lower()) for x in me.roles)
            score = 4 * len(fills) + 2 * len(has) + (2 if role else 0) + 2 * len(ints) + (1 if r.beginner else 0)
            if best is None or score > best[0]: best = (score, r, has, fills, role, must, nice)
        if best is None: continue
        score, r, has, fills, role, must, nice = best
        why = []
        if fills: why.append(_t("fill" if len(fills) == 1 else "fills", lang, x=" and ".join(fills) if len(fills) == 2 else ", ".join(fills)))
        rest = [t for t in has if t not in fills]
        if rest: why.append(_t("have", lang, x=", ".join(rest)))
        if role: why.append(_t("role", lang))
        for x in ints: why.append(_t("interest", lang, x=x))
        if me.hours and p.hours_per_week: why.append(_t("hours", lang, n=p.hours_per_week, m=me.hours))
        if r.beginner: why.append(_t("beginner", lang))
        elif r.years: why.append(_t("years", lang, n=r.years))
        grow = [t for t in must + nice if t not in mine][:3]
        only = project_inst(p, r)
        elig = _t("open_all", lang) if only is None else _t("open_mine", lang, x=inst_name(only, lang) or "one university")
        out.append(dict(p=p, r=r, owner=people.get(p.owner_id), fills=fills, has=has, why=why,
                        team=[t for t in sorted(team_have) if t not in has][:3],
                        grow=_t("grow", lang, x=", ".join(grow)) if grow else "", elig=elig, score=score, days=d,
                        need=(r.about or "").strip()))
    out.sort(key=lambda x: (-len(x["fills"]), -x["score"], x["days"] if x["days"] is not None else 9999, -x["p"].id))
    return out[:limit]


def competitions(s: Session, user, lang="en", limit=4):
    """Automatically collected competitions that fit this person (the home page's For you rule), soonest first."""
    from .opps import comp_status
    me = FY.Me(user); out = []
    for c in s.exec(select(Competition).order_by(Competition.id.desc()).limit(400)).all():
        st = comp_status(c)
        if st[0] in ("past",): continue
        ok, why = FY.competition(me, c, st[0], st[2], lang)
        if ok: out.append(dict(c=c, why=why, st=st))
    out.sort(key=lambda x: (x["st"][2] if x["st"][2] is not None else 9999))
    keep = []
    for x in out:   # two sources often list the same event under slightly different titles: show it once
        if len(keep) == limit: break
        if not any(same_event(x["c"], k["c"]) for k in keep): keep.append(x)
    return keep


def _pairs(title):
    t = "".join(ch for ch in unicodedata.normalize("NFKC", title or "").lower() if ch.isalnum())
    return {t[i:i + 2] for i in range(len(t) - 1)}
def same_event(a, b):
    """Same closing date and nearly the same title (the shorter title is mostly contained in the longer one)."""
    if (a.deadline or "") != (b.deadline or ""): return False
    x, y = _pairs(a.title), _pairs(b.title)
    return bool(x and y) and len(x & y) >= 0.9 * min(len(x), len(y))
