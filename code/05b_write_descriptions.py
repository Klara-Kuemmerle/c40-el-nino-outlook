"""Write the plain-language city descriptions shown on the site.

    python code/05b_write_descriptions.py [--facts PATH] [--out-json PATH] [--out-md PATH]

One description per city and season, in two parts:
  summary   one to three sentences: the 2027 outlook for the season in numbers, then the record note.
  sections  Temperature, Rainfall and rainy days, Humidity. Each follows the same order:
            change since 1951; the 2027 outlook against the 1991-2020 average, split into the part
            from the long-term trend and the part from this year's El Niño, with 80% ranges;
            how unusual the El Niño push is; the chance of an above/below-normal season.

Rules (all in RULES below):
  * El Niño effects are stated with numbers only when the confidence label is Strong or Clear
    (p < 0.05). Suggestive effects are named as weak; weaker ones as no reliable link.
  * A trend is stated when p < 0.05 and it rounds to a nonzero value; station-check decisions in
    code/paragraph_overrides.json replace or soften it.
  * 80% ranges: El Niño part = RONI x slope, with the spread from the slope's standard error and the
    RONI estimate's spread; outlook = expected anomaly +/- 1.28 forecast SD (from 04_build_facts).
  * The chance of a below/near/above-normal season is quoted as a number. When the direction rests
    on a part that is not established (an El Niño link below Clear, or a trend that is not clear),
    the sentence says so.
  * Rainfall totals: no forecast total is given (a bell curve does not fit small, skewed seasonal
    totals); the El Niño effect with its range and the odds are given instead. Seasons flagged as
    dry in the facts (normal under facts_meta.dry_season_mm) get one sentence.

Reads data/processed/city_facts.json and facts_meta.json (04), linear_results.csv (02, for the
El Niño slope's standard error), quantile_results.csv (03, for the hottest/coolest-day shifts and
their ranges) and code/paragraph_overrides.json. Writes data/processed/city_descriptions.json
(keyed "City|SEASON") and docs/city_descriptions.md.
"""
from __future__ import annotations

import argparse
import sys
import json
import math
from pathlib import Path

import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "code"))
import outlook_words as OW  # noqa: E402
Z80 = 1.2816
RULES = {
    "established": ("Strong", "Clear"),   # El Niño effects stated with numbers
    "weak": ("Suggestive",),              # named as a weak link
    "trend_p": 0.05,
    "drizzle_share": 90.0,                # rainy-day statements dropped when it 'rains' on more days than this
    "even_band": 0.55,                    # top chance below this: odds called close to even (45-55% = even odds)
}
SNAME = {"DJF": "Dec–Feb", "MAM": "Mar–May"}


# ---------------------------------------------------------------- number formatting
def r05(x):
    return round(x * 20) / 20


def num(x, nd=1):
    s = f"{x:.{nd}f}"
    if "." in s:
        s = s.rstrip("0").rstrip(".")
    return "0" if s in ("-0", "") else s


def t_amt(x):          # temperature amounts: 0.05 °C steps below 1, else 0.1
    a = abs(x)
    return num(r05(a), 2) if a < 1 else num(round(a, 1), 1)


def t_rng(lo, hi):     # ranges to 0.1 °C
    return f"{num(round(lo, 1), 1)} to {num(round(hi, 1), 1)}"


def mm(x):
    a = abs(x)
    return str(int(round(a / 5) * 5)) if a >= 20 else str(int(round(a)))


def pts(x):            # relative-humidity or rainy-day points
    a = abs(x)
    return num(round(a * 2) / 2, 1) if a >= 1 else num(round(a, 1), 1)


def pct(p):
    return int(round(p * 100 / 5) * 5)


def a_pct(p):
    """'a 70%' / 'an 80%'."""
    if p > 0.95:
        return "more than a 95%"
    n = pct(p)
    return f"{'an' if str(n).startswith('8') or n in (11, 18) else 'a'} {n}%"


def signed_range(lo, hi, fmt, unit):
    """'0.1 to 0.4 °C' for same-sign ranges; '−0.2 to +0.4 °C' when the range spans zero."""
    if lo < 0 < hi:
        return f"−{fmt(lo)} to +{fmt(hi)} {unit}".strip()
    a, b = sorted((abs(lo), abs(hi)))
    return f"{fmt(a)} to {fmt(b)} {unit}".strip()


