"""Super 20 Stocks app: builds the data for the mobile page from the same analysis as the report.

The page (Super 100/app/index.template.html) renders whatever DATA it is given, so a scheduled run only has to
regenerate the page and publish it to the artifact. Research only, no orders.

    python3 -m research.app --data DIR --now 2026-12-18T08:45 --out /tmp/super20.html [--json /tmp/super20.json]
"""
import argparse
import json
import pathlib
from html import escape

from . import collect, market as M, render as R
from .analyze import analyze, detect_mode, earnings_within, now_ct
from .events import session_context
from .report import _top
from .universe import symbols

TEMPLATE = pathlib.Path(__file__).resolve().parent.parent / "Super 100" / "app" / "index.template.html"
MARK = "const DATA = /*__DATA__*/null;"
BENCH = ("SPY", "QQQ", "IWM")


def _num(x, d=2):
    return None if x is None else round(float(x), d)


def _band(res, b, em_spy, spy_atr):
    """Expected range for an index: the VIX-based SPY move, scaled by each index's ATR against SPY's."""
    r = res[b]
    base = (r.get("levels") or {}).get("PDC") or r["price"]
    atr = r.get("atr_pct") or 0
    pct = em_spy * (atr / spy_atr) if spy_atr else em_spy
    return pct, base * (1 - pct / 100), base * (1 + pct / 100)


def payload(ds, now, events_path=None):
    """The page's DATA object, built from the same analysis as the report."""
    agent = "super100"
    syms, bench = symbols(agent)
    mode, sday = detect_mode(ds, now)
    res = {s: analyze(ds, s, mode, sday, now) for s in syms + list(BENCH)}
    qqq = res.get("QQQ", {})
    q_pct = qqq.get("day_pct") if qqq.get("ok") else None
    for r in res.values():
        r["vs_qqq"] = r["day_pct"] - q_pct if (r.get("ok") and q_pct is not None) else None
    q30 = res["QQQ"].get("ret30")
    for r in res.values():  # 30-minute relative strength vs QQQ, as in the report
        r["rs30"] = (r["ret30"] - q30) if (r.get("ok") and r.get("ret30") is not None and q30 is not None) else None
    spy, qqq_r = res["SPY"], res["QQQ"]
    v = M.vix_analysis(ds, sday, spy, qqq_r) or {}
    vix_level = (getattr(ds, "indexes", {}) or {}).get("VIX")
    em_spy = (v.get("spy") or {}).get("em") or (vix_level / 15.87 if vix_level else 0)
    spy_atr = spy.get("atr_pct") or 0

    # index desk
    index = []
    for b in BENCH:
        r = res[b]
        pct, lo, hi = _band(res, b, em_spy, spy_atr)
        lv = r.get("levels") or {}
        index.append({
            "sym": b, "px": _num(r.get("price")), "day": _num(r.get("day_pct")), "vwap": _num(r.get("vwap")),
            "rs30": _num(r.get("rs30")), "bias": r.get("bias_label"), "score": int(r.get("bias") or 0),
            "band_pct": f"±{pct:.2f}%", "band": f"{lo:.2f} – {hi:.2f}",
            "pdh": _num(lv.get("PDH")), "pdl": _num(lv.get("PDL")),
        })

    # technicals
    def trend(r):
        c = r.get("price") or 0
        n = sum(1 for k in ("sma20", "sma50", "sma200") if r.get(k) and c > r[k])
        return f"{n} of 3"
    tech = [["", "SPY", "QQQ", "IWM"],
            ["Daily trend (above 20/50/200)"] + [trend(res[b]) for b in BENCH],
            ["Daily RSI(14)"] + [str(round(res[b].get("rsi_d") or 0)) if res[b].get("rsi_d") else "n/a" for b in BENCH],
            ["Daily ATR"] + [f"{(res[b].get('atr') or 0):.2f} ({(res[b].get('atr_pct') or 0):.2f}%)" for b in BENCH],
            ["Range used"] + [f"{round((res[b].get('range_used') or 0) * 100)}%" for b in BENCH],
            ["5-min RSI(14)"] + [str(round(res[b].get("rsi_5") or 0)) if res[b].get("rsi_5") else "n/a" for b in BENCH],
            ["RSI divergence"] + [str(res[b].get("div") or "none") for b in BENCH]]

    # regime from breadth across the universe (same rule as the report's breadth line)
    ok = [res[s] for s in syms if res[s].get("ok")]
    up = 100 * sum(1 for r in ok if r["day_pct"] > 0) / len(ok) if ok else 50
    vw = [r for r in ok if r.get("vwap")]
    ab = 100 * sum(1 for r in vw if r["price"] > r["vwap"]) / len(vw) if vw else 50
    leader = max(BENCH, key=lambda b: res[b].get("day_pct") or -99)
    # index regime, as the report's plan: HIGH VOLATILITY / TREND UP / TREND DOWN / MIXED
    above = all(res[b].get("vwap") and res[b]["price"] > res[b]["vwap"] for b in BENCH)
    below = all(res[b].get("vwap") and res[b]["price"] < res[b]["vwap"] for b in BENCH)
    allup = all((res[b].get("day_pct") or 0) > 0 for b in BENCH)
    alldn = all((res[b].get("day_pct") or 0) < 0 for b in BENCH)
    vx = vix_level or 0
    if vx >= 25 or any((res[b].get("day_pct") or 0) >= 8 for b in BENCH):
        regime_word = "HIGH VOLATILITY"
    elif above and allup and vx < 20:
        regime_word = "TREND UP"
    elif below and alldn and vx < 25:
        regime_word = "TREND DOWN"
    else:
        regime_word = "MIXED"
    regime = (f"{regime_word}. Breadth: {up:.0f}% up, {ab:.0f}% above VWAP. "
              + ", ".join(f"{b} {'above' if res[b].get('vwap') and res[b]['price'] > res[b]['vwap'] else 'below'} VWAP" for b in BENCH)
              + f". Trade the leader: {leader}.")

    plan = [f"Trade the leader: {leader} ({res[leader].get('day_pct', 0):+.2f}%). Use its VWAP as the flip level.",
            "Key levels: " + " · ".join(f"{b} PDH {index[i]['pdh']} / PDL {index[i]['pdl']}" for i, b in enumerate(BENCH)) + ".",
            "Stand aside if the day range is already used up (more than the full ATR).",
            "No new entries in the first 5 minutes after the open. Flat by 15:55 ET. Stop for the day after a 2% loss."]

    def setup(r):
        s = r["setup"]
        return {"sym": r["sym"], "score": int(r.get("bias") or 0), "entry": f"{s['trigger']:.2f}",
                "target": f"{s['target']:.2f}", "stop": f"{s['stop']:.2f}", "rr": f"{s['rr']:.2f}" if s.get("rr") is not None else "n/a",
                "inplay": f"{r.get('in_play', 0)}/4", "why": s.get("trigger_label", "")}
    bull_r, bear_r = [], []
    top, _note = _top(res, syms, 10)
    for r in top:
        (bull_r if r.get("bias", 0) > 0 else bear_r).append(r)
    bull = [setup(r) for r in bull_r[:5]]
    bear = [setup(r) for r in bear_r[:5]]

    gaps = sorted([r for r in ok if r.get("gap_pct") is not None and abs(r["gap_pct"]) > 2], key=lambda r: -abs(r["gap_pct"]))[:5]
    rs = sorted([r for r in ok if r.get("rs30") is not None], key=lambda r: -r["rs30"])
    lead = [r for r in rs if r["rs30"] > 0][:3]
    lag = [r for r in rs[::-1] if r["rs30"] < 0][:3]
    earn = earnings_within(ds, set(syms), sday if mode == "closed" else now.date())
    e = [f"{s} {d:%m/%d}" for s, (d, t) in sorted(earn.items(), key=lambda x: x[1][0]) if s in syms][:6]
    watch = [
        "Gaps over 2%: " + (", ".join(f"{r['sym']} {r['gap_pct']:+.1f}%" for r in gaps) or "none") + ".",
        "Leaders vs QQQ (30 min): " + (", ".join(f"{r['sym']} {r['rs30']:+.2f}%" for r in lead) or "none")
        + ". Laggards: " + (", ".join(f"{r['sym']} {r['rs30']:+.2f}%" for r in lag) or "none") + ".",
        "Earnings within 14 days: " + (", ".join(e) if e else "none in universe") + ".",
    ]
    cal = session_context(sday if mode == "intraday" else now.date())
    vix_txt = (f"VIX {vix_level:.2f}" if vix_level else "VIX n/a")
    data = {
        "asOf": f"Run: {now:%a %Y-%m-%d %H:%M} CT · session {sday} ({mode})",
        "regime": regime,
        "index": index,
        "vix": f"{vix_txt}. " + ("Elevated (20–25)." if vix_level and 20 <= vix_level < 25 else
                                 "Calm (under 20)." if vix_level and vix_level < 20 else
                                 "High (25 or more)." if vix_level else ""),
        "tech": tech,
        "plan": plan + [c for c in cal][:2],
        "bull": bull,
        "bear": bear,
        "watch": watch,
    }
    return data


