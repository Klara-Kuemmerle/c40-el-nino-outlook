"""Seasons removed from the analysis because the ERA5 value is clearly wrong (excluded_seasons.json).

Each entry names a city, season, season year (Dec-Feb counted with its January) and the variables to
drop. Rainfall entries also drop that season's daily rain, so the quantile fits and the daily
percentiles leave it out too.
"""
from __future__ import annotations

import json
from pathlib import Path

import numpy as np

PATH = Path(__file__).resolve().parent / "excluded_seasons.json"
RAIN = {"precipitation", "wet_day_share"}


def load() -> list[dict]:
    return json.load(open(PATH)) if PATH.exists() else []


def apply_seasonal(df):
    for e in load():
        m = (df["city"] == e["city"]) & (df["season"] == e["season"]) & (df["year"] == e["year"])
        for v in e["variables"]:
            if v in df:
                df.loc[m, v] = np.nan
    return df


def apply_daily(df):
    for e in load():
        if RAIN & set(e["variables"]) and "precip" in df:
            m = (df["city"] == e["city"]) & (df["season"] == e["season"]) & (df["year"] == e["year"])
            df.loc[m, "precip"] = np.nan
    return df
