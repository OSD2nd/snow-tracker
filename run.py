"""One run: read the snow stations, fetch every forecast, save the track record, score it and
write the website's data (docs/data.json). Runs on GitHub Actions every 3 hours."""
import json, math, os, statistics, sys, time, traceback
from datetime import timedelta

from snow import days as D, forecasts as F, obs as O, outside as X, record as R, reports as REP
from snow.util import iso, load, rnd, save, tz, utcnow

CACHE = ".cache/forecasts"


def log(*a):
    print(*a, flush=True)


def km(a, b, c, d):
    return 111.2 * math.hypot(a - c, (b - d) * math.cos(math.radians(a)))


def with_time_limit(job, seconds):
    """Run job() but give up after `seconds` (a stuck download must not hold up the whole run).
    The worker is a daemon thread, so a stuck one doesn't stop the program from finishing."""
    import threading
    box = {}
    def work():
        try:
            box["v"] = job()
        except Exception as e:
            box["e"] = e
    t = threading.Thread(target=work, daemon=True)
    t.start()
    t.join(seconds)
    if t.is_alive():
        raise RuntimeError(f"no answer within {seconds} s")
    if "e" in box:
        raise box["e"]
    return box["v"]


def fetch_all(cfg, now):
    """{source: {point: {hour: row}}}, and the set of sources fetched fresh this run.
    A source that fails falls back to its last copy (up to 12 h old) for the dashboard only."""
    pts = F.points(cfg)
    fc, fresh = {}, set()
    jobs = [(src, (lambda m=m: F.fetch_openmeteo(cfg, m, pts, cfg.get("forecast_days", 10) + 2)))
            for src, (m, *_r) in F.MODELS.items()]
    jobs.append(("nws", lambda: F.fetch_nws(cfg)))
    os.makedirs(CACHE, exist_ok=True)
    from snow.util import parse
    refresh = cfg.get("model_refresh_hours", 5.5)
    limited = False   # Open-Meteo said "too many requests": don't ask again this run
    for src, job in jobs:
        path = f"{CACHE}/{src}.json"
        old = load(path, None)
        age = (now - parse(old["at"])).total_seconds() / 3600 if old else 99
        if src != "nws" and (age < refresh or limited):
            # models only update every ~6 h: reuse the saved copy (Open-Meteo's free limit is shared)
            if old and age < 12:
                fc[src] = {k: {parse(t): v for t, v in rows.items()} for k, rows in old["d"].items()}
                log(f"forecast {src}: saved copy from {old['at']}")
            else:
                log(f"forecast {src}: skipped (Open-Meteo limit reached this run)")
            continue
        try:
            data = with_time_limit(job, 150)
            if not data:
                raise RuntimeError("empty")
            fc[src] = data
            fresh.add(src)
            save(path, {"at": iso(now), "d": {k: {iso(t): v for t, v in rows.items()} for k, rows in data.items()}})
            log(f"forecast {src}: {len(data)} points")
        except Exception as e:
            if getattr(e, "code", None) == 429 and src != "nws":
                limited = True
            if old and (now - parse(old["at"])).total_seconds() < 12 * 3600:
                fc[src] = {k: {parse(t): v for t, v in rows.items()} for k, rows in old["d"].items()}
                log(f"forecast {src}: FAILED ({e}); using copy from {old['at']}")
            else:
                log(f"forecast {src}: FAILED ({e})")
        if src != "nws":
            time.sleep(8)   # stay well under Open-Meteo's 600 calls/minute (each point counts)
    return fc, fresh


RECENT_DAYS = 28


def rng_at(lines, day, z):
    """{"avcan": {lead: [lo, hi]}} from the saved Avalanche Canada ranges for one snow day."""
    out = {}
    for lead in [0] + R.LEADS:
        best = None
        for issued, lo, hi, _ in lines or []:
            if D.lead_days(issued, day, z) == lead and (best is None or issued > best[0]):
                best = (issued, lo, hi)
        if best:
            out[str(lead)] = [best[1], best[2]]
    return {"avcan": out} if out else {}


