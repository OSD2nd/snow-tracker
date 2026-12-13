"""Forecasts published by people and sites other than the raw weather models.

  sfc    snow-forecast.com 6-day page (their robots.txt allows /resorts/*/6day/* for every agent).
         Snow in cm for AM (7-13), PM (13-19) and night (19-7) at bottom, mid and top lifts.
         Snow by the morning of day D = AM + PM + night of day D-1.
  avcan  Avalanche Canada's public forecast for the region (BC and Alberta only). The weather
         summary gives ranges like "5 to 10 cm" per period; "Saturday" and "Saturday night" both
         count toward snow by Sunday morning. The middle of the range is what gets scored; the
         range is kept too so the page can say whether the snow landed inside it.

Each is fetched at most every few hours. A forecast line is saved once per issue time, with the
issue time the site states (so "made the day before" means the same thing as for the models).
"""
import html, re, urllib.parse
from datetime import date, datetime, timedelta

from .forecasts import CONSENSUS, MODELS
from .util import UTC, append_csv, get, iso, load, parse, read_csv, save, tz

SFC_SLUG = {"red": "Red-Mountain", "washington": "Mount-Washington", "whistler": "Whistler-Blackcomb",
            "revelstoke": "Revelstoke", "kickinghorse": "Kicking-Horse", "bigwhite": "Big-White",
            "silverstar": "Silver-Star", "lakelouise": "Lake-Louise", "baker": "Mount-Baker",
            "palisades": "Squaw-Valley-USA", "alta": "Alta", "jackson": "Jackson-Hole",
            "bigsky": "Big-Sky", "vail": "Vail"}
AVCAN = {"red", "washington", "whistler", "revelstoke", "kickinghorse", "bigwhite", "silverstar", "lakelouise"}
LABELS = {
    "sfc": {"name": "Snow-Forecast.com", "note": "snow-forecast.com's 6-day resort forecast (mid-mountain)"},
    "avcan": {"name": "Avalanche Canada", "note": "Avalanche Canada's regional weather outlook (treeline), a range"},
}
EVERY = {"sfc": 6.0, "avcan": 3.0}     # hours between fetches
STATE = "data/outside_state.json"
URLS = {}   # resort -> link to Avalanche Canada's current forecast for its region
RANGES = "data/outside/{}.csv"
RCOLS = ["issued", "resort", "source", "day", "lo", "hi", "text"]
MONTHS = {m: i for i, m in enumerate(["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep",
                                       "oct", "nov", "dec"], 1)}


# ------------------------------------------------------------------ snow-forecast.com
def _sfc_page(slug, elev):
    t = get(f"https://www.snow-forecast.com/resorts/{slug}/6day/{elev}", raw=True,
            headers={"Accept": "text/html"}).decode("utf-8", "replace")
    m = re.search(r"Issued:</div><span[^>]*><b>([^<]+)</b>", t)
    issued = None
    if m:   # "3&thinsp;am 13 Dec 2026" (resort local time)
        s = html.unescape(m.group(1)).replace(" ", " ")
        mm = re.match(r"(\d+)\s*(am|pm)\s+(\d+)\s+(\w{3})\w*\s+(\d{4})", s, re.I)
        if mm:
            h = int(mm.group(1)) % 12 + (12 if mm.group(2).lower() == "pm" else 0)
            issued = (int(mm.group(5)), MONTHS[mm.group(4).lower()], int(mm.group(3)), h)
    heads = [(d, int(c)) for c, d in re.findall(r'colspan="(\d)"[^>]*?data-date="([\d-]+)"', t)]
    i = t.find('data-row="snow"')
    row = t[i:t.find("</tr>", i)]
    cells = re.findall(r'<div class="snow-amount"[^>]*>(.*?)</div>', row)
    vals = []
    for c in cells:
        n = re.search(r'snow-amount__value[^"]*">([\d.]+)<', c)
        vals.append(float(n.group(1)) if n else 0.0)
    out, k = {}, 0
    for d, n in heads:
        part = vals[k:k + n]
        k += n
        if n == 3 and len(part) == 3:       # only whole days (AM, PM, night)
            out[date.fromisoformat(d) + timedelta(days=1)] = sum(part)
    return issued, out


def fetch_sfc(r):
    slug = SFC_SLUG.get(r["id"])
    if not slug:
        return None
    issued, per = None, {}
    for elev, key in (("bot", "base"), ("mid", "mid"), ("top", "top")):
        iss, days = _sfc_page(slug, elev)
        issued = issued or iss
        for d, v in days.items():
            per.setdefault(d, {})[key] = v
    if not issued or not per:
        return None
    y, mo, dd, h = issued
    when = datetime(y, mo, dd, h, tzinfo=tz(r["tz"])).astimezone(UTC)
    return when, {d: {**v, "lo": None, "hi": None, "text": ""} for d, v in per.items() if "mid" in v}


# ------------------------------------------------------------------ Avalanche Canada
WEEKDAYS = ["monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"]


def parse_snow(text):
    """(lo, hi) cm of snow in one period's text, or (0, 0) if none is mentioned."""
    t = text.lower().replace("–", " to ").replace("-", " to ")
    if re.search(r"no (new )?snow|no precipitation|dry", t) and "cm" not in t:
        return 0.0, 0.0
    m = re.search(r"(\d+)\s*to\s*(\d+)\s*cm", t)
    if m:
        return float(m.group(1)), float(m.group(2))   # "5 to 10 cm, up to 20 in the north": the range
    m = re.search(r"up to (\d+)\s*cm", t)
    if m:
        return 0.0, float(m.group(1))
    m = re.search(r"(\d+)\s*cm", t)
    if m and "snow" in t:
        v = float(m.group(1))
        return v, v
    if "trace" in t or "flurr" in t:
        return 0.0, 1.0
    return 0.0, 0.0


