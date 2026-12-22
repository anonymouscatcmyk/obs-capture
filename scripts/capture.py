"""
Capture NIMH station observations that are published on meteo.bg but not archived publicly.

Sources
  * https://meteo.bg/bg/izmervania/tochki  - table of the latest observation term (every 3 h)
  * https://meteo.bg/bg/meteoNow           - map image of the same term
    (the image itself is https://info.meteo.bg/i/meteo/png/0/Observations.png, overwritten each term)

What is stored
  * data/observations.csv  - one row per station and observation term, ONLY for stations that are
                             NOT listed in config/covered_stations.json (i.e. not already available
                             from the WMO/SYNOP exchange via Stringmeteo). Any station that appears on
                             the NIMH table and is not in that list is kept automatically.
  * data/revisions.csv     - if NIMH later shows different values for a station/term already stored,
                             the new values are logged here (the first capture stays in observations.csv)
  * archive/map/YYYY/MM/   - every new version of the map image (saved only when its content changes)
  * archive/tmin/YYYY/MM/, archive/tmax/YYYY/MM/
                           - NIMH's maps of the measured minimum and maximum temperatures
                             (https://info.meteo.bg/i/meteo/png/0/Tmin.png and Tmax.png, shown on
                             weather.bg "Текущи данни"); checked every run, saved only when the image
                             changes, i.e. about once a day each (minimum after 06 UTC, maximum after 18 UTC)
  * data/precip_daily.csv  - NIMH's daily precipitation and snow-cover tables for 166 stations
                             (weather.bg "Текущи данни", tables "tRain" and "tSnow"; 24 h from 07:30 the day before
                             to 07:30 local time on the date, snow cover at 07:30; published once a day around 12 h
                             Sofia time). Checked hourly between 08 and 20 UTC; one row per date and station,
                             later changes by NIMH overwrite the row and are logged in data/precip_revisions.csv.
  * data/surface_temp.csv  - weather.bg "Текущи данни", table "tS": the latest synoptic term at ALL ~44 NIMH synoptic
                             stations (air temperature at 2 m with decimals, relative humidity, wind speed, cloud cover
                             in tenths and the modelled temperature of the ground surface). Checked every run; one row
                             per term and station, later changes by NIMH overwrite the row and are logged in
                             data/surface_revisions.csv.
  * data/runs.csv          - one line per run that added rows, saved a map or failed

Notes
  * meteo.bg answers these pages with HTTP 404 but still sends the full page, so the status code is ignored.
  * The time on the page ("19.12.2026 г.14ч.") is local Sofia time; obs_utc is derived from it.
  * Values are stored exactly as shown (e.g. "-0" for temperatures just below zero is kept as text).
"""

import csv
import hashlib
import html
import json
import os
import re
import sys
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import requests

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TABLE_URL = "https://meteo.bg/bg/izmervania/tochki"
MAP_PAGE_URL = "https://meteo.bg/bg/meteoNow"
MAP_FALLBACK_URL = "https://info.meteo.bg/i/meteo/png/0/Observations.png"
MINMAX_URLS = {"tmin": "https://info.meteo.bg/i/meteo/png/0/Tmin.png",
               "tmax": "https://info.meteo.bg/i/meteo/png/0/Tmax.png"}
SOFIA = ZoneInfo("Europe/Sofia")

HEADERS = {
    "User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) "
                  "Chrome/124.0 Safari/537.36",
    "Accept-Language": "bg,en;q=0.8",
    "Referer": "https://meteo.bg/bg/meteoNow",
}

OBS_FIELDS = ["station", "obs_local", "obs_utc", "temp_c", "weather", "weather_icon",
              "wind_speed_ms", "wind_dir", "pressure_hpa", "captured_utc"]
VALUE_FIELDS = ["temp_c", "weather", "weather_icon", "wind_speed_ms", "wind_dir", "pressure_hpa"]
REV_FIELDS = ["station", "obs_local", "captured_utc"] + [f + "_old" for f in VALUE_FIELDS] + \
             [f + "_new" for f in VALUE_FIELDS]
RUN_FIELDS = ["run_utc", "table_ok", "obs_terms", "stations_total", "rows_added",
              "revisions", "map_saved", "note"]


def get(url, timeout=60):
    """GET with a few retries. meteo.bg returns 404 with real content, so only empty bodies count as failure."""
    last = None
    for _ in range(3):
        try:
            r = requests.get(url, headers=HEADERS, timeout=timeout)
            if r.content:
                return r
            last = f"empty body, HTTP {r.status_code}"
        except requests.RequestException as e:
            last = str(e)
    raise RuntimeError(f"could not fetch {url}: {last}")


