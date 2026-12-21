from research.relstrength import leaders_laggards, quadrant, rs20_vs_spy, table_rows


def _res():
    return {
        "SPY": {"ok": True, "ret20": 2.0},
        "QQQ": {"ok": True, "ret20": 3.0},
        "AAA": {"ok": True, "ret20": 10.0, "rs30": 0.5, "bias_label": "BULLISH"},   # +8 daily, +0.5 intraday
        "BBB": {"ok": True, "ret20": -4.0, "rs30": 0.4, "bias_label": "NEUTRAL"},   # -6 daily, improving
        "CCC": {"ok": True, "ret20": 5.0, "rs30": -0.3, "bias_label": "BEARISH"},   # +3 daily, fading
        "DDD": {"ok": False},
    }


def test_quadrants():
    assert quadrant(8, 0.5) == "leading"
    assert quadrant(-6, 0.4) == "improving"
    assert quadrant(3, -0.3) == "fading"
    assert quadrant(-1, -0.2) == "lagging"
    assert quadrant(None, 0.2) is None


def test_daily_rs_is_vs_spy():
    assert rs20_vs_spy(_res(), "AAA") == 8.0
    assert rs20_vs_spy(_res(), "DDD") is None


def test_table_sorted_with_percentiles_and_leaders():
    rows = table_rows(_res(), ["AAA", "BBB", "CCC", "DDD"])
    assert [r["sym"] for r in rows] == ["AAA", "CCC", "BBB"]
    assert [r["pctile"] for r in rows] == [100, 50, 0]
    assert [r["quad"] for r in rows] == ["leading", "fading", "improving"]
    lead, lag = leaders_laggards(rows, 2)
    assert [r["sym"] for r in lead] == ["AAA", "CCC"] and [r["sym"] for r in lag] == ["BBB", "CCC"]
