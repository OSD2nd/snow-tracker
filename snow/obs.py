"""Snow station observations (the "actuals").

Canada: Environment Canada's open data mirror (SWOB-ML) of partner stations: BC snow pillows
(snow water equivalent, often depth, precipitation gauge, temperature) and BC highway avalanche
stations (snow depth, new snow per hour). One XML file per station per hour; the server keeps
about 30 days, so every hour we read is saved in data/obs/ for good.

US: USDA NRCS SNOTEL hourly data (snow depth, snow water equivalent, precipitation, temperature).

Saved per station and month, hourly, all in UTC:
  data/obs/<station>/YYYY-MM.csv  time,depth_cm,swe_mm,pcum_mm,p1h_mm,temp_c,hn1h_cm
"""
import os, re, statistics, xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta

from .util import UTC, get, load, parse, read_csv, save, snow_ratio_cm

COLS = ["time", "depth_cm", "swe_mm", "pcum_mm", "p1h_mm", "temp_c", "hn1h_cm"]
DD = "https://dd.weather.gc.ca"
AWDB = "https://wcc.sc.egov.usda.gov/awdbRestApi/services/v1"


def key(st):
    return (st["net"] + "-" + st["id"]) if st["kind"] == "swob" else st["id"].replace(":", "-")


def _path(st, month):
    return f"data/obs/{key(st)}/{month}.csv"


def load_obs(st, months):
    """{hour (aware UTC): {col: float|None}} for the given 'YYYY-MM' months."""
    out = {}
    for m in months:
        for r in read_csv(_path(st, m)):
            out[parse(r["time"])] = {c: (float(r[c]) if r.get(c) not in (None, "") else None) for c in COLS[1:]}
    return out


def store(st, rows):
    """Merge {hour: row} into the monthly files (newer values win)."""
    by_month = {}
    for t, r in rows.items():
        by_month.setdefault(t.strftime("%Y-%m"), {})[t] = r
    for m, new in by_month.items():
        cur = load_obs(st, [m])
        cur.update(new)
        p = _path(st, m)
        os.makedirs(os.path.dirname(p), exist_ok=True)
        with open(p, "w") as f:
            f.write(",".join(COLS) + "\n")
            for t in sorted(cur):
                r = cur[t]
                f.write(t.strftime("%Y-%m-%dT%H:%MZ") + "," + ",".join(
                    "" if r.get(c) is None else f"{r[c]:g}" for c in COLS[1:]) + "\n")


# ------------------------------------------------------------------ Canada (SWOB-ML)
def _num(v):
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def parse_swob(xml_bytes):
    vals = {}
    for el in ET.fromstring(xml_bytes).iter():
        if el.tag.endswith("element") and "name" in el.attrib and el.attrib["name"] not in vals:
            vals[el.attrib["name"]] = el.attrib.get("value")
    n = lambda k: _num(vals.get(k))
    depth = n("snw_dpth")
    if depth is None:
        depth = n("avg_snw_dpth_pst5mts")
    return {"depth_cm": depth, "swe_mm": n("snw_dpth_wtr_equiv"), "pcum_mm": n("cum_pcpn_gag_wt"),
            "p1h_mm": n("pcpn_amt_pst1hr"), "temp_c": n("air_temp"), "hn1h_cm": n("snwfl_amt_pst1hr")}


def _swob_dir(st, day):
    d = day.strftime("%Y%m%d")
    return f"{DD}/{d}/WXO-DD/observations/swob-ml/partners/{st['net']}/{d}/{st['id']}/"


def fetch_swob(st, days_back=2, have=None, workers=8):
    """New hourly rows for the last `days_back` UTC days (skips hours already saved)."""
    have = have or {}
    today = datetime.now(UTC).date()
    want = []
    for k in range(days_back, -1, -1):
        day = today - timedelta(days=k)
        try:
            html = get(_swob_dir(st, day), raw=True, tries=2).decode("utf-8", "replace")
        except RuntimeError:
            continue
        for fn in sorted(set(re.findall(r'href="([^"]+\.xml)"', html))):
            m = re.match(r"(\d{4})-(\d\d)-(\d\d)-(\d\d)(\d\d)-", fn)
            if not m:
                continue
            t = datetime(*map(int, m.groups()), tzinfo=UTC)
            if t.minute == 0 and t not in have:
                want.append((t, _swob_dir(st, day) + fn))

    def one(item):
        t, url = item
        try:
            return t, parse_swob(get(url, raw=True, tries=2))
        except Exception:
            return t, None
    out = {}
    with ThreadPoolExecutor(workers) as ex:
        for t, row in ex.map(one, want):
            if row:
                out[t] = row
    return out


# ------------------------------------------------------------------ US (SNOTEL)
META = "data/snotel_meta.json"


