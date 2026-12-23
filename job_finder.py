#!/usr/bin/env python3
"""Remote job finder: lists fresh remote jobs straight from companies' own job boards.

Reads the public job-board feeds of Ashby, Greenhouse, Lever, Workable, SmartRecruiters and
Recruitee (the same data the companies' own career pages show), keeps remote jobs that are open
to India / South Asia, matches them to tech stacks, and writes an HTML + CSV report.

    python job_finder.py run                 # build the report (default stacks from config.json)
    python job_finder.py run --stacks all    # every stack defined in config.json
    python job_finder.py discover            # find new company boards (slow; run now and then)
    python job_finder.py stacks              # list stacks

Standard library only; no pip install needed. See README.md.
"""
import argparse
import concurrent.futures as cf
import csv
import datetime as dt
import html
import json
import math
import re
import shutil
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import webbrowser
from pathlib import Path

ROOT = Path(__file__).resolve().parent
DATA = ROOT / "data"
OUT = ROOT / "output"
STATE = ROOT / "state"
UA = "Mozilla/5.0 (compatible; remote-job-finder/1.0; personal use)"
UTC = dt.timezone.utc
IST = dt.timezone(dt.timedelta(hours=5, minutes=30))
ATS_LIST = ["ashby", "greenhouse", "lever", "workable", "smartrecruiters", "recruitee"]
DISCOVER_ATS = ["ashby", "greenhouse", "lever", "workable"]

# ----------------------------------------------------------------------------- helpers

def log(*a):
    print(*a, flush=True)


def q(s):
    return urllib.parse.quote(str(s), safe="")


# Per-host politeness: some hosts (Workable, Himalayas) rate-limit hard, so keep their concurrency low.
HOST_LIMIT = {"apply.workable.com": 2, "jobs.workable.com": 2, "himalayas.app": 1}
HOST_DELAY = {"apply.workable.com": 0.5, "jobs.workable.com": 0.5, "himalayas.app": 0.8}
DEFAULT_LIMIT = 24
_sems, _sem_lock = {}, threading.Lock()
_429, _blocked = {}, {}


def _sem(host):
    with _sem_lock:
        if host not in _sems:
            _sems[host] = threading.BoundedSemaphore(HOST_LIMIT.get(host, DEFAULT_LIMIT))
        return _sems[host]


def http_json(url, timeout=25, tries=3):
    """Return (status, data). 200 -> parsed JSON; 401/403/404/410 -> (code, None); other failures -> (0, None).
    After repeated 429s a host is left alone for 10 minutes (those boards simply get retried on the next run)."""
    host = urllib.parse.urlsplit(url).netloc
    for attempt in range(tries):
        if _blocked.get(host, 0) > time.time():
            return 0, None
        try:
            with _sem(host):
                req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "application/json"})
                try:
                    with urllib.request.urlopen(req, timeout=timeout) as r:
                        data = json.loads(r.read().decode("utf-8", "replace"))
                    _429[host] = 0
                    return 200, data
                finally:
                    if host in HOST_DELAY:
                        time.sleep(HOST_DELAY[host])
        except urllib.error.HTTPError as e:
            if e.code in (401, 403, 404, 410):
                return e.code, None
            if e.code == 429:
                _429[host] = _429.get(host, 0) + 1
                if _429[host] >= 6:
                    _blocked[host] = time.time() + 600
                time.sleep(3.0 * (attempt + 1))
                continue
            if e.code >= 500:
                time.sleep(2.0 * (attempt + 1))
                continue
            return e.code, None
        except Exception:
            time.sleep(1.5 * (attempt + 1))
    return 0, None


def parse_dt(v):
    if v is None or v == "":
        return None
    if isinstance(v, (int, float)):
        return dt.datetime.fromtimestamp(v / 1000 if v > 1e11 else v, UTC)
    s = str(v).strip().replace("Z", "+00:00").replace(" UTC", "+00:00")
    s = re.sub(r"^(\d{4}-\d{2}-\d{2}) (\d{2}:)", r"\1T\2", s)
    try:
        d = dt.datetime.fromisoformat(s)
    except ValueError:
        try:
            d = dt.datetime.strptime(s[:10], "%Y-%m-%d")
        except ValueError:
            return None
    if d.tzinfo is None:
        d = d.replace(tzinfo=UTC)
    return d.astimezone(UTC)


def is_day_only(v):
    return isinstance(v, str) and re.fullmatch(r"\d{4}-\d{2}-\d{2}", v.strip()) is not None


def text_of(h):
    return re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", h or ""))).strip()


def mk(ats, company, jid, title, url, posted, location, workplace=None, remote=None, countries=None,
       desc=None, salary=None, employment=None, day_only=False, ctx=None):
    return dict(ats=ats, company=company, id=str(jid), title=(title or "").strip(), url=url or "", posted=posted,
                location=location or "", workplace=(workplace or "").lower().replace("-", "").replace("_", ""),
                remote=remote, countries=[c for c in (countries or []) if c], desc=desc, salary=salary,
                employment=employment, day_only=day_only, ctx=ctx or {})


def money(cur, lo, hi, per=None):
    if lo is None and hi is None:
        return None
    cur = cur or ""
    f = lambda x: f"{x:,.0f}"
    s = f"{cur} {f(lo)}-{f(hi)}" if lo is not None and hi is not None and lo != hi else f"{cur} {f(lo if lo is not None else hi)}"
    return (s + (f" / {per}" if per else "")).strip()

