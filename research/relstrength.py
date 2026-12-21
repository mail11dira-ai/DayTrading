"""Relative strength for day trading: who is outperforming the market, on which horizon.

Two horizons, both already computed per stock by analyze():
- daily:    20-session return minus SPY's 20-session return (ret20)
- intraday: 30-minute return minus QQQ's 30-minute return (rs30)

The quadrant pairs them. A long is cleaner when the stock is leading or improving; a short when it is
lagging or fading. This is a label for the email, not a filter: nothing is removed from the setups.
Deterministic: no model judgment. Not validated out of sample (see backtests/report.md).
"""
from __future__ import annotations

QUADRANTS = {
    (True, True): "leading",       # outperforming on both horizons
    (True, False): "fading",       # strong over 20 days, now lagging QQQ intraday
    (False, True): "improving",    # weak over 20 days, now outperforming QQQ intraday
    (False, False): "lagging",     # weak on both horizons
}


def quadrant(rs20: float | None, rs30: float | None) -> str | None:
    if rs20 is None or rs30 is None:
        return None
    return QUADRANTS[(rs20 > 0, rs30 > 0)]


def rs20_vs_spy(res: dict, sym: str) -> float | None:
    """Daily relative strength: 20-session return minus SPY's, in percentage points."""
    r, spy = res.get(sym, {}), res.get("SPY", {})
    if not (r.get("ok") and spy.get("ok")) or r.get("ret20") is None or spy.get("ret20") is None:
        return None
    return r["ret20"] - spy["ret20"]


def table_rows(res: dict, syms: list[str]) -> list[dict]:
    """One row per stock with both horizons, sorted by daily RS (best first)."""
    rows = []
    for s in syms:
        r = res.get(s, {})
        if not r.get("ok"):
            continue
        rs20, rs30 = rs20_vs_spy(res, s), r.get("rs30")
        rows.append({"sym": s, "rs20": rs20, "rs30": rs30, "quad": quadrant(rs20, rs30),
                     "bias": r.get("bias_label"), "bias_score": r.get("bias", 0)})
    rows = [x for x in rows if x["rs20"] is not None]
    rows.sort(key=lambda x: -x["rs20"])
    n = len(rows)
    for i, x in enumerate(rows):                          # percentile: 100 = strongest in the universe
        x["pctile"] = round(100 * (n - 1 - i) / (n - 1)) if n > 1 else 50
    return rows


def leaders_laggards(rows: list[dict], n: int = 5) -> tuple[list[dict], list[dict]]:
    return rows[:n], rows[::-1][:n]
