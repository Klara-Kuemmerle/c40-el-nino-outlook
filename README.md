# C40 El Niño Outlook

How temperature, rainfall, rainy days and relative humidity in the 97 C40 cities have responded to El Niño since 1951, and what that implies for December 2026 – May 2027.

**Live site:** https://klara-kuemmerle.github.io/c40-el-nino-outlook/

Developed by Klara Kuemmerle and Peter Huybers, Department of Earth and Planetary Sciences, Harvard University.

## What it does

For every city, season (Dec–Feb and Mar–May) and variable, one regression is fitted to the 75 seasons from 1951 to 2025:

```
y(t) = a + b · RONI(Sep–Nov, t−1) + c · (t − t̄) + error
```

- **b** is El Niño's effect per +1 °C of the Sep–Nov Relative Oceanic Niño Index (RONI).
- **c** is the long-term trend, so the El Niño effect is measured separately from warming.
- **Confidence** comes from the p-value of b. Strong means it survives a Benjamini–Hochberg false-discovery-rate correction at 5% across all 776 tests (97 cities × 2 seasons × 4 variables). Clear is p < 0.05, Suggestive is 0.05 ≤ p < 0.10, and anything else is No identifiable effect.
- **The 2027 outlook** combines the trend and the El Niño effect at this year's RONI. It is given as the chance of a below-, near- or above-normal season relative to 1991–2020.

The same model is fitted with quantile regression (5th, 50th and 95th percentiles of daily values) to show whether El Niño shifts the coolest and hottest days differently. Every city is also checked against its nearest long-running weather station. Where a station record is long enough, rainfall and rainy days come from the station.

The full method, the label definitions and the caveats are on the site's [Data & Methods](https://klara-kuemmerle.github.io/c40-el-nino-outlook/#methods) page.

## Data

| Source | Used for |
|---|---|
| ERA5 reanalysis (Copernicus Climate Change Service), one grid point per city | Daily mean temperature, rainfall and relative humidity |
| NOAA GHCN-Daily and GSOD | Station check for every city, and station rainfall where the record allows |
| NOAA CPC Relative Oceanic Niño Index (RONI) | El Niño index, Sep–Nov before each season |

## Repository layout

```
site/                 the static site (index.html + data/), deployed to GitHub Pages
  data/cities.json    index of all cities with their labels
  data/meta.json      run settings, RONI estimate, label thresholds
  data/city/*.json    one file per city
code/                 the pipeline (run.py runs it end to end)
data/cities.csv       the 97 cities with coordinates
data/processed/       the fitted tables and facts
data/raw/             CPC ENSO discussion used for the RONI estimate (RONI file downloaded on run)
docs/                 generated city descriptions and the generator notes
C40_ENSO_outlook.xlsx the ERA5 fits with labels and outlook as live formulas
```

### Main tables in `data/processed/`

| File | Contents |
|---|---|
| `linear_results.csv` | ERA5 fits: trend, El Niño effect, p-value, FDR flag, for every city, season and variable |
| `quantile_results.csv` | Quantile fits at the 5th, 50th and 95th percentiles, with bootstrap uncertainty |
| `station_results.csv` | The same model fitted to the nearest weather station, and its agreement with ERA5 |
| `city_facts.json` | Labels, sizes, return periods and the 2027 outlook from the ERA5 fits |
| `city_facts_final.json` | `city_facts.json` with station rainfall, physical limits and the wording rule applied. **This is what the site reads.** |
| `city_descriptions.json` | The plain-language text shown on each city page |
| `seasonal_panel.csv`, `station_seasonal.csv` | Seasonal values per city and year (ERA5 and station) |

### The workbook

`C40_ENSO_outlook.xlsx` holds the ERA5 fits. The confidence and size labels, the 2027 outlook, the tercile chances and the outlook wording are live formulas. Entering a new Sep–Nov RONI in `Settings!B4` updates every outlook. The workbook shows the pure ERA5 analysis: where the site's rainfall comes from a weather station, `station_results.csv` and `city_facts_final.json` are the reference. `code/validate_workbook.py` evaluates every formula in Python and checks it against `city_facts.json`.

