"""Forecast track record and scoring.

Every run, each source's forecast for each resort and snow day is saved to
data/forecasts/YYYY-MM.csv (month the forecast was made), at most every ~6 hours per line unless
it moved by 2+ cm or 2+ mm. Later, each snow day is checked against the station's measurement.

"Lead" = how many days ahead the forecast was made (see days.lead_days): lead 1 is the forecast
in hand the morning before the 24 hours started, lead 3 two days before that, and so on.
"""
import glob, os, statistics
from collections import defaultdict
from datetime import date, timedelta

from . import days as D, obs as O
from .forecasts import CONSENSUS, day_totals
from .util import append_csv, iso, load, parse, read_csv, rnd, save, tz

HEADER = ["issued", "resort", "source", "day", "kind", "snow", "snow_om", "precip", "tmax", "tmin",
          "mid_snow", "top_snow", "base_snow"]
STATE = "data/state.json"
LEADS = [1, 2, 3, 4, 5, 7]
BIG = 10.0       # cm: a "big day"


def _f(x):
    return "" if x is None else f"{x:.1f}"


def daily(cfg, fc, now):
    """{resort: {day: {source: {pt: totals}}}} for the snow days from today on."""
    out = {}
    for r in cfg["resorts"]:
        z = tz(r["tz"])
        first = D.today(now, z)
        per = {}
        for k in range(cfg.get("forecast_days", 10) + 1):
            day = first + timedelta(days=k)
            start, end = D.window(day, z)
            srcs = {}
            for src, pts in fc.items():
                vals = {}
                for pt in ("base", "mid", "top", "stn"):
                    rows = pts.get(f"{r['id']}:{pt}")
                    if rows:
                        t = day_totals(rows, start, end)
                        if t:
                            vals[pt] = t
                if "stn" in vals or "mid" in vals:
                    srcs[src] = vals
            # consensus: average of the global models that have this day
            mean = {}
            for pt in ("base", "mid", "top", "stn"):
                have = [srcs[s][pt] for s in CONSENSUS if s in srcs and pt in srcs[s]]
                if len(have) >= 3:
                    mean[pt] = {k2: (statistics.mean([h[k2] for h in have if h[k2] is not None])
                                     if any(h[k2] is not None for h in have) else None)
                                for k2 in ("p", "s", "som", "tmax", "tmin")}
            if mean:
                srcs["mean"] = mean
            if srcs:
                per[day] = srcs
        out[r["id"]] = per
    return out


def record(cfg, table, now):
    """Append forecast lines that are new or have changed. Returns how many were written."""
    state = load(STATE, {})
    rows = []
    stamp = iso(now)
    for rid, per in table.items():
        for day, srcs in per.items():
            for src, v in srcs.items():
                s = v.get("stn")
                if not s:
                    continue
                k = f"{rid}|{src}|{day}"
                prev = state.get(k)
                if prev:
                    age = (now - parse(prev[0])).total_seconds() / 3600
                    moved = abs((s["s"] or 0) - prev[1]) >= 2 or abs((s["p"] or 0) - prev[2]) >= 2
                    if age < 5.5 and not moved:
                        continue
                g = lambda pt: (v.get(pt) or {}).get("s")
                rows.append([stamp, rid, src, day.isoformat(), "live", _f(s["s"]), _f(s["som"]),
                             _f(s["p"]), _f(s["tmax"]), _f(s["tmin"]), _f(g("mid")), _f(g("top")),
                             _f(g("base"))])
                state[k] = [stamp, s["s"] or 0, s["p"] or 0]
    # forget state for days long past
    cutoff = (now.date() - timedelta(days=3)).isoformat()
    state = {k: v for k, v in state.items() if k.split("|")[2] >= cutoff}
    append_csv(f"data/forecasts/{now.strftime('%Y-%m')}.csv", HEADER, rows)
    save(STATE, state, pretty=False)
    return len(rows)


def load_forecasts():
    """{(resort, source, day): [(issued, kind, row), ...]} from every month file."""
    out = defaultdict(list)
    for p in sorted(glob.glob("data/forecasts/*.csv")):
        for r in read_csv(p):
            out[(r["resort"], r["source"], r["day"])].append((parse(r["issued"]), r["kind"], r))
    return out


