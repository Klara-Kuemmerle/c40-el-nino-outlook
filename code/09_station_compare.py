"""Fit the same model to weather-station records and compare with ERA5, city by city.

    python code/09_station_compare.py [--stations data/stations/station_daily.parquet]

Input: data/stations/station_daily.parquet and station_picks.csv (from 00_fetch_stations.py), the
ERA5 seasonal panel (01, for the RONI lead and the same-years comparison), linear_results.csv (02)
and facts_meta.json (04, for the RONI estimate used in the outlook).

For each city, season and variable with at least MIN_SEASONS station seasons:
  * station seasonal values: mean temperature, rainfall total (mean daily rain x season length, so a
    season with a few missing days is not biased low), share of days with >= 1 mm, mean relative
    humidity; a season counts when >= 80% of its days have data;
  * the site's model y = a + b*RONI + c*(year - mean year) fitted to the station seasons, and to ERA5
    restricted to the same seasons, so the two are compared like for like;
  * the station's own 2027 outlook (same method as 04_build_facts) when it has >= 15 seasons in 1991-2020;
  * agreement on the El Niño effect and on the trend:
        agree           same sign, both p < 0.10
        same direction  same sign, one p < 0.10
        disagree        opposite signs, at least one p < 0.10
        no signal       neither p < 0.10
  * how closely the two track each other year to year (correlation of detrended seasonal values) and
    the ratio of the station's mean to ERA5's over the same seasons, from >= 10 seasons (flags grid points
    that do not represent the city's climate, e.g. rainfall in mountains or deserts).

Writes data/processed/station_results.csv (one row per city, season, variable).
"""
from __future__ import annotations

import argparse
import warnings
import json
import math
from pathlib import Path

import numpy as np
import pandas as pd
from scipy import stats

ROOT = Path(__file__).resolve().parents[1]
SEASON_MONTHS = {"DJF": [12, 1, 2], "MAM": [3, 4, 5]}
SEASON_DAYS = {"DJF": 90, "MAM": 92}
MIN_DAY_SHARE = 0.80
MIN_SEASONS = 25
MIN_BASELINE = 15        # 1991-2020 seasons needed for the station's own outlook (thirds)
MIN_CLIM = 10            # seasons needed to compare the station's normal amount with ERA5's
BASELINE = (1991, 2020)
WET_MM = 1.0
VARS = {"temperature": "tmean", "precipitation": "precip", "wet_day_share": "precip", "rel_humidity": "rh"}
RECORD = {"temperature": "temperature", "precipitation": "rainfall", "wet_day_share": "rainfall", "rel_humidity": "humidity"}


def station_seasons(daily: pd.DataFrame) -> pd.DataFrame:
    """One row per city, season and year; each variable NaN where < 80% of its days are present."""
    d = daily.copy()
    d["date"] = pd.to_datetime(d["date"])
    rows = []
    for season, months in SEASON_MONTHS.items():
        x = d[d["date"].dt.month.isin(months)].copy()
        x["year"] = x["date"].dt.year + ((x["date"].dt.month == 12) & (season == "DJF")).astype(int)
        x["wet"] = (x["precip"] >= WET_MM).where(x["precip"].notna())
        g = x.groupby(["city", "year"])
        need = MIN_DAY_SHARE * SEASON_DAYS[season]
        a = pd.DataFrame({
            "temperature": g["tmean"].mean().where(g["tmean"].count() >= need),
            "precipitation": (g["precip"].mean() * SEASON_DAYS[season]).where(g["precip"].count() >= need),
            "wet_day_share": (100 * g["wet"].mean()).where(g["precip"].count() >= need),
            "rel_humidity": g["rh"].mean().where(g["rh"].count() >= need),
        }).reset_index()
        a["season"] = season
        rows.append(a)
    return pd.concat(rows, ignore_index=True)