def render_html(data):
    """The template with DATA filled in. Values are JSON, with < escaped so they cannot close the script."""
    blob = json.dumps(data, ensure_ascii=False).replace("<", "\\u003c")
    tpl = TEMPLATE.read_text()
    if MARK not in tpl:
        raise SystemExit("template marker missing")
    return tpl.replace(MARK, "const DATA = " + blob + ";")


def main(argv=None):
    ap = argparse.ArgumentParser(description="Super 20 Stocks app page generator")
    ap.add_argument("--data", help="directory of raw tool-result JSON files")
    ap.add_argument("--transcript", help="session transcript (.jsonl); default: newest")
    ap.add_argument("--now", help="override current time (ISO, CT if no offset)")
    ap.add_argument("--out", default="/tmp/super20.html")
    ap.add_argument("--json", help="also write the data object to this file")
    a = ap.parse_args(argv)
    now = now_ct(a.now)
    ds = collect.Dataset()
    if a.data:
        collect.load_dir(a.data, ds)
    if a.transcript or not a.data:
        path = a.transcript or collect.latest_transcript()
        if path:
            collect.load_transcript(path, ds)
    data = payload(ds, now)
    html = render_html(data)
    with open(a.out, "w") as f:
        f.write(html)
    if a.json:
        with open(a.json, "w") as f:
            json.dump(data, f, ensure_ascii=False, indent=1)
    print(json.dumps({"out": a.out, "bytes": len(html), "index": [i["sym"] for i in data["index"]],
                      "bull": len(data["bull"]), "bear": len(data["bear"])}))


if __name__ == "__main__":
    main()