# ---------------------------------------------------------------- facts helpers
class Ctx:
    def __init__(self, meta, lin, qt, overrides):
        self.x = meta["son_2026_roni"]
        self.sx = meta.get("son_2026_roni_sd") or 0.0
        self.estimated = meta.get("son_2026_estimated", True)
        self.record_max = meta.get("roni_record_max")
        self.fit_years = meta.get("fit_years", [1951, 2025])
        self.lin = lin
        self.qt = qt
        sc = dict(overrides.get("station_check", {}).get("shared", {}))
        sc.update(overrides.get("station_check", {}).get("new", {}))
        self.check = sc
        self.confirmed = set(overrides.get("confirmed", []))
        self.stations = None

    def station(self, city, season, var):
        if self.stations is None or (city, season, var) not in self.stations.index:
            return None
        r = self.stations.loc[(city, season, var)]
        return r if r.get("status") == "ok" else None

    def enso_range(self, city, season, var, b, se=None):
        """80% range of this season's El Niño part: x*b with slope and RONI uncertainty."""
        se = float(self.lin.loc[(city, season, var), "enso_se"]) if se is None else float(se)
        sd = math.sqrt((self.x * se) ** 2 + (b * self.sx) ** 2)
        c = self.x * b
        return c - Z80 * sd, c + Z80 * sd

    def tail_range(self, city, season, var, q):
        try:
            r = self.qt.loc[(city, season, var, q)]
        except KeyError:
            return None
        return self.x * float(r["enso_lo80"]), self.x * float(r["enso_hi80"])


def established(v):
    return v.get("confidence") in RULES["established"]


def weak(v):
    return v.get("confidence") in RULES["weak"]


def top_category(v):
    """The side the outlook leans to (outlook_words.lean, the same rule as the outlook bars); "even" when none."""
    side, p = OW.lean(v["p_below"], v["p_near"], v["p_above"], v["expected_anomaly_2027"])
    return (side or "even"), p


def outlook_parts(v, trend_ok):
    """Expected anomaly split into the trend part and the El Niño part (as in 04_build_facts)."""
    total = v["expected_anomaly_2027"]
    trend = v.get("trend_part_2027")
    enso = v["effect_this_season"]
    if trend is None:
        trend = total - enso
    return total, trend, enso


def backed(v, side, trend_ok):
    """Does an established part (El Niño Strong/Clear, or a clear trend) push toward this side?"""
    _, trend, enso = outlook_parts(v, trend_ok)
    up = side == "above"
    return ((enso > 0) == up and established(v)) or ((trend > 0) == up and trend_ok)


def odds_sentence(v, words, trend_ok, why_weak):
    """'There is about a 90% chance of a warmer-than-normal season.' with an honest qualifier."""
    side, p = top_category(v)
    if side == "near":
        return f"There is about {a_pct(p)} chance of {words['near']}."
    if side == "even":
        return f"The chances of {words['below']}, {words['near']} or {words['above']} are close to even."
    cat = words[side]
    chance = a_pct(p) if p > 0.95 else f"about {a_pct(p)}"
    s = f"There is {chance} chance of {cat}"
    if not backed(v, side, trend_ok):
        s += f", but that rests on {why_weak}"
    return s + "."


