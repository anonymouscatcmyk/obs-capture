# obs-capture — NIMH observations

NIMH (meteo.bg) publishes the latest station observations every 3 hours, but keeps no public archive of them.
This repository checks the two pages every 30 minutes with GitHub Actions and keeps a record:

- **Table** – https://meteo.bg/bg/izmervania/tochki (station, time, temperature, weather, wind speed and direction, pressure)
- **Map** – https://meteo.bg/bg/meteoNow (image `Observations.png`, saved whenever it changes)

Only stations that are **not** already in the WMO/SYNOP exchange (in sites like Stringmeteo) are written to the table data.
The skipped stations are listed in `config/covered_stations.json`; every other station on the NIMH table is recorded,
including any station NIMH adds later. Remove a name from that list to start recording it.

## Files

| Path | Content |
|---|---|
| `data/observations.csv` | One row per station and observation term. `obs_local` is the time shown by NIMH (Sofia time), `obs_utc` the same in UTC. Values are stored exactly as shown (`-0` kept). `weather_icon` is the NIMH symbol code (e.g. `image05` and `image28` are both labelled "мъгла"). |
| `data/revisions.csv` | Values that NIMH changed after the first capture of a station/term (the first capture stays in observations.csv). |
| `archive/map/YYYY/MM/*.png` | Every new version of the map. File name = capture time (UTC) + short hash. |
| `data/map_state.json` | Hash of the last saved map. |
| `archive/tmin/YYYY/MM/*.png`, `archive/tmax/YYYY/MM/*.png` | NIMH's maps of the measured minimum and maximum temperatures (Tmin.png / Tmax.png, shown on weather.bg). Checked every run, saved only when the image changes: about once a day each (minimum after 06 UTC, maximum after 18 UTC). |
| `data/minmax_state.json` | Hashes of the last saved min/max maps. |
| `data/precip_daily.csv` | NIMH's daily precipitation and snow-cover table for 166 stations (weather.bg "Текущи данни"): date, station number and name, station kind, precipitation in mm (from the table in tenths of mm), phenomenon, snow cover as shown (cm or symbols such as P%A), the value of the second table in mm and the station's December-type monthly norm. 24 h from 07:30 the day before to 07:30 on the date. Checked hourly 08–20 UTC; later changes overwrite the row. |
| `data/precip_revisions.csv` | Every value NIMH changed after it was first saved (date, station, field, old, new). |
| `data/surface_temp.csv` | weather.bg "Текущи данни", table of the ground-surface temperature: the latest synoptic term at all ~43 NIMH synoptic stations — air temperature at 2 m (to 0.1 °C), relative humidity, wind speed, cloud cover in tenths and NIMH's modelled temperature of the grass/snow surface. One row per term and station; checked every run. |
| `data/surface_revisions.csv` | Every value of that table NIMH changed after it was first saved (term, station, field, old, new). |
| `data/runs.csv` | Runs that added data, saved a map or failed. |

## Schedule

`.github/workflows/capture.yml` runs every 30 minutes, at minutes 17 and 47 (UTC), and can be started by hand (Actions → Capture NIMH observations → Run workflow).
A term is lost only if NIMH replaces it before any run sees it (i.e. if all six runs in a 3-hour window fail). For exact run times, trigger the workflow from cron-job.org (see below).

## Notes

- meteo.bg answers with HTTP 404 but sends the full page; the script ignores the status code.
- Run locally: `pip install -r requirements.txt` then `python scripts/capture.py`.

## Exact timing with cron-job.org (optional)

GitHub's scheduler can start runs late or skip them. cron-job.org can start the workflow on time instead:

1. GitHub token: Settings → Developer settings → Personal access tokens → Fine-grained tokens. Give it access to this repository with Actions = "Read and write" (an existing token can be edited to add this repository).
2. cron-job.org → Create cronjob. URL: `https://api.github.com/repos/anonymouscatcmyk/obs-capture/actions/workflows/capture.yml/dispatches`. Schedule: every 30 minutes (e.g. minutes 17 and 47).
3. Advanced: method POST; headers `Authorization: Bearer <token>`, `Accept: application/vnd.github+json`, `X-GitHub-Api-Version: 2022-11-28`, `Content-Type: application/json`; body `{"ref":"main"}`.
4. Test run: response 204 = accepted.
