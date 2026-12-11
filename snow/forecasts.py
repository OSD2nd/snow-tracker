"""Forecast sources.

Open-Meteo gives each weather model separately (free, no key). Every model is asked for the same
points: each resort's base, mid and top elevation, and the snow station used to check it ("stn").
Open-Meteo shifts temperature to the elevation we ask for, but a coarse model's own snowfall is
worked out at its smoothed (often much lower) ground height, so it shows rain on mountains that
are getting snow. So we also make our own snow number from each model's precipitation and the
elevation-corrected temperature ("snow"); the model's own figure is kept as "snow_om".

NWS (US National Weather Service) official gridpoint forecasts are added for US resorts: those
are forecaster-edited, so they are a different kind of forecast from a raw model.
"""
import re
import urllib.parse
from datetime import timedelta

from .util import get, load, parse, save, snow_ratio, UTC

OM_URL = "https://api.open-meteo.com/v1/forecast"
HOURLY = "temperature_2m,precipitation,snowfall,freezing_level_height,wind_speed_10m,wind_gusts_10m"

# key: (Open-Meteo model name, label, note)
MODELS = {
    "ecmwf": ("ecmwf_ifs025", "ECMWF (Europe)", "European Centre's main model, 25 km, 15 days"),
    "aifs":  ("ecmwf_aifs025_single", "ECMWF AI", "European Centre's machine-learning model"),
    "gfs":   ("gfs_global", "GFS (US)", "US global model, 13-25 km, 16 days"),
    "gem":   ("gem_seamless", "GEM (Canada)", "Environment Canada: HRDPS, then regional, then global"),
    "icon":  ("icon_seamless", "ICON (Germany)", "German weather service model"),
    "ukmo":  ("ukmo_seamless", "UKMO (UK)", "UK Met Office model"),
    "hrdps": ("gem_hrdps_continental", "HRDPS 2.5 km", "Environment Canada high resolution, 2 days"),
    "hrrr":  ("gfs_hrrr", "HRRR 3 km", "US high resolution, 2 days (US only)"),
    "nbm":   ("ncep_nbm_conus", "NBM (US blend)", "US National Blend of Models (US only)"),
}
NWS = ("nws", "NWS official", "US National Weather Service forecast (forecaster-edited)")
# high-resolution models only run a couple of days ahead; asking for more is refused
SHORT_RANGE = {"gem_hrdps_continental": 3, "gfs_hrrr": 3}
# models whose average is the "consensus" line (global models that reach the whole week)
CONSENSUS = ["ecmwf", "gfs", "gem", "icon", "ukmo", "aifs"]
POINTS = ("base", "mid", "top", "stn")


def labels():
    out = {k: {"name": v[1], "note": v[2]} for k, v in MODELS.items()}
    out["nws"] = {"name": NWS[1], "note": NWS[2]}
    out["mean"] = {"name": "Consensus", "note": "Average of " + ", ".join(MODELS[k][1] for k in CONSENSUS)}
    return out


def points(cfg):
    """[(key, lat, lon, elevation m)] for every resort point."""
    out = []
    for r in cfg["resorts"]:
        for p in ("base", "mid", "top"):
            out.append((f"{r['id']}:{p}", r["lat"], r["lon"], r[p]))
        s = r["station"]
        out.append((f"{r['id']}:stn", s["lat"], s["lon"], s["elev"]))
    return out


def snow_cm(p, t):
    """Snow (cm) from precipitation (mm water) and air temperature (°C) at that elevation.
    All snow at 0 °C and colder, all rain at +2 °C, mixed in between. Snow-to-water ratio rises
    as it gets colder: about 8:1 near freezing, 10:1 at -3 °C, 15:1 at -10 °C, at most 18:1."""
    if p is None or t is None or p <= 0:
        return 0.0 if p is not None else None
    frac = 1.0 if t <= 0 else (0.0 if t >= 2 else (2 - t) / 2)
    return p * frac * snow_ratio(t) / 10


def fetch_openmeteo(cfg, model, pts, days):
    """{point key: {hour (aware UTC, end of the hour): row}} for one model. If Open-Meteo refuses
    the whole batch (a point outside a regional model's area), ask resort by resort instead."""
    try:
        return _fetch_openmeteo(model, pts, days)
    except RuntimeError as e:
        if getattr(e, "code", None) != 400:
            raise
    out = {}
    groups = {}
    for p in pts:
        groups.setdefault(p[0].split(":")[0], []).append(p)
    for g in groups.values():
        try:
            out.update(_fetch_openmeteo(model, g, days))
        except RuntimeError as e:
            if getattr(e, "code", None) != 400:
                raise
    return out


