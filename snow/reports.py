"""The resorts' own morning snow reports.

Read each run between 6:30 am and 2 pm local (the latest read that day is kept), after the resort posts it, and saved to
data/reports/YYYY-MM.csv. The report's "last 24 hours" is the resort's measured new snow for the
snow day ending that morning, which is the same span as our snow day.

Only sites whose robots.txt allows it are read, at most a couple of times a day. Whistler and Vail
(Vail Resorts) and Palisades block automated reading, and Big Sky's robots.txt blocks Claude, so
those come from data/reported.csv (add a line by hand: day,resort,new24_cm,note).
"""
import csv, html, json, os, re
from datetime import datetime, timedelta

from .util import get, read_csv, tz

PATH = "data/reports/{}.csv"
MANUAL = "data/reported.csv"
COLS = ["day", "resort", "read_at", "new24_cm", "overnight_cm", "base_cm", "report_time", "how"]
WINDOW = (6.5, 14.0)   # local hours to read in (the latest read of the morning is kept)
IN = 2.54


def _text(url):
    t = get(url, raw=True, headers={"Accept": "text/html"}).decode("utf-8", "replace")
    t = re.sub(r"(?s)<(script|style)[^>]*>.*?</\1>", " ", t)
    return re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", t)))


def _num(pat, t, group=1):
    m = re.search(pat, t, re.I)
    return float(m.group(group)) if m else None


# ---------------------------------------------------------------- one reader per resort
def red():
    m = get("https://api.redresort.com/report/full")["MountainReport"]
    return {"new24_cm": m.get("Metric24hours"), "overnight_cm": m.get("MetricOvernight"),
            "base_cm": m.get("MetricAlpineSnowDepth"), "report_time": m.get("DateTime")}


def washington():
    t = _text("https://www.mountwashington.ca/the-mountain/snow-report/")
    return {"new24_cm": _num(r"Base Depth \(cm\) (\d+) New Snow", t),
            "base_cm": _num(r"(\d+) Base Depth \(cm\)", t),
            "report_time": (re.search(r"Updated ([A-Z][a-z]+ \d+, \d{4} [\d:]+ ?[ap]m)", t) or [None, None])[1]}


def revelstoke():
    t = _text("https://www.revelstokemountainresort.com/mountain/conditions/snow-report/")
    return {"new24_cm": _num(r"24 hours (\d+) cm", t), "overnight_cm": _num(r"New Snow (\d+) cm", t),
            "base_cm": _num(r"Base Depth (\d+) cm", t)}


def kickinghorse():
    t = _render("https://kickinghorseresort.com/conditions/snow-report/")
    base = _num(r"(\d+) ?cm BASE\b", t)
    m = re.search(r"(\d+) ?cm OVERNIGHT (\d+) ?cm LAST 24 HOURS", t, re.I)
    if m:
        return {"overnight_cm": float(m.group(1)), "new24_cm": float(m.group(2)), "base_cm": base}
    m = re.search(r"(\d+) ?cm (\d+) ?cm OVERNIGHT 48 HOURS (\d+) ?cm (\d+) ?cm 24 HOURS", t, re.I)
    if not m:
        return None
    return {"overnight_cm": float(m.group(1)), "new24_cm": float(m.group(3)), "base_cm": base}


def bigwhite():
    t = _text("https://www.bigwhite.com/")
    return {"new24_cm": _num(r"(\d+) ?CM \d+ ?CM 24hr Snowfall", t), "base_cm": _num(r"(\d+) ?CM \d+ ?CM Snow Base", t)}


def silverstar():
    r = get("https://api.skisilverstar.com/api/v1/dor/drupal/snow-reports?sort=date&direction=desc")[0]
    return {"new24_cm": r["computed"].get("24_hour"), "overnight_cm": r.get("overnight_amount"),
            "base_cm": r.get("base_depth"), "report_time": r.get("date")}


def lakelouise():
    t = _text("https://www.skilouise.com/snow-conditions/")
    m = re.search(r"Mountain Snowfall ([A-Z][a-z]+ \d+, \d{4} \| [\d:]+ ?[ap]m) (\d+) cm [\d.]+ in Overnight (\d+) cm [\d.]+ in Last 24 Hours", t)
    if not m:
        return None
    return {"report_time": m.group(1), "overnight_cm": float(m.group(2)), "new24_cm": float(m.group(3)),
            "base_cm": _num(r"Base (\d+) cm", t)}


def baker():
    t = _text("https://www.mtbaker.us/snow-report/")
    return {"new24_cm": _num(r"(\d+) ″ (\d+) cm 24 HR", t, 2), "overnight_cm": _num(r"(\d+) ″ (\d+) cm NEW SNOW", t, 2),
            "base_cm": _num(r"HEATHER MEADOWS (\d+) ″ (\d+) cm", t, 2)}


