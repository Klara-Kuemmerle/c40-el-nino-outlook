"""Download weather-station records for every city: GHCN-Daily (temperature, rainfall) and GSOD (humidity).

    python3 code/00_fetch_stations.py [--cache DIR] [--radius-km 50] [--candidates 3] [--workers 8]

Needs internet access to NOAA (www.ncei.noaa.gov). Run it on your own computer; it takes roughly
30-60 minutes the first time and minutes afterwards, because every download is cached in --cache.
Point --cache at the folder the earlier notebook used (ENSO/stations) to reuse its downloads.

For each city and each record type the script looks at stations within --radius-km of the city
centre, downloads up to --candidates of them (longest record first), and keeps the one with the most
complete Dec-Feb and Mar-May seasons between 1951 and 2025 (a season counts when at least 80% of its
days have data). Closer stations win ties.

  temperature  GHCN-Daily TMAX and TMIN (daily mean = (TMAX + TMIN) / 2, the usual station definition)
  rainfall     GHCN-Daily PRCP (mm)
  humidity     GSOD daily mean temperature and dew point (>= 4 observations a day), relative humidity
               computed from them

Quality: values with a GHCN quality flag are dropped, temperatures outside -60..60 °C and days with
TMIN > TMAX are dropped, negative rainfall is dropped.

Writes
  data/stations/station_daily.parquet   city, date, tmean, precip, rh (NaN where that record is missing)
  data/stations/station_picks.csv       one row per city and record type: station id, name, distance,
                                        elevation, years, complete seasons, and the candidates tried
"""
from __future__ import annotations

import argparse
import io
import math
import sys
import time
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
GHCN_BASE = "https://www.ncei.noaa.gov/pub/data/ghcn/daily"
GHCN_STATION = ["https://www.ncei.noaa.gov/data/global-historical-climatology-network-daily/access/{id}.csv",
                "https://noaa-ghcn-pds.s3.amazonaws.com/csv/by_station/{id}.csv"]
ISD_HISTORY = "https://www.ncei.noaa.gov/pub/data/noaa/isd-history.csv"
GSOD_URL = "https://www.ncei.noaa.gov/data/global-summary-of-the-day/access/{year}/{station}.csv"
YEARS = (1950, 2025)            # Dec 1950 belongs to Dec-Feb 1951
SEASON_MONTHS = {"DJF": [12, 1, 2], "MAM": [3, 4, 5]}
SEASON_DAYS = {"DJF": 90, "MAM": 92}
MIN_SEASON_SHARE = 0.80


def get(url: str, path: Path | None = None, tries: int = 3, timeout: int = 120) -> bytes | None:
    """Download url (cached at path if given). Returns None on 404 or repeated failure."""
    if path is not None and path.exists() and path.stat().st_size > 0:
        return path.read_bytes()
    for k in range(tries):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "c40-el-nino-outlook/1.0"})
            with urllib.request.urlopen(req, timeout=timeout) as r:
                data = r.read()
            if path is not None:
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(data)
            return data
        except urllib.error.HTTPError as e:
            if e.code == 404:
                return None
            time.sleep(2 * (k + 1))
        except Exception:
            time.sleep(2 * (k + 1))
    return None


def km(lat1, lon1, lat2, lon2):
    p1, p2 = np.radians(lat1), np.radians(lat2)
    a = np.sin((p2 - p1) / 2) ** 2 + np.cos(p1) * np.cos(p2) * np.sin(np.radians(lon2 - lon1) / 2) ** 2
    return 6371 * 2 * np.arcsin(np.sqrt(a))


