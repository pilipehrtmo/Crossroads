"""Rules every automatic reader of other websites follows (competition sources, funding pages).

  * public pages only: no logins, no cookies, nothing behind a captcha or a block
  * robots.txt is read first (RFC 9309): no robots.txt (4xx) means allowed; a server error means "not now"
  * a site that asks us to stop (SCRAPE_OPTOUT, or the built-in list) is never opened again
  * a site that answers 429 (too many requests) or 503 is left alone for the rest of the run
  * a source that failed several runs in a row is rested for a day instead of being hit again every 6 hours
  * every request names us in its User-Agent, so a site owner can see who we are and ask us to stop
"""
import logging, os, time, urllib.robotparser as rp
from datetime import datetime, timedelta
from urllib.parse import urlparse
import httpx

log = logging.getLogger("crawl")
from .config import CONTACT_EMAIL
UA = f"Crossroads/0.1 (student project; lists public competitions and programs for students; contact: {CONTACT_EMAIL})"
MAX_HOPS = 5
OPTOUT_BUILTIN: set[str] = set()   # hosts whose owners asked us to stop (none so far)
OPTOUT = OPTOUT_BUILTIN | {h.strip().lower() for h in os.getenv("SCRAPE_OPTOUT", "").split(",") if h.strip()}
ROBOTS_TTL = timedelta(hours=6)
_robots: dict[str, tuple[datetime, object]] = {}   # host -> (fetched at, parser | True (allow all) | False (not now))
_cooling: dict[str, datetime] = {}                  # host -> until when we leave it alone (429/503)

class Refused(RuntimeError):
    """The site told us not to read this page now (robots.txt, opt-out, rate limit)."""

class Unreachable(Refused):
    """The site could not be reached at all (its robots.txt didn't answer)."""

def host(url: str) -> str:
    return (urlparse(url).hostname or "").lower()

def opted_out(url: str) -> bool:
    h = host(url)
    return any(h == o or h.endswith("." + o) for o in OPTOUT)

def _robots_for(url: str, get=None):
    p = urlparse(url); key = f"{p.scheme}://{p.netloc}"
    hit = _robots.get(key)
    if hit and datetime.utcnow() - hit[0] < ROBOTS_TTL: return hit[1]
    get = get or (lambda u: httpx.get(u, headers={"User-Agent": UA}, timeout=15, follow_redirects=True))
    try: r = get(f"{key}/robots.txt")
    except httpx.HTTPError as e: raise Unreachable(f"could not reach {p.netloc} ({type(e).__name__})")
    if r.status_code >= 500: val = False
    elif r.status_code >= 400: val = True
    else:
        parser = rp.RobotFileParser(); parser.parse(r.text.splitlines()); val = parser
    _robots[key] = (datetime.utcnow(), val)
    return val

def allowed(url: str, get=None) -> bool:
    """May we read this page now? Opt-out, cooling-off and robots.txt, in that order."""
    if opted_out(url): return False
    until = _cooling.get(host(url))
    if until and until > datetime.utcnow(): return False
    val = _robots_for(url, get)
    if val is True or val is False: return val
    return val.can_fetch(UA, url)

def crawl_delay(url: str, default: float = 1.0) -> float:
    """At least one second between pages on the same site, longer if robots.txt asks for it."""
    hit = _robots.get(f"{urlparse(url).scheme}://{urlparse(url).netloc}")
    d = None
    if hit and not isinstance(hit[1], bool):
        try: d = hit[1].crawl_delay(UA)
        except Exception: d = None
    return max(default, float(d or 0))

def fetch(url: str, client=None, timeout: float = 25, robots_get=None, **kw):
    """GET a page we are allowed to read, following redirects ourselves so that every hop (often another host) passes
    the same checks. Raises Refused if we may not read a hop, httpx errors otherwise."""
    from urllib.parse import urljoin
    headers = {"User-Agent": UA, "Accept-Language": "zh-TW,zh;q=0.9,en;q=0.8"} | kw.pop("headers", {})
    get = client.get if client else httpx.get
    for _ in range(MAX_HOPS + 1):
        if urlparse(url).scheme not in ("http", "https"): raise Refused(f"not a web address: {url[:60]}")
        if not allowed(url, robots_get): raise Refused(f"{host(url)}: robots.txt, an opt-out or a rate limit says not now")
        r = get(url, headers=headers, timeout=timeout, follow_redirects=False, **kw)
        if r.status_code in (301, 302, 303, 307, 308) and r.headers.get("location"):
            url = urljoin(url, r.headers["location"]); kw.pop("params", None); continue
        if r.status_code in (429, 503):
            _cooling[host(url)] = datetime.utcnow() + timedelta(hours=1)
            raise Refused(f"{host(url)} asked us to slow down (HTTP {r.status_code}); resting for an hour")
        r.raise_for_status()
        return r
    raise Refused(f"too many redirects from {host(url)}")

def pause(url: str):
    time.sleep(crawl_delay(url))

def resting(source: str, logs, now=None, fails: int = 3, rest: timedelta = timedelta(hours=24)) -> bool:
    """A source whose last `fails` runs all failed is rested until `rest` after the latest failure.
    logs: that source's ScrapeLog rows, newest first."""
    now = now or datetime.utcnow()
    recent = list(logs)[:fails]
    return len(recent) == fails and all(l.error for l in recent) and now - recent[0].at < rest

def reset():   # tests
    _robots.clear(); _cooling.clear()