# ---------------------------------------------------------------- temperature
def temperature(city, season, v, ctx):
    S = SNAME[season]
    chk = ctx.check.get(f"{city}|{season}|temperature")
    out = []
    tr, tp = v["trend_per_decade"], v["trend_p"]
    trend_ok = tp < RULES["trend_p"] and r05(abs(tr)) >= 0.05 and not chk
    if trend_ok:
        word = "warmed" if tr > 0 else "cooled"
        out.append(f"{S} in {city} has {word} by about {num(round(abs(tr) * 7.5, 1), 1)} °C since 1951, "
                   f"about {num(r05(abs(tr)), 2)} °C per decade.")
    elif chk and chk.get("text"):
        out.append(chk["text"])
    else:
        out.append(f"{S} temperatures in {city} show no clear long-term change since 1951.")

    total, trend, enso = outlook_parts(v, trend_ok)
    lo, hi = total - Z80 * v["forecast_sd"], total + Z80 * v["forecast_sd"]
    word = "warmer" if total >= 0 else "cooler"
    if abs(total) < 0.05:
        s = (f"{season_full(season)} is expected to be close to the 1991–2020 average "
             f"(80% range: {signed_range(lo, hi, t_amt, '°C')})")
    else:
        s = (f"Compared with the 1991–2020 average, {season_full(season)} is expected to be about {t_amt(total)} °C {word} "
             f"(80% range: {signed_range(lo, hi, t_amt, '°C')})")
    parts = []
    if trend_ok and abs(trend) >= 0.05:
        parts.append(f"about {t_amt(trend)} °C {'from continued warming' if trend > 0 else 'from the long-term cooling'}")
    if established(v) and abs(enso) >= 0.05:
        elo, ehi = ctx.enso_range(city, season, "temperature", v["enso_effect_per_degC"])
        parts.append(f"about {t_amt(enso)} °C from this year's El Niño (80% range: {signed_range(elo, ehi, t_amt, '°C')})")
    if len(parts) == 2:
        s += ": " + " and ".join(parts)
    elif len(parts) == 1 and established(v):
        s += ", of which " + parts[0]
    out.append(s + ".")

    if established(v):
        n = v.get("once_every_n_years_without_el_nino")
        if n:
            when = "less than once a century" if n == ">100" else f"only about once every {int(n)} years"
            out.append(f"The El Niño push on its own would make this a season that comes along {when}.")
        # extremes: the tail El Niño moves most, when its own effect is established and the tails differ
        pc = v.get("percentiles") or {}
        tails = pc.get("tails") or {}
        p05, p95 = pc.get("p05") or {}, pc.get("p95") or {}
        if p05 and p95 and not (p05.get("lines_cross") or p95.get("lines_cross")) \
                and (tails.get("enso_difference_p") is not None and tails["enso_difference_p"] < 0.1):
            hot = abs(p95["shift_this_season"]) >= abs(p05["shift_this_season"])
            main, other = (p95, p05) if hot else (p05, p95)
            if main.get("confidence") in RULES["established"]:
                q = "0.95" if hot else "0.05"
                rng = ctx.tail_range(city, season, "temperature", q)
                a, b = main["shift_this_season"], other["shift_this_season"]
                name, oname = ("hottest", "coolest") if hot else ("coolest", "hottest")
                dirw = "hotter" if a > 0 else "cooler"
                s = f"The {name} days are most affected, at about {t_amt(a)} °C {dirw} than they would otherwise be"
                if rng:
                    s += f" (80% range: {signed_range(rng[0], rng[1], t_amt, '°C')})"
                s += f", compared with {t_amt(b)} °C for the {oname} days."
                out.append(s)
    elif weak(v):
        d = "warmer" if v["enso_effect_per_degC"] > 0 else "cooler"
        out.append(f"El Niño years have tended to be slightly {d} here, but the link is weak in the record.")
    else:
        out.append(f"El Niño has shown no reliable effect on {S} temperature here.")

    words = {"below": "a cooler-than-normal season", "near": "a near-normal season", "above": "a warmer-than-normal season"}
    why = "an El Niño link too weak to rely on" if not established(v) else "a long-term trend that is not clear in the record"
    out.append(odds_sentence(v, words, trend_ok, why))
    return " ".join(out), trend_ok