# ---------------------------------------------------------------- catalogues
def catalogues(cache: Path):
    inv_b = get(f"{GHCN_BASE}/ghcnd-inventory.txt", cache / "ghcnd-inventory.txt")
    sta_b = get(f"{GHCN_BASE}/ghcnd-stations.txt", cache / "ghcnd-stations.txt")
    isd_b = get(ISD_HISTORY, cache / "isd-history.csv")
    if inv_b is None or sta_b is None or isd_b is None:
        sys.exit("Could not download the station catalogues from NOAA. Check your internet connection and try again.")
    inv = pd.read_fwf(io.BytesIO(inv_b), colspecs=[(0, 11), (12, 20), (21, 30), (31, 35), (36, 40), (41, 45)],
                      names=["id", "lat", "lon", "element", "first", "last"])
    inv = inv[inv["element"].isin(["TMAX", "TMIN", "PRCP"])]
    sta = pd.read_fwf(io.BytesIO(sta_b), colspecs=[(0, 11), (31, 37), (41, 71)], names=["id", "elev", "name"]).set_index("id")
    isd = pd.read_csv(io.BytesIO(isd_b), dtype={"USAF": str, "WBAN": str}).dropna(subset=["LAT", "LON", "BEGIN", "END"])
    isd["id"] = isd["USAF"].str.zfill(6) + isd["WBAN"].str.zfill(5)
    isd = isd.rename(columns={"LAT": "lat", "LON": "lon", "STATION NAME": "name", "ELEV(M)": "elev"})
    isd["first"], isd["last"] = isd["BEGIN"] // 10000, isd["END"] // 10000
    return inv, sta, isd


def candidates(table: pd.DataFrame, lat: float, lon: float, radius: float, n: int) -> pd.DataFrame:
    c = table.copy()
    c["km"] = km(lat, lon, c["lat"].to_numpy(float), c["lon"].to_numpy(float))
    c = c[c["km"] <= radius]
    c["overlap"] = (np.minimum(c["last"], YEARS[1]) - np.maximum(c["first"], YEARS[0]) + 1).clip(lower=0)
    c = c[c["overlap"] >= 15]
    return c.sort_values(["overlap", "km"], ascending=[False, True]).head(n)


# ---------------------------------------------------------------- readers
def read_ghcn(sid: str, cache: Path) -> pd.DataFrame | None:
    """Daily TMAX, TMIN, PRCP in °C and mm, quality-flagged values removed."""
    path = cache / "ghcn" / f"{sid}.csv"
    raw = None
    for u in GHCN_STATION:
        raw = get(u.format(id=sid), path)
        if raw:
            break
    if not raw:
        return None
    head = raw[:300].decode("utf-8", "ignore").splitlines()[0].upper()
    if head.lstrip('"').startswith("STATION"):                       # NCEI access: wide, tenths
        d = pd.read_csv(io.BytesIO(raw), low_memory=False)
        out = pd.DataFrame({"date": pd.to_datetime(d["DATE"], errors="coerce")})
        for e in ("TMAX", "TMIN", "PRCP"):
            if e not in d:
                out[e] = np.nan
                continue
            v = pd.to_numeric(d[e], errors="coerce")
            flags = d.get(f"{e}_ATTRIBUTES", pd.Series([""] * len(d))).fillna("").astype(str)
            q = flags.str.split(",").str[1].fillna("").str.strip()
            out[e] = np.where(q == "", v, np.nan)
        temps = out[["TMAX", "TMIN"]].to_numpy(float)
        # GHCN raw units are tenths of °C and tenths of mm. Over decades every station has some
        # |T| above 7 °C, i.e. above 70 in tenths; a file already in °C never exceeds about 60.
        scale = 10.0
        if np.isfinite(temps).any() and np.nanmax(np.abs(temps)) <= 70:
            scale = 1.0
        out[["TMAX", "TMIN", "PRCP"]] = out[["TMAX", "TMIN", "PRCP"]] / scale
    else:                                                            # AWS by_station: long, tenths
        has_header = "ELEMENT" in head
        d = pd.read_csv(io.BytesIO(raw), header=0 if has_header else None, usecols=range(6),
                        names=["ID", "DATE", "ELEMENT", "V", "M", "Q"], dtype={"Q": str, "M": str}, low_memory=False)
        d = d[d["ELEMENT"].isin(["TMAX", "TMIN", "PRCP"]) & d["Q"].isna()]
        d["DATE"] = pd.to_datetime(d["DATE"].astype(str), format="%Y%m%d", errors="coerce")
        out = d.pivot_table(index="DATE", columns="ELEMENT", values="V", aggfunc="first") / 10.0
        out = out.reindex(columns=["TMAX", "TMIN", "PRCP"]).rename_axis("date").reset_index()
    out = out.dropna(subset=["date"])
    for c in ("TMAX", "TMIN"):
        out.loc[(out[c] < -60) | (out[c] > 60), c] = np.nan
    bad = out["TMIN"] > out["TMAX"]
    out.loc[bad, ["TMAX", "TMIN"]] = np.nan
    out.loc[out["PRCP"] < 0, "PRCP"] = np.nan
    out["tmean"] = (out["TMAX"] + out["TMIN"]) / 2
    out = out.rename(columns={"PRCP": "precip"})
    return out[(out["date"].dt.year >= YEARS[0]) & (out["date"].dt.year <= YEARS[1])][["date", "tmean", "precip"]]


