"""Turn the ERA5 facts (04) and the station comparison (09) into the facts the site and text use.

    python code/09b_final_facts.py

Reads data/processed/city_facts.json, facts_meta.json and station_results.csv; writes
data/processed/city_facts_final.json (same layout, a few added keys). city_facts.json is left as it
is, so the workbook (07) keeps showing the pure ERA5 analysis.

1. Rain from stations. Rainfall and rainy days come from the nearest weather station wherever it
   can carry a forecast (STATION_RULES): the station's own fit of the same model gives the normal,
   trend, El Niño effect, odds and expected amount. Everywhere else they stay ERA5. Such cells get
   "source": "station" plus the station's name and years. A station label tops out at Clear: the FDR
   correction behind "Strong" was run over the ERA5 tests (776 with Pune), not over station fits.
2. Clipping. The outlook is a bell curve, which can run past physical limits: expected rain is
   floored at 0 mm, rainy days kept within 0-100%, humidity at most 100%. The chances are unchanged
   (all the mass past a limit already sits in the outer third).
3. One wording rule (outlook_words.py) for every outlook: a side is named only from 55% and when the
   expected change points the same way.
4. Unconfirmed trends: where paragraph_overrides.json records that the weather stations do not
   confirm an ERA5 trend, the trend is left out of that outlook, as the text already leaves it out.
5. Softened results (SOFTEN): where the checks contradict an ERA5 result, its El Niño part is left
   out of the outlook and its label drops to Suggestive.
7. Level-mismatch notes ("level_mismatch"): rainfall, humidity or temperature series that stay ERA5
   but whose average sits far from the nearest station's (MISMATCH), for a line above that chart.
6. Rainfall flags. Where rainfall stays ERA5 but the nearest station's average amount differs by more
   than 1.5x (>= 10 seasons in common), or where the grid point is known to misrepresent the city
   (MANUAL_RAIN_FLAGS), the cell gets "rain_flag": True so the page can say its amounts are uncertain.
"""
from __future__ import annotations

import importlib.util
import json
import math
from pathlib import Path

import numpy as np
import pandas as pd
from scipy import stats

import outlook_words as OW

ROOT = Path(__file__).resolve().parents[1]
STATION_RULES = {"min_seasons": 25, "min_baseline": 15, "last_year_from": 2010}
RAIN_RATIO_OK = (1 / 1.5, 1.5)
# A chart says so when ERA5's average level is far from the nearest station's (>= 10 seasons in common).
# Rainy days are left out: ERA5's drizzle makes it high almost everywhere (see Data & Methods).
MISMATCH = {
    "precipitation": lambda s, e: e > 0 and not (RAIN_RATIO_OK[0] <= s / e <= RAIN_RATIO_OK[1]),
    "rel_humidity": lambda s, e: abs(s - e) >= 10.0,   # points
    "temperature": lambda s, e: abs(s - e) >= 2.0,     # °C
}
MANUAL_RAIN_FLAGS = {"Lima", "Quito"}   # no usable station; ERA5 normals implausible for a desert coast and a high valley
RAIN_VARS = ("precipitation", "wet_day_share")
# ERA5 trends the stations do not confirm (paragraph_overrides.json station_check): left out of the outlook.
UNCONFIRMED_KINDS = ("none", "uncertain", "unverified", "slight_decline")
# Results the checks do not support: the El Niño part is left out of the outlook and the label drops
# to Suggestive. Mexico City Dec-Feb: the nearest station shows no wetter season after El Niño, ERA5
# puts 2.5x the station's rain into this dry season, and only 5 of the 9 strong El Niños were wetter.
SOFTEN = {("Ciudad de México", "DJF", "precipitation"), ("Ciudad de México", "DJF", "wet_day_share")}
LIMITS = {"precipitation": (0.0, None), "wet_day_share": (0.0, 100.0), "rel_humidity": (0.0, 100.0), "temperature": (None, None)}

spec = importlib.util.spec_from_file_location("facts04", ROOT / "code/04_build_facts.py")
F04 = importlib.util.module_from_spec(spec)
spec.loader.exec_module(F04)


def station_can_forecast(st) -> bool:
    return (st is not None and st.get("status") == "ok" and pd.notna(st.get("station_p_below"))
            and st["station_seasons"] >= STATION_RULES["min_seasons"]
            and st["station_n_base"] >= STATION_RULES["min_baseline"]
            and st["last_year"] >= STATION_RULES["last_year_from"])


def station_label(p: float) -> str:
    return "Clear" if p < 0.05 else "Suggestive" if p < 0.10 else "No identifiable effect"