# ---------------------------------------------------------------- rainfall
def rainfall(city, season, v, w, ctx):
    S = SNAME[season]
    normal = v["normal_1991_2020"]
    if v.get("dry_season"):
        return (f"Very little rain falls in {S} in {city}, about {mm(normal)} mm in a normal season, "
                f"too little for the El Niño effect or the odds to mean much."), False
    out = []
    station = v.get("source") == "station"
    since = v["station_years"][0] if station else 1951
    drizzle = w is not None and w["normal_1991_2020"] >= RULES["drizzle_share"]
    if station:
        out.append(f"Rainfall figures here come from the {v['station_name']} weather station "
                   f"({v['station_years'][0]}–{v['station_years'][1]}).")
    s = f"{city} normally gets about {mm(normal)} mm of rain in {S}"
    if w is not None and not drizzle:
        s += f", with rain on about {pct(w['normal_1991_2020'] / 100)}% of days"
    out.append(s + ".")
    chk = None if station else ctx.check.get(f"{city}|{season}|precipitation")
    pc_tr = v.get("trend_pct_of_normal_per_decade")
    trend_ok = v["trend_p"] < RULES["trend_p"] and pc_tr is not None and abs(pc_tr) >= 2
    if chk and chk.get("kind") == "slight_decline":
        out.append("Rainfall has declined slightly since 1951, though local weather-station records show the decline only weakly.")
        trend_ok = False
    elif chk and chk.get("kind") == "unverified" and trend_ok:
        r = int(round(abs(pc_tr) / 5) * 5) or 2
        out.append(f"In this record, rainfall has {'fallen' if pc_tr < 0 else 'risen'} by about {r}% per decade since 1951, "
                   f"a trend that local weather-station records are too incomplete to confirm.")
        trend_ok = False
    elif trend_ok:
        r = int(round(abs(pc_tr) / 5) * 5)
        out.append(f"Rainfall has {'risen' if pc_tr > 0 else 'fallen'} by about {r}% per decade since {since}." if r
                   else f"Rainfall has {'risen' if pc_tr > 0 else 'fallen'} slightly since {since}.")
    else:
        out.append(f"Rainfall shows no clear long-term change since {since}.")

    b = v["enso_effect_per_degC"]
    drier = b < 0
    if v.get("softened"):
        out.append(f"In the ERA5 record this season has tended to be {'drier' if drier else 'wetter'} after an El Niño, but the nearest "
                   "weather station does not show this and strong El Niños have been mixed, so the outlook does not count on it.")
    elif established(v):
        eff = v["effect_this_season"]
        lo, hi = ctx.enso_range(city, season, "precipitation", b, v.get("enso_se"))
        s = (f"After an El Niño, the season tends to be {'drier' if drier else 'wetter'}: this year's El Niño is expected to "
             f"{'reduce' if drier else 'raise'} rainfall by about {mm(eff)} mm (80% range: {signed_range(lo, hi, mm, 'mm')})")
        share = abs(eff) / normal if normal > 0 else 0
        if share >= 0.1:
            s += f", about {pct(share)}% of a normal season's total"
        if w is not None and not drizzle and established(w) and (w["enso_effect_per_degC"] < 0) == drier:
            we = w["effect_this_season"]
            wlo, whi = ctx.enso_range(city, season, "wet_day_share", w["enso_effect_per_degC"], w.get("enso_se"))
            s += (f", and the share of rainy days by about {pts(we)} percentage points "
                  f"(80% range: {signed_range(wlo, whi, pts, 'points')})")
        out.append(s + ".")
    elif w is not None and not drizzle and established(w):
        we = w["effect_this_season"]
        wlo, whi = ctx.enso_range(city, season, "wet_day_share", w["enso_effect_per_degC"], w.get("enso_se"))
        out.append(f"Rain totals show no reliable link to El Niño, but after an El Niño rain tends to fall on "
                   f"{'fewer' if we < 0 else 'more'} days: about {pts(we)} percentage points "
                   f"(80% range: {signed_range(wlo, whi, pts, 'points')}) this year.")
    elif weak(v):
        out.append(f"El Niño years have tended to be slightly {'drier' if drier else 'wetter'}, but the link is weak in the record.")
    elif out[-1] == f"Rainfall shows no clear long-term change since {since}.":
        out[-1] = f"Rainfall shows no clear long-term change since {since} and no reliable link to El Niño."
    else:
        out.append("Rainfall shows no reliable link to El Niño.")

    words = {"below": "a drier-than-normal season", "near": "a near-normal season", "above": "a wetter-than-normal season"}
    why = "an El Niño link too weak to rely on"
    s = odds_sentence(v, words, trend_ok, why)
    out.append(s)
    return " ".join(out), trend_ok