def read_gsod(sid: str, first: int, last: int, cache: Path, workers: int) -> pd.DataFrame | None:
    """Daily relative humidity from GSOD mean temperature and dew point (cached as one parquet per station)."""
    path = cache / "gsod" / f"{sid}.parquet"
    if path.exists():
        d = pd.read_parquet(path)
        return d[["date", "rh"]] if "rh" in d else None
    years = range(int(max(first, YEARS[0])), int(min(last, YEARS[1])) + 1)

    def one(y):
        b = get(GSOD_URL.format(year=y, station=sid), None, tries=2, timeout=60)
        return pd.read_csv(io.BytesIO(b)) if b else None
    with ThreadPoolExecutor(workers) as ex:
        frames = [f for f in ex.map(one, years) if f is not None]
    if not frames:
        return None
    df = pd.concat(frames, ignore_index=True)
    f2c = lambda s: (pd.to_numeric(s, errors="coerce").where(lambda v: v < 9000) - 32) * 5 / 9
    d = pd.DataFrame({"date": pd.to_datetime(df["DATE"]), "t": f2c(df["TEMP"]), "dewpoint": f2c(df["DEWP"])})
    ok = (pd.to_numeric(df.get("TEMP_ATTRIBUTES"), errors="coerce") >= 4) & \
         (pd.to_numeric(df.get("DEWP_ATTRIBUTES"), errors="coerce") >= 4)
    d = d[ok.to_numpy()].dropna()
    d["rh"] = (100 * np.exp(17.625 * d["dewpoint"] / (243.04 + d["dewpoint"])
                            - 17.625 * d["t"] / (243.04 + d["t"]))).clip(0, 100)
    path.parent.mkdir(parents=True, exist_ok=True)
    d.to_parquet(path, index=False)
    return d[["date", "rh"]]


def complete_seasons(daily: pd.DataFrame, col: str) -> int:
    """Number of Dec-Feb and Mar-May seasons, 1951-2025, with >= 80% of days present."""
    d = daily.dropna(subset=[col])
    if d.empty:
        return 0
    n = 0
    for s, months in SEASON_MONTHS.items():
        x = d[d["date"].dt.month.isin(months)]
        yr = x["date"].dt.year + ((x["date"].dt.month == 12) & (s == "DJF")).astype(int)
        cnt = yr[(yr >= YEARS[0] + 1) & (yr <= YEARS[1])].value_counts()
        n += int((cnt >= MIN_SEASON_SHARE * SEASON_DAYS[s]).sum())
    return n