def clean(cell_html):
    text = re.sub(r"<[^>]+>", " ", cell_html)
    return re.sub(r"\s+", " ", html.unescape(text)).strip()


def parse_table(page):
    """Return a list of dicts, one per station row of the observations table."""
    m = re.search(r"<table[^>]*>(.*?)</table>", page, re.S | re.I)
    if not m or "Станция" not in m.group(1):
        raise RuntimeError("observations table not found on the page")
    rows = []
    for tr in re.findall(r"<tr[^>]*>(.*?)</tr>", m.group(1), re.S | re.I):
        cells = re.findall(r"<td[^>]*>(.*?)</td>", tr, re.S | re.I)
        if len(cells) != 7:
            continue  # header row or unexpected layout
        icon = re.search(r"naborizm/(image\d+)\.\w+", cells[3])
        rows.append({
            "station": clean(cells[0]),
            "time_text": clean(cells[1]),
            "temp_c": clean(cells[2]),
            "weather": clean(cells[3]),
            "weather_icon": icon.group(1) if icon else "",
            "wind_speed_ms": clean(cells[4]),
            "wind_dir": clean(cells[5]),
            "pressure_hpa": clean(cells[6]),
        })
    if not rows:
        raise RuntimeError("observations table has no station rows")
    return rows


def parse_time(text):
    """'19.12.2026 г.14ч.' -> (local 'YYYY-MM-DD HH:00', UTC 'YYYY-MM-DD HH:00')."""
    m = re.search(r"(\d{1,2})\.(\d{1,2})\.(\d{4})\D*?(\d{1,2})\s*ч", text)
    if not m:
        raise ValueError(f"unrecognised date/time: {text!r}")
    d, mo, y, h = map(int, m.groups())
    local = datetime(y, mo, d, h, tzinfo=SOFIA)
    utc = local.astimezone(timezone.utc)
    return local.strftime("%Y-%m-%d %H:00"), utc.strftime("%Y-%m-%d %H:00")


def read_csv(path):
    if not os.path.exists(path):
        return []
    with open(path, newline="", encoding="utf-8") as f:
        return list(csv.DictReader(f))


def append_csv(path, fields, rows):
    if not rows:
        return
    new = not os.path.exists(path)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "a", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=fields)
        if new:
            w.writeheader()
        w.writerows(rows)


def capture_table(now_utc, covered):
    page = get(TABLE_URL).content.decode("utf-8", "replace")
    rows = parse_table(page)

    obs_path = os.path.join(ROOT, "data", "observations.csv")
    existing = {(r["station"], r["obs_local"]): r for r in read_csv(obs_path)}

    added, revisions, terms = [], [], set()
    for r in rows:
        try:
            obs_local, obs_utc = parse_time(r["time_text"])
        except ValueError as e:
            print("WARNING:", e, file=sys.stderr)
            continue
        terms.add(obs_local)
        if r["station"] in covered:
            continue
        rec = {"station": r["station"], "obs_local": obs_local, "obs_utc": obs_utc,
               "captured_utc": now_utc, **{k: r[k] for k in VALUE_FIELDS}}
        key = (r["station"], obs_local)
        old = existing.get(key)
        if old is None:
            added.append(rec)
            existing[key] = rec
        elif any(old.get(k, "") != rec[k] for k in VALUE_FIELDS):
            rev = {"station": r["station"], "obs_local": obs_local, "captured_utc": now_utc}
            for k in VALUE_FIELDS:
                rev[k + "_old"] = old.get(k, "")
                rev[k + "_new"] = rec[k]
            revisions.append(rev)

    append_csv(obs_path, OBS_FIELDS, added)
    # Avoid logging the same revision on every hourly run: keep only revisions not logged before.
    rev_path = os.path.join(ROOT, "data", "revisions.csv")
    seen = {tuple(x.get(f, "") for f in REV_FIELDS if f != "captured_utc") for x in read_csv(rev_path)}
    revisions = [x for x in revisions
                 if tuple(x.get(f, "") for f in REV_FIELDS if f != "captured_utc") not in seen]
    append_csv(rev_path, REV_FIELDS, revisions)

    unknown = sorted({r["station"] for r in rows} - covered)
    return {"terms": sorted(terms), "total": len(rows), "added": len(added),
            "revisions": len(revisions), "kept_stations": unknown}