# ---------------------------------------------------------------- humidity
def humidity(city, season, v, temp_rising, ctx):
    S = SNAME[season]
    key = f"{city}|{season}|rel_humidity"
    chk = ctx.check.get(key)
    tr, tp = v["trend_per_decade"], v["trend_p"]
    out = []
    trend_ok = tp < RULES["trend_p"] and abs(tr) >= 0.1
    if chk:
        kind = chk.get("kind")
        if kind == "none":
            out.append("Relative humidity shows no clear long-term change in local weather-station records.")
            trend_ok = False
        elif kind == "uncertain":
            out.append(f"This record shows relative humidity rising by about {pts(tr)} points per decade since 1951, "
                       f"but local weather-station records do not confirm it.")
            trend_ok = False
        elif kind == "value":
            x = chk["value"]
            out.append(f"Relative humidity has {'fallen' if x < 0 else 'risen'} by about {pts(x)} point"
                       f"{'' if pts(x) == '1' else 's'} per decade since 1951, according to local weather-station records.")
            tr = x
    elif trend_ok:
        s = (f"Relative humidity has {'risen' if tr > 0 else 'fallen'} by about {pts(tr * 7.5)} points since 1951, "
             f"about {pts(tr)} point{'' if pts(tr) == '1' else 's'} per decade")
        if key in ctx.confirmed:
            s += ", a change local weather-station records confirm"
        out.append(s + ".")
    else:
        out.append("Relative humidity shows no clear long-term change since 1951.")
    if trend_ok and tr < 0 and temp_rising:
        out.append("Because warmer air can hold more moisture, falling relative humidity does not necessarily mean the air holds less water.")

    b = v["enso_effect_per_degC"]
    if established(v):
        eff = v["effect_this_season"]
        lo, hi = ctx.enso_range(city, season, "rel_humidity", b)
        out.append(f"After an El Niño, the season tends to be {'more' if b > 0 else 'less'} humid: this year's El Niño is expected to "
                   f"{'raise' if b > 0 else 'lower'} relative humidity by about {pts(eff)} point{'' if pts(eff) == '1' else 's'} "
                   f"(80% range: {signed_range(lo, hi, pts, 'points')}).")
    elif weak(v):
        out.append(f"El Niño years have tended to be slightly {'more' if b > 0 else 'less'} humid, but the link is weak in the record.")
    elif out[-1] == "Relative humidity shows no clear long-term change since 1951.":
        out[-1] = "Relative humidity shows no clear long-term change since 1951 and no reliable link to El Niño."
    else:
        out.append("Humidity shows no reliable link to El Niño.")
    words = {"below": "a less humid season than normal", "near": "a near-normal season", "above": "a more humid season than normal"}
    out.append(odds_sentence(v, words, trend_ok, "an El Niño link too weak to rely on"))
    return " ".join(out), trend_ok


# ---------------------------------------------------------------- summary
def season_full(season):
    return {"DJF": "Dec 2026–Feb 2027", "MAM": "Mar–May 2027"}[season]