# ----------------------------------------------------------------------------- ATS fetchers
# Each fetcher returns (state, jobs). state is "ok", "missing" (board doesn't exist) or "error".

def _state(st):
    return "missing" if st in (401, 403, 404, 410) else "error"


def fetch_ashby(slug, cutoff):
    st, d = http_json(f"https://api.ashbyhq.com/posting-api/job-board/{q(slug)}?includeCompensation=true")
    if st != 200 or not isinstance(d, dict):
        return _state(st), []
    out = []
    for j in d.get("jobs") or []:
        if j.get("isListed") is False:
            continue
        p = parse_dt(j.get("publishedAt"))
        if not p or p < cutoff:
            continue
        locs, countries = [j.get("location")], []
        pa = ((j.get("address") or {}).get("postalAddress")) or {}
        countries.append(pa.get("addressCountry"))
        for s in j.get("secondaryLocations") or []:
            if isinstance(s, dict):
                locs.append(s.get("location"))
                a = s.get("address") or {}
                a = a.get("postalAddress", a) if isinstance(a, dict) else {}
                countries.append(a.get("addressCountry") if isinstance(a, dict) else None)
            elif isinstance(s, str):
                locs.append(s)
        comp = j.get("compensation") or {}
        salary = comp.get("compensationTierSummary") or comp.get("scrapeableCompensationSalarySummary")
        out.append(mk("ashby", slug, j.get("id"), j.get("title"), j.get("jobUrl"), p,
                      "; ".join(x for x in locs if x), workplace=j.get("workplaceType"), remote=j.get("isRemote"),
                      countries=countries, desc=j.get("descriptionPlain") or text_of(j.get("descriptionHtml")),
                      salary=salary, employment=j.get("employmentType")))
    return "ok", out


def fetch_greenhouse(slug, cutoff):
    st, d = http_json(f"https://boards-api.greenhouse.io/v1/boards/{q(slug)}/jobs")
    if st != 200 or not isinstance(d, dict):
        return _state(st), []
    out = []
    for j in d.get("jobs") or []:
        p = parse_dt(j.get("first_published")) or parse_dt(j.get("updated_at"))
        if not p or p < cutoff:
            continue
        out.append(mk("greenhouse", slug, j.get("id"), j.get("title"), j.get("absolute_url"), p,
                      (j.get("location") or {}).get("name"), desc=None, ctx={"slug": slug}))
    return "ok", out


def desc_greenhouse(job):
    st, d = http_json(f"https://boards-api.greenhouse.io/v1/boards/{q(job['ctx']['slug'])}/jobs/{q(job['id'])}")
    if st != 200 or not isinstance(d, dict):
        return
    job["desc"] = text_of(html.unescape(d.get("content") or ""))
    for r in d.get("pay_input_ranges") or []:
        try:
            job["salary"] = money(r.get("currency_type"), int(r["min_cents"]) / 100, int(r["max_cents"]) / 100)
            break
        except Exception:
            pass


def fetch_lever(slug, cutoff):
    st, d = 0, None
    for host in ("api.lever.co", "api.eu.lever.co"):
        st, d = http_json(f"https://{host}/v0/postings/{q(slug)}?mode=json")
        if st == 200 and isinstance(d, list):
            break
    else:
        return _state(st), []
    out = []
    for j in d:
        p = parse_dt(j.get("createdAt"))
        if not p or p < cutoff:
            continue
        c = j.get("categories") or {}
        parts = [j.get("descriptionPlain")]
        for l in j.get("lists") or []:
            parts += [l.get("text"), text_of(l.get("content"))]
        parts.append(j.get("additionalPlain"))
        sr = j.get("salaryRange") or {}
        out.append(mk("lever", slug, j.get("id"), j.get("text"), j.get("hostedUrl"), p,
                      "; ".join(x for x in [c.get("location")] + list(c.get("allLocations") or []) if x),
                      workplace=j.get("workplaceType"), countries=[j.get("country")],
                      desc=" ".join(x for x in parts if x), employment=c.get("commitment"),
                      salary=money(sr.get("currency"), sr.get("min"), sr.get("max"), sr.get("interval")) if sr else None))
    return "ok", out


def fetch_workable(slug, cutoff):
    st, d = http_json(f"https://apply.workable.com/api/v1/widget/accounts/{q(slug)}?details=true")
    if st != 200 or not isinstance(d, dict):
        return _state(st), []
    out = []
    for j in d.get("jobs") or []:
        raw = j.get("published_on") or j.get("created_at")
        p = parse_dt(raw)
        if p is None:
            continue
        day_only = is_day_only(raw)
        if day_only:
            p = p.replace(hour=12)
        if p < cutoff:
            continue
        locs = [j.get("city"), j.get("state"), j.get("country")]
        for l in j.get("locations") or []:
            if isinstance(l, dict):
                locs += [l.get("city"), l.get("region"), l.get("country")]
        sc = j.get("shortcode")
        url = f"https://apply.workable.com/{slug}/j/{sc}/" if sc else j.get("url")
        out.append(mk("workable", slug, sc or j.get("id"), j.get("title"), url, p,
                      ", ".join(dict.fromkeys(x for x in locs if x)),
                      workplace="remote" if j.get("telecommuting") else None, remote=j.get("telecommuting") or None,
                      countries=[j.get("country")], desc=text_of(j.get("description")),
                      employment=j.get("employment_type"), day_only=day_only))
    return "ok", out