def capture_map(now):
    """Save the map image if it differs from the last saved one. Returns the saved path or ''."""
    url = MAP_FALLBACK_URL
    try:
        page = get(MAP_PAGE_URL).content.decode("utf-8", "replace")
        m = re.search(r'<img[^>]+src="([^"]*Observations[^"]*\.png)"', page)
        if m:
            url = requests.compat.urljoin(MAP_PAGE_URL, html.unescape(m.group(1)))
    except RuntimeError as e:
        print("WARNING: map page:", e, file=sys.stderr)

    r = get(url)
    if r.status_code != 200 or not r.content.startswith(b"\x89PNG"):
        raise RuntimeError(f"map image not a PNG (HTTP {r.status_code}, {len(r.content)} bytes)")
    digest = hashlib.sha256(r.content).hexdigest()

    state_path = os.path.join(ROOT, "data", "map_state.json")
    state = json.load(open(state_path, encoding="utf-8")) if os.path.exists(state_path) else {}
    if state.get("sha256") == digest:
        return ""

    folder = os.path.join(ROOT, "archive", "map", now.strftime("%Y"), now.strftime("%m"))
    os.makedirs(folder, exist_ok=True)
    name = f"{now.strftime('%Y-%m-%d_%H%MZ')}_{digest[:8]}.png"
    with open(os.path.join(folder, name), "wb") as f:
        f.write(r.content)
    state = {"sha256": digest, "file": f"archive/map/{now:%Y}/{now:%m}/{name}",
             "saved_utc": now.strftime("%Y-%m-%d %H:%M"),
             "last_modified": r.headers.get("Last-Modified", "")}
    with open(state_path, "w", encoding="utf-8") as f:
        json.dump(state, f, ensure_ascii=False, indent=1)
    return state["file"]


def capture_minmax(now):
    """Save the Tmin/Tmax maps when they change. Returns the list of saved paths."""
    state_path = os.path.join(ROOT, "data", "minmax_state.json")
    state = json.load(open(state_path, encoding="utf-8")) if os.path.exists(state_path) else {}
    saved, errors = [], []
    for kind, url in MINMAX_URLS.items():
        try:
            r = get(url)
            if r.status_code != 200 or not r.content.startswith(b"\x89PNG"):
                raise RuntimeError(f"not a PNG (HTTP {r.status_code}, {len(r.content)} bytes)")
            digest = hashlib.sha256(r.content).hexdigest()
            if state.get(kind, {}).get("sha256") == digest:
                continue
            folder = os.path.join(ROOT, "archive", kind, now.strftime("%Y"), now.strftime("%m"))
            os.makedirs(folder, exist_ok=True)
            name = f"{kind}_{now.strftime('%Y-%m-%d_%H%MZ')}_{digest[:8]}.png"
            with open(os.path.join(folder, name), "wb") as f:
                f.write(r.content)
            state[kind] = {"sha256": digest, "file": f"archive/{kind}/{now:%Y}/{now:%m}/{name}",
                           "saved_utc": now.strftime("%Y-%m-%d %H:%M"),
                           "last_modified": r.headers.get("Last-Modified", "")}
            saved.append(state[kind]["file"])
        except Exception as e:
            errors.append(f"{kind}: {e}")
    if saved:
        with open(state_path, "w", encoding="utf-8") as f:
            json.dump(state, f, ensure_ascii=False, indent=1)
    if errors:
        raise RuntimeError("; ".join(errors) + (f" (saved {' '.join(saved)})" if saved else ""))
    return saved


PRECIP_URL = "https://weather.bg/index.php?koiFail=tekushti&lng=0"
PRECIP_FIELDS = ["date", "station_no", "station", "kind", "precip_mm", "precip_raw", "phenomenon",
                 "snow_raw", "rain_table_raw", "norm_month_mm", "captured_utc"]
PREV_FIELDS = ["date", "station_no", "captured_utc", "field", "old", "new"]


_PAGES = {}


def weather_bg():
    """The weather.bg page is read once per run and shared by the precipitation and surface tables."""
    if PRECIP_URL not in _PAGES:
        _PAGES[PRECIP_URL] = get(PRECIP_URL).content.decode("utf-8", "replace")
    return _PAGES[PRECIP_URL]


def _div(page, div_id):
    i = page.find(f'id="{div_id}"')
    if i < 0:
        raise RuntimeError(f"{div_id} not found on weather.bg")
    j = page.find('class="card"', i)
    return page[i:j if j > 0 else len(page)]


