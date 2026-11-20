"""One wording rule for the outlook, shared by the outlook bars (09b -> site) and the city text (05b).

The largest of the three chances names a side only when it is at least 55% AND the expected change
points the same way. Below 55%, or when the expected change points the other way (possible when the
1991-2020 thirds are uneven, e.g. skewed rainfall), the odds are called close to even.

    >= 95%   Very likely (>95%): <side>
    >= 66%   Likely (NN%): <side>
    >= 55%   More likely than not (NN%): <side>
    else     Close to even odds
"""
from __future__ import annotations

EVEN_BELOW = 0.55
LIKELY = 0.66
VERY_LIKELY = 0.95

DIRECTION = {
    "temperature": ("a cooler-than-normal season", "a near-normal season", "a warmer-than-normal season"),
    "precipitation": ("a drier-than-normal season", "a near-normal season", "a wetter-than-normal season"),
    "wet_day_share": ("fewer rainy days than normal", "a normal number of rainy days", "more rainy days than normal"),
    "rel_humidity": ("a less humid season than normal", "a near-normal season", "a more humid season than normal"),
}
SIDES = ("below", "near", "above")


def lean(p_below: float, p_near: float, p_above: float, expected_change: float) -> tuple[str | None, float]:
    """(side, chance) when the outlook leans one way, else (None, largest chance)."""
    probs = {"below": p_below, "near": p_near, "above": p_above}
    side = max(probs, key=probs.get)
    p = probs[side]
    if p < EVEN_BELOW:
        return None, p
    if side == "above" and expected_change < 0 or side == "below" and expected_change > 0:
        return None, p
    return side, p


def words(var: str, p_below: float, p_near: float, p_above: float, expected_change: float) -> str:
    side, p = lean(p_below, p_near, p_above, expected_change)
    if side is None:
        return "Close to even odds of below, near and above normal"
    what = DIRECTION[var][SIDES.index(side)]
    if p >= VERY_LIKELY:
        return f"Very likely (>95%): {what}"
    if p >= LIKELY:
        return f"Likely ({int(round(p * 100))}%): {what}"
    return f"More likely than not ({int(round(p * 100))}%): {what}"