def site(cfg, now, fc, table, acts, per, allr, pairs, fcs):
    ranges = X.load_ranges(sorted({(now - timedelta(days=k)).strftime("%Y-%m") for k in range(0, 32, 4)}))
    out = {"updated": iso(now), "labels": {**F.labels(), **X.LABELS}, "report_hour": D.REPORT_HOUR,
           "leads": R.LEADS, "big_cm": R.BIG, "resorts": [], "acc_all": allr}
    for r in cfg["resorts"]:
        z = tz(r["tz"])
        st = r["station"]
        hours = O.load_obs(st, sorted({(now - timedelta(days=k)).strftime("%Y-%m") for k in (0, 2)}))
        latest = max(hours) if hours else None
        cur = {}
        if latest:
            h = hours[latest]
            cur = {"time": iso(latest), "depth": h["depth_cm"], "swe": h["swe_mm"], "temp": h["temp_c"]}
            last24 = O.day_actual(hours, latest - timedelta(hours=24), latest)
            if last24:
                cur["new24"] = rnd(last24["new_cm"]); cur["how24"] = last24["how"]
                cur["precip24"] = rnd(last24["precip"])
        rep = REP.load(sorted({(now - timedelta(days=k)).strftime("%Y-%m") for k in range(0, 33, 3)}))
        mine = sorted((d, v) for (rid, d), v in rep.items() if rid == r["id"])
        if mine and mine[-1][0] >= (now - timedelta(days=2)).date().isoformat():
            d, v = mine[-1]
            cur["rep"] = {"day": d, "new24": rnd(float(v["new24_cm"])), "how": v.get("how"),
                          "base": rnd(float(v["base_cm"])) if v.get("base_cm") else None}
        days = []
        for day, srcs in sorted(table.get(r["id"], {}).items()):
            ent = {"day": day.isoformat(), "fc": {}, "rng": {}}
            for src in X.LABELS:   # latest forecast line from snow-forecast.com / Avalanche Canada
                lines = fcs.get((r["id"], src, day.isoformat()))
                if lines:
                    row = max(lines, key=lambda x: x[0])[2]
                    ent["fc"][src] = {k: rnd(float(row[c])) for k, c in (("b", "base_snow"), ("m", "mid_snow"),
                                      ("t", "top_snow"), ("s", "snow")) if row.get(c)}
                rg = ranges.get((r["id"], day.isoformat()))
                if src == "avcan" and rg:
                    i = max(rg, key=lambda x: x[0])
                    ent["rng"][src] = [i[1], i[2], i[3]]
            for src, v in srcs.items():
                ent["fc"][src] = {pt[0]: rnd(v[pt]["s"]) for pt in ("base", "mid", "top", "stn") if v.get(pt)}
                if v.get("mid"):
                    ent["fc"][src]["p"] = rnd(v["mid"]["p"])
            # ski-day weather: average of the consensus models
            s0, s1 = D.ski_window(day, z)
            ski = {}
            for pt in ("base", "mid", "top"):
                xs = [F.ski_day(fc[s][f"{r['id']}:{pt}"], s0, s1) for s in F.CONSENSUS
                      if s in fc and f"{r['id']}:{pt}" in fc[s]]
                xs = [x for x in xs if x]
                if xs:
                    ski[pt] = {k: rnd(statistics.mean([x[k] for x in xs if x[k] is not None]))
                               for k in ("tmax", "tmin", "gust", "wind", "fz", "snow", "rain")
                               if any(x[k] is not None for x in xs)}
            ent["ski"] = ski
            days.append(ent)
        recent = []
        for k in range(28, 0, -1):
            day = D.today(now, z) - timedelta(days=k)
            a = acts.get(r["id"], {}).get(day)
            p = pairs.get(r["id"], {}).get(day.isoformat(), {})
            if not a and not p:
                continue
            recent.append({"day": day.isoformat(),
                           "act": {kk: (rnd(v) if isinstance(v, float) else v) for kk, v in (a or {}).items()},
                           "fc": {src: {str(l): rnd(v[0]) for l, v in by.items()} for src, by in p.items()},
                           "fcm": {src: {str(l): rnd(v[1]) for l, v in by.items()} for src, by in p.items()},
                           "rng": rng_at(ranges.get((r["id"], day.isoformat())), day, z)})
        # base depth: the resort's reported base, and the snow station's depth at 6 am, each morning
        hrs = O.load_obs(st, sorted({(now - timedelta(days=k)).strftime("%Y-%m") for k in range(0, 33, 3)}))
        base = []
        for k in range(RECENT_DAYS, -1, -1):
            day = D.today(now, z) - timedelta(days=k)
            _, end = D.window(day, z)
            sd = None
            for dh in (0, -1, 1, -2, 2):
                h = hrs.get(end + timedelta(hours=dh))
                if h and h.get("depth_cm") is not None:
                    sd = h["depth_cm"]; break
            rv = rep.get((r["id"], day.isoformat()), {}).get("base_cm")
            rb = rnd(float(rv)) if rv not in (None, "") else None
            if rb is not None or sd is not None:
                base.append({"day": day.isoformat(), "rep": rb, "stn": rnd(sd) if sd is not None else None})
        out["resorts"].append({
            "id": r["id"], "name": r["name"], "region": r["region"], "tz": r["tz"],
            "elev": {"base": r["base"], "mid": r["mid"], "top": r["top"]},
            "station": {"name": st["name"], "elev": st["elev"], "kind": st["kind"],
                        "km": round(km(r["lat"], r["lon"], st["lat"], st["lon"]))},
            "now": cur, "days": days, "recent": recent, "base": base,
            "acc": per.get(r["id"], {}),
            "report": "hand" if r["id"] in REP.MANUAL_ONLY else ("site" if r["id"] in REP.READERS else None),
        })
    lk = X.links(cfg)
    for r in out["resorts"]:
        r["links"] = lk.get(r["id"], {})
    save("docs/data.json", out)