## Running the pipeline

Python 3.10 or later.

```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
```

**Inputs that are not stored in the repository** (too large, or downloaded fresh):

1. `data/processed/daily_panel.parquet`: the daily ERA5 panel for all 97 cities. Download it from the [latest release](https://github.com/Klara-Kuemmerle/c40-el-nino-outlook/releases/latest) and place it in `data/processed/`.
2. `data/raw/RONI.ascii.txt`: the RONI index from CPC:
   ```bash
   curl -o data/raw/RONI.ascii.txt https://www.cpc.ncep.noaa.gov/data/indices/RONI.ascii.txt
   ```
3. `data/stations/`: weather-station records. Fetch them with
   ```bash
   .venv/bin/python code/00_fetch_stations.py
   ```
   This needs internet access to NOAA and takes 30–60 minutes the first time (downloads are cached). Without it, the station comparison is skipped and the stored `data/processed/station_results.csv` is used as it is.

**Run everything:**

```bash
# current release: CPC's central estimate of the Sep–Nov 2026 RONI (+2.53 ± 0.25 °C)
.venv/bin/python code/run.py --roni-cpc data/raw/cpc_enso_discussion_2026-10-08.json

# once CPC has published the observed Sep–Nov value in RONI.ascii.txt, no option is needed
.venv/bin/python code/run.py
```

The quantile step takes about 20 minutes on seven cores. Add `--skip-quantiles` to reuse `quantile_results.csv` when only the outlook or the text has changed. `--roni X --roni-sd Y --roni-source "..."` sets the index by hand.

### Steps

| Script | Does |
|---|---|
| `01_seasonal_panel.py` | Daily panel → seasonal panel |
| `02_fit_linear.py` | Seasonal panel → `linear_results.csv` (trend, El Niño effect, FDR) |
| `03_fit_quantiles.py` | Daily panel → `quantile_results.csv` (5th/50th/95th, year-block bootstrap) |
| `04_build_facts.py` | Tables → `city_facts.json` + `facts_meta.json` (labels, outlook) |
| `05_write_paragraphs.py` | Facts → `docs/city_paragraphs.md` |
| `09_station_compare.py` | Station records → `station_results.csv` |
| `09b_final_facts.py` | `city_facts` + station results → `city_facts_final.json` |
| `05b_write_descriptions.py` | Final facts → `docs/city_descriptions.md` + `city_descriptions.json` (the site text) |
| `06_export_site.py` | Everything → `site/data/` |
| `07_build_workbook.py` | Tables → `C40_ENSO_outlook.xlsx` |
| `validate_workbook.py` | Checks the workbook's formulas against `city_facts.json` |
| `08_plots.py` | One figure per city in `figures/` |

Each script can also be run on its own. `validate.py`, `validate_json.py` and `validate_quantiles.py` compare a rebuilt table or JSON file with an earlier copy, to confirm a rerun reproduces it.

## Viewing the site locally

```bash
python3 -m http.server --directory site
```

Then open http://localhost:8000. Pushing changes under `site/` to `main` redeploys the live site through `.github/workflows/deploy-site.yml`.

## Caveats

- One ERA5 grid point (about 25 km) stands for each city, which smooths coastal and urban effects. ERA5 rainfall is model-generated, so where rainfall stays ERA5 its direction is more dependable than its amount.
- The Sep–Nov 2026 RONI is beyond the largest value in the fit (+2.22 °C, 1997), so the outlook extends past the fitted range.
- El Niño is the only climate driver in the model; the Indian Ocean Dipole and Atlantic patterns are not included.
- The analysis measures the weather hazard only, not vulnerability or risk.

## Citation

Kuemmerle, K. and Huybers, P. (2026). *C40 El Niño Outlook.* Department of Earth and Planetary Sciences, Harvard University. https://klara-kuemmerle.github.io/c40-el-nino-outlook/
