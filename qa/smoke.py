import os, sys; sys.path.insert(0, os.path.dirname(os.path.abspath(__file__))); import common as QA
import sys, re, subprocess, httpx, base64, hmac, hashlib, struct, time
def totp(sec, t=None):
    k=base64.b32decode(sec+"="*(-len(sec)%8)); h=hmac.new(k,struct.pack(">Q",int((t or time.time())//30)),hashlib.sha1).digest(); o=h[-1]&15
    return str((struct.unpack(">I",h[o:o+4])[0]&0x7FFFFFFF)%10**6).zfill(6)
B=f"http://localhost:{sys.argv[1]}"; DB=sys.argv[2]
def q(sql): return QA.q(sql, DB)
bad=[]; n=0
def _signup(email, name, sid):   # a fresh CI database has no accounts: create the two the checks sign in with
    c=httpx.Client(base_url=B,follow_redirects=True,timeout=30); tok=re.search(r'name="csrf" value="([^"]+)"',c.get("/signup").text)[1]
    c.post("/signup",data=dict(csrf=tok,role="student",email=email,name=name,student_id=sid,degree="bachelor",password="Tr0ub4dor&3xyz",password2="Tr0ub4dor&3xyz",agree="1",privacy="1"))
    lg=open(QA.log(),errors="ignore").read(); m=re.findall(r">>> EMAIL to "+re.escape(email)+r".*?(http\S+/verify/\S+)",lg,re.S)
    if m: c.get(m[-1].replace(B,""))
if q("select count(*) from \\\"user\\\" where email='admin@audit.test'")=="0": _signup("admin@audit.test","Smoke Admin","118000001")
if q("select count(*) from \\\"user\\\" where name='Test Amy'")=="0": _signup("amy.smoke@example.com","Test Amy","118000002")
q("update \"user\" set mfa_on=false, mfa_secret='', mfa_last_step=0, mfa_recovery='', mfa_fails=0, mfa_locked_until=null where email='admin@audit.test'")   # start each run from a fresh admin
pids=q("select id from project order by id").split(); oids=q("select id from opening order by id").split(); cids=q("select id from competition order by id limit 5").split()
handles=q("select handle from \\\"user\\\" order by id").split()
pages=["/","/research","/funding","/discuss","/help","/privacy","/login","/signup","/forgot","/map"]+[f"/projects/{p}" for p in pids]+[f"/openings/{o}" for o in oids]+[f"/competitions/{c}" for c in cids]+[f"/u/{h}" for h in handles]
authed=["/profile","/activity","/notifications","/matches","/discover","/admin","/admin/matching","/admin/analytics","/admin/domains","/admin/verification/exceptions","/admin/verification/profiles","/admin/verification/metrics","/projects/new","/verification","/advisor"]
for who in ("anon","amy","admin"):
    for lang in ("en","zh"):
        c=httpx.Client(base_url=B,follow_redirects=True,timeout=30,cookies={"lang":lang})
        if who!="anon":
            em=q("select email from \\\"user\\\" where name='Test Amy' limit 1") if who=="amy" else "admin@audit.test"
            tok=re.search(r'name="csrf" value="([^"]+)"',c.get("/login").text)[1]; c.post("/login",data=dict(csrf=tok,email=em,password="Tr0ub4dor&3xyz"))
            if who=="admin":   # every /admin page needs two-step sign-in: refused first, then set up (or confirmed) like a real admin
                r=c.get("/admin/verification",follow_redirects=False); n+=1
                if not (r.status_code==303 and r.headers["location"].startswith("/mfa/")): bad.append((who,lang,"admin without two-step",r.status_code))
                pg=c.get(r.headers["location"]); tok=re.search(r'name="csrf" value="([^"]+)"',pg.text)[1]
                m=re.search(r"<code>([A-Z2-7]+)</code>",pg.text)
                if m:   # a one-time setup code from the console, as on a real first deployment without MFA_SETUP_CODE
                    import os as _o
                    env=dict(_o.environ, DB_URL=f"{_o.getenv('QA_PG_URL', 'postgresql+psycopg2://postgres@127.0.0.1:5433')}/{DB}", SECRET_KEY="audit-secret")
                    out=subprocess.run([sys.executable,"scripts/mfa_admin.py","setup-code","admin@audit.test"],capture_output=True,text=True,env=env,cwd=_o.path.dirname(_o.path.dirname(_o.path.abspath(__file__)))).stdout
                    sc=re.search(r"([A-Z2-9]{4}-[A-Z2-9]{4}-[A-Z2-9]{4})",out)[1]
                    sec=m[1]; c.post("/mfa/setup",data=dict(csrf=tok,password="Tr0ub4dor&3xyz",setup_code=sc,code=totp(sec)))
                else: c.post("/mfa/verify",data=dict(csrf=tok,code=totp(sec,time.time()+30)))
                if c.get("/admin/verification",follow_redirects=False).status_code!=200: bad.append((who,lang,"two-step did not open admin",0))
        for p in pages+(authed if who!="anon" else []):
            r=c.get(p); n+=1
            if r.status_code>=500 or "Traceback" in r.text: bad.append((who,lang,p,r.status_code))
print("requests",n,"errors",bad[:10])