def fetch_smartrecruiters(slug, cutoff):
    out, offset = [], 0
    for _ in range(5):
        st, d = http_json(f"https://api.smartrecruiters.com/v1/companies/{q(slug)}/postings?limit=100&offset={offset}")
        if st != 200 or not isinstance(d, dict):
            return (_state(st) if offset == 0 else "ok"), out
        content = d.get("content") or []
        for j in content:
            p = parse_dt(j.get("releasedDate"))
            if not p or p < cutoff:
                continue
            l = j.get("location") or {}
            wp = "remote" if l.get("remote") else ("hybrid" if l.get("hybrid") else "onsite")
            out.append(mk("smartrecruiters", slug, j.get("id"), j.get("name"),
                          f"https://jobs.smartrecruiters.com/{slug}/{j.get('id')}", p,
                          l.get("fullLocation") or ", ".join(x for x in [l.get("city"), l.get("country")] if x),
                          workplace=wp, remote=l.get("remote"), countries=[(l.get("country") or "").upper()],
                          employment=(j.get("typeOfEmployment") or {}).get("label"), ctx={"slug": slug}))
        offset += 100
        if offset >= (d.get("totalFound") or 0):
            break
    return "ok", out


def desc_smartrecruiters(job):
    st, d = http_json(f"https://api.smartrecruiters.com/v1/companies/{q(job['ctx']['slug'])}/postings/{q(job['id'])}")
    if st != 200 or not isinstance(d, dict):
        return
    secs = ((d.get("jobAd") or {}).get("sections")) or {}
    job["desc"] = " ".join(text_of((v or {}).get("text")) for v in secs.values())


def fetch_recruitee(slug, cutoff):
    st, d = http_json(f"https://{q(slug)}.recruitee.com/api/offers/")
    if st != 200 or not isinstance(d, dict):
        return _state(st), []
    out = []
    for j in d.get("offers") or []:
        p = parse_dt(j.get("published_at") or j.get("created_at"))
        if not p or p < cutoff:
            continue
        wp = "remote" if j.get("remote") else ("hybrid" if j.get("hybrid") else None)
        out.append(mk("recruitee", slug, j.get("id"), j.get("title"), j.get("careers_url"), p,
                      j.get("location") or ", ".join(x for x in [j.get("city"), j.get("country")] if x),
                      workplace=wp, remote=j.get("remote"), countries=[j.get("country_code"), j.get("country")],
                      desc=text_of((j.get("description") or "") + " " + (j.get("requirements") or "")),
                      salary=money(j.get("salary_currency"), j.get("min_salary"), j.get("max_salary"))))
    return "ok", out


FETCHERS = dict(ashby=fetch_ashby, greenhouse=fetch_greenhouse, lever=fetch_lever, workable=fetch_workable,
                smartrecruiters=fetch_smartrecruiters, recruitee=fetch_recruitee)
DESC_FETCHERS = dict(greenhouse=desc_greenhouse, smartrecruiters=desc_smartrecruiters)


def search_workable(queries, locations, cutoff, workers):
    """Workable's own job search covers every company hosted on Workable (not just known boards)."""
    day_range = max(1, math.ceil((dt.datetime.now(UTC) - cutoff).total_seconds() / 86400))
    seen = {}

    def one(args):
        qry, loc = args
        token, n = None, 0
        for _ in range(5):
            u = "https://jobs.workable.com/api/v1/jobs?" + urllib.parse.urlencode(
                {"query": qry, "location": loc, "workplace": "remote", "day_range": day_range})
            if token:
                u += "&pageToken=" + q(token)
            st, d = http_json(u)
            if st != 200 or not d or not d.get("jobs"):
                break
            for j in d["jobs"]:
                seen[j["id"]] = j
            token = d.get("nextPageToken")
            if not token:
                break

    combos = [(a, b) for a in queries for b in locations]
    with cf.ThreadPoolExecutor(min(workers, 8)) as ex:
        list(ex.map(one, combos))
    out = []
    for j in seen.values():
        p = parse_dt(j.get("created"))
        if not p or p < cutoff:
            continue
        loc = j.get("location") or {}
        locs = [loc.get("city"), loc.get("subregion"), loc.get("countryName")]
        for l in j.get("locations") or []:
            if isinstance(l, str) and l != "TELECOMMUTE":
                locs.append(l)
        comp = j.get("company") or {}
        out.append(mk("workable-search", comp.get("title") or "?", j.get("id"), j.get("title"), j.get("url"), p,
                      ", ".join(dict.fromkeys(x for x in locs if x)), workplace=j.get("workplace"),
                      countries=[loc.get("countryName")],
                      desc=text_of((j.get("description") or "") + " " + (j.get("requirementsSection") or "")),
                      employment=j.get("employmentType")))
    return out

# ----------------------------------------------------------------------------- eligibility

SA_CITIES = ("bengaluru|bangalore|hyderabad|mumbai|pune|delhi|gurgaon|gurugram|noida|chennai|kolkata|ahmedabad|jaipur|"
             "kochi|cochin|trivandrum|thiruvananthapuram|indore|chandigarh|coimbatore|nagpur|lucknow|karachi|lahore|"
             "islamabad|dhaka|colombo|kathmandu")
