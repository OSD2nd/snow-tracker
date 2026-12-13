# Snow Forecast Tracker

Follows every major weather model's snow forecast for 14 ski areas and checks each one against
what a nearby snow station actually measured, so you can see which forecast to trust where,
and how far ahead.

- **Dashboard:** GitHub Pages (`docs/`), rebuilt every 3 hours by `.github/workflows/snow.yml`.
- **Resorts and stations:** `config.json`.
- **Forecasts:** Open-Meteo (ECMWF, ECMWF AI, GFS, GEM, ICON, UKMO, HRDPS, HRRR, NBM) at each
  resort's base/mid/top and at its check station; NWS official gridpoint forecasts for US resorts.
- **Other forecasters** (`snow/outside.py`): snow-forecast.com 6-day resort pages (allowed by its robots.txt)
  and Avalanche Canada regional weather outlooks (BC/AB, saved as ranges in `data/outside/`).
- **Measurements:** BC snow pillows and highway avalanche stations (Environment Canada SWOB-ML
  partner data), USDA SNOTEL for US resorts. Saved hourly in `data/obs/<station>/YYYY-MM.csv`.
- **Track record:** `data/forecasts/YYYY-MM.csv`, one line per forecast per snow day, kept every
  ~6 h or when it moves 2+ cm / 2+ mm. `kind=bf` lines were back-filled from Open-Meteo's archive.

A snow day is the 24 h ending 6 am local (like a morning snow report). Lead 1 = the forecast in
hand when those 24 h started; lead 3 = two days earlier.

Run locally: `python run.py` (no keys needed). Back-fill: `python backfill.py obs 30` and
`python backfill.py forecasts 30`, or run the workflow by hand with "backfill_days".