def alta():
    # Snowbird publishes a plain-text feed meant for automated readers
    t = get("https://api.snowbird.com/api/v1/dor/agent-friendly/snow-reports", raw=True).decode("utf-8", "replace")
    n = lambda p: _num(p, t)
    v24, vo, base = n(r"24 Hour Total: (\d+(?:\.\d+)?)"), n(r"Overnight snow amount: (\d+(?:\.\d+)?)"), n(r"Base Depth: (\d+)")
    return {"new24_cm": None if v24 is None else v24 * IN, "overnight_cm": None if vo is None else vo * IN,
            "base_cm": None if base is None else base * IN,
            "report_time": (re.search(r"Published Date: ([\d\- :]+)", t) or [None, None])[1]}


def jackson():
    s = get("https://jacksonhole-prod.zaneray.com/api/snow.json")["snow"]
    mid = s.get("midMountain") or {}
    v = lambda k: (mid.get(k) or {}).get("value")
    f = lambda x: None if x in (None, "") else float(str(x).replace(",", "")) * IN
    return {"new24_cm": f(v("newSnowLast24H")), "base_cm": f(v("totalSnowDepth")), "report_time": s.get("lastModified")}


READERS = {"red": red, "washington": washington, "revelstoke": revelstoke, "kickinghorse": kickinghorse,
           "bigwhite": bigwhite, "silverstar": silverstar, "lakelouise": lakelouise, "baker": baker,
           "alta": alta, "jackson": jackson}
MANUAL_ONLY = {"whistler": "Vail Resorts blocks automated reading", "vail": "Vail Resorts blocks automated reading",
               "palisades": "site blocks automated reading", "bigsky": "robots.txt blocks Claude"}


def _render(url):
    """Page text after its JavaScript runs (headless Chromium via Playwright)."""
    from playwright.sync_api import sync_playwright
    with sync_playwright() as p:
        b = p.chromium.launch()
        pg = b.new_page(user_agent="Mozilla/5.0 (ski-snow-tracker; personal, non-commercial)")
        pg.goto(url, wait_until="networkidle", timeout=60000)
        t = pg.inner_text("body")
        b.close()
    return re.sub(r"\s+", " ", t)


# ---------------------------------------------------------------- storage
def load(months):
    """{(resort, 'YYYY-MM-DD'): row} from automatic reads, with hand-entered lines on top."""
    out = {}
    for m in months:
        for r in read_csv(PATH.format(m)):
            out[(r["resort"], r["day"])] = r
    for r in read_csv(MANUAL):
        if r.get("day") and r.get("resort") and r.get("new24_cm") not in (None, ""):
            out[(r["resort"], r["day"])] = {**r, "how": "hand"}
    return out


def _save(month, rows):
    path = PATH.format(month)
    cur = {(r["resort"], r["day"]): r for r in read_csv(path)}
    for r in rows:
        cur[(r["resort"], r["day"])] = r
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", newline="") as f:
        w = csv.DictWriter(f, COLS)
        w.writeheader()
        for k in sorted(cur, key=lambda k: (k[1], k[0])):
            w.writerow({c: cur[k].get(c, "") for c in COLS})


def due(cfg, now, force=False):
    """Resorts whose local time is in the morning reading window now."""
    out = []
    have = load([now.strftime("%Y-%m"), (now - timedelta(days=1)).strftime("%Y-%m")])
    for r in cfg["resorts"]:
        if r["id"] not in READERS:
            continue
        loc = now.astimezone(tz(r["tz"]))
        hr = loc.hour + loc.minute / 60
        # GitHub often skips scheduled runs, so if no run landed in the morning, take the day's
        # report on any later run (resorts post it once in the morning and it stays up all day)
        late = WINDOW[1] <= hr < 23.5 and (r["id"], loc.date().isoformat()) not in have
        if force or WINDOW[0] <= hr < WINDOW[1] or late:
            out.append((r, loc.date()))
    return out


def update(cfg, now, force=False, log=print):
    rows = {}
    for r, day in due(cfg, now, force):
        try:
            v = READERS[r["id"]]()
        except Exception as e:
            log(f"report {r['id']}: FAILED {str(e)[:120]}")
            continue
        if not v or v.get("new24_cm") is None:
            log(f"report {r['id']}: no 24 h number found on the page")
            continue
        fmt = lambda x: "" if x is None else f"{float(x):.1f}"
        row = {"day": day.isoformat(), "resort": r["id"], "read_at": now.strftime("%Y-%m-%dT%H:%MZ"),
               "new24_cm": fmt(v.get("new24_cm")), "overnight_cm": fmt(v.get("overnight_cm")),
               "base_cm": fmt(v.get("base_cm")), "report_time": v.get("report_time") or "", "how": "site"}
        rows.setdefault(day.strftime("%Y-%m"), []).append(row)
        log(f"report {r['id']}: {row['new24_cm']} cm in 24 h")
    for m, rs in rows.items():
        _save(m, rs)
    return sum(len(x) for x in rows.values())


if __name__ == "__main__":
    import sys
    from .util import utcnow
    cfg = json.load(open("config.json"))
    update(cfg, utcnow(), force="--now" in sys.argv)
