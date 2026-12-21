import os, sys; sys.path.insert(0, os.path.dirname(os.path.abspath(__file__))); import common as QA
"""All server-side races in one self-contained script, on real accounts it creates itself (example and demo
accounts cannot sign in, and example projects never take applications). Run against a server started with VERIFY=1.

  1. the same student ID signs up twice at the same instant: one account
  2. five students apply to one seat at the same instant: five applications; one student applying 3x at once: one
  3. the lead accepts two applicants for a one-person seat at the same instant, 10 times: exactly one wins each time
  4. an invitation accept and an application accept for the same seat at the same instant, 10 times: one wins
"""
import re, random, threading, time, httpx
B, PW = QA.B, QA.PW
q = lambda s: QA.q(s)
R = random.randint(100000, 999999)
fails = []
def check(cond, msg):
    print(("PASS " if cond else "FAIL ") + msg)
    if not cond: fails.append(msg)
def csrf(c, path): return re.search(r'name="csrf" value="([^"]+)"', c.get(path).text)[1]
def verify_link(email):
    for _ in range(40):
        m = re.findall(re.escape(email) + r": Confirm.*?(http\S+/verify/\S+)", open(QA.log(), errors="ignore").read(), re.S)
        if m: return m[-1].replace(B, "")
        time.sleep(.25)
def signup(email, name, sid, confirm=True):
    c = httpx.Client(base_url=B, follow_redirects=True, timeout=60)
    r = c.post("/signup", data=dict(csrf=csrf(c, "/signup"), role="student", email=email, name=name, student_id=sid,
                                    degree="bachelor", password=PW, password2=PW, agree="1"))
    if confirm:
        link = verify_link(email); assert link, f"no confirmation email for {email}"; c.get(link)
    return c, r
def uid(email): return q(f'select id from "user" where email=\'{email}\'')
def letters(n): return "".join(chr(97 + int(d)) for d in str(n))

# 1) same student ID, two emails, same instant
sid, out = f"117{R}", {}
def one(i): out[i] = signup(f"race{i}{R}@example.com", f"Racer {letters(R).capitalize()} {'ab'[i]}", sid, confirm=False)[1].status_code
ts = [threading.Thread(target=one, args=(i,)) for i in range(2)]; [t.start() for t in ts]; [t.join() for t in ts]
check(q(f"select count(*) from \"user\" where student_id='{sid}'") == "1" and all(v < 500 for v in out.values()),
      "same student ID twice at once -> one account, no server error")

# accounts: one lead and five applicants
lead_email = f"lead{R}@example.com"; lead, _ = signup(lead_email, f"Lead {letters(R).capitalize()}", f"119{R}")
lid = uid(lead_email)
apps = []
for i in range(5):
    e = f"app{i}{R}@example.com"; c, _ = signup(e, f"Applicant {letters(R).capitalize()} {'abcde'[i]}", f"118{R}"[:-1] + str(i))
    apps.append((c, uid(e)))
def project(title):
    pid = q(f"insert into project (owner_id,title,description,kind,category,stage,tagline,problem,audience,solution,objectives,methodology,outcomes,progress,needs,metrics,tags,event_name,links,hours_per_week,deadline,status,origin,created) values ({lid},'{title}','Race test project','Side project','','','','','','','','','','','','','','','',4,'','open','real',now()) returning id").splitlines()[0]
    rid = q(f"insert into role (project_id,name,skills,filled,advisor,about,must,nice,years,years_in,beginner) values ({pid},'Designer','figma',false,false,'','','',0,'',false) returning id").splitlines()[0]
    return pid, rid

# 2) five apply at once; one applies three times at once
pid, rid = project(f"Apply race {R}")
def apply(c, i):
    c.post(f"/roles/{rid}/apply", data=dict(csrf=csrf(c, f"/projects/{pid}"), message=f"I would like to join, applicant {i}.", link=""))
ts = [threading.Thread(target=apply, args=(c, i)) for i, (c, _) in enumerate(apps)]; [t.start() for t in ts]; [t.join() for t in ts]
check(q(f"select count(*) from application where role_id={rid}") == "5", "five students apply at the same instant -> five applications")
pid2, rid2 = project(f"Double apply {R}")
def apply2(): apps[0][0].post(f"/roles/{rid2}/apply", data=dict(csrf=csrf(apps[0][0], f"/projects/{pid2}"), message="Applying three times at once.", link=""))
ts = [threading.Thread(target=apply2) for _ in range(3)]; [t.start() for t in ts]; [t.join() for t in ts]
check(q(f"select count(*) from application where role_id={rid2}") == "1", "one student applies 3x at the same instant -> one application")

# 3) two accepts at the same instant, 10 times
cs = [httpx.Client(base_url=B, follow_redirects=True, timeout=60) for _ in range(2)]
for c in cs: c.post("/login", data=dict(csrf=csrf(c, "/login"), email=lead_email, password=PW))
wins = []
for n in range(10):
    p, r = project(f"Accept race {R} {n}")
    a = [q(f"insert into application (role_id,user_id,message,status,at) values ({r},{apps[i][1]},'Race applicant note here','pending',now()) returning id").splitlines()[0] for i in (1, 2)]
    tok = [csrf(c, f"/projects/{p}") for c in cs]
    def go(i): cs[i].post(f"/applications/{a[i]}/accepted", data=dict(csrf=tok[i]))
    ts = [threading.Thread(target=go, args=(i,)) for i in range(2)]; [t.start() for t in ts]; [t.join() for t in ts]
    wins.append(int(q(f"select count(*) from application where role_id={r} and status='accepted'")))
check(all(w == 1 for w in wins), f"lead accepts two at once on a one-person seat, 10 times -> exactly one each time {wins}")

# 4) invitation accept vs application accept, 10 times
inv_c, inv_uid = apps[3]
wins = []
for n in range(10):
    p, r = project(f"Invite race {R} {n}")
    app = q(f"insert into application (role_id,user_id,message,status,at) values ({r},{apps[4][1]},'Race applicant note here','pending',now()) returning id").splitlines()[0]
    inv = q(f"insert into invitation (role_id,project_id,user_id,from_id,message,status,at) values ({r},{p},{inv_uid},{lid},'','pending',now()) returning id").splitlines()[0]
    t1, t2 = csrf(cs[0], f"/projects/{p}"), csrf(inv_c, "/activity")
    def acc_app(): cs[0].post(f"/applications/{app}/accepted", data=dict(csrf=t1))
    def acc_inv(): inv_c.post(f"/invitations/{inv}/accepted", data=dict(csrf=t2))
    ts = [threading.Thread(target=acc_app), threading.Thread(target=acc_inv)]; [t.start() for t in ts]; [t.join() for t in ts]
    won = int(q(f"select count(*) from application where role_id={r} and status='accepted'"))   # either path ends in one accepted application
    inv_ok = q(f"select status from invitation where id={inv}") in ("accepted", "closed")
    won = won if inv_ok else -1
    wins.append((won, q(f"select filled from role where id={r}")))
check(all(w == (1, "t") for w in wins), f"invitation accept vs application accept, 10 times -> one winner, seat filled {wins}")

log = open(QA.log(), errors="ignore").read()
check("Traceback" not in log, "no server crash in the log")
print(f"\n{7 - len(fails)}/7 passed")
sys.exit(1 if fails else 0)