def fetch_snotel(st, start, end):
    """Hourly rows between start and end (aware UTC)."""
    meta = load(META, {})
    if st["id"] not in meta:
        js = get(f"{AWDB}/stations?stationTriplets={st['id']}&returnStationElementMetadata=false")
        meta[st["id"]] = {"tz": js[0].get("dataTimeZone", -8.0), "name": js[0]["name"]}
        save(META, meta, pretty=True)
    off = timedelta(hours=meta[st["id"]]["tz"])
    b, e = (start + off).strftime("%Y-%m-%d %H:%M"), (end + off).strftime("%Y-%m-%d %H:%M")
    js = get(f"{AWDB}/data?stationTriplets={st['id']}&elements=WTEQ,SNWD,PREC,TOBS&duration=HOURLY"
             f"&beginDate={b.replace(' ', '%20')}&endDate={e.replace(' ', '%20')}", timeout=90)
    out = {}
    conv = {"WTEQ": ("swe_mm", lambda v: v * 25.4), "SNWD": ("depth_cm", lambda v: v * 2.54),
            "PREC": ("pcum_mm", lambda v: v * 25.4), "TOBS": ("temp_c", lambda v: (v - 32) / 1.8)}
    for s in js:
        for el in s.get("data", []):
            code = el["stationElement"]["elementCode"]
            col, f = conv[code]
            for v in el.get("values", []):
                if v.get("value") is None:
                    continue
                t = datetime.strptime(v["date"], "%Y-%m-%d %H:%M").replace(tzinfo=UTC) - off
                row = out.setdefault(t, {c: None for c in COLS[1:]})
                row[col] = round(f(v["value"]), 2)
    return out


def update(st, days_back=2):
    """Fetch recent hours for one station and save them. Returns number of new hours."""
    now = datetime.now(UTC).replace(minute=0, second=0, microsecond=0)
    months = sorted({(now - timedelta(days=k)).strftime("%Y-%m") for k in range(days_back + 1)})
    have = load_obs(st, months)
    if st["kind"] == "swob":
        rows = fetch_swob(st, days_back, have)
    else:
        rows = fetch_snotel(st, now - timedelta(days=days_back), now)
    if rows:
        store(st, rows)
    return len(rows)


# ------------------------------------------------------------------ daily actuals
def _med(xs):
    xs = [x for x in xs if x is not None]
    return statistics.median(xs) if xs else None


def day_actual(obs, start, end):
    """What the station measured over (start, end]. Returns None without enough data.
    new_cm: best estimate of new snow, from (in order) the station's own new-snow sensor,
    the rise in snow depth, or the gain in snow water (x a cold-weather ratio, marked 'est')."""
    hrs = sorted(t for t in obs if start - timedelta(hours=3) <= t <= end + timedelta(hours=1))
    inside = [t for t in hrs if start < t <= end]
    if len(inside) < 16:
        return None
    col = lambda c, ts: [obs[t][c] for t in ts]
    near = lambda t0: [t for t in hrs if abs((t - t0).total_seconds()) <= 2 * 3600]
    out = {"hours": len(inside)}

    temps = [x for x in col("temp_c", inside) if x is not None]
    out["tmax"] = max(temps) if len(temps) >= 12 else None
    out["tmin"] = min(temps) if len(temps) >= 12 else None

    # precipitation (mm water)
    p1 = [x for x in col("p1h_mm", inside) if x is not None]
    p_start, p_end = _med(col("pcum_mm", near(start))), _med(col("pcum_mm", near(end)))
    precip = None
    if p_start is not None and p_end is not None and 0 <= p_end - p_start < 250:
        precip = p_end - p_start
    elif len(p1) >= 20:
        precip = sum(max(0.0, x) for x in p1)
    out["precip"] = precip

    # snow water gain (mm) and depth rise (cm)
    w0, w1 = _med(col("swe_mm", near(start))), _med(col("swe_mm", near(end)))
    out["swe_gain"] = None if w0 is None or w1 is None else w1 - w0
    d0 = _med(col("depth_cm", near(start)))
    depths = [(t, obs[t]["depth_cm"]) for t in hrs if obs[t]["depth_cm"] is not None]
    rise = None
    if d0 is not None and len(depths) >= 16:
        # 5-hour running median removes sensor spikes; peak catches snow before it settles
        roll = [_med([d for t2, d in depths if abs((t2 - t).total_seconds()) <= 2 * 3600])
                for t, _ in depths if start < t <= end]
        roll = [x for x in roll if x is not None]
        if roll:
            rise = max(0.0, max(roll) - d0)
    out["depth_rise"] = rise
    hn = [x for x in col("hn1h_cm", inside) if x is not None]

    if len(hn) >= 20:
        out["new_cm"], out["how"] = sum(max(0.0, x) for x in hn), "sensor"
    elif rise is not None:
        out["new_cm"], out["how"] = rise, "depth"
    elif out["swe_gain"] is not None:
        t_mean = statistics.mean(temps) if temps else -4.0
        out["new_cm"], out["how"] = snow_ratio_cm(max(0.0, out["swe_gain"]), t_mean), "est"
    else:
        out["new_cm"], out["how"] = None, None
    return out