def _date(block):
    m = re.search(r"(\d{2})\.(\d{2})\.(\d{4})", block)
    if not m:
        raise RuntimeError("date not found in precipitation table")
    return f"{m.group(3)}-{m.group(2)}-{m.group(1)}"


def parse_precip(page):
    """-> (date, {station_no: row}) from the two tables of weather.bg."""
    snow, rain = _div(page, "tSnow"), _div(page, "tRain")
    d_snow, d_rain = _date(snow), _date(rain)
    rows = {}
    for tr in re.findall(r"<tr[^>]*>(.*?)</tr>", snow, re.S | re.I):
        c = [clean(x) for x in re.findall(r"<td[^>]*>(.*?)</td>", tr, re.S | re.I)]
        if len(c) != 6 or not c[0].isdigit():
            continue
        raw = c[3]
        mm = ""
        if re.fullmatch(r"\d+", raw):
            mm = f"{int(raw) / 10:.1f}"
        rows[c[0]] = {"date": d_snow, "station_no": c[0], "station": c[1], "kind": c[2], "precip_mm": mm,
                      "precip_raw": raw, "phenomenon": c[4], "snow_raw": c[5], "rain_table_raw": "", "norm_month_mm": ""}
    if d_rain == d_snow:
        for tr in re.findall(r"<tr[^>]*>(.*?)</tr>", rain, re.S | re.I):
            c = [clean(x) for x in re.findall(r"<td[^>]*>(.*?)</td>", tr, re.S | re.I)]
            if len(c) != 4 or not c[0].isdigit() or c[0] not in rows:
                continue
            rows[c[0]]["rain_table_raw"], rows[c[0]]["norm_month_mm"] = c[2], c[3]
    if len(rows) < 100:
        raise RuntimeError(f"precipitation table has only {len(rows)} stations")
    return d_snow, rows


def capture_precip(now, now_s):
    """Store NIMH's daily precipitation/snow table. Returns (date, added, changed) or None when skipped."""
    if not (8 <= now.hour <= 20) or now.minute >= 30:
        return None
    date, rows = parse_precip(weather_bg())
    path = os.path.join(ROOT, "data", "precip_daily.csv")
    old = read_csv(path)
    index = {(r["date"], r["station_no"]): k for k, r in enumerate(old)}
    added, revs = 0, []
    for no, r in rows.items():
        r["captured_utc"] = now_s
        k = index.get((date, no))
        if k is None:
            old.append(r); added += 1
            continue
        for f in PRECIP_FIELDS[2:-1]:
            if old[k].get(f, "") != r[f]:
                revs.append({"date": date, "station_no": no, "captured_utc": now_s,
                             "field": f, "old": old[k].get(f, ""), "new": r[f]})
        if any(old[k].get(f, "") != r[f] for f in PRECIP_FIELDS[2:-1]):
            old[k] = r
    if added or revs:
        old.sort(key=lambda r: (r["date"], int(r["station_no"])))
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", newline="", encoding="utf-8") as f:
            w = csv.DictWriter(f, fieldnames=PRECIP_FIELDS)
            w.writeheader(); w.writerows(old)
        append_csv(os.path.join(ROOT, "data", "precip_revisions.csv"), PREV_FIELDS, revs)
    return date, added, len(revs)


SURF_FIELDS = ["term_utc", "station", "temp_c", "rh_pct", "wind_ms", "cloud_tenths", "surface_temp_c", "captured_utc"]
SREV_FIELDS = ["term_utc", "station", "captured_utc", "field", "old", "new"]


def parse_surface(page):
    """-> (term 'YYYY-MM-DD HH:00', [rows]) from weather.bg's table of ground-surface temperature (div tS)."""
    block = _div(page, "tS")
    m = re.search(r"(\d{2})\.(\d{2})\.(\d{4})\s*в\s*(\d{1,2})\s*ч", block)
    if not m:
        raise RuntimeError("term not found in the surface-temperature table")
    term = f"{m.group(3)}-{m.group(2)}-{m.group(1)} {int(m.group(4)):02d}:00"
    # The heading's date is the page's local (Sofia) date, not the term's UTC date: after local midnight the
    # 21 UTC term is shown with the new date. A term later than now therefore belongs to the day before.
    t = datetime.strptime(term, "%Y-%m-%d %H:%M").replace(tzinfo=timezone.utc)
    while t > datetime.now(timezone.utc) + timedelta(minutes=30):
        t -= timedelta(days=1)
    term = t.strftime("%Y-%m-%d %H:%M")
    num = lambda v: v[:-1] if v.endswith(".") else v  # "0." -> "0"
    rows = []
    for tr in re.findall(r"<tr[^>]*>(.*?)</tr>", block, re.S | re.I):
        c = [clean(x) for x in re.findall(r"<td[^>]*>(.*?)</td>", tr, re.S | re.I)]
        if len(c) != 6 or not c[0]:
            continue
        rows.append({"term_utc": term, "station": c[0], "temp_c": num(c[1]), "rh_pct": num(c[2]),
                     "wind_ms": num(c[3]), "cloud_tenths": num(c[4]), "surface_temp_c": num(c[5])})
    if not rows:   # NIMH empties the table for a while around 00 UTC: nothing to save, not an error
        return term, rows
    if len(rows) < 30:
        raise RuntimeError(f"surface-temperature table has only {len(rows)} stations")
    return term, rows