RE_INDIA = re.compile(r"\bindia\b|\b(?:" + SA_CITIES.split("|karachi")[0] + r")\b", re.I)
RE_SA = re.compile(r"south asia|pakistan|bangladesh|sri lanka|nepal|bhutan|maldives|\b(?:karachi|lahore|islamabad|dhaka|colombo|kathmandu)\b", re.I)
RE_APAC = re.compile(r"\bapac\b|\basia\b|asia[- ]pacific", re.I)
RE_WORLD = re.compile(r"anywhere|worldwide|world[- ]wide|\bglobal(ly)?\b|work from anywhere|\binternational\b|\bearth\b", re.I)
RE_WORLD_STRONG = re.compile(r"worldwide|world[- ]wide|\bglobal(ly)?\b|anywhere in the world|work from anywhere", re.I)
RE_OTHER_GEO = re.compile(
    r"united states|\busa?\b|\bu\.s\.|canada|\buk\b|united kingdom|\beurope|\beu\b|emea|latam|latin america|brazil|mexico|"
    r"germany|france|spain|poland|portugal|netherlands|ireland|australia|new zealand|israel|turkey|t[uü]rkiye|ukraine|romania|"
    r"bulgaria|serbia|argentina|colombia|north america|americas|nordic|dach|south africa|nigeria|kenya|egypt|philippines|"
    r"singapore|japan|china|korea|vietnam|indonesia|malaysia|thailand|\buae\b|dubai|saudi|italy|sweden|norway|denmark|"
    r"finland|switzerland|austria|belgium|czech|hungary|greece|estonia|latvia|lithuania|croatia|slovenia|slovakia|georgia|"
    r"armenia|chile|peru|uruguay|costa rica|hong kong|taiwan|london|berlin|new york|san francisco|toronto|"
    r"alabama|alaska|arizona|arkansas|california|colorado|connecticut|delaware|florida|hawaii|idaho|illinois|indiana|iowa|"
    r"kansas|kentucky|louisiana|maine|maryland|massachusetts|michigan|minnesota|mississippi|missouri|montana|nebraska|nevada|"
    r"new hampshire|new jersey|new mexico|north carolina|north dakota|ohio|oklahoma|oregon|pennsylvania|rhode island|"
    r"south carolina|south dakota|tennessee|texas|utah|vermont|virginia|washington|west virginia|wisconsin|wyoming|"
    r"austin|boston|chicago|seattle|denver|atlanta|dallas|houston|miami|los angeles|san diego|san jose|philadelphia|"
    r"portland|phoenix|minneapolis|columbus|nashville|raleigh|charlotte|pittsburgh|detroit|vancouver|montreal|ottawa|"
    r"calgary|sydney|melbourne|dublin|amsterdam|paris|madrid|barcelona|lisbon|warsaw|krakow|prague|vienna|zurich|munich|"
    r"stockholm|copenhagen|oslo|helsinki|tel aviv|istanbul|cairo|lagos|nairobi|manila|jakarta|bangkok|tokyo|seoul|beijing|shanghai", re.I)
RE_NOT_REMOTE = re.compile(r"\b(hybrid|on-?site|in-?office|office[- ]based)\b", re.I)
RE_REMOTE = re.compile(r"\bremote\b|work from home|\bwfh\b|anywhere|telecommut|distributed", re.I)
RE_RESTRICT = re.compile(
    r"(must|need to|required to|should)\s+(be\s+)?(located|based|reside|living|resident)[^.]{0,80}"
    r"(united states|u\.s\.|\busa?\b|canada|europe|\beu\b|\buk\b|united kingdom|emea|latam)"
    r"|\b(us|u\.s\.|usa|eu|uk)[- ]only\b|authori[sz]ed to work in the (united states|u\.s\.|us|uk|eu|canada)"
    r"|(united states|u\.s\.|canada|europe)\s+(residents?|citizens?)\s+only|work authori[sz]ation (in|for) the (united states|u\.s\.)"
    r"|\bus[- ]based\b|u\.?s\.? citizen|security clearance|secret clearance|ts/sci", re.I)
SA_ISO = {"IN", "PK", "BD", "LK", "NP", "BT", "MV"}


def classify(job):
    """Return (eligibility_label, note) or (None, None) when the job is not remote / not open to South Asia."""
    text = " | ".join([job["location"]] + job["countries"])
    title = job["title"]
    if job["workplace"] in ("hybrid", "onsite", "office"):
        return None, None
    if RE_NOT_REMOTE.search(text) or RE_NOT_REMOTE.search(title):
        return None, None
    remote = (job["workplace"] == "remote" or job["remote"] is True or RE_REMOTE.search(text) or RE_REMOTE.search(title))
    if not remote:
        return None, None
    iso = {c.upper() for c in job["countries"]}
    if RE_INDIA.search(text) or "IN" in iso or "INDIA" in iso:
        label = "india"
    elif RE_SA.search(text) or (iso & SA_ISO):
        label = "south-asia"
    elif RE_APAC.search(text):
        label = "apac"
    elif RE_WORLD.search(text) and (not RE_OTHER_GEO.search(text) or RE_WORLD_STRONG.search(text)):
        label = "worldwide"
    elif RE_OTHER_GEO.search(text + " " + title) or any(c.upper() not in ("REMOTE", "") for c in job["countries"]):
        # remote, but tied to another country/region (checked after India / Asia / worldwide wording above)
        return None, None
    else:
        label = "remote-unspecified"
    note = None
    if label in ("worldwide", "remote-unspecified", "apac") and job.get("desc"):
        m = RE_RESTRICT.search(job["desc"])
        if m:
            note = "restriction wording in text: \"" + m.group(0)[:70] + "\""
    return label, note