def summary(city, season, V, ctx, ok):
    """One to three sentences: each variable whose outlook leans clearly one way for an
    established reason (66% or more, i.e. 'likely'), in numbers; then the note on the El Niño estimate."""
    sf = season_full(season)
    first, others = None, []
    t = V["temperature"]
    side, p = top_category(t)
    if side in ("above", "below") and p >= 0.66 and backed(t, side, ok["temperature"]):
        total = t["expected_anomaly_2027"]
        lo, hi = total - Z80 * t["forecast_sd"], total + Z80 * t["forecast_sd"]
        word = "very likely" if p > 0.95 else "likely"
        first = (f"{sf} in {city} is {word} to be {'warmer' if side == 'above' else 'cooler'} than normal, about {t_amt(total)} °C "
                 f"{'above' if total >= 0 else 'below'} the 1991–2020 average (80% range: {signed_range(lo, hi, t_amt, '°C')}).")
    chance = lambda q: a_pct(q) if q > 0.95 else "about " + a_pct(q)
    r = V["precipitation"]
    if not r.get("dry_season"):
        rs, rp = top_category(r)
        if rs in ("above", "below") and rp >= 0.66 and backed(r, rs, ok["precipitation"]):
            others.append(f"{'drier' if rs == 'below' else 'wetter'} ({chance(rp)} chance of {'below' if rs == 'below' else 'above'}-normal rainfall)")
    h = V["rel_humidity"]
    hs, hp = top_category(h)
    if hs in ("above", "below") and hp >= 0.66 and ok["rel_humidity"] is not None and backed(h, hs, ok["rel_humidity"]):
        others.append(f"{'less' if hs == 'below' else 'more'} humid ({chance(hp)} chance of {'below' if hs == 'below' else 'above'}-normal humidity)")
    joined = " and ".join(others)
    if first and others:
        s = first + f" It is also likely to be {joined}."
    elif first:
        s = first
    elif others:
        s = f"{sf} in {city} is likely to be {joined} than normal." if len(others) == 1 else f"{sf} in {city} is likely to be {joined}."
        s = s.replace(") than normal.", ").").replace(" than normal.", ".")
    else:
        # name only what the outlook bars also show as even, so the summary never contradicts a bar
        names = [("temperature", t), ("humidity", h)] if r.get("dry_season") else [("temperature", t), ("rainfall", r), ("humidity", h)]
        even = [n for n, x in names if top_category(x)[0] in ("even", "near")]
        if not even:
            s = f"None of the outlooks for {sf} in {city} rests on an established El Niño link or a clear trend."
        else:
            lst = even[0] if len(even) == 1 else ", ".join(even[:-1]) + " or " + even[-1]
            s = f"The outlook for {sf} in {city} shows no clear lean in {lst}."
    out = [s]
    beyond = ctx.record_max is not None and ctx.x > ctx.record_max
    years = ctx.fit_years[1] - ctx.fit_years[0] + 1
    if ctx.estimated and beyond:
        out.append(f"The El Niño expected for Sep–Nov 2026 would be the strongest in {years} years "
                   "of records, so these estimates go beyond what has been observed and will be updated in early December.")
    elif ctx.estimated:
        out.append("These estimates use the El Niño expected for Sep–Nov 2026 and will be updated in early December.")
    elif beyond:
        out.append(f"This El Niño was the strongest in {years} years of records, so these estimates go beyond what has been observed.")
    return " ".join(out)


def station_note(city, season, var, v, ctx):
    """One or two sentences comparing ERA5 with the nearest long-running weather station."""
    st = ctx.station(city, season, var)
    if st is None:
        return ""
    name = str(st.get("station_name") or "").strip().title() or "the nearest station"
    yrs = f"{int(st['first_year'])}–{int(st['last_year'])}"
    out = []
    if var == "precipitation" and pd.notna(st.get("normal_ratio")) and not (0.67 <= st["normal_ratio"] <= 1.5):
        out.append(f"ERA5's rainfall here differs strongly from the nearest long-running weather station ({name}, {yrs}): "
                   f"about {mm(st['station_normal'])} mm in a normal season against ERA5's {mm(st['era5_normal_same_years'])} mm, "
                   f"so the rainfall amounts above do not represent the city well.")
    who = f"That station" if out else f"The nearest long-running weather station ({name}, {yrs})"
    agree = st.get("enso_agreement")
    sb, sp = st["station_enso_effect"], st["station_enso_p"]
    wordmap = {"temperature": ("warmer", "cooler"), "precipitation": ("wetter", "drier"), "rel_humidity": ("more humid", "less humid")}
    up, down = wordmap[var]
    if established(v):
        if agree == "agree" or (agree == "same direction" and pd.notna(sp) and sp < 0.10):
            out.append(f"{who} shows the same El Niño link.")
        elif agree == "same direction":
            out.append(f"{who} points the same way, though less clearly.")
        elif agree == "disagree":
            out.append(f"{who} shows the opposite El Niño link, "
                       f"so treat this result with caution.")
        else:
            out.append(f"{who} doesn't show the link clearly, but neither does ERA5 over the same years, "
                       f"so the station can't confirm or rule it out.")
    elif sp < 0.05:
        out.append(f"{who} does show a {up if sb > 0 else down} "
                   f"{SNAME[season]} after El Niño, which ERA5 does not show clearly.")
    return " ".join(out)