def fit(years, x, y, forecast_year):
    """The site's model on one series; None when too short."""
    ok = np.isfinite(y) & np.isfinite(x)
    years, x, y = years[ok], x[ok], y[ok]
    n = len(y)
    if n < MIN_SEASONS or np.nanstd(y) == 0:      # too short, or no variation (e.g. never a wet day)
        return None
    tbar = years.mean()
    X = np.column_stack([np.ones(n), x, years - tbar])
    beta, *_ = np.linalg.lstsq(X, y, rcond=None)
    resid = y - X @ beta
    dof = n - 3
    s2 = resid @ resid / dof
    cov = s2 * np.linalg.inv(X.T @ X)
    se = np.sqrt(np.diag(cov))
    p = 2 * stats.t.sf(np.abs(beta / se), dof)
    g = np.array([1.0, 0.0, forecast_year - tbar])
    base = y[(years >= BASELINE[0]) & (years <= BASELINE[1])]
    # partial R^2 of RONI given the trend
    Xr = np.column_stack([np.ones(n), years - tbar])
    rr = y - Xr @ np.linalg.lstsq(Xr, y, rcond=None)[0]
    pr2 = max(0.0, 1 - (resid @ resid) / (rr @ rr)) if rr @ rr > 0 else 0.0
    out = dict(n=n, first=int(years.min()), last=int(years.max()), b=beta[1], b_se=se[1], b_p=p[1], partial_r2=pr2, tbar=tbar,
               trend=10 * beta[2], trend_p=p[2], sd_resid=math.sqrt(s2),
               a_fc=g @ beta, var_a=g @ cov @ g, cov_ab=g @ cov[:, 1], var_b=cov[1, 1],
               n_base=len(base), normal=base.mean() if len(base) else np.nan)
    if len(base) >= MIN_BASELINE:
        out["t_lo"], out["t_hi"] = np.percentile(base, [100 / 3, 200 / 3])
    return out


def agreement(b1, p1, b2, p2):
    s1, s2 = p1 < 0.10, p2 < 0.10
    same = np.sign(b1) == np.sign(b2)
    if same and s1 and s2:
        return "agree"
    if same and (s1 or s2):
        return "same direction"
    if not same and (s1 or s2):
        return "disagree"
    return "no signal"


