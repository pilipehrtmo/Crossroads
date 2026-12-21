import os, sys; sys.path.insert(0, os.path.dirname(os.path.abspath(__file__))); import common as QA
import sys
from playwright.sync_api import sync_playwright
B=QA.B; errs=[]; out=[]
import re, time, httpx
ADM="admin@audit.test"
def admin_cookies():
    """Sign the admin in over HTTP (creating the account on a fresh database), pass two-step, hand the cookies to the browser."""
    c=httpx.Client(base_url=B,follow_redirects=True,timeout=60)
    if QA.q(f"select count(*) from \"user\" where email='{ADM}'")=="0":
        t=re.search(r'name="csrf" value="([^"]+)"',c.get("/signup").text)[1]
        c.post("/signup",data=dict(csrf=t,role="student",email=ADM,name="Tour Admin",student_id="118000009",degree="bachelor",password=QA.PW,password2=QA.PW,agree="1"))
        for _ in range(40):
            m=re.findall(re.escape(ADM)+r": Confirm.*?(http\S+/verify/\S+)",open(QA.log(),errors="ignore").read(),re.S)
            if m: c.get(m[-1].replace(B,"")); break
            time.sleep(.25)
    t=re.search(r'name="csrf" value="([^"]+)"',c.get("/login").text)[1]; c.post("/login",data=dict(csrf=t,email=ADM,password=QA.PW))
    assert QA.admin_two_step(c, ADM), "admin two-step failed"
    return [{"name":k,"value":v,"url":B} for k,v in c.cookies.items()]
with sync_playwright() as p:
    br=p.chromium.launch()
    for lang in ("en","zh"):
      for name,size in (("desk",{"width":1280,"height":900}),("phone",{"width":390,"height":844})):
        ctx=br.new_context(viewport=size); ctx.add_cookies([{"name":"lang","value":lang,"url":B}]); pg=ctx.new_page()
        pg.on("pageerror",lambda e: errs.append(str(e)))
        ctx.add_cookies(admin_cookies())
        pg.goto(B+"/admin"); pg.wait_for_timeout(500)
        pg.click('[data-tour="admin:a_start"]'); pg.wait_for_timeout(600)
        titles=[]
        for i in range(12):
            t=pg.locator(".tour-card h3, .tour h3, [class*=tour] h3").first
            titles.append(t.inner_text() if t.count() else "?")
            if i==4: pg.screenshot(path=f"{QA.SHOTS}/at_{lang}_{name}.png")
            nb=pg.get_by_role("button",name="下一步" if lang=="zh" else "Next")
            fin=pg.get_by_role("button",name="完成" if lang=="zh" else "Finish")
            if nb.count() and nb.first.is_visible(): nb.first.click(); pg.wait_for_timeout(400)
            elif fin.count() and fin.first.is_visible(): fin.first.click(); pg.wait_for_timeout(400); titles.append("FINISHED"); break
            else: break
        # student tour must not leak to admin
        leak=pg.evaluate("Object.keys(JSON.parse(document.getElementById('tourdata').textContent).tours)")
        out.append((lang,name,len(titles),titles[0],titles[-2],titles[-1],leak))
        ctx.close()
    br.close()
for o in out: print(o)
print("errors:",errs)