def capture_surface(now_s):
    """Store the latest term of the surface-temperature table. Returns (term, added, changed)."""
    term, rows = parse_surface(weather_bg())
    path = os.path.join(ROOT, "data", "surface_temp.csv")
    old = read_csv(path)
    n0 = len(old)   # drop rows saved under a wrong date before 22 Dec 2026 (term later than its capture)
    old = [r for r in old if r["term_utc"] <= r.get("captured_utc", "9")]
    fixed = n0 - len(old)
    index = {(r["term_utc"], r["station"]): k for k, r in enumerate(old)}
    added, revs = 0, []
    for r in rows:
        r["captured_utc"] = now_s
        k = index.get((term, r["station"]))
        if k is None:
            old.append(r); added += 1
            continue
        ch = [f for f in SURF_FIELDS[2:-1] if old[k].get(f, "") != r[f]]
        revs += [{"term_utc": term, "station": r["station"], "captured_utc": now_s,
                  "field": f, "old": old[k].get(f, ""), "new": r[f]} for f in ch]
        if ch:
            old[k] = r
    if added or revs or fixed:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", newline="", encoding="utf-8") as f:
            w = csv.DictWriter(f, fieldnames=SURF_FIELDS)
            w.writeheader(); w.writerows(old)
        append_csv(os.path.join(ROOT, "data", "surface_revisions.csv"), SREV_FIELDS, revs)
    return term, added, len(revs)


def main():
    now = datetime.now(timezone.utc)
    now_s = now.strftime("%Y-%m-%d %H:%M")
    with open(os.path.join(ROOT, "config", "covered_stations.json"), encoding="utf-8") as f:
        covered = set(json.load(f)["stations"])

    run = {"run_utc": now_s, "table_ok": "0", "obs_terms": "", "stations_total": "",
           "rows_added": "0", "revisions": "0", "map_saved": "", "note": ""}
    errors = []
    try:
        t = capture_table(now_s, covered)
        run.update(table_ok="1", obs_terms=" ".join(t["terms"]), stations_total=str(t["total"]),
                   rows_added=str(t["added"]), revisions=str(t["revisions"]))
        print(f"table: terms {t['terms']}, {t['total']} stations, kept {len(t['kept_stations'])}: "
              f"{', '.join(t['kept_stations'])}; added {t['added']}, revisions {t['revisions']}")
    except Exception as e:  # keep going so the map is still captured
        errors.append(f"table: {e}")
    try:
        saved = capture_map(now)
        run["map_saved"] = saved
        print("map:", saved or "unchanged")
    except Exception as e:
        errors.append(f"map: {e}")
    try:
        mm = capture_minmax(now)
        if mm:
            run["map_saved"] = " ".join(([run["map_saved"]] if run["map_saved"] else []) + mm)
        print("min/max maps:", " ".join(mm) or "unchanged")
    except Exception as e:
        errors.append(f"min/max maps: {e}")

    try:
        pr = capture_precip(now, now_s)
        if pr:
            print(f"precipitation/snow {pr[0]}: added {pr[1]}, changed values {pr[2]}")
    except Exception as e:
        errors.append(f"precipitation: {e}")

    try:
        sf = capture_surface(now_s)
        print(f"surface temperature {sf[0]} UTC: added {sf[1]}, changed values {sf[2]}")
    except Exception as e:
        errors.append(f"surface temperature: {e}")

    run["note"] = "; ".join(errors)
    # Log only runs that changed something or failed, so quiet hourly runs make no commit.
    if run["rows_added"] != "0" or run["revisions"] != "0" or run["map_saved"] or errors:
        append_csv(os.path.join(ROOT, "data", "runs.csv"), RUN_FIELDS, [run])
    if errors:
        print("ERRORS:", run["note"], file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main()
