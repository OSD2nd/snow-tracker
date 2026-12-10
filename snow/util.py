"""Small shared helpers: HTTP with retries, file I/O, time zones."""
import csv, json, os, time, urllib.request
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

UA = "ski-snow-tracker/1.0 (GitHub Actions; non-commercial)"
UTC = timezone.utc


def get(url, tries=3, timeout=45, raw=False, headers=None):
    last = None
    for i in range(tries):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": UA, **(headers or {})})
            with urllib.request.urlopen(req, timeout=timeout) as r:
                body = r.read()
            return body if raw else json.loads(body)
        except urllib.error.HTTPError as e:
            last = e
            if e.code in (400, 404, 429):  # won't get better by retrying now (429 = rate limit)
                break
            time.sleep(3 * (i + 1) * (4 if e.code == 429 else 1))
        except Exception as e:            # network hiccup
            last = e
            time.sleep(3 * (i + 1))
    err = RuntimeError(f"fetch failed: {url[:140]} -> {last}")
    err.code = getattr(last, "code", None)
    raise err


def load(path, default):
    try:
        with open(path) as f:
            return json.load(f)
    except (FileNotFoundError, json.JSONDecodeError):
        return default


def save(path, obj, pretty=False):
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w") as f:
        if pretty:
            json.dump(obj, f, indent=1, sort_keys=True)
        else:
            json.dump(obj, f, separators=(",", ":"), sort_keys=True)
    os.replace(tmp, path)


def read_csv(path):
    try:
        with open(path, newline="") as f:
            return list(csv.DictReader(f))
    except FileNotFoundError:
        return []


def append_csv(path, header, rows):
    if not rows:
        return
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    new = not os.path.exists(path)
    with open(path, "a", newline="") as f:
        w = csv.writer(f)
        if new:
            w.writerow(header)
        w.writerows(rows)


def tz(spec):
    """'fixed:-7' -> fixed UTC offset (BC is on permanent UTC-7; many servers still have the old
    DST rule, so we never ask for America/Vancouver). Anything else is an IANA zone name."""
    if spec.startswith("fixed:"):
        return timezone(timedelta(hours=float(spec.split(":")[1])))
    return ZoneInfo(spec)


def utcnow():
    return datetime.now(UTC).replace(second=0, microsecond=0)


def iso(dt):
    return dt.astimezone(UTC).strftime("%Y-%m-%dT%H:%MZ")


def parse(s):
    s = s.strip().replace("Z", "+00:00")
    d = datetime.fromisoformat(s)
    return d if d.tzinfo else d.replace(tzinfo=UTC)


def rnd(x, n=1):
    return None if x is None else round(x, n)


def snow_ratio(t):
    """Snow-to-water ratio at air temperature t (°C): about 8:1 near freezing, 10:1 at -3 °C,
    15:1 at -10 °C, at most 18:1."""
    if t is None:
        return 10.0
    return 8.0 if t > -1 else min(18.0, 10 + max(0.0, -t - 3) * 0.7)


def snow_ratio_cm(water_mm, t):
    """cm of snow from mm of water already known to be frozen (a snow pillow's gain)."""
    return water_mm * snow_ratio(t) / 10