# ----------------------------------------------------------------------------- stacks

def stack_hits(job, stacks, enabled):
    """Which enabled stacks does this job match? Returns list of (stack, evidence). desc may be None (title-only pass)."""
    title = job["title"].lower()
    desc = (job.get("desc") or "").lower()
    out = []
    for name in enabled:
        s = stacks[name]
        strong = next((p for p in s.get("title_any", []) if re.search(p, title)), None)
        if strong:
            out.append((name, "title"))
            continue
        generic = any(re.search(p, title) for p in s.get("title_generic_any", []))
        if generic and desc:
            n = sum(len(re.findall(p, desc)) for p in s.get("desc_any", []))
            if n >= s.get("desc_min_mentions", 3):
                out.append((name, f"description x{n}"))
    return out


def title_could_match(job, stacks, enabled):
    title = job["title"].lower()
    for name in enabled:
        s = stacks[name]
        if any(re.search(p, title) for p in s.get("title_any", []) + s.get("title_generic_any", [])):
            return True
    return False

# ----------------------------------------------------------------------------- config / state

def load_json(path, default):
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except Exception:
        return default


def save_json(path, obj):
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    Path(path).write_text(json.dumps(obj, indent=1, ensure_ascii=False), encoding="utf-8")


def read_lines(path):
    try:
        return [l.strip() for l in Path(path).read_text(encoding="utf-8").splitlines() if l.strip() and not l.lstrip().startswith("#")]
    except FileNotFoundError:
        return []


def load_boards():
    boards = load_json(DATA / "boards.json", {})
    for a in ATS_LIST:
        boards.setdefault(a, [])
    for line in read_lines(ROOT / "my_companies.txt"):      # "ats:slug" pins a board to an ATS; plain slugs are for discover
        if ":" in line:
            a, s = line.split(":", 1)
            a, s = a.strip().lower(), s.strip()
            if a in boards and s and s not in boards[a]:
                boards[a].append(s)
    return boards

# ----------------------------------------------------------------------------- run