# ---------------------------------------------------------------- main
def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--cities", default=ROOT / "data/cities.csv")
    ap.add_argument("--cache", default=ROOT / "data/raw/stations")
    ap.add_argument("--out-dir", default=ROOT / "data/stations")
    ap.add_argument("--radius-km", type=float, default=50.0)
    ap.add_argument("--candidates", type=int, default=3)
    ap.add_argument("--workers", type=int, default=8)
    ap.add_argument("--only", nargs="*", help="limit to these cities (for a quick test)")
    a = ap.parse_args()
    cache, out_dir = Path(a.cache), Path(a.out_dir)
    cache.mkdir(parents=True, exist_ok=True)
    out_dir.mkdir(parents=True, exist_ok=True)

    print("Station catalogues ...", flush=True)
    inv, sta, isd = catalogues(cache)
    temp_cat = inv[inv["element"].isin(["TMAX", "TMIN"])].groupby("id").agg(
        lat=("lat", "first"), lon=("lon", "first"), first=("first", "max"), last=("last", "min"), n=("element", "nunique"))
    temp_cat = temp_cat[temp_cat["n"] == 2].reset_index()
    prcp_cat = inv[inv["element"] == "PRCP"][["id", "lat", "lon", "first", "last"]]

    cities = pd.read_csv(a.cities)
    if a.only:
        cities = cities[cities["city"].isin(a.only)]
    picks, frames = [], []
    t0 = time.time()
    for i, c in enumerate(cities.itertuples(index=False), 1):
        parts = {}
        for kind, cat, col in (("temperature", temp_cat, "tmean"), ("rainfall", prcp_cat, "precip")):
            best, tried = None, []
            for cand in candidates(cat, c.lat, c.lon, a.radius_km, a.candidates).itertuples(index=False):
                d = read_ghcn(cand.id, cache)
                n = complete_seasons(d, col) if d is not None else 0
                tried.append(f"{cand.id}:{n}")
                if n > 0 and (best is None or n > best[2] or (n == best[2] and cand.km < best[0].km)):
                    best = (cand, d, n)
            if best:
                cand, d, n = best
                parts[col] = d.set_index("date")[[col]]
                picks.append(dict(city=c.city, record=kind, source="GHCN-Daily", station_id=cand.id,
                                  name=str(sta["name"].get(cand.id, "")).strip(), lat=cand.lat, lon=cand.lon,
                                  elevation_m=sta["elev"].get(cand.id, np.nan), km=round(float(cand.km), 1),
                                  first_year=int(d["date"].dt.year.min()), last_year=int(d["date"].dt.year.max()),
                                  complete_seasons=n, candidates_tried=" ".join(tried)))
            else:
                picks.append(dict(city=c.city, record=kind, source="GHCN-Daily", station_id="", complete_seasons=0,
                                  candidates_tried=" ".join(tried)))
        best, tried = None, []
        for cand in candidates(isd[["id", "lat", "lon", "first", "last", "name", "elev"]], c.lat, c.lon, a.radius_km, a.candidates).itertuples(index=False):
            d = read_gsod(cand.id, cand.first, cand.last, cache, a.workers)
            n = complete_seasons(d, "rh") if d is not None else 0
            tried.append(f"{cand.id}:{n}")
            if n > 0 and (best is None or n > best[2] or (n == best[2] and cand.km < best[0].km)):
                best = (cand, d, n)
            if best and best[2] >= 140:      # nearly complete record: no need to try more
                break
        if best:
            cand, d, n = best
            parts["rh"] = d.set_index("date")[["rh"]]
            picks.append(dict(city=c.city, record="humidity", source="GSOD", station_id=cand.id, name=str(cand.name),
                              lat=cand.lat, lon=cand.lon, elevation_m=cand.elev, km=round(float(cand.km), 1),
                              first_year=int(d["date"].dt.year.min()), last_year=int(d["date"].dt.year.max()),
                              complete_seasons=n, candidates_tried=" ".join(tried)))
        else:
            picks.append(dict(city=c.city, record="humidity", source="GSOD", station_id="", complete_seasons=0,
                              candidates_tried=" ".join(tried)))
        if parts:
            df = pd.concat([p[~p.index.duplicated()] for p in parts.values()], axis=1).sort_index()
            df = df.reindex(columns=["tmean", "precip", "rh"]).rename_axis("date").reset_index()
            df.insert(0, "city", c.city)
            frames.append(df)
        got = ", ".join(f"{k} {p['complete_seasons']}" for k, p in
                        ((p["record"], p) for p in picks if p["city"] == c.city))
        el = time.time() - t0
        print(f"  [{i}/{len(cities)}] {c.city}: complete seasons {got}  ({el / 60:.1f} min)", flush=True)

    daily = pd.concat(frames, ignore_index=True) if frames else pd.DataFrame(columns=["city", "date", "tmean", "precip", "rh"])
    daily.to_parquet(out_dir / "station_daily.parquet", index=False)
    pd.DataFrame(picks).to_csv(out_dir / "station_picks.csv", index=False)
    print(f"\nWrote {out_dir / 'station_daily.parquet'} ({len(daily):,} rows) and {out_dir / 'station_picks.csv'}")
    print("Upload both files (they are small) so the comparison can be run.")


if __name__ == "__main__":
    main()
