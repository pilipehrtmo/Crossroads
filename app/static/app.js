(() => {
  // ---------- set up once per browser tab ----------
  const applyTheme = t => {
    const h = document.documentElement; h.dataset.theme = t;
    h.dataset.mode = t === "system" ? (matchMedia("(prefers-color-scheme: dark)").matches ? "dark" : "light") : t;
    document.cookie = "theme=" + t + "; path=/; max-age=31536000; samesite=lax";
    document.querySelectorAll("input[name=theme]").forEach(r => r.checked = r.value === t);
  };
  matchMedia("(prefers-color-scheme: dark)").addEventListener("change", () => { if (document.documentElement.dataset.theme === "system") applyTheme("system"); });
  const calm = matchMedia("(prefers-reduced-motion: reduce)").matches;

  // clicks are handled on the whole document, so they keep working after a page is swapped in
  document.addEventListener("click", e => {
    if (e.target.closest("#themetoggle,.themebtn")) applyTheme(document.documentElement.dataset.mode === "dark" ? "light" : "dark");
    const menu = document.querySelector("details.nme");   // name menu: close when clicking elsewhere
    if (menu && menu.open && !menu.contains(e.target) && !e.target.closest(".tour")) menu.open = false;   // the tutorial panel may be explaining this menu
    const nn = e.target.closest("#namenote button");      // one-time notice that full names are shown
    if (nn) { document.cookie = "namenote=1; path=/; max-age=31536000; samesite=lax"; nn.closest("#namenote").remove(); }
    const d = e.target.closest("input[type=date]");       // clicking anywhere in a date field opens the calendar
    if (d) { try { d.showPicker(); } catch (err) {} }
  });
  document.addEventListener("change", e => { if (e.target.matches("input[name=theme]")) applyTheme(e.target.value); });
  document.addEventListener("keydown", e => {
    const menu = document.querySelector("details.nme");
    if (e.key === "Escape" && menu && menu.open) { menu.open = false; menu.querySelector("summary").focus(); }
  });
  // iOS-style scrollbars: show the thin bar only while something is scrolling
  const sbTimers = new WeakMap();
  document.addEventListener("scroll", e => {
    const el = e.target === document ? document.documentElement : e.target;
    if (!el.classList) return;
    el.classList.add("sb-on"); clearTimeout(sbTimers.get(el));
    sbTimers.set(el, setTimeout(() => el.classList.remove("sb-on"), 800));
  }, { capture: true, passive: true });

  // ---------- pages load in place (htmx boost): no white flash; same-page actions keep the scroll position ----------
  let before = null;
  document.addEventListener("htmx:beforeRequest", e => {
    if (!e.detail.boosted) return;
    before = { path: location.pathname, y: scrollY, post: (e.detail.requestConfig.verb || "get") !== "get" };
    document.documentElement.classList.add("loading");
  });
  document.addEventListener("htmx:afterRequest", () => document.documentElement.classList.remove("loading"));
  document.addEventListener("htmx:beforeSwap", e => {   // show our friendly error pages (404, 429...) instead of doing nothing
    if (e.detail.xhr.status >= 400) { e.detail.shouldSwap = true; e.detail.isError = false; }
  });
  document.addEventListener("htmx:afterSettle", () => {
    if (before && before.post && location.pathname === before.path) scrollTo(0, before.y);
    before = null;
  });
  // if the network fails, fall back to a normal page load
  document.addEventListener("htmx:sendError", () => { document.documentElement.classList.remove("loading"); location.reload(); });

  // ---------- password fields: eye button to show or hide what was typed ----------
  const EYE_OPEN = '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M2 12s3.6-7 10-7 10 7 10 7-3.6 7-10 7S2 12 2 12z"/><circle cx="12" cy="12" r="3"/></svg>';
  const EYE_SHUT = '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M3 3l18 18"/><path d="M10.6 5.1A10.9 10.9 0 0 1 12 5c6.4 0 10 7 10 7a17.6 17.6 0 0 1-3.2 4.2M6.6 6.6A17.4 17.4 0 0 0 2 12s3.6 7 10 7a10 10 0 0 0 5.4-1.6"/><path d="M9.9 9.9a3 3 0 0 0 4.2 4.2"/></svg>';
  const zh = () => document.documentElement.lang.startsWith("zh");
  const eyeLabel = shown => shown ? (zh() ? "隱藏密碼" : "Hide password") : (zh() ? "顯示密碼" : "Show password");
  function addEyes(root) {
    root.querySelectorAll("input[type=password]:not([data-eye])").forEach(inp => {
      inp.dataset.eye = "1";
      const wrap = document.createElement("span"); wrap.className = "pw-wrap";
      inp.parentNode.insertBefore(wrap, inp); wrap.appendChild(inp);
      const b = document.createElement("button");
      b.type = "button"; b.className = "pw-eye"; b.innerHTML = EYE_SHUT;
      b.setAttribute("aria-pressed", "false"); b.setAttribute("aria-label", eyeLabel(false)); b.title = eyeLabel(false);
      if (inp.id) b.setAttribute("aria-controls", inp.id);
      wrap.appendChild(b);
    });
  }
  // keep focus where it is when the eye is pressed: leaving another field (e.g. the email) can show a hint that moves the
  // password field down between press and release, and then the click lands beside the eye and nothing happens
  document.addEventListener("mousedown", e => { if (e.button === 0 && e.target.closest && e.target.closest(".pw-eye")) e.preventDefault(); });
  document.addEventListener("click", e => {
    const b = e.target.closest(".pw-eye"); if (!b) return;
    const inp = b.parentNode.querySelector("input"); if (!inp) return;
    const show = inp.type === "password";
    const at = [inp.selectionStart, inp.selectionEnd];
    inp.type = show ? "text" : "password";
    b.innerHTML = show ? EYE_OPEN : EYE_SHUT;
    b.setAttribute("aria-pressed", String(show)); b.setAttribute("aria-label", eyeLabel(show)); b.title = eyeLabel(show);
    if (document.activeElement === inp) try { inp.setSelectionRange(at[0], at[1]); } catch (err) {}
  });
  // hide again before sending, so the browser's password manager still sees a password field
  document.addEventListener("submit", e => {
    e.target.querySelectorAll("input[data-eye]").forEach(inp => {
      inp.type = "password"; const b = inp.parentNode.querySelector(".pw-eye");
      if (b) { b.innerHTML = EYE_SHUT; b.setAttribute("aria-pressed", "false"); b.setAttribute("aria-label", eyeLabel(false)); b.title = eyeLabel(false); }
    });
  }, true);

  // ---------- admin page: sections that open and close (remembered on this device) ----------
  const foldKey = id => "mm-fold-" + id;
  function setFold(btn, open, instant) {
    const body = document.getElementById(btn.getAttribute("aria-controls")); if (!body) return;
    if (instant) { body.classList.add("noanim"); requestAnimationFrame(() => requestAnimationFrame(() => body.classList.remove("noanim"))); }
    btn.setAttribute("aria-expanded", String(open)); body.classList.toggle("open", open);
    if (open) body.removeAttribute("inert"); else body.setAttribute("inert", "");
  }
  document.addEventListener("click", e => {
    const jump = e.target.closest('a[href^="#"]');   // a shortcut to a closed section opens it
    if (jump) { const fb = document.querySelector(`.foldbtn[data-fold="${jump.getAttribute("href").slice(1)}"]`); if (fb && fb.getAttribute("aria-expanded") !== "true") setFold(fb, true); }
    const b = e.target.closest(".foldbtn"); if (!b) return;
    const open = b.getAttribute("aria-expanded") !== "true"; setFold(b, open);
    try { localStorage.setItem(foldKey(b.dataset.fold), open ? "1" : "0"); } catch (err) {}
  });
  const restoreFolds = root => root.querySelectorAll(".foldbtn").forEach(b => {
    let v = null; try { v = localStorage.getItem(foldKey(b.dataset.fold)); } catch (err) {}
    if (v === "1" || b.dataset.force) setFold(b, true, true);
  });

  // ---------- Save buttons on lists (competitions, funding): no page reload ----------
  // Runs in the capture phase so the site's page-loading (htmx boost) never sends the same form a second time.
  document.addEventListener("submit", async e => {
    const f = e.target.closest && e.target.closest("form.savef"); if (!f) return;
    e.preventDefault(); e.stopPropagation();
    const b = f.querySelector("button"); if (!b || b.dataset.busy) return;
    const was = b.getAttribute("aria-pressed") === "true";
    b.dataset.busy = "1"; b.setAttribute("aria-pressed", String(!was)); b.classList.remove("pop"); void b.offsetWidth; if (!was) b.classList.add("pop");   // show it at once
    try {
      const r = await fetch(f.action, { method: "POST", body: new FormData(f), headers: { "x-fetch": "1" } });
      if (r.status === 401) { location.href = "/login"; return; }
      if (!r.ok) throw 0;
      const j = await r.json(), on = !!j.saved;
      b.setAttribute("aria-pressed", String(on)); b.title = on ? b.dataset.on || "Saved" : b.dataset.off || "Save";
      const card = f.closest("[data-saved]"); if (card) card.dataset.saved = on ? "1" : "0";
      document.dispatchEvent(new CustomEvent("mm:saved", { detail: { form: f, saved: on } }));
    } catch (err) { b.setAttribute("aria-pressed", String(was)); b.classList.remove("pop"); }
    finally { delete b.dataset.busy; }
  }, true);

  // ---------- form helpers: live character counters, "Did you mean ...?" for skills and email ----------
  // The server enforces every limit; these only give quicker feedback. Suggestions are offered, never applied by themselves.
  const VD = () => { try { return JSON.parse(document.getElementById("vdata").textContent); } catch (e) { return null; } };
  const fmt = (s, o) => s.replace(/\{(\w+)\}/g, (_, k) => o[k]);
  const dist = (a, b) => {   // Damerau-Levenshtein, same as app/validate.py
    const d = Array.from({ length: a.length + 1 }, (_, i) => [i, ...Array(b.length).fill(0)]);
    for (let j = 0; j <= b.length; j++) d[0][j] = j;
    for (let i = 1; i <= a.length; i++) for (let j = 1; j <= b.length; j++) {
      d[i][j] = Math.min(d[i - 1][j] + 1, d[i][j - 1] + 1, d[i - 1][j - 1] + (a[i - 1] !== b[j - 1] ? 1 : 0));
      if (i > 1 && j > 1 && a[i - 1] === b[j - 2] && a[i - 2] === b[j - 1]) d[i][j] = Math.min(d[i][j], d[i - 2][j - 2] + 1);
    }
    return d[a.length][b.length];
  };
  const skillFix = (v, D) => {
    const k = v.trim().toLowerCase(); if (!k) return "";
    const canon = D.canon.map(c => c.toLowerCase()); if (canon.includes(k)) return "";
    if (D.typos[k]) return D.typos[k];
    if (k.length < 4) return "";
    const allow = k.length < 6 ? 1 : 2; let best = "", bd = 99;
    canon.forEach((c, i) => { const x = dist(k, c); if (x < bd || (x === bd && c < best.toLowerCase())) { bd = x; best = D.canon[i]; } });
    return bd <= allow && Math.abs(best.length - k.length) <= allow ? best : "";
  };
  const emailFix = (v, D) => {
    const m = v.trim().match(/^([^@\s]+)@([^@\s]+)$/); if (!m) return "";
    const dom = m[2].toLowerCase(); let fix = D.domain_typos[dom] || "";
    if (!fix && (D.known_domains.includes(dom) || /^[a-z0-9-]+\.nthu\.edu\.tw$/.test(dom))) return "";
    if (!fix && !/\.(edu|ac|gov)(\.[a-z]{2})?$|\.edu\.tw$/.test(dom)) {
      let bd = 99; D.domains.forEach(c => { const x = dist(dom, c); if (x < bd || (x === bd && c < fix)) { bd = x; fix = c; } });
      if (!(bd > 0 && bd <= (dom.length < 8 ? 1 : 2))) fix = "";
    }
    return fix ? m[1] + "@" + fix : "";
  };
  const splitSkills = v => { const seen = new Set(); return v.split(/[,，、;；\n]/).map(t => t.replace(/\s+/g, " ").trim()).filter(t => t && !seen.has(t.toLowerCase()) && seen.add(t.toLowerCase())); };
  const helpBox = (el, cls) => {   // one message area right after a field
    let b = el.nextElementSibling; if (b && b.classList.contains(cls)) return b;
    b = document.createElement("p"); b.className = cls + " muted fine"; b.setAttribute("aria-live", "polite"); el.after(b); return b;
  };
  function counter(el) {
    const D = VD(); if (!D) return;
    const max = +el.getAttribute("maxlength") || 0, min = +el.getAttribute("minlength") || 0, n = el.value.replace(/\r\n/g, "\n").trim().length;
    const b = helpBox(el, "ccount");
    b.textContent = fmt(D.t.count, { n, max }) + (min && n < min ? " · " + fmt(D.t.need, { min }) : "");
    b.classList.toggle("bad", (min && n > 0 && n < min) || (max && n > max)); b.classList.toggle("near", !!max && n >= max * 0.9 && n <= max);
  }
  // The full list of known skills (every spelling), fetched once when a skills field is first used.
  let SN = null, SNP = null;
  const flat = v => v.normalize("NFKC").toLowerCase().replace(/[\s_\-]+/g, " ").trim();
  const skillNames = D => SNP || (SNP = D.names ? fetch(D.names).then(r => r.ok ? r.json() : []).then(l => {
    SN = { list: l, form: new Map() }; l.forEach(g => g.slice(1).forEach(f => { if (!SN.form.has(f)) SN.form.set(f, g[0]); }));
  }).catch(() => { SNP = null; }) : Promise.resolve());
  const skillPick = (v, taken) => {   // skills that start with what is being typed: the name first, then other spellings
    const k = flat(v); if (!SN || k.length < (/^[\x00-\x7f]*$/.test(k) ? 2 : 1)) return [];
    const hit = [];
    SN.list.forEach(g => {
      if (taken.has(flat(g[0])) || flat(g[0]) === k) return;
      const n = g[1], r = SN.form.get(k) === g[0] ? 0 : SN.form.has(k) && !n.startsWith(k) ? 9 : n.startsWith(k) ? 1 : n.includes(" " + k) ? 2 : k.length > 2 || !/^[\x00-\x7f]*$/.test(k) ? (g.slice(2).some(f => f.startsWith(k)) ? 3 : 9) : 9;
      if (r < 9) hit.push([r, n.length, g[0]]);
    });
    return hit.sort((a, b) => a[0] - b[0] || a[1] - b[1]).slice(0, 5).map(h => h[2]);
  };
  const skillNear = v => {   // for a skill nobody listed: the closest known one, only when it is clearly closest
    const k = flat(v); if (!SN || k.length < 5 || !/^[a-z .+#]+$/.test(k) || SN.form.has(k)) return "";
    const max = k.length < 8 ? 1 : k.length < 12 ? 2 : 3; let bd = 9, best = new Set();
    SN.form.forEach((name, f) => { if (Math.abs(f.length - k.length) > max || f.length < 4) return; const x = dist(k, f); if (x > max || x > bd) return; if (x < bd) { bd = x; best = new Set(); } best.add(name); });
    return best.size === 1 ? [...best][0] : "";
  };
  function skillHelp(el, done) {
    const D = VD(); if (!D) return;
    if (!SN && D.names) skillNames(D).then(() => SN && skillHelp(el, done));
    const items = splitSkills(el.value), b = helpBox(el, "skillhelp"); b.replaceChildren();
    const long = items.find(t => t.length > D.max_skill_len);
    if (long) { b.append(fmt(D.t.too_long, { x: long.slice(0, 40), max: D.max_skill_len })); b.classList.add("bad"); return; }
    if (items.length > D.max_skills) { b.append(fmt(D.t.too_many, { max: D.max_skills, extra: items.length - D.max_skills })); b.classList.add("bad"); return; }
    b.classList.remove("bad");
    const typing = !done && document.activeElement === el && el.selectionStart === el.value.length && !/[,，、;；\n]\s*$/.test(el.value) ? items[items.length - 1] : "";
    const picks = typing ? skillPick(typing, new Set(items.slice(0, -1).map(flat))) : [];
    if (picks.length) {
      const s = document.createElement("span"); s.className = "sugg picks"; s.append(D.pick + " ");
      picks.forEach(f => {
        const u = document.createElement("button"); u.type = "button"; u.className = "linkbtn sm"; u.textContent = f;
        u.onclick = () => { el.value = [...items.slice(0, -1), f].join(", ") + ", "; el.focus(); el.setSelectionRange(el.value.length, el.value.length); el.dispatchEvent(new Event("input", { bubbles: true })); };
        s.append(u);
      });
      b.append(s);
    }
    items.filter(t => !(picks.length && t === typing)).map(t => [t, skillFix(t, D) || skillNear(t)]).filter(([t, f]) => f && f.toLowerCase() !== t.toLowerCase()).slice(0, 3).forEach(([t, f]) => {
      const s = document.createElement("span"); s.className = "sugg"; s.append(fmt(D.t.mean, { x: f }) + " ");
      const u = document.createElement("button"); u.type = "button"; u.className = "linkbtn sm"; u.textContent = fmt(D.t.use, { x: f });
      u.onclick = () => { el.value = splitSkills(el.value).map(x => x.toLowerCase() === t.toLowerCase() ? f : x).join(", "); el.dispatchEvent(new Event("input", { bubbles: true })); el.focus(); };
      s.append(u); b.append(s);
    });
  }
  function emailHelp(el) {
    const D = VD(); if (!D) return;
    const b = helpBox(el, "emailhelp"), fix = el.value && el.dataset.kept !== el.value ? emailFix(el.value, D) : "";
    b.replaceChildren(); b.hidden = !fix; if (!fix) return;
    b.append(fmt(D.t.mean, { x: fix }) + " ");
    const use = document.createElement("button"); use.type = "button"; use.className = "linkbtn sm"; use.textContent = D.t.use_email;
    use.onclick = () => { el.value = fix; b.hidden = true; el.focus(); };
    const keep = document.createElement("button"); keep.type = "button"; keep.className = "linkbtn sm"; keep.textContent = D.t.keep;
    keep.onclick = () => { el.dataset.kept = el.value; b.hidden = true; };
    b.append(use, " · ", keep);
  }
  // Pressing a suggestion must not take the focus from the field: its "change" event would redraw the buttons before the click lands.
  document.addEventListener("mousedown", e => { if (e.target.closest && e.target.closest(".skillhelp button, .emailhelp button")) e.preventDefault(); });
  document.addEventListener("input", e => {
    const el = e.target; if (!el.matches) return;
    if (el.matches("[data-counter]")) counter(el);
    if (el.matches("[data-skills]")) { clearTimeout(el._sk); el._sk = setTimeout(() => skillHelp(el), 250); }
    if (el.matches("input[data-suggest-email]")) { const b = el.nextElementSibling; if (b && b.classList.contains("emailhelp")) b.hidden = true; }
  });
  document.addEventListener("focusout", e => {
    const el = e.target; if (!el.matches) return;
    if (el.matches("input[data-suggest-email]")) emailHelp(el);
    if (el.matches("[data-skills]")) skillHelp(el);
  });

  // ---------- set up each page: first load and every page swapped in ----------
  function setup(root) {
    root.querySelectorAll("[data-counter]").forEach(counter);
    addEyes(root); restoreFolds(root);
    // content is visible as soon as it loads: no scroll reveal and no card tilt
    if (calm) return;
    root.querySelectorAll("[data-count]:not([data-counted])").forEach(el => {
      el.dataset.counted = "1"; const n = +el.dataset.count, t0 = performance.now();
      (function tick(t) { const p = Math.min((t - t0) / 900, 1); el.textContent = Math.round(n * (1 - Math.pow(1 - p, 3))); if (p < 1) requestAnimationFrame(tick); })(t0);
    });
  }
  setup(document);
  document.addEventListener("htmx:load", e => setup(e.detail.elt.querySelectorAll ? e.detail.elt : document));
})();
// research files: say right away when a file is too big, before a 25 MB upload is wasted
document.addEventListener("change", e => {
  const f = e.target; if (!f.matches || !f.matches("input[type=file][data-max]")) return;
  const box = f.closest(".filepick"), file0 = f.files && f.files[0];
  if (box) { box.classList.toggle("has", !!file0); const n = box.querySelector(".fp-n"); if (n) { n.dataset.empty = n.dataset.empty || n.textContent; n.textContent = file0 ? file0.name + " · " + (file0.size / 1048576).toFixed(1) + " MB" : n.dataset.empty; } }
  const out = f.form && f.form.querySelector(".fsize"), file = f.files && f.files[0]; if (!out) return;
  const big = file && file.size > +f.dataset.max;
  out.hidden = !file || (box && !big); out.classList.toggle("bad", !!big); if (box) box.classList.toggle("bad", !!big);
  if (file) out.textContent = big ? (f.dataset.toobig || "This file is over 25 MB. Choose a smaller one.") : file.name + " · " + (file.size / 1048576).toFixed(1) + " MB";
  f.setCustomValidity(big ? (f.dataset.toobig || "This file is over 25 MB.") : "");
});

/* Department picker: show the IBP track or the "Other" box only for those choices. */
(function () {
  function sync(sel) {
    const box = sel.closest("[data-deptpick]"); if (!box) return;
    box.querySelectorAll(".dsub").forEach(d => {
      const on = d.dataset.for === sel.value; d.hidden = !on;
      const f = d.querySelector("select, input"); if (f) f.required = on;
    });
  }
  document.addEventListener("change", e => { if (e.target.matches && e.target.matches("[data-deptpick] select[name=dept_sel]")) sync(e.target); });
  const all = () => document.querySelectorAll("[data-deptpick] select[name=dept_sel]").forEach(sync);
  document.addEventListener("DOMContentLoaded", all); document.addEventListener("htmx:afterSettle", all); all();
})();

/* Department picker search: type to filter the long list, in English or Chinese, by course code (CS) or short
   name (資工). The real <select> stays the form field, so everything else (IBP track, Other, CV fill) still works;
   without JavaScript the plain dropdown is shown. Own-name matches come first, then matches on the college name. */
(function () {
  const norm = s => (s || "").toLowerCase().normalize("NFKC").replace(/[\s\-–·.,:()（）、&/]+/g, " ").trim();
  function enhance(box) {
    const sel = box.querySelector("select[name=dept_sel]"), wrap = box.querySelector(".dq");
    if (!sel || !wrap || box.dataset.dq) return;
    box.dataset.dq = "1";
    const inp = wrap.querySelector(".dqi"), list = wrap.querySelector(".dql"), live = wrap.querySelector("[data-n]");
    const word = (wrap.querySelector("[data-results]") || {}).textContent || "results";
    const items = [];
    sel.querySelectorAll("option").forEach(o => {
      if (!o.value) return;
      const og = o.parentElement.tagName === "OPTGROUP" ? o.parentElement : null;
      const g = og ? og.label + (og.dataset.alt ? " · " + og.dataset.alt : "") : "";
      items.push({ v: o.value, l: o.textContent, alt: o.dataset.alt || "", g, own: norm(o.textContent + " " + (o.dataset.alt || "") + " " + (o.dataset.s || "")), grp: norm(g) });
    });
    sel.classList.add("vh"); sel.tabIndex = -1; sel.setAttribute("aria-hidden", "true"); wrap.hidden = false;
    const lab = box.querySelector("label[for=dsel]"); if (lab) lab.htmlFor = inp.id;
    let shown = [], act = -1;
    const showCur = () => { const o = sel.selectedOptions[0]; inp.value = o && o.value ? o.textContent + (o.dataset.alt ? " · " + o.dataset.alt : "") : ""; };
    function render(q) {
      const t = norm(q).split(" ").filter(Boolean);
      if (!t.length) shown = items.slice();
      else {
        const a = [], c = [], b = [];   // departments named by the search, then "college only" options, then college-name matches
        items.forEach(it => {
          if (t.every(w => it.own.includes(w))) (it.v.startsWith("c:") ? c : a).push(it);
          else if (t.every(w => it.own.includes(w) || it.grp.includes(w))) b.push(it);
        });
        shown = a.concat(c, b);
        const other = items.find(x => x.v === "other");
        if (other && !shown.includes(other)) shown.push(other);   // "Other / not listed" is always one tap away
      }
      list.textContent = "";
      const frag = document.createDocumentFragment();
      if (t.length && shown.length === 1 && shown[0].v === "other") {
        const e = document.createElement("p"); e.className = "dqe"; e.textContent = list.dataset.empty; frag.appendChild(e);
      }
      let lastG = null;
      shown.forEach((it, i) => {
        if (it.g !== lastG) { lastG = it.g; const h = document.createElement("div"); h.className = "dqg"; h.setAttribute("role", "presentation"); h.textContent = it.g; frag.appendChild(h); }
        const d = document.createElement("div"); d.className = "dqo"; d.id = inp.id + "-o" + i; d.setAttribute("role", "option"); d.dataset.i = i;
        if (it.alt) {   // both names, the page's language first, like the other universities' department list
          const a = document.createElement("span"); a.className = "dqz"; a.textContent = it.l; d.appendChild(a);
          const b = document.createElement("span"); b.className = "dqe"; b.lang = document.documentElement.lang && document.documentElement.lang.startsWith("zh") ? "en" : "zh-Hant"; b.textContent = it.alt; d.appendChild(b);
        } else d.textContent = it.l;
        d.setAttribute("aria-selected", it.v === sel.value ? "true" : "false"); frag.appendChild(d);
      });
      list.appendChild(frag);
      live.textContent = t.length ? shown.length + " " + word : "";
      move(t.length ? 0 : Math.max(0, shown.findIndex(x => x.v === sel.value)), !t.length);
    }
    function move(i, center) {
      const opts = list.querySelectorAll(".dqo"); opts.forEach(o => o.classList.remove("on"));
      if (!opts.length) { act = -1; inp.removeAttribute("aria-activedescendant"); return; }
      act = (i + opts.length) % opts.length; const o = opts[act]; o.classList.add("on");
      inp.setAttribute("aria-activedescendant", o.id);
      if (center) list.scrollTop = Math.max(0, o.offsetTop - list.clientHeight / 2); else o.scrollIntoView({ block: "nearest" });
    }
    function open(q) { list.hidden = false; inp.setAttribute("aria-expanded", "true"); render(q); }
    function close() { list.hidden = true; inp.setAttribute("aria-expanded", "false"); inp.removeAttribute("aria-activedescendant"); live.textContent = ""; showCur(); }
    function pick(i) { const it = shown[i]; if (!it) return; sel.value = it.v; sel.dispatchEvent(new Event("change", { bubbles: true })); close(); }
    inp.addEventListener("focus", () => { inp.select(); open(""); });
    inp.addEventListener("click", () => { if (list.hidden) { inp.select(); open(""); } });   // typing then replaces the shown name
    inp.addEventListener("input", () => open(inp.value));
    inp.addEventListener("keydown", e => {
      if (e.key === "ArrowDown") { e.preventDefault(); if (list.hidden) open(""); else move(act + 1); }
      else if (e.key === "ArrowUp") { e.preventDefault(); if (!list.hidden) move(act - 1); }
      else if (e.key === "Enter") { if (!list.hidden && act >= 0) { e.preventDefault(); pick(act); } }
      else if (e.key === "Escape") { if (!list.hidden) { e.preventDefault(); close(); } }
      else if (e.key === "Tab") { if (!list.hidden) close(); }
    });
    list.addEventListener("mousedown", e => e.preventDefault());   // keep the focus in the box while choosing
    list.addEventListener("click", e => { const o = e.target.closest(".dqo"); if (o) pick(+o.dataset.i); });
    inp.addEventListener("blur", () => setTimeout(() => { if (document.activeElement !== inp && !list.hidden) close(); }, 0));
    sel.addEventListener("change", showCur);   // CV fill and the server's choice update the box too
    showCur();
  }
  const all = () => document.querySelectorAll("[data-deptpick]").forEach(enhance);
  document.addEventListener("DOMContentLoaded", all); document.addEventListener("htmx:afterSettle", all); all();
})();

/* "For you" tag and verification badges: tap or click to show why (phones have no hover); the card link underneath is not followed. */
(function () {
  const closeAll = except => document.querySelectorAll(".fytag.open, .vtip.open").forEach(t => { if (t !== except) { t.classList.remove("open"); t.setAttribute("aria-expanded", "false"); } });
  document.addEventListener("click", e => {
    const t = e.target.closest && e.target.closest(".fytag, .vtip");
    if (!t) { closeAll(null); return; }
    e.preventDefault(); e.stopPropagation();
    const on = !t.classList.contains("open"); closeAll(t);
    t.classList.toggle("open", on); t.setAttribute("aria-expanded", on ? "true" : "false");
  }, true);
  document.addEventListener("keydown", e => {
    if (e.key === "Escape") closeAll(null);
    if ((e.key === "Enter" || e.key === " ") && e.target.classList && (e.target.classList.contains("fytag") || e.target.classList.contains("vtip"))) { e.preventDefault(); e.target.click(); }
  });
})();

/* University and department search (sign-up, profile, admin). The <select> / text box underneath stays the real form
   field, so the page works without JavaScript. Matching: Chinese or English, any case, 台/臺 treated alike, partial
   words, the school's own short form (from its web domain, e.g. NTU), and small typos in English words. */
(function () {
  const ZH = { "台": "臺", "湾": "灣", "学": "學", "国": "國", "大": "大" };
  const norm = s => (s || "").normalize("NFKC").toLowerCase().replace(/[台湾学国]/g, c => ZH[c] || c)
    .replace(/[\s\-–—·.,:;()（）、&/'’"]+/g, " ").trim();
  const toks = q => norm(q).split(" ").filter(Boolean);
  function near(a, b) {   // edit distance <= 1 (or 2 for long words): "tsinghua" ~ "tsing hua", "chengkung" ~ ...
    if (Math.abs(a.length - b.length) > 2) return false;
    const m = a.length, n = b.length, lim = Math.max(m, n) >= 8 ? 2 : 1; let prev = Array.from({ length: n + 1 }, (_, j) => j);
    for (let i = 1; i <= m; i++) { const cur = [i]; let best = i;
      for (let j = 1; j <= n; j++) { cur[j] = Math.min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (a[i - 1] === b[j - 1] ? 0 : 1)); best = Math.min(best, cur[j]); }
      if (best > lim) return false; prev = cur; }
    return prev[n] <= lim;
  }
  function score(it, t, raw) {   // 0 = no match
    if (!t.length) return 1;
    const q = norm(raw), qs = q.replace(/ /g, "");
    if (it.ab && it.ab.split(" ").includes(qs)) return 1000;   // exact short form: NTU -> National Taiwan University
    let s = 0;
    if (it.zh && it.zhn.startsWith(qs)) s += 300; else if (it.zh && it.zhn.includes(qs)) s += 220;
    if (it.enn && it.enn.startsWith(q)) s += 260;
    if (it.ab && it.ab.split(" ").some(a => a.startsWith(qs))) s += 240;
    let all = true, fz = 0;
    for (const w of t) {
      if (it.hay.includes(w)) { s += it.words.some(x => x.startsWith(w)) ? 40 : 20; continue; }
      if (w.length >= 3 && it.cmp.includes(w)) { s += 15; continue; }
      if (w.length >= 4 && it.words.some(x => near(w, x) || (x.length > w.length && near(w, x.slice(0, w.length))))) { fz++; continue; }
      all = false; break;
    }
    if (!all) return s >= 220 ? s : 0;
    return s + 10 - fz;
  }
  function prep(it) {
    it.zhn = norm(it.zh).replace(/ /g, ""); it.enn = norm(it.en); it.ab = norm(it.ab || "");
    it.hay = [it.zhn, it.enn, it.ab, norm(it.extra || "")].join(" "); it.words = it.hay.split(" ").filter(Boolean);
    it.cmp = it.hay.replace(/ /g, "");   // "tsinghua" finds "Tsing Hua", "chengkung" finds "Cheng Kung"
    return it;
  }

  /* one listbox engine for both pickers */
  function Combo(inp, list, live, opts) {
    let shown = [], act = -1;
    const word = opts.word || "results";
    function draw(items, q, extra) {
      shown = items; list.textContent = "";
      const frag = document.createDocumentFragment(); let lastG = null;
      if (!items.length && !extra) { const e = document.createElement("p"); e.className = "dqe"; e.textContent = list.dataset.empty; frag.appendChild(e); }
      items.forEach((it, i) => {
        if (opts.group && it.g !== lastG && it.g) { lastG = it.g; const h = document.createElement("div"); h.className = "dqg"; h.setAttribute("role", "presentation"); h.textContent = it.g; frag.appendChild(h); }
        const d = document.createElement("div"); d.className = "dqo cbo"; d.id = inp.id + "-o" + i; d.setAttribute("role", "option"); d.dataset.i = i;
        d.setAttribute("aria-selected", it.v === opts.value() ? "true" : "false");
        const a = document.createElement("span"); a.className = "cbz"; a.textContent = it.zh || it.en; d.appendChild(a);
        if (it.tag) { const k = document.createElement("span"); k.className = "cbk"; k.textContent = it.tag; d.appendChild(k); }
        if (it.zh && it.en) { const b = document.createElement("span"); b.className = "cbe"; b.lang = "en"; b.textContent = it.en;
          if (it.tr && opts.tr) { const h = document.createElement("span"); h.className = "cbtr"; h.textContent = " (" + opts.tr + ")"; b.appendChild(h); }   // our translation, not the school's own name
          d.appendChild(b); }
        frag.appendChild(d);
      });
      if (extra) { const d = document.createElement("div"); d.className = "dqo cbo cbtyped"; d.id = inp.id + "-ot"; d.setAttribute("role", "option"); d.dataset.i = "t";
        d.textContent = extra; frag.appendChild(d); }
      list.appendChild(frag);
      live.textContent = q ? items.length + " " + word : "";
      const sel = items.findIndex(x => x.v === opts.value());
      move(q ? 0 : Math.max(0, sel), !q);
    }
    function move(i, center) {
      const o = list.querySelectorAll(".cbo"); o.forEach(x => x.classList.remove("on"));
      if (!o.length) { act = -1; inp.removeAttribute("aria-activedescendant"); return; }
      act = (i + o.length) % o.length; o[act].classList.add("on"); inp.setAttribute("aria-activedescendant", o[act].id);
      if (center) list.scrollTop = Math.max(0, o[act].offsetTop - list.clientHeight / 2); else o[act].scrollIntoView({ block: "nearest" });
    }
    const isOpen = () => !list.hidden;
    function open() { list.hidden = false; inp.setAttribute("aria-expanded", "true"); }
    function close() { list.hidden = true; inp.setAttribute("aria-expanded", "false"); inp.removeAttribute("aria-activedescendant"); live.textContent = ""; }
    function pickAct() { const o = list.querySelectorAll(".cbo")[act]; if (o) opts.pick(o.dataset.i === "t" ? "t" : shown[+o.dataset.i]); }
    inp.addEventListener("keydown", e => {
      if (e.key === "ArrowDown") { e.preventDefault(); if (!isOpen()) opts.refresh(true); else move(act + 1); }
      else if (e.key === "ArrowUp") { e.preventDefault(); if (isOpen()) move(act - 1); }
      else if (e.key === "Enter") { if (isOpen() && act >= 0) { e.preventDefault(); pickAct(); } }
      else if (e.key === "Escape") { if (isOpen()) { e.preventDefault(); opts.cancel(); } }
      else if (e.key === "Tab") { if (isOpen()) opts.cancel(true); }
    });
    list.addEventListener("mousedown", e => e.preventDefault());
    list.addEventListener("click", e => { const o = e.target.closest(".cbo"); if (o) opts.pick(o.dataset.i === "t" ? "t" : shown[+o.dataset.i]); });
    inp.addEventListener("blur", () => setTimeout(() => { if (document.activeElement !== inp && isOpen()) opts.cancel(true); }, 0));
    return { draw, open, close, isOpen };
  }

  /* university: enhances <select name=institution> */
  function school(box) {
    if (box.dataset.cb) return; box.dataset.cb = "1";
    const sel = box.querySelector("select"), wrap = box.querySelector(".cbw"), inp = wrap.querySelector(".cbi"), list = wrap.querySelector(".cbl"),
      live = wrap.querySelector("[data-n]"), clr = wrap.querySelector(".cbx"), lab = box.querySelector("label");
    const zhUI = document.documentElement.lang && document.documentElement.lang.startsWith("zh");
    const items = [...sel.options].filter(o => o.value).map(o => prep({ v: o.value, zh: o.dataset.zh || o.textContent, en: o.dataset.en || "", ab: o.dataset.a || "" }));
    items.forEach(it => { if (it.ab) it.tag = it.ab.toUpperCase(); });
    sel.classList.add("vh"); sel.tabIndex = -1; sel.setAttribute("aria-hidden", "true"); wrap.hidden = false; if (lab) lab.htmlFor = inp.id;
    const label = it => it ? (zhUI || !it.en ? it.zh + (it.en ? " · " + it.en : "") : it.en + " · " + it.zh) : "";
    const cur = () => items.find(x => x.v === sel.value);
    const showCur = () => { inp.value = label(cur()); clr.hidden = !sel.value; };
    let c;
    function refresh(all) {
      const q = all ? "" : inp.value, t = toks(q);
      let res = items;
      if (t.length) res = items.map(it => [score(it, t, q), it]).filter(x => x[0] > 0).sort((a, b) => b[0] - a[0] || a[1].v.localeCompare(b[1].v)).map(x => x[1]);
      c.open(); c.draw(res, t.length ? q : "");
    }
    c = Combo(inp, list, live, {
      word: (wrap.querySelector("[data-results]") || {}).textContent, value: () => sel.value, refresh,
      pick: it => { if (!it || it === "t") return; const ch = sel.value !== it.v; sel.value = it.v; c.close(); showCur(); if (ch) sel.dispatchEvent(new Event("change", { bubbles: true })); },
      cancel: () => { c.close(); showCur(); },
    });
    inp.addEventListener("focus", () => { inp.select(); refresh(true); });
    inp.addEventListener("click", () => { if (!c.isOpen()) { inp.select(); refresh(true); } });
    inp.addEventListener("input", () => { clr.hidden = !inp.value; refresh(false); });
    clr.addEventListener("click", () => { sel.value = ""; if (![...sel.options].some(o => o.value === "")) { const o = new Option("", ""); sel.add(o, 0); sel.value = ""; }
      sel.dispatchEvent(new Event("change", { bubbles: true })); inp.value = ""; clr.hidden = true; inp.focus(); });
    sel.addEventListener("change", showCur);
    showCur();
  }

  /* department: a text box (the typed fallback) + a hidden official key, list loaded for the chosen school only */
  const cache = {};
  function unit(box) {
    if (box.dataset.cb) return; box.dataset.cb = "1";
    const key = box.querySelector("[data-key]"), wrap = box.querySelector(".cbw"), inp = wrap.querySelector(".cbi"), list = wrap.querySelector(".cbl"),
      live = wrap.querySelector("[data-n]"), clr = wrap.querySelector(".cbx"), st = box.querySelector("[data-state]");
    const L = n => (box.querySelector("[data-l-" + n + "]") || {}).textContent || "";
    const K = k => (box.querySelector("[data-k-" + k + "]") || {}).textContent || "";
    const zhUI = document.documentElement.lang && document.documentElement.lang.startsWith("zh");
    inp.setAttribute("role", "combobox"); inp.setAttribute("aria-autocomplete", "list"); inp.setAttribute("aria-expanded", "false"); inp.setAttribute("aria-controls", list.id);
    let items = [], inst = box.dataset.inst || "", loading = false, picked = key.value;
    const label = it => zhUI || !it.en ? it.zh + (it.en ? " · " + it.en : "") : it.en + " · " + it.zh;
    function state() {
      clr.hidden = !inp.value;
      if (loading) { st.textContent = L("loading"); st.className = "cbstate fine muted"; return; }
      if (key.value) { st.textContent = "✓ " + L("official"); st.className = "cbstate fine ok"; }
      else if (inp.value.trim().length >= 2) { st.textContent = items.length ? L("own") : L(inst ? "none" : "own"); st.className = "cbstate fine muted"; }
      else { st.textContent = inst && !items.length && !loading ? L("none") : ""; st.className = "cbstate fine muted"; }
    }
    async function load(code) {
      inst = code; items = []; if (!code || code === "0002") { state(); return; }   // NTHU: its own reviewed department picker
      if (cache[code]) { items = cache[code]; state(); return; }
      loading = true; state();
      try {
        const r = await fetch("/api/units/" + encodeURIComponent(code) + "?v=" + encodeURIComponent(document.documentElement.dataset.uv || ""), { headers: { "Accept": "application/json" }, credentials: "same-origin" });
        const j = r.ok ? await r.json() : { units: [] };
        if (inst !== code) return;   // the school changed while this was loading
        items = cache[code] = (j.units || []).map(u => prep({ v: u.k, zh: u.zh, en: u.en, tr: !!u.tr, g: u.col + (u.col_en ? " · " + u.col_en : ""), extra: u.col, tag: K(u.kind) }));
        loading = false; state();
        if (key.value && !items.some(x => x.v === key.value)) { key.value = ""; state(); }   // never keep a key from another school
      } catch (e) { loading = false; items = []; st.textContent = L("fail"); st.className = "cbstate fine warn"; }
    }
    let c;
    function refresh(all) {
      if (!items.length) { c.close(); state(); return; }
      const q = all || key.value ? "" : inp.value, t = toks(q);
      let res = items;
      if (t.length) res = items.map(it => [score(it, t, q), it]).filter(x => x[0] > 0).sort((a, b) => b[0] - a[0]).map(x => x[1]);
      const typed = t.length && inp.value.trim().length >= 2 && !res.some(x => norm(x.zh) === norm(inp.value) || norm(x.en) === norm(inp.value)) ? L("typed") + ": “" + inp.value.trim() + "”" : "";
      c.open(); c.draw(res.slice(0, 200), t.length ? q : "", typed);
    }
    c = Combo(inp, list, live, {
      word: (wrap.querySelector("[data-results]") || {}).textContent, group: true, value: () => key.value, refresh, tr: zhUI ? "" : L("translation"),
      pick: it => { if (it === "t") { key.value = ""; } else { key.value = it.v; inp.value = label(it); } picked = key.value; c.close(); state(); },
      cancel: () => { c.close(); state(); },
    });
    inp.addEventListener("focus", () => { if (key.value) inp.select(); refresh(true); });
    inp.addEventListener("input", () => { if (key.value) key.value = ""; refresh(false); state(); });   // editing the name makes it a typed one
    clr.addEventListener("click", () => { key.value = ""; inp.value = ""; state(); inp.focus(); });
    box.addEventListener("unitpick:school", e => { if (e.detail !== inst) { key.value = ""; inp.value = ""; } load(e.detail); });
    load(inst); state();
  }
  function all() {
    document.querySelectorAll("[data-schoolpick]").forEach(school);
    document.querySelectorAll("[data-unitpick]").forEach(unit);
  }
  /* the department list follows the university chosen in the same form */
  document.addEventListener("change", e => {
    if (!e.target.matches || !e.target.matches("[data-schoolpick] select")) return;
    const f = e.target.form; if (!f) return;
    f.querySelectorAll("[data-unitpick]").forEach(b => b.dispatchEvent(new CustomEvent("unitpick:school", { detail: e.target.value })));
  });
  document.addEventListener("DOMContentLoaded", all); document.addEventListener("htmx:afterSettle", all); all();
})();

/* Share: copy a link, and draw a 1080x1920 story image of a project in the browser (share.py) */
async function storyBlob(src){
  const W=1080,H=1920,M=90,cv=document.createElement("canvas");cv.width=W;cv.height=H;const x=cv.getContext("2d");
  const g=x.createLinearGradient(0,0,W,H);g.addColorStop(0,"#4a2170");g.addColorStop(1,"#7a3fb0");x.fillStyle=g;x.fillRect(0,0,W,H);
  const glow=x.createRadialGradient(W*.85,H*.12,0,W*.85,H*.12,700);glow.addColorStop(0,"rgba(242,195,107,.22)");glow.addColorStop(1,"rgba(242,195,107,0)");x.fillStyle=glow;x.fillRect(0,0,W,H);
  const font=(w,s)=>`${w} ${s}px "Instrument Sans","Bricolage Grotesque",system-ui,"PingFang TC","Noto Sans TC","Microsoft JhengHei",sans-serif`;
  const rr=(X,Y,w,h,r)=>{x.beginPath();x.roundRect?x.roundRect(X,Y,w,h,r):x.rect(X,Y,w,h)};
  const wrap=(t,max,f)=>{x.font=f;const out=[];let line="";for(const ch of (String(t).match(/[\u3000-\u9fff\uff00-\uffef]|[^\s\u3000-\u9fff\uff00-\uffef]+\s*|\s+/g)||[])){const tr=line+ch;if(x.measureText(tr.trim()).width>max&&line.trim()){out.push(line.trim());line=ch.trimStart()}else line=tr}if(line.trim())out.push(line.trim());return out};
  const clip=(ls,n,f)=>{if(ls.length<=n)return ls;const o=ls.slice(0,n);x.font=f;let l=o[n-1];while(l&&x.measureText(l+"…").width>W-2*M)l=l.slice(0,-1);o[n-1]=l.replace(/\s+$/,"")+"…";return o};
  const d=src.dataset,max=W-2*M,seats=(d.seats||"").split("|").filter(Boolean);
  /* header */
  x.fillStyle="#f2c36b";rr(M,140,72,72,20);x.fill();x.fillStyle="#fff";x.font=font("800",64);x.fillText("Crossroads",M+96,200);
  /* body: measured first, then centred between the header and the QR block */
  let ts=92,title=wrap(d.title||"",max,font("700",ts));if(title.length>3){ts=76;title=wrap(d.title||"",max,font("700",ts))}title=clip(title,4,font("700",ts));
  const sum=clip(wrap(d.summary||"",max,font("500",40)),5,font("500",40));
  const blocks=[];let h=0;const add=(hh,fn)=>{blocks.push([h,fn]);h+=hh};
  add(64,y=>{x.fillStyle="#f2c36b";x.font=font("700",40);x.fillText([d.kind,d.hours].filter(Boolean).join("  ·  "),M,y+44)});
  add(title.length*ts*1.18+20,y=>{x.fillStyle="#fff";x.font=font("700",ts);title.forEach((l,k)=>x.fillText(l,M,y+ts+k*ts*1.18))});
  if(sum.length)add(sum.length*56+30,y=>{x.fillStyle="#ece2f7";x.font=font("500",40);sum.forEach((l,k)=>x.fillText(l,M,y+40+k*56))});
  if(d.by)add(76,y=>{x.fillStyle="#c79bf2";x.font=font("600",36);x.fillText(clip(wrap(d.by,max,font("600",36)),1,font("600",36))[0]||"",M,y+44)});
  if(seats.length){add(70,y=>{x.fillStyle="#ece2f7";x.font=font("700",38);x.fillText(d.open,M,y+50)});
   seats.forEach(s=>add(104,y=>{x.font=font("600",44);const t=clip(wrap(s,max-64,font("600",44)),1,font("600",44))[0]||s;const w=Math.min(max,x.measureText(t).width+64);x.fillStyle="rgba(255,255,255,.14)";rr(M,y+10,w,84,42);x.fill();x.fillStyle="#fff";x.fillText(t,M+32,y+68)}))}
  if(d.days!=="")add(96,y=>{x.fillStyle="#f2c36b";x.font=font("700",48);x.fillText(d.days+" "+d.left,M,y+70)});
  const top=300,bottom=1380,y0=top+Math.max(0,(bottom-top-h)/2.4);
  blocks.forEach(([o,fn])=>fn(y0+o));
  /* QR and call to action; the link wraps instead of running off the edge */
  const img=new Image();img.src=d.qr;await img.decode();
  x.fillStyle="#fff";rr(M,1450,360,360,28);x.fill();x.drawImage(img,M+20,1470,320,320);
  const cx=M+360+48,cw=W-cx-M;x.fillStyle="#fff";x.font=font("700",50);const cta=wrap(d.cta,cw,font("700",50));cta.forEach((l,k)=>x.fillText(l,cx,1570+k*62));
  const u=(d.url||"").replace(/^https?:\/\//,""),cut=u.indexOf("/"),parts=cut>0?[u.slice(0,cut),u.slice(cut)]:[u];
  x.fillStyle="#c79bf2";let us=34;x.font=font("500",us);while(us>22&&Math.max(...parts.map(p=>x.measureText(p).width))>cw){us-=2;x.font=font("500",us)}
  parts.forEach((p,k)=>x.fillText(p,cx,1570+cta.length*62+14+k*(us+10)));
  return await new Promise(r=>cv.toBlob(r,"image/png"));
}
function shareMsg(t){const m=document.getElementById("shmsg");if(m){m.textContent=t;clearTimeout(m._t);m._t=setTimeout(()=>m.textContent="",6000)}}
function saveBlob(blob,name){const a=document.createElement("a");a.href=URL.createObjectURL(blob);a.download=name;document.body.appendChild(a);a.click();setTimeout(()=>{URL.revokeObjectURL(a.href);a.remove()},1500)}
/* LINE and WhatsApp: the story picture, a ready message and the link together.
   Phone: the share sheet gets the picture and the message at once (pick LINE or WhatsApp there).
   Computer: the chat opens with the message filled in, and the picture is copied so it can be pasted (Ctrl+V). */
document.addEventListener("click",async e=>{
 const a=e.target.closest("a[data-send]");if(!a)return;
 const src=document.getElementById("storydata");if(!src)return;
 const probe=new File([""],"a.png",{type:"image/png"});
 const phone=!!(navigator.canShare&&navigator.canShare({files:[probe]})&&matchMedia("(pointer:coarse)").matches);
 e.preventDefault();
 const win=phone?null:window.open("about:blank","_blank");   // opened now, inside the click, so pop-up blockers allow it
 try{
  const blob=await storyBlob(src),file=new File([blob],"crossroads-project.png",{type:"image/png"});
  if(phone){try{await navigator.share({files:[file],text:src.dataset.msg});shareMsg(src.dataset.pick)}catch(_){}return}
  let copied=false;
  try{if(window.ClipboardItem&&navigator.clipboard&&navigator.clipboard.write){await navigator.clipboard.write([new ClipboardItem({"image/png":blob})]);copied=true}}catch(_){}
  if(win)win.location.href=a.href;else window.open(a.href,"_blank");
  shareMsg(copied?src.dataset.pasted:src.dataset.noimg);
 }catch(err){console.error(err);if(win)win.location.href=a.href}
});
document.addEventListener("click",async e=>{
 const c=e.target.closest("[data-copy]");
 if(c){const v=c.dataset.copy,done=c.dataset.done||"Copied ✓";let ok=true;try{await navigator.clipboard.writeText(v)}catch(_){ok=false;window.prompt("",v)}
  if(c.dataset.target){if(ok)shareMsg(done)}else{const old=c.textContent;c.textContent=done;setTimeout(()=>c.textContent=old,1800)}return}
 const b=e.target.closest("[data-story]");if(!b)return;
 const src=document.getElementById("storydata");if(!src)return;
 b.disabled=true;
 try{
  const blob=await storyBlob(src),file=new File([blob],"crossroads-story.png",{type:"image/png"});
  if(b.dataset.story==="download"){saveBlob(blob,file.name);shareMsg(src.dataset.saved);return}
  /* Instagram: on a phone the share sheet opens with the image, pick Instagram > Story. A website cannot open the Story
     editor directly, so on a computer the image is saved for you to post from your phone. */
  if(navigator.canShare&&navigator.canShare({files:[file]})&&matchMedia("(pointer:coarse)").matches){
   try{await navigator.share({files:[file]});shareMsg(src.dataset.igpick)}catch(_){}}
  else{saveBlob(blob,file.name);shareMsg(src.dataset.igdesk)}
 }catch(err){console.error(err)}finally{b.disabled=false}
});

/* popups made with <dialog>: a button with data-dialog="id" opens it; data-close or a click outside closes it */
document.addEventListener("click",e=>{
 const o=e.target.closest("[data-dialog]");
 if(o){const d=document.getElementById(o.dataset.dialog);if(d&&d.showModal){d.showModal();o.setAttribute("aria-expanded","true")}return}
 const c=e.target.closest("dialog [data-close]");if(c){c.closest("dialog").close();return}
 if(e.target.tagName==="DIALOG"){const r=e.target.getBoundingClientRect();if(e.clientX<r.left||e.clientX>r.right||e.clientY<r.top||e.clientY>r.bottom)e.target.close()}
});