def cmd_run(args):
    cfg = load_json(ROOT / "config.json", {})
    stacks = cfg.get("stacks", {})
    if args.stacks:
        enabled = list(stacks) if args.stacks.strip().lower() == "all" else [s.strip() for s in args.stacks.split(",") if s.strip()]
    else:
        enabled = cfg.get("stacks_enabled", ["python"])
    bad = [s for s in enabled if s not in stacks]
    if bad:
        sys.exit(f"Unknown stack(s): {', '.join(bad)}. Available: {', '.join(stacks)}")
    accept = set((args.accept or ",".join(cfg.get("eligibility_accept", []))).replace(" ", "").split(","))
    hours = args.since_hours or cfg.get("since_hours", 60)
    workers = args.workers or cfg.get("workers", 40)
    cutoff = dt.datetime.now(UTC) - dt.timedelta(hours=hours)
    excl_co = {c.lower() for c in cfg.get("exclude_companies", [])}
    excl_title = re.compile(cfg.get("exclude_title_regex", r"$^"), re.I)
    atses = [a.strip() for a in (args.ats or ",".join(ATS_LIST)).split(",") if a.strip()]
    boards = load_boards()

    log(f"Stacks: {', '.join(enabled)} | window: last {hours}h (since {cutoff.astimezone(IST):%Y-%m-%d %H:%M} IST) | "
        f"eligibility: {', '.join(sorted(accept))}")
    tasks = [(a, s) for a in atses for s in boards.get(a, []) if s.lower() not in excl_co]
    log(f"Scanning {len(tasks)} company boards ({', '.join(f'{a}:{len(boards.get(a, []))}' for a in atses)}) ...")

    jobs, stats, err_by = [], dict(ok=0, missing=0, error=0), {}
    lock = threading.Lock()
    done = [0]

    def work(t):
        a, s = t
        try:
            st, js = FETCHERS[a](s, cutoff)
        except Exception:
            st, js = "error", []
        with lock:
            stats[st] += 1
            if st == "error":
                err_by[a] = err_by.get(a, 0) + 1
            jobs.extend(js)
            done[0] += 1
            if done[0] % 200 == 0:
                log(f"  ... {done[0]}/{len(tasks)} boards")

    t0 = time.time()
    with cf.ThreadPoolExecutor(workers) as ex:
        list(ex.map(work, tasks))

    ws = cfg.get("workable_search", {})
    if ws.get("enabled", True) and not args.no_search and "workable" in atses:
        queries = []
        for name in enabled:
            queries += stacks[name].get("search_queries", [])
        if queries:
            log(f"Workable search: {len(set(queries))} queries x {len(ws.get('locations', []))} locations ...")
            jobs.extend(search_workable(list(dict.fromkeys(queries)), ws.get("locations", ["India"]), cutoff, workers))
    log(f"Fetched in {time.time() - t0:.0f}s: boards ok={stats['ok']}, missing={stats['missing']}, errors={stats['error']}; "
        f"{len(jobs)} jobs inside the window")
    if err_by:
        log("  boards that errored (rate-limited or temporarily down; they are retried next run): " +
            ", ".join(f"{a}={n}" for a, n in sorted(err_by.items())))

    # 1) not-excluded, remote, and open to South Asia
    stage = []
    for j in jobs:
        if j["company"].lower() in excl_co or excl_title.search(j["title"]):
            continue
        label, note = classify(j)
        if label is None or label not in accept:
            continue
        j["elig"], j["note"] = label, note
        stage.append(j)
    # 2) fetch descriptions only where needed and the title could match a stack
    need = [j for j in stage if j["desc"] is None and title_could_match(j, stacks, enabled)]
    if need:
        log(f"Reading {len(need)} job descriptions ...")
        with cf.ThreadPoolExecutor(workers) as ex:
            list(ex.map(lambda j: DESC_FETCHERS[j["ats"]](j) if j["ats"] in DESC_FETCHERS else None, need))
    # 3) stack match + restriction wording (needs description)
    final = []
    for j in stage:
        hits = stack_hits(j, stacks, enabled)
        if not hits:
            continue
        j["stacks"], j["evidence"] = [h[0] for h in hits], "; ".join(f"{h[0]}: {h[1]}" for h in hits)
        if j["note"] is None and j["elig"] in ("worldwide", "remote-unspecified", "apac") and j.get("desc"):
            m = RE_RESTRICT.search(j["desc"])
            if m:
                j["note"] = "restriction wording in text: \"" + m.group(0)[:70] + "\""
        j["py"] = len(re.findall(r"python", (j.get("desc") or "") + " " + j["title"], re.I))
        final.append(j)
    # 4) merge duplicates (same company + title posted per location)
    merged = {}
    for j in sorted(final, key=lambda j: j["posted"], reverse=True):
        k = (j["company"].lower(), j["title"].lower())
        if k in merged:
            m = merged[k]
            m["variants"] += 1
            if j["location"] and j["location"] not in m["location"]:
                m["location"] += " / " + j["location"]
        else:
            j["variants"] = 1
            merged[k] = j
    final = list(merged.values())

    # new vs already shown
    seen = load_json(STATE / "seen.json", {})
    first_run = not seen
    today = dt.datetime.now(UTC).strftime("%Y-%m-%d")
    for j in final:
        j["key"] = f"{j['ats']}|{j['company']}|{j['id']}"
        j["new"] = j["key"] not in seen
    final.sort(key=lambda j: (not j["new"], -j["posted"].timestamp()))

    OUT.mkdir(exist_ok=True)
    stamp = dt.datetime.now(IST).strftime("%Y-%m-%d_%H%M")
    meta = dict(generated=dt.datetime.now(IST), hours=hours, cutoff=cutoff.astimezone(IST), enabled=enabled,
                accept=sorted(accept), boards=len(tasks), stats=stats, first_run=first_run)
    html_path, csv_path = OUT / f"jobs_{stamp}.html", OUT / f"jobs_{stamp}.csv"
    html_path.write_text(render_html(final, meta), encoding="utf-8")
    write_csv(csv_path, final)
    shutil.copyfile(html_path, OUT / "latest.html")
    shutil.copyfile(csv_path, OUT / "latest.csv")

    if not args.no_state:
        for j in final:
            seen.setdefault(j["key"], today)
        cutoff_keep = (dt.datetime.now(UTC) - dt.timedelta(days=90)).strftime("%Y-%m-%d")
        save_json(STATE / "seen.json", {k: v for k, v in seen.items() if v >= cutoff_keep})

    n_new = sum(1 for j in final if j["new"])
    log(f"\n{len(final)} matching jobs ({n_new} new since last run).")
    for j in final[:25]:
        log(f"  {'NEW ' if j['new'] else '    '}{j['posted'].astimezone(IST):%m-%d %H:%M} | {j['company'][:22]:22} | "
            f"{j['title'][:58]:58} | {j['elig']:18} | {j['url']}")
    if len(final) > 25:
        log(f"  ... and {len(final) - 25} more in the report")
    log(f"\nReport: {html_path}\n        {csv_path}\nLatest copy: {OUT / 'latest.html'}")
    if args.open:
        webbrowser.open((OUT / "latest.html").as_uri())

# ----------------------------------------------------------------------------- report

BADGE = {"india": "#1a7f37", "south-asia": "#1a7f37", "apac": "#0f766e", "worldwide": "#1d4ed8", "remote-unspecified": "#b45309"}


def safe_url(u):
    return u if re.match(r"https?://", u or "") else ""


def fmt_dt(j):
    d = j["posted"].astimezone(IST)
    return f"{d:%d %b %Y}" if j["day_only"] else f"{d:%d %b %Y %H:%M}"