def _fetch_openmeteo(model, pts, days):
    q = dict(latitude=",".join(f"{p[1]:.4f}" for p in pts),
             longitude=",".join(f"{p[2]:.4f}" for p in pts),
             elevation=",".join(str(p[3]) for p in pts),
             hourly=HOURLY, models=model, timezone="GMT", past_days=2,
             forecast_days=min(days, SHORT_RANGE.get(model, days)))
    js = get(OM_URL + "?" + urllib.parse.urlencode(q), timeout=60, tries=2)
    if isinstance(js, dict):
        js = [js]
    out = {}
    for (key, *_), loc in zip(pts, js):
        h = loc["hourly"]
        rows = {}
        for i, t in enumerate(h["time"]):
            def v(name):
                arr = h.get(name)
                return arr[i] if arr else None
            p, tt = v("precipitation"), v("temperature_2m")
            if p is None and tt is None:
                continue
            rows[parse(t)] = {"t": tt, "p": p, "s": snow_cm(p, tt), "som": v("snowfall"),
                              "fz": v("freezing_level_height"), "w": v("wind_speed_10m"),
                              "g": v("wind_gusts_10m")}
        if rows:
            out[key] = rows
    return out


# ------------------------------------------------------------------ NWS
NWS_POINTS = "data/nws_points.json"


def _duration_hours(s):
    m = re.fullmatch(r"P(?:(\d+)D)?(?:T(?:(\d+)H)?)?", s)
    return (int(m.group(1) or 0) * 24 + int(m.group(2) or 0)) if m else 1


def _expand(series, amount):
    """NWS values over periods -> {hour end (UTC): value}. Amounts are split evenly over the hours."""
    out = {}
    for v in (series or {}).get("values", []):
        start, dur = v["validTime"].split("/")
        n = max(1, _duration_hours(dur))
        t0 = parse(start)
        for k in range(n):
            val = v["value"]
            if val is not None and amount:
                val = val / n
            out[t0 + timedelta(hours=k + 1)] = val
    return out


def fetch_nws(cfg):
    """{point key: {hour: row}} for US resorts (mid and stn points)."""
    cache = load(NWS_POINTS, {})
    out = {}
    for r in cfg["resorts"]:
        if not r.get("nws"):
            continue
        for pt, lat, lon in (("mid", r["lat"], r["lon"]), ("stn", r["station"]["lat"], r["station"]["lon"])):
            key = f"{r['id']}:{pt}"
            if key not in cache:
                js = get(f"https://api.weather.gov/points/{lat:.4f},{lon:.4f}")
                cache[key] = js["properties"]["forecastGridData"]
                save(NWS_POINTS, cache, pretty=True)
            g = get(cache[key], headers={"Accept": "application/geo+json"})["properties"]
            qpf = _expand(g.get("quantitativePrecipitation"), True)      # mm
            snow = _expand(g.get("snowfallAmount"), True)                 # mm of snow depth
            temp = _expand(g.get("temperature"), False)                   # °C
            gust = _expand(g.get("windGust"), False)                      # km/h
            wind = _expand(g.get("windSpeed"), False)
            rows = {}
            for t in sorted(set(qpf) | set(temp)):
                s = snow.get(t)
                rows[t] = {"t": temp.get(t), "p": qpf.get(t), "s": None if s is None else s / 10,
                           "som": None if s is None else s / 10, "fz": None,
                           "w": wind.get(t), "g": gust.get(t)}
            out[key] = rows
    return out


# ------------------------------------------------------------------ daily totals
def day_totals(rows, start, end, min_hours=22):
    """Totals over hours ending in (start, end]: precip, snow, model snow, temp max/min.
    None if the forecast doesn't cover the whole window."""
    hrs = [rows[t] for t in rows if start < t <= end]
    have = [r for r in hrs if r.get("p") is not None]
    if len(have) < min_hours:
        return None
    temps = [r["t"] for r in hrs if r.get("t") is not None]
    def tot(k):
        xs = [r[k] for r in hrs if r.get(k) is not None]
        return sum(xs) if len(xs) >= min_hours else None
    return {"p": tot("p"), "s": tot("s"), "som": tot("som"),
            "tmax": max(temps) if temps else None, "tmin": min(temps) if temps else None}


def ski_day(rows, start, end):
    hrs = [rows[t] for t in rows if start < t <= end]
    if len(hrs) < 6:
        return None
    def xs(k):
        return [r[k] for r in hrs if r.get(k) is not None]
    t, g, w, fz, s = xs("t"), xs("g"), xs("w"), xs("fz"), xs("s")
    return {"tmax": max(t) if t else None, "tmin": min(t) if t else None,
            "gust": max(g) if g else None, "wind": max(w) if w else None,
            "fz": max(fz) if fz else None, "snow": sum(s) if s else None,
            "rain": sum(r["p"] for r in hrs if r.get("p") and r.get("t") is not None and r["t"] >= 1)}