def from_station(x: dict, st, roni: float, fy: int, dry_mm: float, var: str) -> dict:
    v = dict(x)
    b, sd, normal = float(st["station_enso_effect"]), float(st["station_sd_resid"]), float(st["station_normal"])
    effect = b * roni
    ratio = abs(effect) / sd if sd > 0 else 0.0
    first, last = int(st["first_year"]), int(st["last_year"])
    # The station's trend is not carried past its last season: the level is the fitted value in
    # min(forecast year, last year). Many station records stop years before 2027.
    c = float(st["station_trend_per_decade"]) / 10
    level = float(st["station_level_fy"]) - c * max(0, fy - last)
    mean = level + effect
    fsd = float(st["station_forecast_sd"])
    t_lo, t_hi = float(st["station_tercile_low"]), float(st["station_tercile_high"])
    pb, pa = float(stats.norm.cdf((t_lo - mean) / fsd)), float(stats.norm.sf((t_hi - mean) / fsd))
    v.update({
        "source": "station", "station_name": str(st["station_name"]).strip().title(), "station_years": [first, last],
        "normal_1991_2020": normal,
        "trend_per_decade": float(st["station_trend_per_decade"]), "trend_p": float(st["station_trend_p"]),
        "trend_total_since_1951": float(st["station_trend_per_decade"]) * (last - first + 1) / 10,
        "enso_effect_per_degC": b, "enso_p": float(st["station_enso_p"]), "enso_se": float(st["station_enso_se"]),
        "confidence": station_label(float(st["station_enso_p"])), "survives_fdr": False,
        "fraction_explained": float(st["station_partial_r2"]), "intrinsic_sd": sd,
        "effect_this_season": effect, "effect_ratio": ratio,
        "size": F04.label_from_table(F04.SIZE_TIERS, ratio),
        "size_typical_el_nino": F04.label_from_table(F04.SIZE_TIERS, abs(b) * F04.TYPICAL_EL_NINO / sd if sd > 0 else 0),
        "once_every_n_years_without_el_nino": F04.return_period(ratio),
        "forecast_mean": mean, "forecast_sd": fsd, "p_below": pb, "p_near": 1 - pb - pa, "p_above": pa,
        "trend_part_2027": level - normal,
        "fit": {"a2027": level, "b": b, "c": c, "tercile_low": t_lo, "tercile_high": t_hi, "trend_until": min(fy, last)},
        "percentiles": None,
    })
    if var == "precipitation":
        v["trend_pct_of_normal_per_decade"] = 100 * v["trend_per_decade"] / normal if normal else None
        v["dry_season"] = normal < dry_mm
    v["expected_anomaly_2027"] = v["forecast_mean"] - normal
    return v


def soften(v: dict, lr) -> None:
    """Drop the El Niño part from the outlook; keep the fitted effect for the charts."""
    v["softened"] = True
    v["confidence"] = "Suggestive" if v["confidence"] in ("Strong", "Clear") else v["confidence"]
    v["survives_fdr"] = False
    mean = v["normal_1991_2020"] + v["trend_part_2027"]
    sd = v["forecast_sd"]
    pb = float(stats.norm.cdf((float(lr["tercile_low"]) - mean) / sd))
    pa = float(stats.norm.sf((float(lr["tercile_high"]) - mean) / sd))
    v.update(forecast_mean=mean, expected_anomaly_2027=mean - v["normal_1991_2020"], p_below=pb, p_near=1 - pb - pa, p_above=pa)


def drop_trend(v: dict, lr) -> None:
    """Outlook without the long-term trend: for trends the weather stations do not confirm."""
    v["trend_unconfirmed"] = True
    mean = v["normal_1991_2020"] + (0.0 if v.get("softened") else v["effect_this_season"])
    sd = v["forecast_sd"]
    pb = float(stats.norm.cdf((float(lr["tercile_low"]) - mean) / sd))
    pa = float(stats.norm.sf((float(lr["tercile_high"]) - mean) / sd))
    v.update(forecast_mean=mean, expected_anomaly_2027=mean - v["normal_1991_2020"], trend_part_2027=0.0,
             p_below=pb, p_near=1 - pb - pa, p_above=pa)


def clip(v: dict, var: str) -> None:
    lo, hi = LIMITS[var]
    m = v["normal_1991_2020"] + v["expected_anomaly_2027"] if v.get("forecast_mean") is None else v["forecast_mean"]
    c = m
    if lo is not None:
        c = max(lo, c)
    if hi is not None:
        c = min(hi, c)
    if c != m:
        v["clipped"] = True
    v["forecast_mean"] = c
    v["expected_anomaly_2027"] = c - v["normal_1991_2020"]
    v["range80"] = [max(lo, c - 1.2816 * v["forecast_sd"]) if lo is not None else c - 1.2816 * v["forecast_sd"],
                    min(hi, c + 1.2816 * v["forecast_sd"]) if hi is not None else c + 1.2816 * v["forecast_sd"]]