def render_html(jobs, meta):
    E = html.escape

    def row(j):
        u = safe_url(j["url"])
        link = f'<a href="{E(u)}" target="_blank" rel="noopener noreferrer">open</a>' if u else ""
        note = f'<div class="warn">{E(j["note"])}</div>' if j.get("note") else ""
        var = f' <span class="muted">(+{j["variants"] - 1} similar)</span>' if j["variants"] > 1 else ""
        elig = {"remote-unspecified": "uncertain"}.get(j["elig"], j["elig"])
        return (f'<tr data-elig="{E(j["elig"])}"><td>{E(fmt_dt(j))}</td><td>{E(j["company"])}</td>'
                f'<td><b>{E(j["title"])}</b>{var}<div class="muted">{E(j["evidence"])}'
                f'{" | python x" + str(j["py"]) if j["py"] and "python" not in j["evidence"] else ""}</div>{note}</td>'
                f'<td>{E(", ".join(j["stacks"]))}</td>'
                f'<td><span class="badge" style="background:{BADGE.get(j["elig"], "#555")}">{E(elig)}</span></td>'
                f'<td>{E(j["location"][:140])}</td><td>{E(j["salary"] or "")}</td><td>{E(j["ats"])}</td><td>{link}</td></tr>')

    head = ("<thead><tr><th>Posted (IST)</th><th>Company</th><th>Role</th><th>Stack</th><th>Open to</th>"
            "<th>Location as written</th><th>Pay</th><th>Source</th><th>Link</th></tr></thead>")
    new = [j for j in jobs if j["new"]]
    old = [j for j in jobs if not j["new"]]
    m = meta
    page = f"""<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Remote jobs {m['generated']:%Y-%m-%d}</title><style>
:root{{--bg:#fff;--fg:#1c1c1e;--mut:#6b7280;--line:#e5e7eb;--card:#f8fafc;--warn:#b45309}}
@media (prefers-color-scheme:dark){{:root{{--bg:#0f1115;--fg:#e6e6e6;--mut:#9aa3af;--line:#2a2f3a;--card:#171a21;--warn:#f59e0b}}}}
body{{margin:0;padding:16px;background:var(--bg);color:var(--fg);font:14px/1.45 system-ui,Segoe UI,sans-serif}}
h1{{font-size:20px;margin:0 0 4px}}h2{{font-size:16px;margin:22px 0 8px}}
.meta,.muted{{color:var(--mut);font-size:12px}}.warn{{color:var(--warn);font-size:12px}}
.card{{background:var(--card);border:1px solid var(--line);border-radius:8px;padding:10px 12px;margin:10px 0}}
.wrap{{overflow-x:auto}}table{{border-collapse:collapse;width:100%;min-width:980px}}
th,td{{border-bottom:1px solid var(--line);padding:6px 8px;text-align:left;vertical-align:top}}
th{{font-size:12px;color:var(--mut);position:sticky;top:0;background:var(--bg)}}
.badge{{color:#fff;border-radius:10px;padding:1px 8px;font-size:12px;white-space:nowrap}}
input,select{{padding:5px 8px;border:1px solid var(--line);border-radius:6px;background:var(--bg);color:var(--fg)}}
a{{color:#2563eb}}details>summary{{cursor:pointer;font-weight:600;margin:16px 0 8px}}
</style></head><body>
<h1>Remote jobs open to India / South Asia</h1>
<div class="meta">Generated {m['generated']:%d %b %Y %H:%M} IST &middot; jobs posted since {m['cutoff']:%d %b %H:%M} IST (last {m['hours']}h)
&middot; stacks: {E(', '.join(m['enabled']))} &middot; {m['boards']} company boards scanned ({m['stats']['error']} temporary errors)</div>
<div class="card"><b>{len(jobs)}</b> matching jobs, <b>{len(new)}</b> new since the previous report{' (first run: everything is new)' if m['first_run'] else ''}.
Dates are the company job board's own publish timestamps. <b>Open to</b> comes from the posting's location wording:
india / south-asia / apac = named explicitly; worldwide = "anywhere/global" wording; <b>uncertain</b> = remote but no region stated
(read the posting before applying). Always confirm on the posting itself.</div>
<p><input id="f" placeholder="filter: company, title, location..." size="36"> <select id="e"><option value="">all eligibility</option>
<option value="india">india</option><option value="south-asia">south-asia</option><option value="apac">apac</option>
<option value="worldwide">worldwide</option><option value="remote-unspecified">uncertain</option></select></p>
<h2>New ({len(new)})</h2><div class="wrap"><table id="t1">{head}<tbody>{''.join(row(j) for j in new) or '<tr><td colspan="9" class="muted">Nothing new.</td></tr>'}</tbody></table></div>
<details {'open' if old and not new else ''}><summary>Seen in an earlier report, still inside the window ({len(old)})</summary>
<div class="wrap"><table id="t2">{head}<tbody>{''.join(row(j) for j in old)}</tbody></table></div></details>
<script>
const f=document.getElementById('f'),e=document.getElementById('e');
function go(){{const s=f.value.toLowerCase(),v=e.value;
document.querySelectorAll('tbody tr[data-elig]').forEach(r=>{{r.style.display=(r.innerText.toLowerCase().includes(s)&&(!v||r.dataset.elig===v))?'':'none'}})}}
f.oninput=go;e.onchange=go;
</script></body></html>"""
    return page


def write_csv(path, jobs):
    with open(path, "w", newline="", encoding="utf-8-sig") as fh:
        w = csv.writer(fh)
        w.writerow(["new", "posted_ist", "company", "title", "stacks", "evidence", "open_to", "location", "pay",
                    "employment", "source", "url", "note"])
        for j in jobs:
            w.writerow(["yes" if j["new"] else "", fmt_dt(j), j["company"], j["title"], ",".join(j["stacks"]), j["evidence"],
                        j["elig"], j["location"], j["salary"] or "", j["employment"] or "", j["ats"], j["url"], j.get("note") or ""])

# ----------------------------------------------------------------------------- discover

def slug_candidates(name):
    base = re.sub(r"\(.*?\)", "", name or "").lower()
    base = re.sub(r"[^a-z0-9 -]", "", base).strip()
    c = {base.replace(" ", ""), base.replace(" ", "-")}
    for x in list(c):
        for suf in ("inc", "llc", "ltd", "pvt", "limited", "corp", "technologies", "technology", "labs"):
            if x.endswith("-" + suf):
                c.add(x[: -len(suf) - 1])
            elif x.endswith(suf) and len(x) > len(suf) + 3:
                c.add(x[: -len(suf)])
    return {x for x in c if 1 < len(x) < 50}