def describe(rec, ctx):
    city, season = rec["city"], rec["season"]
    V = rec["variables"]
    ttext, ttrend = temperature(city, season, V["temperature"], ctx)
    temp_rising = ttrend and V["temperature"]["trend_per_decade"] > 0
    rtext, rtrend = rainfall(city, season, V["precipitation"], V.get("wet_day_share"), ctx)
    htext, htrend = humidity(city, season, V["rel_humidity"], temp_rising, ctx)
    hchk = ctx.check.get(f"{city}|{season}|rel_humidity")
    ok = {"temperature": ttrend, "precipitation": rtrend,
          "rel_humidity": None if (hchk and hchk.get("kind") in ("none", "uncertain") and not established(V["rel_humidity"])) else htrend}
    add = lambda text, var: text.strip()   # station comparisons live in the station strip and Data & Methods
    return {
        "summary": summary(city, season, V, ctx, ok),
        "sections": [
            {"title": "Temperature", "text": add(ttext, "temperature")},
            {"title": "Rainfall and rainy days", "text": add(rtext, "precipitation")},
            {"title": "Humidity", "text": add(htext, "rel_humidity")},
        ],
    }


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--facts", default=ROOT / "data/processed/city_facts_final.json")
    ap.add_argument("--facts-meta", default=ROOT / "data/processed/facts_meta.json")
    ap.add_argument("--linear", default=ROOT / "data/processed/linear_results.csv")
    ap.add_argument("--quantiles", default=ROOT / "data/processed/quantile_results.csv")
    ap.add_argument("--overrides", default=ROOT / "code/paragraph_overrides.json")
    ap.add_argument("--out-json", default=ROOT / "data/processed/city_descriptions.json")
    ap.add_argument("--out-md", default=ROOT / "docs/city_descriptions.md")
    ap.add_argument("--stations", default=ROOT / "data/processed/station_results.csv")
    ap.add_argument("--only", nargs="*", help="cities to print instead of writing files")
    a = ap.parse_args()
    facts = json.load(open(a.facts, encoding="utf-8"))
    meta = json.load(open(a.facts_meta, encoding="utf-8"))
    lin = pd.read_csv(a.linear).set_index(["city", "season", "variable"])
    qt = pd.read_csv(a.quantiles)
    qt["quantile"] = qt["quantile"].astype(str)
    qt = qt[qt["quantile"].isin(["0.05", "0.5", "0.95"])].set_index(["city", "season", "variable", "quantile"])
    ctx = Ctx(meta, lin, qt, json.load(open(a.overrides, encoding="utf-8")))
    if Path(a.stations).exists():
        ctx.stations = pd.read_csv(a.stations, dtype={"station_id": str}).set_index(["city", "season", "variable"])
    out = {}
    for rec in facts:
        if a.only and rec["city"] not in a.only:
            continue
        out[f"{rec['city']}|{rec['season']}"] = describe(rec, ctx)
    nb = lambda t: t.replace(" °C", " °C").replace(" mm", " mm")   # keep numbers with their units
    out = {k: {"summary": nb(d["summary"]), "sections": [{"title": s["title"], "text": nb(s["text"])} for s in d["sections"]]}
           for k, d in out.items()}
    if a.only:
        for k, d in out.items():
            print(f"\n## {k}\n\n{d['summary']}\n")
            for s in d["sections"]:
                print(f"**{s['title']}**  \n{s['text']}\n")
        return
    Path(a.out_json).write_text(json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")
    lines = ["# City descriptions", "", "Written by `code/05b_write_descriptions.py` from `city_facts.json`.", ""]
    for k, d in out.items():
        lines += ["---", "", f"## {k.replace('|', ' — ')}", "", d["summary"], ""]
        for s in d["sections"]:
            lines += [f"**{s['title']}.** {s['text']}", ""]
    Path(a.out_md).write_text("\n".join(lines), encoding="utf-8")
    print(f"Wrote {len(out)} descriptions to {a.out_json} and {a.out_md}")


if __name__ == "__main__":
    main()