def fetch_avcan(r):
    if r["id"] not in AVCAN:
        return None
    d = get(f"https://api.avalanche.ca/forecasts/en/products/point?lat={r['lat']}&long={r['lon']}")
    rep = d.get("report") or {}
    w = [s for s in rep.get("summaries") or [] if "weather" in (s.get("type") or {}).get("value", "")]
    if not w or not rep.get("dateIssued"):
        return None
    issued = parse(rep["dateIssued"])
    if d.get("url"):
        URLS[r["id"]] = d["url"]
    z = tz(rep.get("timezone") or r["tz"])
    local = issued.astimezone(z).date()
    parts = [p.strip() for p in re.split(r"<[^>]+>", html.unescape(w[0]["content"])) if p.strip()]
    per, cur = {}, None
    for p in parts:
        m = re.fullmatch(r"(monday|tuesday|wednesday|thursday|friday|saturday|sunday)( night)?", p.strip().lower())
        if m:
            wd = WEEKDAYS.index(m.group(1))
            ahead = (wd - local.weekday()) % 7
            cur = local + timedelta(days=ahead) + timedelta(days=1)   # counts toward the next morning
            per.setdefault(cur, {"lo": 0.0, "hi": 0.0, "text": []})
            continue
        if cur is None or p in (".", ",") or p.lower().startswith(("more details", "mountain weather forecast")):
            continue
        lo, hi = parse_snow(p)
        per[cur]["lo"] += lo
        per[cur]["hi"] += hi
        per[cur]["text"].append(p)
    out = {}
    for day, v in per.items():
        mid = (v["lo"] + v["hi"]) / 2
        out[day] = {"mid": mid, "lo": v["lo"], "hi": v["hi"], "text": " ".join(v["text"])[:300]}
    return issued, out


# ------------------------------------------------------------------ update + save
def update(cfg, now, header, log=print):
    """Fetch what's due and append new forecast lines. Returns number of lines written."""
    st = load(STATE, {})
    rows, rng = [], []
    for src, fn in (("sfc", fetch_sfc), ("avcan", fetch_avcan)):
        last = st.get("last_" + src)
        if last and (now - parse(last)).total_seconds() / 3600 < EVERY[src] - 0.2:
            continue
        ok = 0
        for r in cfg["resorts"]:
            try:
                got = fn(r)
            except Exception as e:
                log(f"{src} {r['id']}: FAILED {e}")
                continue
            if not got:
                continue
            issued, per = got
            ok += 1
            key = f"{src}|{r['id']}"
            if st.get(key) == iso(issued):
                continue       # already saved this issue
            st[key] = iso(issued)
            for day, v in sorted(per.items()):
                if day < issued.astimezone(tz(r["tz"])).date():
                    continue
                f = lambda x: "" if x is None else f"{x:.1f}"
                rows.append([iso(issued), r["id"], src, day.isoformat(), "live", f(v.get("mid")), "", "", "", "",
                             f(v.get("mid")), f(v.get("top")), f(v.get("base"))])
                if src == "avcan":
                    rng.append([iso(issued), r["id"], src, day.isoformat(), f(v["lo"]), f(v["hi"]), v["text"]])
        log(f"{src}: {ok} resorts")
        if ok:
            st["last_" + src] = iso(now)
    for rid, u in URLS.items():
        st["url|" + rid] = u
    month = now.strftime("%Y-%m")
    append_csv(f"data/forecasts/{month}.csv", header, rows)
    append_csv(RANGES.format(month), RCOLS, rng)
    save(STATE, st, pretty=True)
    return len(rows)


def load_ranges(months):
    """{(resort, day): (issued, lo, hi, text)} keeping every issue: {(resort, day): [..]}"""
    out = {}
    for m in months:
        for r in read_csv(RANGES.format(m)):
            out.setdefault((r["resort"], r["day"]), []).append(
                (parse(r["issued"]), float(r["lo"]), float(r["hi"]), r["text"]))
    return out


def links(cfg):
    """{resort: {source: url}} where each forecast can be seen for that resort."""
    st = load(STATE, {})
    out = {}
    for r in cfg["resorts"]:
        lat, lon = r["lat"], r["lon"]
        # Open-Meteo's chart page for that exact model at the resort (mid-mountain), the same data scored here
        zone = "America/Vancouver" if r["tz"].startswith("fixed") else r["tz"]
        def om(models):
            return ("https://open-meteo.com/en/docs?" + urllib.parse.urlencode({
                "latitude": f"{lat:.3f}", "longitude": f"{lon:.3f}", "elevation": r["mid"],
                "hourly": "snowfall,precipitation,temperature_2m", "models": models,
                "timezone": zone, "forecast_days": 7}, safe=",/"))
        L = {k: om(v[0]) for k, v in MODELS.items()}
        L["mean"] = om(",".join(MODELS[k][0] for k in CONSENSUS))
        if r["id"] in SFC_SLUG:
            L["sfc"] = f"https://www.snow-forecast.com/resorts/{SFC_SLUG[r['id']]}/6day/mid"
        if r["id"] in AVCAN:
            L["avcan"] = st.get("url|" + r["id"]) or "https://avalanche.ca/"
        if r.get("nws"):
            L["nws"] = f"https://forecast.weather.gov/MapClick.php?lat={lat:.4f}&lon={lon:.4f}"
        out[r["id"]] = L
    return out