def main():
    cfg = json.load(open("config.json"))
    D.REPORT_HOUR = cfg.get("report_hour", 6)
    now = utcnow()
    log("run at", iso(now))

    try:
        with_time_limit(lambda: REP.update(cfg, now, log=log), 240)
    except Exception as e:
        log(f"resort reports: FAILED {e}")

    t0, slow = time.time(), {}
    for r in cfg["resorts"]:
        feed = r["station"]["kind"]                 # Canadian SWOB feed and US SNOTEL fail separately
        if slow.get(feed, 0) >= 2 or time.time() - t0 > 360:   # a feed is down: don't let it eat the run
            log(f"station {r['id']}: skipped this run ({feed} feed slow)")
            continue
        try:
            n = with_time_limit(lambda st=r["station"]: O.update(st, days_back=2), 90)
            log(f"station {r['id']}: +{n} hours")
            slow[feed] = 0
        except Exception as e:
            slow[feed] = slow.get(feed, 0) + ("no answer" in str(e))
            log(f"station {r['id']}: FAILED {e}")

    fc, fresh = fetch_all(cfg, now)
    table = R.daily(cfg, fc, now)
    live = {rid: {day: {s: v for s, v in srcs.items() if s in fresh or s == "mean"} for day, srcs in per.items()}
            for rid, per in table.items()}
    log("forecast lines saved:", R.record(cfg, live, now))
    try:
        log("outside forecast lines saved:", with_time_limit(lambda: X.update(cfg, now, R.HEADER, log=log), 180))
    except Exception as e:
        log(f"outside forecasts: FAILED {e}")

    log("scoring…")
    first = now.date() - timedelta(days=60)
    acts = R.actuals(cfg, first, now.date())
    # the resorts' own morning reports ride along as a second measurement ("rep_cm")
    months = sorted({(now - timedelta(days=k)).strftime("%Y-%m") for k in range(0, 62, 15)} | {now.strftime("%Y-%m")})
    for (rid, day_s), rep in REP.load(months).items():
        from datetime import date as _d
        day = _d.fromisoformat(day_s)
        if day >= first and rid in acts:
            acts[rid].setdefault(day, {})["rep_cm"] = float(rep["new24_cm"])
            acts[rid][day]["rep_how"] = rep.get("how", "site")
    log("actuals done")
    fcs = R.load_forecasts()
    per, allr, pairs = R.score(cfg, fcs, acts)
    log("scores done")
    site(cfg, now, fc, table, acts, per, allr, pairs, fcs)
    log("site data written")
    sys.stdout.flush()
    if len(fc) < 3:
        sys.exit("most forecast sources failed")


if __name__ == "__main__":
    main()
