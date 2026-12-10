"""One-off: fill in the past so the accuracy pages have something from day one.

  python backfill.py obs 30        station hours for the last 30 days (Canada keeps ~30 days)
  python backfill.py forecasts 30  what each model forecast 1..7 days ahead for the last 30 days,
                                   from Open-Meteo's archive of earlier runs (marked kind=bf)

Back-filled forecasts are approximate on lead: Open-Meteo's "previous day N" is the run made
about N days before each hour, which lines up with our lead N within a few hours.
"""
import json, sys, time, urllib.parse
from datetime import timedelta

from snow import days as D, obs as O
from snow.forecasts import CONSENSUS, MODELS, day_totals, points, snow_cm
from snow.record import HEADER, _f
from snow.util import UTC, append_csv, get, iso, parse, tz, utcnow

PREV = "https://previous-runs-api.open-meteo.com/v1/forecast"


def backfill_obs(cfg, ndays):
    for r in cfg["resorts"]:
        st = r["station"]
        n = O.update(st, days_back=ndays)
        print(f"{r['id']:13s} {O.key(st):22s} +{n} hours", flush=True)


def backfill_forecasts(cfg, ndays):
    now = utcnow()
    pts = points(cfg)
    first = now.date() - timedelta(days=ndays)
    last = now.date() - timedelta(days=1)
    leads = range(1, 8)
    hourly = ",".join(f"{v}_previous_day{k}" for k in leads for v in ("precipitation", "temperature_2m", "snowfall"))
    out_rows = []
    per_src = {}
    for src, (model, *_r) in MODELS.items():
        q = dict(latitude=",".join(f"{p[1]:.4f}" for p in pts), longitude=",".join(f"{p[2]:.4f}" for p in pts),
                 elevation=",".join(str(p[3]) for p in pts), hourly=hourly, models=model, timezone="GMT",
                 start_date=(first - timedelta(days=1)).isoformat(), end_date=(last + timedelta(days=1)).isoformat())
        js = None
        for attempt in range(4):
            try:
                js = get(PREV + "?" + urllib.parse.urlencode(q), timeout=180)
                break
            except RuntimeError as e:
                if getattr(e, "code", None) == 429 and attempt < 3:
                    # Open-Meteo counts each point as a call: wait out the per-minute limit
                    print(f"{src}: busy, waiting a minute", flush=True)
                    time.sleep(65)
                    continue
                print(f"{src}: no archive ({e})", flush=True)
                break
        if js is None:
            continue
        js = js if isinstance(js, list) else [js]
        per_src[src] = {}
        for (key, *_), loc in zip(pts, js):
            h = loc["hourly"]
            for k in leads:
                rows = {}
                P, T, S = (h.get(f"{v}_previous_day{k}") or [] for v in ("precipitation", "temperature_2m", "snowfall"))
                for i, t in enumerate(h["time"]):
                    p = P[i] if i < len(P) else None
                    tt = T[i] if i < len(T) else None
                    if p is None:
                        continue
                    rows[parse(t)] = {"t": tt, "p": p, "s": snow_cm(p, tt), "som": S[i] if i < len(S) else None}
                per_src[src].setdefault(k, {})[key] = rows
        print(f"{src}: ok", flush=True)
        time.sleep(30)

    for r in cfg["resorts"]:
        z = tz(r["tz"])
        day = first
        while day <= last:
            start, end = D.window(day, z)
            for k in leads:
                issued = start - timedelta(hours=(k - 1) * 24 + 1)
                vals_by_src = {}
                for src, by_lead in per_src.items():
                    pts_rows = by_lead.get(k, {})
                    vals = {pt: day_totals(pts_rows.get(f"{r['id']}:{pt}", {}), start, end)
                            for pt in ("base", "mid", "top", "stn")}
                    if vals["stn"]:
                        vals_by_src[src] = vals
                have = [vals_by_src[s] for s in CONSENSUS if s in vals_by_src]
                if len(have) >= 3:
                    m = {}
                    for pt in ("base", "mid", "top", "stn"):
                        xs = [h[pt] for h in have if h[pt]]
                        m[pt] = ({kk: (sum(x[kk] for x in xs if x[kk] is not None) /
                                       max(1, sum(1 for x in xs if x[kk] is not None))) for kk in ("p", "s", "som", "tmax", "tmin")}
                                 if xs else None)
                    vals_by_src["mean"] = m
                for src, v in vals_by_src.items():
                    s = v["stn"]
                    g = lambda pt: (v.get(pt) or {}).get("s")
                    out_rows.append([iso(issued), r["id"], src, day.isoformat(), "bf", _f(s["s"]), _f(s["som"]),
                                     _f(s["p"]), _f(s["tmax"]), _f(s["tmin"]), _f(g("mid")), _f(g("top")), _f(g("base"))])
            day += timedelta(days=1)
    # file by the month each forecast was made, like live lines
    by_month = {}
    for row in out_rows:
        by_month.setdefault(row[0][:7], []).append(row)
    for m, rows in by_month.items():
        append_csv(f"data/forecasts/{m}.csv", HEADER, rows)
    print(f"{len(out_rows)} back-filled forecast lines")


if __name__ == "__main__":
    cfg = json.load(open("config.json"))
    what, n = sys.argv[1], int(sys.argv[2]) if len(sys.argv) > 2 else 30
    D.REPORT_HOUR = cfg.get("report_hour", 6)
    if what == "obs":
        backfill_obs(cfg, n)
    else:
        backfill_forecasts(cfg, n)