def himalayas_names(max_pages, hours):
    """Company names from the Himalayas public feed (used only to find new boards)."""
    cutoff = int((dt.datetime.now(UTC) - dt.timedelta(hours=hours)).timestamp())
    names, cursor = set(), None
    for page in range(max_pages):
        u = "https://himalayas.app/jobs/api?limit=20" + (f"&cursor={q(cursor)}" if cursor else "")
        st, d = http_json(u, tries=4)
        if st != 200 or not d or not d.get("jobs"):
            break
        for j in d["jobs"]:
            names.add(j.get("companyName"))
        cursor = d.get("nextCursor")
        if not cursor or min(int(j["pubDate"]) for j in d["jobs"]) < cutoff:
            break
        time.sleep(0.8)
    return {n for n in names if n}


EXISTS = dict(
    ashby=lambda s: http_json(f"https://api.ashbyhq.com/posting-api/job-board/{q(s)}", tries=2)[0],
    greenhouse=lambda s: http_json(f"https://boards-api.greenhouse.io/v1/boards/{q(s)}", tries=2)[0],
    lever=lambda s: http_json(f"https://api.lever.co/v0/postings/{q(s)}?mode=json&limit=1", tries=2)[0],
    workable=lambda s: http_json(f"https://apply.workable.com/api/v1/widget/accounts/{q(s)}", tries=2)[0],
)


def cmd_discover(args):
    cfg = load_json(ROOT / "config.json", {})
    workers = args.workers or cfg.get("workers", 40)
    boards = load_json(DATA / "boards.json", {})
    for a in ATS_LIST:
        boards.setdefault(a, [])
    tried = load_json(DATA / "tried.json", {})
    now = dt.datetime.now(UTC)
    slugs = set(read_lines(args.file or DATA / "candidate_slugs.txt")) | {l for l in read_lines(ROOT / "my_companies.txt") if ":" not in l}
    if args.himalayas:
        log(f"Reading company names from Himalayas feed (up to {args.himalayas_pages} pages) ...")
        for n in himalayas_names(args.himalayas_pages, 72):
            slugs |= slug_candidates(n)
    skip_before = (now - dt.timedelta(days=args.retry_days)).isoformat()
    tasks = []
    for s in sorted(slugs):
        if tried.get(s, "") > skip_before:
            continue
        for a in DISCOVER_ATS:
            if s not in boards[a]:
                tasks.append((a, s))
    log(f"{len(slugs)} candidate names, {len(tasks)} board checks to run (skipping names tried in the last {args.retry_days} days).")
    if not tasks:
        return
    found, lock, done = [], threading.Lock(), [0]

    def work(t):
        a, s = t
        st = EXISTS[a](s)
        with lock:
            done[0] += 1
            if st == 200:
                found.append(t)
            if done[0] % 500 == 0:
                log(f"  ... {done[0]}/{len(tasks)} checked, {len(found)} new boards")

    with cf.ThreadPoolExecutor(workers) as ex:
        list(ex.map(work, tasks))
    for a, s in found:
        if s not in boards[a]:
            boards[a].append(s)
    for s in slugs:
        tried[s] = now.isoformat()
    for a in boards:
        boards[a] = sorted(set(boards[a]), key=str.lower)
    save_json(DATA / "boards.json", boards)
    save_json(DATA / "tried.json", tried)
    log(f"Done: {len(found)} new boards added. Totals: " + ", ".join(f"{a}={len(boards[a])}" for a in ATS_LIST))


def cmd_stacks(args):
    cfg = load_json(ROOT / "config.json", {})
    on = set(cfg.get("stacks_enabled", []))
    for n, s in cfg.get("stacks", {}).items():
        log(f"{'*' if n in on else ' '} {n:12} {s.get('description', '')}")
    log("\n* = enabled by default (stacks_enabled in config.json). Use --stacks a,b or --stacks all.")


def main():
    p = argparse.ArgumentParser(description="Remote job finder")
    sub = p.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("run", help="build the job report")
    r.add_argument("--stacks", help="comma list of stacks, or 'all'")
    r.add_argument("--since-hours", type=int, help="look back this many hours (default from config)")
    r.add_argument("--accept", help="eligibility labels to keep, e.g. india,south-asia,apac,worldwide,remote-unspecified")
    r.add_argument("--ats", help="limit to some ATS, e.g. ashby,lever")
    r.add_argument("--workers", type=int)
    r.add_argument("--no-search", action="store_true", help="skip Workable's global search")
    r.add_argument("--no-state", action="store_true", help="do not remember what was shown (for test runs)")
    r.add_argument("--open", action="store_true", help="open the report in the browser when done")
    r.set_defaults(fn=cmd_run)
    d = sub.add_parser("discover", help="find new company boards (slow, run occasionally)")
    d.add_argument("--file", help="candidate names file (default data/candidate_slugs.txt)")
    d.add_argument("--himalayas", action="store_true", help="also take company names from the Himalayas feed")
    d.add_argument("--himalayas-pages", type=int, default=60)
    d.add_argument("--retry-days", type=int, default=30, help="don't re-check a name tried within this many days")
    d.add_argument("--workers", type=int)
    d.set_defaults(fn=cmd_discover)
    s = sub.add_parser("stacks", help="list stacks")
    s.set_defaults(fn=cmd_stacks)
    a = p.parse_args()
    a.fn(a)


if __name__ == "__main__":
    main()