def main() -> None:
    facts = json.load(open(ROOT / "data/processed/city_facts.json"))
    meta = json.load(open(ROOT / "data/processed/facts_meta.json"))
    roni, fy, dry_mm = meta["son_2026_roni"], meta["forecast_year"], meta.get("dry_season_mm") or 25.0
    lin = pd.read_csv(ROOT / "data/processed/linear_results.csv").set_index(["city", "season", "variable"])
    oc = json.load(open(ROOT / "code/paragraph_overrides.json")).get("station_check", {})
    unconfirmed = {**oc.get("shared", {}), **oc.get("new", {})}
    stp = ROOT / "data/processed/station_results.csv"
    stn = pd.read_csv(stp, dtype={"station_id": str}).set_index(["city", "season", "variable"]) if stp.exists() else None
    n_station = n_clip = n_flag = n_word = n_mis = 0
    for rec in facts:
        city, season = rec["city"], rec["season"]
        V = rec["variables"]
        get = lambda var: stn.loc[(city, season, var)] if stn is not None and (city, season, var) in stn.index else None
        # 1. rain from stations: rainfall and rainy days move together, from the rainfall station
        pr = get("precipitation")
        if station_can_forecast(pr):
            V["precipitation"] = from_station(V["precipitation"], pr, roni, fy, dry_mm, "precipitation")
            n_station += 1
            wd = get("wet_day_share")
            if station_can_forecast(wd):
                V["wet_day_share"] = from_station(V["wet_day_share"], wd, roni, fy, dry_mm, "wet_day_share")
        for var, v in V.items():
            v.setdefault("source", "ERA5")
            if (city, season, var) in SOFTEN:
                soften(v, lin.loc[(city, season, var)])
            if v["source"] == "ERA5" and unconfirmed.get(f"{city}|{season}|{var}", {}).get("kind") in UNCONFIRMED_KINDS:
                drop_trend(v, lin.loc[(city, season, var)])
            old = v.get("forecast_words")
            clip(v, var)
            n_clip += bool(v.get("clipped"))
            v["forecast_words"] = OW.words(var, v["p_below"], v["p_near"], v["p_above"], v["expected_anomaly_2027"])
            side, _ = OW.lean(v["p_below"], v["p_near"], v["p_above"], v["expected_anomaly_2027"])
            v["lean"] = side
            n_word += old != v["forecast_words"]
        # 4. rainfall flag where ERA5 still drives the amounts
        r = V["precipitation"]
        flag = False
        if r["source"] == "ERA5":
            if city in MANUAL_RAIN_FLAGS:
                flag = True
            elif pr is not None and pd.notna(pr.get("normal_ratio")) and pr.get("clim_seasons", 0) >= 10 \
                    and not (RAIN_RATIO_OK[0] <= pr["normal_ratio"] <= RAIN_RATIO_OK[1]):
                flag = True
        for var in RAIN_VARS:
            V[var]["rain_flag"] = flag
        n_flag += flag
        # 7. level mismatch notes for the charts: ERA5 series whose average level is far from the station's
        for var, v in V.items():
            st = get(var)
            if v["source"] != "ERA5" or var not in MISMATCH:
                continue
            note = None
            if st is not None and pd.notna(st.get("station_mean_common")) and st.get("clim_seasons", 0) >= 10:
                sm, em = float(st["station_mean_common"]), float(st["era5_mean_common"])
                if MISMATCH[var](sm, em):
                    note = {"station_name": str(st["station_name"]).strip().title(), "station_mean": sm, "era5_mean": em,
                            "seasons": int(st["clim_seasons"])}
            elif var == "precipitation" and city in MANUAL_RAIN_FLAGS:
                note = {"station_name": None, "era5_mean": v["normal_1991_2020"]}
            if note:
                v["level_mismatch"] = note
                n_mis += 1
    out = ROOT / "data/processed/city_facts_final.json"
    out.write_text(json.dumps(facts, ensure_ascii=False, indent=1, default=lambda o: o.item() if hasattr(o, "item") else str(o)))
    print(f"{out}: rainfall from a station in {n_station} of {len(facts)} city-seasons; "
          f"{n_clip} outlooks clipped; {n_word} outlook wordings changed; {n_flag} city-seasons with flagged ERA5 rainfall; "
          f"{n_mis} ERA5 series with a level-mismatch note")


if __name__ == "__main__":
    main()