def main() -> None:
    warnings.filterwarnings("ignore", category=RuntimeWarning)
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--stations", default=ROOT / "data/stations/station_daily.parquet")
    ap.add_argument("--picks", default=ROOT / "data/stations/station_picks.csv")
    ap.add_argument("--seasonal", default=ROOT / "data/processed/seasonal_panel.csv")
    ap.add_argument("--linear", default=ROOT / "data/processed/linear_results.csv")
    ap.add_argument("--facts-meta", default=ROOT / "data/processed/facts_meta.json")
    ap.add_argument("--out", default=ROOT / "data/processed/station_results.csv")
    ap.add_argument("--forecast-year", type=int, default=2027)
    a = ap.parse_args()
    if not Path(a.stations).exists():
        print(f"No station file at {a.stations}; skipping the station comparison (run 00_fetch_stations.py first).")
        return
    meta = json.load(open(a.facts_meta))
    x26, sx = meta["son_2026_roni"], meta.get("son_2026_roni_sd") or 0.0
    era = pd.read_csv(a.seasonal)
    lin = pd.read_csv(a.linear).set_index(["city", "season", "variable"])
    picks = pd.read_csv(a.picks, dtype={"station_id": str}).set_index(["city", "record"])
    st = station_seasons(pd.read_parquet(a.stations))
    st = st.merge(era[["city", "season", "year", "roni_lead"]], on=["city", "season", "year"], how="inner")
    rows = []
    for (city, season), g in era.groupby(["city", "season"], sort=False):
        s = st[(st["city"] == city) & (st["season"] == season)].set_index("year")
        e = g.set_index("year")
        for var, col in VARS.items():
            r = {"city": city, "season": season, "variable": var}
            try:
                pk = picks.loc[(city, RECORD[var])]
            except KeyError:
                pk = None
            if pk is not None and isinstance(pk.get("station_id"), str) and pk["station_id"]:
                r.update(station_id=pk["station_id"], station_name=pk.get("name", ""), station_km=pk.get("km"),
                         station_elevation_m=pk.get("elevation_m"), station_source=pk.get("source"))
            # normal amount compared over the seasons both have (from MIN_CLIM seasons, even if too few to fit)
            if not s.empty and var in s:
                common = [y for y in s.index[s[var].notna()] if y in e.index and pd.notna(e.loc[y, var])]
                if len(common) >= MIN_CLIM:
                    sm, em = float(s.loc[common, var].mean()), float(e.loc[common, var].mean())
                    r.update(clim_seasons=len(common), station_mean_common=sm, era5_mean_common=em,
                             normal_ratio=(sm / em if em else np.nan))
            if s.empty or var not in s or s[var].notna().sum() < MIN_SEASONS:
                r["status"] = "no usable station record" if pk is None or not r.get("station_id") else \
                              f"fewer than {MIN_SEASONS} complete seasons"
                r["station_seasons"] = int(s[var].notna().sum()) if not s.empty and var in s else 0
                rows.append(r)
                continue
            yrs = s.index.to_numpy(float)
            fs = fit(yrs, s["roni_lead"].to_numpy(float), s[var].to_numpy(float), a.forecast_year)
            common = [y for y in s.index[s[var].notna()] if y in e.index and pd.notna(e.loc[y, var])]
            fe = fit(np.array(common, float), e.loc[common, "roni_lead"].to_numpy(float),
                     e.loc[common, var].to_numpy(float), a.forecast_year)
            if fs is None or fe is None:
                r["status"] = f"fewer than {MIN_SEASONS} complete seasons"
                rows.append(r)
                continue
            # detrended year-to-year agreement
            sv, ev = s.loc[common, var].to_numpy(float), e.loc[common, var].to_numpy(float)
            t = np.array(common, float)
            det = lambda v: v - np.polyval(np.polyfit(t, v, 1), t)
            track = float(np.corrcoef(det(sv), det(ev))[0, 1])
            L = lin.loc[(city, season, var)]
            r.update(status="ok", station_seasons=fs["n"], first_year=fs["first"], last_year=fs["last"],
                     station_normal=fs["normal"], era5_normal_same_years=fe["normal"], era5_normal=L["normal_1991_2020"],
                     station_n_base=fs["n_base"], station_enso_se=fs["b_se"], station_sd_resid=fs["sd_resid"],
                     station_partial_r2=fs["partial_r2"], station_tbar=fs["tbar"], station_level_fy=fs["a_fc"],
                     station_enso_effect=fs["b"], station_enso_p=fs["b_p"],
                     era5_enso_effect_same_years=fe["b"], era5_enso_p_same_years=fe["b_p"],
                     era5_enso_effect=L["enso_effect"], era5_enso_p=L["enso_p"],
                     station_trend_per_decade=fs["trend"], station_trend_p=fs["trend_p"],
                     era5_trend_same_years=fe["trend"], era5_trend_p_same_years=fe["trend_p"],
                     track_r=track,
                     enso_agreement=agreement(fs["b"], fs["b_p"], fe["b"], fe["b_p"]),
                     trend_agreement=agreement(fs["trend"], fs["trend_p"], fe["trend"], fe["trend_p"]),
                     station_effect_this_season=fs["b"] * x26,
                     station_effect_pct_of_normal=(100 * fs["b"] * x26 / fs["normal"]
                                                   if var == "precipitation" and fs["normal"] else np.nan))
            if "t_lo" in fs:
                mean = fs["a_fc"] + fs["b"] * x26
                fsd = math.sqrt(fs["sd_resid"] ** 2 + fs["var_a"] + x26 ** 2 * fs["var_b"] + 2 * x26 * fs["cov_ab"]
                                + fs["b"] ** 2 * sx ** 2)
                pb = float(stats.norm.cdf((fs["t_lo"] - mean) / fsd))
                pa = float(stats.norm.sf((fs["t_hi"] - mean) / fsd))
                r.update(station_p_below=pb, station_p_near=1 - pb - pa, station_p_above=pa,
                         station_expected_anomaly=mean - fs["normal"], station_forecast_mean=mean,
                         station_forecast_sd=fsd, station_tercile_low=fs["t_lo"], station_tercile_high=fs["t_hi"])
            rows.append(r)
    out = pd.DataFrame(rows)
    out.to_csv(a.out, index=False)
    st.to_csv(Path(a.out).with_name("station_seasonal.csv"), index=False)
    ok = out[out["status"] == "ok"]
    print(f"{len(out)} rows -> {a.out}; {len(ok)} with a usable station record "
          f"({ok['city'].nunique()} cities)")
    if len(ok):
        print("El Niño effect, station vs ERA5 (same seasons):", ok["enso_agreement"].value_counts().to_dict())
        print("Trend, station vs ERA5 (same seasons):", ok["trend_agreement"].value_counts().to_dict())


if __name__ == "__main__":
    main()