def actuals(cfg, first, last):
    """{resort: {day: actual}} for snow days first..last, from the saved station hours."""
    out = {}
    for r in cfg["resorts"]:
        z = tz(r["tz"])
        months = set()
        d = first - timedelta(days=1)
        while d <= last + timedelta(days=1):
            months.add(d.strftime("%Y-%m"))
            d += timedelta(days=1)
        hours = O.load_obs(r["station"], sorted(months))
        per = {}
        d = first
        while d <= last:
            start, end = D.window(d, z)
            a = O.day_actual(hours, start, end)
            if a:
                per[d] = a
            d += timedelta(days=1)
        out[r["id"]] = per
    return out


def at_lead(lines, day, z, lead):
    """The latest forecast line made `lead` days ahead (live lines win over back-filled ones)."""
    best = None
    for issued, kind, row in lines:
        if D.lead_days(issued, day, z) != lead:
            continue
        rank = (kind == "live", issued)
        if best is None or rank > best[0]:
            best = (rank, row)
    return best[1] if best else None


def _num(x):
    return float(x) if x not in (None, "") else None


def score(cfg, fcs, acts):
    """Accuracy per resort, source and lead, plus all resorts together.
    Returns ({resort: {src: {lead: stats}}}, {src: {lead: stats}}, pairs) where pairs holds
    {resort: {day: {src: {lead: forecast snow cm}}}} for charts."""
    bucket = defaultdict(list)       # (resort|*, src, lead) -> [(fc_row, actual)]
    pairs = defaultdict(lambda: defaultdict(dict))
    zs = {r["id"]: tz(r["tz"]) for r in cfg["resorts"]}
    for (rid, src, day_s), lines in fcs.items():
        day = date.fromisoformat(day_s)
        a = acts.get(rid, {}).get(day)
        z = zs.get(rid)
        if z is None:
            continue
        for lead in [0] + LEADS:
            row = at_lead(lines, day, z, lead)
            if not row:
                continue
            pairs[rid][day_s].setdefault(src, {})[lead] = (_num(row["snow"]), _num(row["mid_snow"]))
            if a and lead:
                bucket[(rid, src, lead)].append((row, a))
                bucket[("*", src, lead)].append((row, a))
    per, allr = defaultdict(lambda: defaultdict(dict)), defaultdict(dict)
    for (rid, src, lead), items in bucket.items():
        st = stats(items)
        if rid == "*":
            allr[src][lead] = st
        else:
            per[rid][src][lead] = st
    return per, allr, pairs


def stats(items):
    def errs(fk, ak):
        e = []
        for row, a in items:
            f, x = _num(row[fk]), a.get(ak)
            if f is not None and x is not None:
                e.append(f - x)
        return e
    out = {"n": len(items)}
    for name, fk, ak in (("snow", "snow", "new_cm"), ("snow_om", "snow_om", "new_cm"),
                         ("precip", "precip", "precip"), ("tmax", "tmax", "tmax"), ("tmin", "tmin", "tmin"),
                         ("rep", "mid_snow", "rep_cm")):
        e = errs(fk, ak)
        if len(e) >= 3:
            out[name] = {"n": len(e), "mae": rnd(statistics.mean(abs(x) for x in e), 2),
                         "bias": rnd(statistics.mean(e), 2)}
    # big days (10+ cm): caught, missed, false alarms
    out["big"] = _big(items, "snow", "new_cm")
    out["big_rep"] = _big(items, "mid_snow", "rep_cm")
    return out


def _big(items, fk, ak):
    hit = miss = false = 0
    for row, a in items:
        f, x = _num(row[fk]), a.get(ak)
        if f is None or x is None:
            continue
        if x >= BIG and f >= BIG * 0.6:
            hit += 1
        elif x >= BIG:
            miss += 1
        elif f >= BIG and x < BIG * 0.5:
            false += 1
    return {"hit": hit, "miss": miss, "false": false}
