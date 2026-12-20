"""Cross-university collaboration map: universities as points on Taiwan, lines where Crossroads really connected them.

Only real data draws a line: real projects (not [Example] or demo ones) and real, active, non-admin accounts.
  * team     a student from university B was accepted onto a project led from university A (A != B)
  * applied  a student from B applied to a seat on a project led from A
Lines carry counts only, never names or projects, and a university's student count is shown only from 3 up, so
nobody can be picked out. The page is computed from the database when it is opened, so a new application, an
accepted seat or a completed project changes it at once; nobody draws or maintains anything.

Points: each university sits at its city (Ministry of Education directory), spread a little so neighbours don't
overlap. Kinmen is drawn in a small inset. The outline is Natural Earth (public domain) via world-atlas.
"""
import json, math, os
from collections import defaultdict
from sqlmodel import Session, select
from .models import Institution, Project, Role, Application, User

_O = json.load(open(os.path.join(os.path.dirname(__file__), "taiwan_outline.json")))
W, H = _O["W"], _O["H"]
CITY = {   # approximate centre of each city's universities (lat, lon)
    "臺北市": (25.033, 121.555), "新北市": (25.000, 121.450), "基隆市": (25.130, 121.745), "桃園市": (24.975, 121.270),
    "新竹市": (24.795, 120.990), "新竹縣": (24.830, 121.050), "苗栗縣": (24.560, 120.830), "臺中市": (24.150, 120.670),
    "彰化縣": (24.070, 120.545), "南投縣": (23.960, 120.965), "雲林縣": (23.700, 120.430), "嘉義市": (23.480, 120.450),
    "嘉義縣": (23.560, 120.470), "臺南市": (23.000, 120.230), "高雄市": (22.660, 120.330), "屏東縣": (22.670, 120.490),
    "宜蘭縣": (24.750, 121.750), "花蓮縣": (23.980, 121.600), "臺東縣": (22.760, 121.150), "澎湖縣": (23.570, 119.580),
}
INSET = {"金門縣": (44.0, 222.0)}   # drawn in the Kinmen inset box (not to scale)
MIN_SHOWN = 3


def project_xy(lat, lon):
    return ((lon - _O["L0"]) / (_O["L1"] - _O["L0"]) * W, (_O["A1"] - lat) / (_O["A1"] - _O["A0"]) * H)


def positions(insts):
    """{institution id: (x, y)}: city centre plus a small sunflower spread, stable by MOE code."""
    by_city = defaultdict(list)
    for i in sorted(insts, key=lambda i: i.moe_code): by_city[i.city].append(i)
    out = {}
    for city, items in by_city.items():
        if city in INSET: cx, cy = INSET[city]
        elif city in CITY: cx, cy = project_xy(*CITY[city])
        else: continue
        for k, i in enumerate(items):
            if k == 0: out[i.id] = (round(cx, 1), round(cy, 1)); continue
            r = 4.2 * math.sqrt(k); a = k * 2.39996
            out[i.id] = (round(cx + r * math.cos(a), 1), round(cy + r * math.sin(a), 1))
    return out


_CACHE: dict = {}
TTL = 120   # seconds: the public page is cheap to serve and at most two minutes behind


def cached(s: Session, lang="en"):
    """build(), reused for TTL seconds per language, so a burst of visitors can't make the server reread every table."""
    import time
    hit = _CACHE.get(lang)
    if hit and time.monotonic() - hit[0] < TTL: return hit[1]
    m = build(s, lang); _CACHE[lang] = (time.monotonic(), m); return m


def build(s: Session, lang="en"):
    from .academics import institution_of_factory
    insts = s.exec(select(Institution).where(Institution.active == True)).all()
    pos = positions(insts)
    inst_of = institution_of_factory(s)
    real = lambda u: u is not None and (u.origin or "real") == "real" and not u.is_admin and not u.banned
    users = {u.id: u for u in s.exec(select(User)).all() if real(u)}
    uinst = {uid: inst_of(u) for uid, u in users.items()}
    students = defaultdict(int)
    for uid, iid in uinst.items():
        if iid: students[iid] += 1
    edges = defaultdict(lambda: dict(team=0, applied=0, done=0))
    led = defaultdict(int)
    projs = [p for p in s.exec(select(Project)).all() if (p.origin or "real") == "real" and p.owner_id in users]
    pids = {p.id: p for p in projs}
    for p in projs:
        a = uinst.get(p.owner_id)
        if a: led[a] += 1
    rows = s.exec(select(Application, Role).join(Role, Role.id == Application.role_id).where(Role.project_id.in_(list(pids) or [-1]))).all()
    seen_team = set()
    for app_, r in rows:
        p = pids[r.project_id]; a = uinst.get(p.owner_id); b = uinst.get(app_.user_id)
        if app_.user_id not in users or not a or not b or a == b: continue
        key = tuple(sorted((a, b)))
        if app_.status != "withdrawn": edges[key]["applied"] += 1
        if app_.status == "accepted" and (p.id, b) not in seen_team:
            seen_team.add((p.id, b)); edges[key]["team"] += 1
            if p.status == "completed": edges[key]["done"] += 1
    nm = lambda i: (i.name_en or i.name_zh) if lang != "zh" else (i.name_zh or i.name_en)
    nodes = []
    active = {i for k in edges for i in k} | {i for i, n in students.items() if n} | set(led)
    for i in insts:
        if i.id not in pos: continue
        n = students.get(i.id, 0)
        nodes.append(dict(id=i.id, name=nm(i), city=i.city, x=pos[i.id][0], y=pos[i.id][1], on=i.id in active,
                          students=(str(n) if n >= MIN_SHOWN else ("fewer than 3" if n else "0")), projects=led.get(i.id, 0),
                          links=sum(1 for k in edges if i.id in k)))
    E = []
    for (a, b), v in edges.items():
        if a not in pos or b not in pos: continue
        (x1, y1), (x2, y2) = pos[a], pos[b]
        mx, my = (x1 + x2) / 2, (y1 + y2) / 2; dx, dy = x2 - x1, y2 - y1; L = math.hypot(dx, dy) or 1
        bend = min(60, 0.25 * L)
        cx, cy = mx - dy / L * bend, my + dx / L * bend     # a gentle curve, always bending the same way
        E.append(dict(a=a, b=b, team=v["team"], applied=v["applied"], done=v["done"],
                      d=f"M{x1},{y1} Q{cx:.1f},{cy:.1f} {x2},{y2}", w=round(1.2 + 1.6 * math.log1p(2 * v["team"] + v["applied"]), 2)))
    totals = dict(universities=len([n for n in nodes if n["on"]]), teams=sum(e["team"] for e in E), applied=sum(e["applied"] for e in E),
                  pairs=len([e for e in E if e["team"]]), done=sum(e["done"] for e in E))
    return dict(W=W, H=H, outline=_O["d"], nodes=nodes, edges=E, totals=totals, inset=bool(any(n["city"] in INSET for n in nodes)))
