"""Build the MAG 7 / AI Sectors HTML email from collected Robinhood data.

Usage (inside a routine session, after the Robinhood tool calls):
    python -m research.report --agent mag7 --out /tmp/report.html
    python -m research.report --agent aisectors --data DIR --now 2026-10-12T15:00 --test

Prints a one-line JSON summary (subject, output path, size, missing symbols).
"""
import argparse
import json
import sys
from html import escape

from . import collect, market as M, render as R
from .events import load_events, session_context
from .analyze import analyze, detect_mode, earnings_within, now_ct
from .universe import (AI_SECTORS, EMPTY_LAYER_NOTE, INVERSE, modern_layout, symbols)
from . import relstrength as RS
from src.risk import RiskLimits, position_size

ACCOUNT_EQUITY = 25_000.0  # the paper account used throughout this repo (src/risk.py limits apply)
MAX_SPREAD_BPS = 5.0       # convention, not validated: wider index spreads make stops unreliable

TITLES = {"mag7": "MAG 7", "aisectors": "AI Sectors", "modern": "Modern AI Sectors", "ai100": "AI Sectors 100",
          "super100": "Super 20 Stocks"}


def build(agent, ds, now, test=False, events_path=None):
    syms, bench = symbols(agent)
    mode, sday = detect_mode(ds, now)
    res = {s: analyze(ds, s, mode, sday, now) for s in syms + bench}
    missing = [s for s, r in res.items() if not r["ok"]]
    qqq = res.get("QQQ", {})
    q_pct = qqq.get("day_pct") if qqq.get("ok") else None
    q15, q30 = (qqq.get("ret15"), qqq.get("ret30")) if qqq.get("ok") else (None, None)
    for r in res.values():
        r["vs_qqq"] = r["day_pct"] - q_pct if (r["ok"] and q_pct is not None) else None
        r["rs15"] = r["ret15"] - q15 if (r["ok"] and r.get("ret15") is not None and q15 is not None) else None
        r["rs30"] = r["ret30"] - q30 if (r["ok"] and r.get("ret30") is not None and q30 is not None) else None
    earn = earnings_within(ds, set(syms + bench), sday if mode == "closed" else now.date())

    stamp = now.strftime("%Y-%m-%d %H:%M")
    title = f"{TITLES[agent]} Research - {stamp} CT"
    if mode == "premarket":
        note = f"Pre-market run: prices are extended-hours; intraday VWAP/RVOL/opening range not available yet. Prior session {sday}."
        title += " (pre-market)"
    elif mode == "closed":
        note = f"Market closed: all intraday figures use the {sday} regular session; price = that session's close."
        title += f" (as of {sday} close)"
    else:
        note = f"Intraday run on the {sday} session (regular hours 8:30-15:00 CT)."
    if test:
        title = "[TEST] " + title
    if missing:
        note += f" No data for: {', '.join(missing)}."

    if agent in ("super100", "ai100"):  # short emails: market, sectors, top 5 setups, watch list, events
        body = _brief_body(agent, res, syms, bench, earn, ds, sday, sday if mode == "intraday" else now.date(), events_path)
    elif agent == "modern":
        body = _modern(res, syms, bench, earn, ds, agent, sday)
    else:
        body = _mag7(res, syms, bench, earn, ds, sday) if agent == "mag7" else _ai(res, syms, bench, earn, ds)
    return title, R.doc(title, note, body), missing, mode


def _breadth(res, syms, ds, day_only=False):
    """Breadth / regime lines for the snapshot: how broad is the move, plus VIX."""
    ok = [res[s] for s in syms if res[s]["ok"] and s not in INVERSE]
    n = len(ok)
    if not n:
        return []
    cl = lambda p: "g" if p >= 60 else "r" if p <= 40 else "z"
    sp = lambda p, txt: f'<span class="{cl(p)}">{txt}</span>'
    up = 100 * sum(1 for r in ok if r["day_pct"] > 0) / n
    vw = [r for r in ok if r["vwap"] and not r["thin"]]
    ab = 100 * sum(1 for r in vw if r["price"] > r["vwap"]) / len(vw) if vw else None
    hold = 100 * sum(1 for r in ok if r.get("hold_821") == "holding") / n
    bull = sum(1 for r in ok if r["bias_label"] == "BULLISH")
    bear = sum(1 for r in ok if r["bias_label"] == "BEARISH")
    lead = sum(1 for r in ok if (r.get("rs30") or 0) >= 0.3)
    parts = [sp(up, f"{up:.0f}% up")]
    if ab is not None:
        parts.append(sp(ab, f"{ab:.0f}% above VWAP"))
    if not day_only:  # AI Sectors 100 is day-trading only: no daily 8/21 trend line
        parts.append(sp(hold, f"{hold:.0f}% holding 8/21"))
    parts.append(f'<span class="g">{bull} bullish</span> / <span class="r">{bear} bearish</span> bias')
    parts.append(f"{lead} leading QQQ (30m)")
    # Regime uses today's (intraday) measures only; holding 8/21 is slow daily context and
    # was not predictive in backtests/bias_validation.md, so it is shown but not scored.
    score = [up] + ([ab] if ab is not None else [])
    avg = sum(score) / len(score)
    regime = R.pill("RISK-ON" if avg >= 60 else "RISK-OFF" if avg <= 40 else "MIXED", cl(avg))
    out = [f"<li><b>Breadth ({n} stocks):</b> " + " &middot; ".join(parts) + f" &rarr; {regime}</li>"]
    vix = (getattr(ds, "indexes", {}) or {}).get("VIX")
    if vix is not None:
        lab = "calm" if vix < 15 else "normal" if vix < 20 else "elevated" if vix < 30 else "high"
        c = "g" if vix < 20 else "r" if vix >= 25 else "z"
        out.append(f'<li><b>VIX</b> <span class="{c}">{vix:.1f}</span> ({lab})</li>')
    return out


def _snapshot(res, bench, extra_line, more=()):
    items = []
    for b in bench:
        r = res[b]
        if not r["ok"]:
            items.append(f"<li><b>{b}</b> {R.NA}</li>")
            continue
        vw = f"VWAP {R.num(r['vwap'])} (px {R.pct(r['vs_vwap'])})" if r["vwap"] else f"VWAP {R.NA}"
        items.append(f"<li><b>{b}</b> {R.num(r['price'])} ({R.pct(r['day_pct'])}); {vw}; "
                     f"bias {R.bias(r)}; RVOL {R.ratio(r['rvol'])}</li>")
    items.append(f"<li>{extra_line}</li>")
    items += list(more)
    return "<h3>1. Market snapshot</h3><ul>" + "".join(items) + "</ul>"


def _row(r, first=None):
    lead = [first] if first is not None else []
    if not r["ok"]:
        return lead + [f"<b>{r['sym']}</b>"] + [R.NA] * 13
    return lead + [f"<b>{r['sym']}</b>", R.num(r["price"]), R.pct(r["day_pct"]), R.pct(r["vs_qqq"]),
                   R.pct(r.get("rs30")), R.bias(r), R.vw_cell(r), R.rvol_cell(r), f"{R.rsi(r['rsi_5'])} / {R.rsi(r['rsi_d'])}",
                   R.ratio(r["atr_pct"]) + ("%" if r["atr_pct"] else ""), R.ratio(r["range_used"]),
                   f"{R.short_lvl(r['sup'])} / {R.short_lvl(r['res'])}", R.tone(r["stack"]), f"{r.get('in_play', 0)}/4"]


HDR = ["Ticker", "Price", "Day %", "vs QQQ", "RS 30m", "Bias", "vs VWAP", "RVOL", "RSI 5m/D", "ATR%",
       "Range used", "Nearest S / R", "MA stack", "In play"]


def _top(res, syms, n):
    cands = [res[s] for s in syms if res[s]["ok"] and res[s]["bias_label"] != "NEUTRAL" and res[s]["setup"]]
    good = [r for r in cands if r["setup"]["rr"] is not None and r["setup"]["rr"] >= 1.0]
    good.sort(key=lambda r: (-r.get("in_play", 0), -abs(r["bias"]), -r.get("conf", 0), -(r["rvol"] or 0), -(r["setup"]["rr"] or 0)))
    note = ""
    if len(good) < n:
        note = (f"Only {len(good)} setup(s) qualify (BULLISH/BEARISH bias with bias-side R/R &ge; 1.0); "
                f"{len(cands) - len(good)} excluded for R/R &lt; 1.0.")
    return good[:n], note


def _ratings_extra(ds, r):
    s = r["sym"]
    out = ""
    f = ds.fundamentals.get(s)
    if f and f.get("pe_ratio"):
        out += f"; P/E {float(f['pe_ratio']):.1f}"
    a = ds.ratings.get(s)
    if a:
        pt = a.get("mean_price_target")
        out += (f"; analysts {a.get('num_buy_ratings', 0)}B/{a.get('num_hold_ratings', 0)}H/"
                f"{a.get('num_sell_ratings', 0)}S" + (f", avg PT {float(pt):,.0f}" if pt else ""))
    return out


def _risks(res, syms, earn, gap_thr, rng_thr, rsi_hi, rsi_lo, day_only=False):
    items = []
    e = [f"{s} {d:%m/%d} {t}".strip() for s, (d, t) in sorted(earn.items(), key=lambda x: x[1][0]) if s in syms]
    items.append("Earnings within 14 days: " + (", ".join(e[:14]) + (f" (+{len(e) - 14} more)" if len(e) > 14 else "") if e else "none in universe"))
    ok = [res[s] for s in syms if res[s]["ok"]]
    def lst(rs, f, k=12):
        more = f" (+{len(rs) - k} more)" if len(rs) > k else ""
        return ", ".join(f(r) for r in rs[:k]) + more if rs else "none"
    ip = sorted([r for r in ok if r.get("in_play", 0) >= 2], key=lambda r: (-r["in_play"], -(r["rvol"] or 0)))
    items.append("<b>Most in play</b> (2+ of: RVOL &ge; 1.5, gap &ge; 0.5 ATR, range used &ge; 1 ATR, ORB confirmed - "
                 "expect bigger moves, direction not implied): " + lst(ip, lambda r: f"{r['sym']} {r['in_play']}/4", 15))
    items.append("RVOL &gt; 2: " + lst([r for r in ok if (r["rvol"] or 0) > 2 and not r["thin"]], lambda r: f"{r['sym']} {r['rvol']:.1f}"))
    items.append(f"Gaps &gt; {gap_thr:g}%: " + lst(sorted([r for r in ok if r["gap_pct"] is not None and abs(r["gap_pct"]) > gap_thr], key=lambda r: -abs(r["gap_pct"])), lambda r: f"{r['sym']} {r['gap_pct']:+.1f}%"))
    if day_only:  # 5-minute RSI only: the daily RSI is swing context
        ext = [r for r in ok if r["rsi_5"] is not None and (r["rsi_5"] > rsi_hi or r["rsi_5"] < rsi_lo)]
        items.append(f"5m RSI &gt; {rsi_hi} or &lt; {rsi_lo}: " + lst(ext, lambda r: f"{r['sym']} ({R.rsi(r['rsi_5'])})"))
    else:
        ext = [r for r in ok if any(x is not None and (x > rsi_hi or x < rsi_lo) for x in (r["rsi_5"], r["rsi_d"]))]
        items.append(f"RSI &gt; {rsi_hi} or &lt; {rsi_lo}: " + lst(ext, lambda r: f"{r['sym']} ({R.rsi(r['rsi_5'])}/{R.rsi(r['rsi_d'])})"))
    def orb(state, d=None):
        return [r for r in ok if r.get("orb") and r["orb"]["state"] == state and (d is None or r["orb"]["dir"] == d)]
    f_orb = lambda r: f"{r['sym']} ({r['orb']['volx']:.1f}x @ {r['orb']['time']})" if r["orb"]["volx"] else f"{r['sym']} @ {r['orb']['time']}"
    items.append('ORB confirmed (15m range, breakout on volume): <span class="g">up</span> ' + lst(orb("confirmed", "up"), f_orb)
                 + ' &middot; <span class="r">down</span> ' + lst(orb("confirmed", "down"), f_orb))
    items.append("ORB failed (breakout reversed back inside): " + lst(orb("failed"), lambda r: f"{r['sym']} ({r['orb']['dir']})"))
    gq = lambda kind: [r for r in ok if r.get("gap_q") and r["gap_q"][0] == kind]
    items.append("Gap-and-go (gap + 2x pre-market volume, holding): " + lst(gq("go"), lambda r: f"{r['sym']} {R.pct(r['gap_pct'], 1)}")
                 + " &middot; fade risk (large gap, no volume edge): " + lst(gq("fade"), lambda r: f"{r['sym']} {R.pct(r['gap_pct'], 1)}"))
    items.append("Pre-market volume &gt; 2x normal: " + lst(sorted([r for r in ok if (r.get("pm_rvol") or 0) > 2], key=lambda r: -r["pm_rvol"])[:10],
                                                           lambda r: f"{r['sym']} {r['pm_rvol']:.1f}x"))
    rs = sorted([r for r in ok if r.get("rs30") is not None], key=lambda r: -r["rs30"])
    lead_rs = [r for r in rs if r["rs30"] > 0][:5]
    lag_rs = [r for r in rs[::-1] if r["rs30"] < 0][:5]
    items.append("Intraday RS leaders (30m vs QQQ): " + lst(lead_rs, lambda r: f"{r['sym']} {R.pct(r['rs30'])}")
                 + " &middot; laggards: " + lst(lag_rs, lambda r: f"{r['sym']} {R.pct(r['rs30'])}"))
    return "<ul>" + "".join(f"<li>{x}</li>" for x in items) + "</ul>"


def _vix_lines(v):
    """VIX and implied-move bullets for the market deep dive."""
    if not v:
        return ["<li><b>VIX:</b> n/a (no VIX data)</li>"]
    f = lambda x, d=2: R.NA if x is None else f"{x:.{d}f}"
    s = lambda x, d=2, u="": R.NA if x is None else f"{x:+.{d}f}{u}"
    side = (f"{abs(v['vs_sma20']):.0f}% {'above' if v['vs_sma20'] > 0 else 'below'} its 20-day average {f(v['sma20'])}"
            if v["vs_sma20"] is not None else "20-day average n/a")
    out = [f"<li><b>VIX {f(v['level'])}</b> ({v['regime']}; {s(v['chg'])} pts / {s(v['chg_pct'], 1, '%')} vs prior close "
           f"{f(v['prev'])}); {side}; 20-day range {f(v['lo20'])}&ndash;{f(v['hi20'])}"
           + (f"; higher than {v['pctile']:.0f}% of the last year's closes" if v["pctile"] is not None else "") + "</li>"]
    if v["open"] is not None:
        out.append(f"<li><b>VIX today:</b> open {f(v['open'])}, high {f(v['hi'])}, low {f(v['lo'])}, last 30 min {s(v['chg30'])} pts "
                   + ("(rising = traders buying protection)" if (v["chg30"] or 0) > 0.2 else
                      "(falling = fear easing)" if (v["chg30"] or 0) < -0.2 else "(flat)") + "</li>")
    if v.get("diverge"):
        out.append("<li><b>Warning:</b> " + ("SPY up while the VIX rises - the rally is being hedged; rallies like this "
                                             "often stall" if v["diverge"] == "up" else
                                             "SPY down while the VIX falls - selling without fear; often orderly, "
                                             "less likely to cascade") + "</li>")
    for key, name in (("spy", "SPY"), ("qqq", "QQQ")):
        m = v.get(key)
        if not m:
            continue
        rare = f" - SPY closed outside it on only {100 - v['band'][0]:.0f}% of recent days: trend-day risk" if v.get("band") else " - trend-day risk"
        where = {1: "price is ABOVE the band" + rare, -1: "price is BELOW the band" + rare, 0: "price is inside the band"}[m["outside"]]
        out.append(f"<li><b>{name} implied move today</b>{' (est. from VIX x QQQ/SPY ATR)' if key == 'qqq' else ''}: "
                   f"&plusmn;{m['em']:.2f}% (&plusmn;{m['pts']:.2f}) &rarr; band {f(m['lo'])}&ndash;{f(m['hi'])}; "
                   + (f"today's range has used {m['used']:.0%} of the full band; " if m["used"] is not None else "")
                   + where + "</li>")
    if v.get("band"):
        hit, ratio, n = v["band"]
        out.append(f"<li><b>How reliable is the band:</b> over the last {n} sessions SPY closed inside the prior day's VIX "
                   f"1-sigma band on {hit:.0f}% of days (theory: about 68%); the average day used {ratio:.0%} of the implied move.</li>")
    return out


def _market(res, syms, bench, ds, sday, tape):
    """Section 1 for MAG 7: SPY / QQQ / VIX deep dive for day trading."""
    spy, qqq = res.get("SPY", {}), res.get("QQQ", {})
    v = M.vix_analysis(ds, sday, spy, qqq)
    items = []
    if spy.get("ok") and qqq.get("ok"):
        d = qqq["day_pct"] - spy["day_pct"]
        r30 = (qqq["ret30"] - spy["ret30"]) if (qqq.get("ret30") is not None and spy.get("ret30") is not None) else None
        lead = "tech leading the market" if d > 0.15 else "tech lagging the market" if d < -0.15 else "moving together"
        items.append(f"<li><b>QQQ vs SPY:</b> {R.pct(d)} today" + (f", {R.pct(r30)} over the last 30 min" if r30 is not None else "")
                     + f" &rarr; {lead}</li>")
    items.append(f"<li>{tape}</li>")
    items += _breadth(res, syms, ds)[:1]  # breadth only; the VIX gets its own lines below
    items += _vix_lines(v)
    out = "<h3>1. Market deep dive (SPY, QQQ, VIX)</h3><ul>" + "".join(items) + "</ul>"
    out += R.table(HDR, [_row(res[b]) for b in bench])
    out += "".join(R.card(res[b], full_levels=True) for b in bench if res[b]["ok"])
    return out


def _mag7(res, syms, bench, earn, ds, sday=None):
    ok = [res[s] for s in syms if res[s]["ok"]]
    ups = sum(1 for r in ok if r["day_pct"] > 0)
    tape = "n/a"
    if ok:
        best = max(ok, key=lambda r: r["day_pct"])
        worst = min(ok, key=lambda r: r["day_pct"])
        avg_q = [r["vs_qqq"] for r in ok if r["vs_qqq"] is not None]
        tape = (f"Tape: {ups}/{len(ok)} MAG 7 up; avg vs QQQ {R.pct(sum(avg_q) / len(avg_q) if avg_q else None)}; "
                f"strongest {best['sym']} {R.pct(best['day_pct'])}, weakest {worst['sym']} {R.pct(worst['day_pct'])}.")
    out = _market(res, syms, bench, ds, sday, tape)
    order = sorted(syms, key=lambda s: -(res[s]["bias"] if res[s]["ok"] else -99))
    out += "<h3>2. Scoreboard</h3>" + R.table(HDR, [_row(res[s]) for s in order])
    out += "<h3>3. Technical cards</h3>" + "".join(R.card(res[s], _ratings_extra(ds, res[s])) for s in order if res[s]["ok"])
    top, note = _top(res, syms, 3)
    out += "<h3>4. Top 3 setups</h3>" + _top_html(top, note)
    out += "<h3>5. Risks / catalysts</h3>" + _risks(res, syms, earn, 2, 1.0, 70, 30)
    return out


VALIDATION_NOTE = ("Note: setups are ranked by the in-play (movement) score first, then bias. In a 65-session test on the "
                   "AI Sectors 100 stocks (Jul-Oct 2026, 8:59 CT) the in-play score predicted bigger moves, but neither it nor "
                   "the bias score predicted direction - use bias to describe the chart, not to forecast.")


def _top_html(top, note):
    items = []
    for r in top:
        s = r["setup"]
        side = R.tone("bull above" if r["bias"] > 0 else "bear below")
        items.append(f"<li><b>{r['sym']}</b> {R.bias(r)}, in play {r.get('in_play', 0)}/4, RVOL {R.rvol_cell(r)}; {side} {R.num(s['trigger'])} "
                     f"&rarr; {R.num(s['target'])}, invalid {R.num(s['stop'])}; reward {s['reward_atr']:.2f} ATR vs "
                     f"risk {s['risk_atr']:.2f} ATR (R/R {s['rr']:.2f}); confirmations {r.get('conf', 0)}/2; "
                     f"VWAP {R.vw_cell(r)}</li>")
    return ((f"<ol>{''.join(items)}</ol>" if items else "") + (f"<p>{note}</p>" if note else "")
            + f'<p class="lg">{VALIDATION_NOTE}</p>')


def _avg(xs):
    xs = [x for x in xs if x is not None]
    return sum(xs) / len(xs) if xs else None


def _ai(res, syms, bench, earn, ds):
    eco_avgs, sections = [], []
    for eco, layers in AI_SECTORS:
        score_rows, tick_rows, lay_stats = [], [], []
        for code, name, tickers in layers:
            if not tickers:
                score_rows.append(f'<tr><td class="l">{code}</td><td class="l">{name}</td>'
                                  f'<td class="l" colspan="5">{EMPTY_LAYER_NOTE}</td></tr>')
                continue
            live = [res[s] for _, s in tickers if s and res[s]["ok"]]
            a = _avg([r["day_pct"] for r in live])
            vq = _avg([r["vs_qqq"] for r in live])
            ab = _avg([r["bias"] for r in live])
            best = max(live, key=lambda r: r["day_pct"]) if live else None
            worst = min(live, key=lambda r: r["day_pct"]) if live else None
            lay_stats.append((code, name, a, vq))
            score_rows.append([code, name, R.pct(a), R.pct(vq), R.score(ab),
                               f"{best['sym']} {R.pct(best['day_pct'])}" if best else R.NA,
                               f"{worst['sym']} {R.pct(worst['day_pct'])}" if worst else R.NA])
            for disp, s in tickers:
                if not s:
                    tick_rows.append(f'<tr><td class="l">{code}</td><td class="l"><b>{escape(disp)}</b></td>'
                                     f'<td class="l" colspan="12">n/a - not on Robinhood</td></tr>')
                else:
                    tick_rows.append(_row(res[s], code))
        eco_avg = _avg([x[2] for x in lay_stats])
        eco_avgs.append((eco, eco_avg))
        flow = _flow(lay_stats)
        sections.append((eco, eco_avg, score_rows, tick_rows, flow))

    valid = [e for e in eco_avgs if e[1] is not None]
    lead = max(valid, key=lambda e: e[1]) if valid else None
    lag = min(valid, key=lambda e: e[1]) if valid else None
    tape = "Tape: " + (f"leader {lead[0]} {R.pct(lead[1])}, laggard {lag[0]} {R.pct(lag[1])}." if lead else R.NA)
    out = _snapshot(res, bench, tape)
    for i, (eco, eco_avg, score_rows, tick_rows, flow) in enumerate(sections, 2):
        out += f"<h3>{i}. {eco} ecosystem (avg {R.pct(eco_avg)})</h3>"
        out += R.table(["Layer", "Sector", "Avg Day %", "vs QQQ", "Avg bias", "Best", "Worst"], score_rows, left=2)
        out += R.table(["Layer"] + HDR, tick_rows, left=2)
        out += f"<p><b>Money flow:</b> {flow}</p>"
    n = len(sections) + 2
    top, note = _top(res, syms, 5)
    out += f"<h3>{n}. Top 5 setups</h3>" + _top_html(top, note) + "".join(R.card(r, _ratings_extra(ds, r)) for r in top)
    out += f"<h3>{n + 1}. Risks / catalysts</h3>" + _risks(res, syms, earn, 3, 1.2, 75, 25)
    return out


def _flow(stats):
    s = [x for x in stats if x[2] is not None]
    if not s:
        return R.NA
    best = max(s, key=lambda x: x[2])
    worst = min(s, key=lambda x: x[2])
    beat = sum(1 for x in s if x[3] is not None and x[3] > 0)
    up = _avg([x[2] for x in s if x[0] in ("L1", "L2")])
    dn = _avg([x[2] for x in s if x[0] in ("L4", "L5")])
    return (f"strongest {best[0]} {best[1]} {R.pct(best[2])}, weakest {worst[0]} {worst[1]} {R.pct(worst[2])}; "
            f"{beat}/{len(s)} layers beat QQQ; upstream L1-L2 {R.pct(up)} vs downstream L4-L5 {R.pct(dn)}.")


M_HDR = ["Type", "Ticker", "Price", "Day %", "vs QQQ", "RS 30m", "20d RS", "Bias", "vs VWAP", "RVOL", "RSI 5m/D",
         "8/21", "Nearest S / R", "In play"]


def _rs(r, spy20):
    return r["ret20"] - spy20 if (r.get("ok") and r.get("ret20") is not None and spy20 is not None) else None


def _m_row(r, kind, spy20, show_type=True):
    lead = [kind] if show_type else []
    if not r["ok"]:
        return lead + [f"<b>{r['sym']}</b>"] + [R.NA] * 12
    return lead + [f"<b>{r['sym']}</b>", R.num(r["price"]), R.pct(r["day_pct"]), R.pct(r["vs_qqq"]),
            R.pct(r.get("rs30")), R.pct(_rs(r, spy20), 1), R.bias(r), R.vw_cell(r), R.rvol_cell(r),
            f"{R.rsi(r['rsi_5'])} / {R.rsi(r['rsi_d'])}", R.tone(r.get("hold_821")),
            f"{R.short_lvl(r['sup'])} / {R.short_lvl(r['res'])}", f"{r.get('in_play', 0)}/4"]


def _context_html(day, events_path):
    """Session flags (calendar rules) and the validated policy / macro events for day."""
    flags = session_context(day)
    events, dropped = load_events(events_path, day)
    out = ("<ul>" + "".join(f"<li>{escape(f)}</li>" for f in flags) + "</ul>") if flags else "<p>No calendar flags for this session.</p>"
    if events:
        rows = [[e["time_ct"], escape(e["event"]) + (f" - {escape(e['note'])}" if e["note"] else ""), e["impact"],
                 f'<a href="{escape(e["source"])}">source</a>'] for e in events]
        out += R.table(["Time (CT)", "Event", "Impact", "Source"], rows, left=2)
    else:
        out += "<p>No policy or macro events were filed for this session.</p>"
    if dropped:
        out += f"<p><i>{dropped} item(s) left out: no time, impact or source link.</i></p>"
    return out


def _modern(res, syms, bench, earn, ds, agent="modern", sday=None, context_html=None):
    spy = res.get("SPY", {})
    qqq = res.get("QQQ", {})
    spy20 = spy.get("ret20") if spy.get("ok") else None
    qqq20 = qqq.get("ret20") if qqq.get("ok") else None
    secs = modern_layout(agent)
    has_etf = any(k == "ETF" for sec in secs for _, k, _ in sec["members"])
    score_rows, stats = [], []
    for sec in secs:
        mem = [(s, k) for s, k, _ in sec["members"] if k != "n/a" and s not in INVERSE]
        live = [res[s] for s, k in mem if res[s]["ok"]]
        etf = _avg([res[s]["day_pct"] for s, k in mem if k == "ETF" and res[s]["ok"]])
        stk = _avg([res[s]["day_pct"] for s, k in mem if k == "Stock" and res[s]["ok"]])
        a = _avg([r["day_pct"] for r in live])
        vq = _avg([r["vs_qqq"] for r in live])
        rs = _avg([_rs(r, spy20) for r in live])
        rs30 = _avg([r.get("rs30") for r in live])
        ab = _avg([r["bias"] for r in live])
        hold = [r for r in live if r.get("hold_821") == "holding"]
        best = max(live, key=lambda r: r["day_pct"]) if live else None
        worst = min(live, key=lambda r: r["day_pct"]) if live else None
        stats.append((sec, a, rs))
        score_rows.append([sec["num"], escape(sec["name"])] + ([R.pct(etf)] if has_etf else []) + [R.pct(stk), R.pct(vq), R.pct(rs30), R.pct(rs, 1),
                           R.score(ab), f"{len(hold)}/{len(live)}",
                           f"{best['sym']} {R.pct(best['day_pct'])}" if best else R.NA,
                           f"{worst['sym']} {R.pct(worst['day_pct'])}" if worst else R.NA])
    valid = [x for x in stats if x[1] is not None]
    lead = max(valid, key=lambda x: x[1]) if valid else None
    lag = min(valid, key=lambda x: x[1]) if valid else None
    tape = "Tape: " + (f"leader {lead[0]['num']} {escape(lead[0]['name'])} {R.pct(lead[1])}, "
                       f"laggard {lag[0]['num']} {escape(lag[0]['name'])} {R.pct(lag[1])}." if lead else R.NA)
    if agent == "super100":  # replaces the MAG 7 agent, so it keeps the SPY / QQQ / VIX deep dive
        out = _market(res, syms, bench, ds, sday, tape)
    else:
        out = _snapshot(res, bench, tape, _breadth(res, syms, ds, day_only=agent == "ai100"))
    drop = {x + has_etf for x in (5, 7)} if agent == "ai100" else set()  # column indexes: 20d RS, Holding 8/21  # AI Sectors 100 is day-trading only: no 20-day RS, no 8/21 holding
    keep = [i for i in range(len(score_rows[0]) if score_rows else 0) if i not in drop]
    out += "<h3>2. Sector scoreboard</h3>" + R.table(
        [h for i, h in enumerate(["#", "Sector"] + (["ETFs Day %", "Leaders Day %"] if has_etf else ["Avg Day %"])
                                 + ["vs QQQ", "RS 30m", "20d RS vs SPY", "Avg bias", "Holding 8/21", "Best", "Worst"]) if i not in drop],
        [[row[i] for i in keep] for row in score_rows], left=2,
        tint=(3 if has_etf else 2) - sum(1 for d in drop if d < (3 if has_etf else 2)))  # leaders' / average day % column
    large = agent == "super100"  # large caps: MAG 7 thresholds (2% gaps, RSI 70/30)
    short = agent in ("ai100", "super100")  # short email: no weekend checklist, 3 setups, short cards
    n = 3
    if not short:
        out += "<h3>3. Weekend checklist</h3>" + _checklist(res, syms, stats, spy20, qqq20)
        n = 4
    for sec in ([] if short else secs):  # short email: no per-sector tables (scoreboard already has best/worst per sector)
        rows = []
        for s, k, desc in sec["members"]:
            if k == "n/a":
                rows.append(f'<tr><td class="l">ETF</td><td class="l"><b>{s}</b></td>'
                            f'<td class="l" colspan="11">n/a - not on Robinhood ({escape(desc)})</td></tr>')
            else:
                rows.append(_m_row(res[s], k, spy20, has_etf))
        out += f"<h3>{n}. {sec['num']} {escape(sec['name'])}</h3><p><i>{escape(sec['sub'])}</i></p>"
        out += R.table(M_HDR if has_etf else M_HDR[1:], rows, left=2 if has_etf else 1)
        if sec["notes"]:
            out += "<p><i>" + "; ".join(escape(x) for x in sec["notes"]) + ".</i></p>"
        n += 1
    if context_html is not None:
        out += f"<h3>{n}. Session context and policy / macro</h3>" + context_html
        n += 1
    top, note = _top(res, syms, {"ai100": 7, "super100": 10}.get(agent, 3 if short else 5))  # AI Sectors 100 shows 7 setups, Super 20 Stocks 10
    out += (f"<h3>{n}. Top {len(top)} setups</h3>" + _top_html(top, note)
            + "".join(R.card(r, _ratings_extra(ds, r), brief=short) for r in top))
    out += f"<h3>{n + 1}. Risks / catalysts</h3>" + (_risks(res, syms, earn, 2, 1.0, 70, 30) if large
                                                     else _risks(res, syms, earn, 3, 1.2, 75, 25, day_only=agent == "ai100"))
    return out


# ---------------------------------------------------------------- short emails (Super 10, AI Sectors 100)
def _brief_market(res, bench, ds, sday):
    out = []
    for b in bench:
        r = res[b]
        if not r["ok"]:
            out.append(f"<li><b>{b}</b> {R.NA}</li>")
            continue
        vw = "" if not r["vwap"] else (" &middot; above VWAP" if r["price"] > r["vwap"] else " &middot; below VWAP")
        out.append(f"<li><b>{b}</b> {R.num(r['price'])} {R.pct(r['day_pct'])} &middot; {R.bias(r)}{vw}</li>")
    v = M.vix_analysis(ds, sday, res.get("SPY", {}), res.get("QQQ", {}), res.get("IWM", {}))
    if v and v.get("spy"):
        m = v["spy"]
        out.append(f"<li><b>SPY expected range today</b> &plusmn;{m['em']:.2f}% ({R.num(m['lo'])}&ndash;{R.num(m['hi'])}), from VIX</li>")
    return out


def _brief_sectors(res, secs):
    rows, stats = [], []
    for sec in secs:
        live = [res[s] for s, k, _ in sec["members"] if k != "n/a" and s not in INVERSE and res[s]["ok"]]
        a = _avg([r["day_pct"] for r in live])
        vq = _avg([r["vs_qqq"] for r in live])
        ab = _avg([r["bias"] for r in live])
        best = max(live, key=lambda r: r["day_pct"]) if live else None
        worst = min(live, key=lambda r: r["day_pct"]) if live else None
        stats.append((sec, a))
        rows.append([sec["num"], escape(sec["name"]), R.pct(a), R.pct(vq), R.score(ab),
                     f"{best['sym']} {R.pct(best['day_pct'])}" if best else R.NA,
                     f"{worst['sym']} {R.pct(worst['day_pct'])}" if worst else R.NA])
    return R.table(["#", "Sector", "Day %", "vs QQQ", "Bias", "Best", "Worst"], rows, left=2), stats


def _brief_setups(top, note):
    rows = []
    for i, r in enumerate(top, 1):
        s = r["setup"]
        rows.append([i, f"<b>{r['sym']}</b>", R.bias(r), f"{R.num(s['trigger'])} <i>{escape(s['trigger_label'])}</i>",
                     R.num(s["target"]), R.num(s["stop"]), R.ratio(s["rr"]), f"{r.get('in_play', 0)}/4"])
    out = (R.table(["#", "Stock", "Bias", "Entry trigger", "Target", "Invalid", "R/R", "In play"], rows, left=4)
           if rows else "<p>No setups qualify: need a BULLISH or BEARISH bias and R/R &ge; 1.0.</p>")
    return out + (f"<p><i>{note}</i></p>" if note else "")


def _brief_watch(res, syms, earn, gap_thr, rsi=None):
    ok = [res[s] for s in syms if res[s]["ok"]]

    def names(rs, f, k=5):
        if not rs:
            return "none"
        return ", ".join(f(r) for r in rs[:k]) + (f" (+{len(rs) - k})" if len(rs) > k else "")
    ip = sorted([r for r in ok if r.get("in_play", 0) >= 3], key=lambda r: (-r["in_play"], -(r["rvol"] or 0)))
    gaps = sorted([r for r in ok if r["gap_pct"] is not None and abs(r["gap_pct"]) > gap_thr], key=lambda r: -abs(r["gap_pct"]))
    rs = sorted([r for r in ok if r.get("rs30") is not None], key=lambda r: -r["rs30"])
    lead = [r for r in rs if r["rs30"] > 0][:3]
    lag = [r for r in rs[::-1] if r["rs30"] < 0][:3]
    e = [f"{s} {d:%m/%d}" for s, (d, t) in sorted(earn.items(), key=lambda x: x[1][0]) if s in syms][:6]
    items = [
        "<b>In play (3+ of 4):</b> " + names(ip, lambda r: f"{r['sym']} {r['in_play']}/4"),
        f"<b>Gaps over {gap_thr:g}%:</b> " + names(gaps, lambda r: f"{r['sym']} {R.pct(r['gap_pct'], 1)}"),
        "<b>Leaders vs QQQ (30m):</b> " + names(lead, lambda r: f"{r['sym']} {R.pct(r['rs30'])}")
        + " &middot; <b>laggards:</b> " + names(lag, lambda r: f"{r['sym']} {R.pct(r['rs30'])}"),
    ]
    if rsi:  # day-trading signal: 5-minute RSI extremes (no daily RSI in the short email)
        ext = [r for r in ok if r["rsi_5"] is not None and (r["rsi_5"] > rsi[0] or r["rsi_5"] < rsi[1])]
        items.append(f"<b>5m RSI above {rsi[0]} or below {rsi[1]}:</b> "
                     + names(ext, lambda r: f"{r['sym']} ({R.rsi(r['rsi_5'])})"))
    items.append("<b>Earnings within 14 days:</b> " + (", ".join(e) if e else "none in universe"))
    return "<ul>" + "".join(f"<li>{x}</li>" for x in items) + "</ul>"


def _brief_events(day, events_path):
    flags = session_context(day)
    events, _ = load_events(events_path, day)
    items = [f"<li>{escape(f)}</li>" for f in flags[:2]]
    for e in events[:4]:
        note = f" &ndash; {escape(e['note'])}" if e.get("note") else ""
        items.append(f"<li><b>{escape(e['time_ct'])} CT</b> {escape(e['event'])} ({escape(e['impact'])}){note} "
                     f'<a href="{escape(e["source"])}">source</a></li>')
    return ("<ul>" + "".join(items) + "</ul>") if items else "<p>No calendar flags and no policy or macro events filed.</p>"


def _spread_bps(ds, sym):
    """Bid-ask spread in basis points from the live quote, or None if the quote lacks a two-sided market."""
    q = (ds.quotes.get(sym) or {}).get("quote", {})
    try:
        bid, ask = float(q["bid_price"]), float(q["ask_price"])
    except (KeyError, TypeError, ValueError):
        return None
    mid = (bid + ask) / 2
    return (ask - bid) / mid * 1e4 if mid > 0 and ask >= bid else None


def _div(r):
    """RSI divergence label, or None when there is none (the analysis returns 'none' or None)."""
    d = r.get("div")
    return None if d in (None, "", "none", False) else str(d)


def _index_tech(res, ds, names):
    """Technical detail for SPY, QQQ and IWM: daily trend, momentum, volatility, volume and liquidity."""
    def row(label, fn):
        return [f"<b>{label}</b>"] + [fn(res[s], s) if res.get(s, {}).get("ok") else R.NA for s in names]

    def above(r):
        ma = [r.get(k) for k in ("sma20", "sma50", "sma200")]
        ok = [m for m in ma if m is not None]
        return f"{sum(r['price'] > m for m in ok)} of {len(ok)} above SMA 20/50/200" if ok else R.NA

    def spread(r, s):
        bps = _spread_bps(ds, s)
        if bps is None:
            return R.NA
        txt = f"{bps:.1f} bp"
        return f'<span class="r">{txt} (wide)</span>' if bps > MAX_SPREAD_BPS else txt

    def sqz(r, _):
        return f"{r['sqz'][0]} ({r['sqz'][1]} bars)" if r.get("sqz") else R.NA

    def vp(r, _):
        lv = r.get("levels", {})
        return f"{R.num(lv.get('POC'))} / {R.num(lv.get('VAH'))} / {R.num(lv.get('VAL'))}" if lv.get("POC") else R.NA

    rows = [
        row("Daily trend", lambda r, _: above(r)),
        row("Daily RSI(14)", lambda r, _: R.num(r.get("rsi_d"), 0)),
        row("Daily ATR", lambda r, _: f"{R.num(r.get('atr'))} ({r['atr_pct']:.2f}%)" if r.get("atr") else R.NA),
        row("Today's range used", lambda r, _: f"{r['range_used']:.0%} of ATR" if r.get("range_used") is not None else R.NA),
        row("5-min RSI(14)", lambda r, _: R.num(r.get("rsi_5"), 0)),
        row("5-min MACD histogram", lambda r, _: ("positive" if r["macd_hist"] > 0 else "negative")
            if r.get("macd_hist") is not None else R.NA),
        row("ADX(14) / trend checks", lambda r, _: f"{R.num(r.get('adx'), 0)} / {r.get('conf', 0)} of 2"
            if r.get("adx") is not None else R.NA),
        row("Squeeze (TTM)", sqz),
        row("RSI divergence", lambda r, _: _div(r) or "none"),
        row("Volume POC / VAH / VAL", vp),
        row("Bid-ask spread", spread),
    ]
    return R.table(["Technical", *names], rows, left=1)


def _index_desk(res, ds, sday, events_path, ctx_day):
    """Super 20 Stocks: SPY, QQQ, IWM and VIX read-out, then a rules-based day-trading plan.

    Every number and every plan line is a fixed rule on the data, so the email can be checked by hand."""
    names = ("SPY", "QQQ", "IWM")
    v = M.vix_analysis(ds, sday, res.get("SPY", {}), res.get("QQQ", {}), res.get("IWM", {}))
    rows = []
    for sym in names:
        r = res.get(sym, {})
        if not r.get("ok"):
            rows.append([f"<b>{sym}</b>", R.NA, R.NA, R.NA, R.NA, R.NA, R.NA, R.NA])
            continue
        lv = r.get("levels", {})
        above = "above" if r.get("vwap") and r["price"] > r["vwap"] else "below" if r.get("vwap") else None
        em = v.get(sym.lower()) if v else None
        band = f"&plusmn;{em['em']:.2f}% ({R.num(em['lo'])}&ndash;{R.num(em['hi'])})" if em else R.NA
        rows.append([f"<b>{sym}</b>", R.num(r["price"]), R.pct(r["day_pct"]),
                     f"{above} {R.num(r['vwap'])}" if above else R.NA,
                     R.pct(r["ret30"]) if r.get("ret30") is not None else R.NA,
                     R.bias(r), band,
                     f"{R.num(lv.get('PDH'))} / {R.num(lv.get('PDL'))}"])
    table = R.table(["Index", "Last", "Day", "vs VWAP", "30 min", "Bias", "Expected range", "Prior H / L"],
                    rows, left=1)
    out = [table, "<h4>Technicals: daily and 5-minute</h4>", _index_tech(res, ds, names)]
    items = []
    if v:
        items += _vix_lines(v)[:2]                       # VIX level and today's path
        items += [x for x in _vix_lines(v) if "Warning" in x]
    spy, qqq, iwm = (res.get(s, {}) for s in names)
    if spy.get("ok") and qqq.get("ok") and iwm.get("ok"):
        d_q, d_i = qqq["day_pct"] - spy["day_pct"], iwm["day_pct"] - spy["day_pct"]
        items.append(f"<li><b>QQQ vs SPY:</b> {R.pct(d_q)} &rarr; "
                     + ("tech leading" if d_q > 0.15 else "tech lagging" if d_q < -0.15 else "moving together") + "</li>")
        items.append(f"<li><b>IWM vs SPY:</b> {R.pct(d_i)} &rarr; "
                     + ("small caps leading: broad risk appetite" if d_i > 0.15 else
                        "small caps lagging: narrow market" if d_i < -0.15 else "moving together") + "</li>")
    out.append("<ul>" + "".join(items) + "</ul>")
    out.append("<h4>Day-trading plan (rules, not forecasts)</h4>" + _playbook(res, v, ds, events_path, ctx_day))
    return "".join(out)


def _playbook(res, v, ds, events_path, ctx_day):
    names = ("SPY", "QQQ", "IWM")
    ok = [res[s] for s in names if res.get(s, {}).get("ok") and res[s].get("vwap")]
    if not v:
        return "<p>VIX data missing: no regime call today.</p>"
    if len(ok) < 3:
        return "<p>SPY, QQQ or IWM has no VWAP today: no regime call.</p>"
    spy, qqq, iwm = (res[s] for s in names)
    above = [r["price"] > r["vwap"] for r in ok]
    vix, vchg = v["level"], v["chg_pct"] or 0
    if vix >= 25 or vchg >= 8:
        regime, rule = "HIGH VOLATILITY", ("half size; trade only fades back toward VWAP and the range edges; "
                                           "no breakouts before 10:00 ET")
    elif all(above) and all(r["day_pct"] > 0 for r in ok) and vix < 20:
        regime, rule = "TREND UP", ("buy pullbacks to VWAP on the leader; long opening-range breaks need "
                                    "volume above normal")
    elif not any(above) and all(r["day_pct"] < 0 for r in ok) and vix < 25:
        regime, rule = "TREND DOWN", ("sell rallies into VWAP on the leader; short opening-range breaks need "
                                      "volume above normal")
    else:
        regime, rule = "MIXED", ("no broad-market trade; trade only the strongest index, and only after it "
                                 "crosses VWAP on volume")
    leader = max(ok, key=lambda r: abs(r.get("day_pct") or 0))
    lines = [f"<li><b>Regime: {regime}.</b> VIX {v['level']:.1f} ({v['regime']}); "
             f"SPY, QQQ, IWM {sum(above)} of 3 above VWAP. {rule[0].upper() + rule[1:]}.</li>",
             f"<li><b>Trade the leader:</b> {leader['sym']} ({R.pct(leader['day_pct'])} today), "
             f"the index with the biggest move. Use its VWAP as the flip level.</li>"]
    if qqq.get("day_pct") is not None and iwm.get("day_pct") is not None:
        if (qqq["day_pct"] > 0.3 and iwm["day_pct"] < -0.3) or (qqq["day_pct"] < -0.3 and iwm["day_pct"] > 0.3):
            lines.append("<li><b>Divergence:</b> QQQ and IWM are moving in opposite directions. Cut size by half "
                         "and trade only the index with the stronger 30-minute trend.</li>")
    levels = []
    for s in names:
        r = res[s]
        lv = r.get("levels", {})
        levels.append(f"{s} PDH {R.num(lv.get('PDH'))} / PDL {R.num(lv.get('PDL'))} / VWAP {R.num(r['vwap'])}")
    lines.append("<li><b>Key levels:</b> " + " &middot; ".join(levels) + "</li>")
    if regime in ("TREND UP", "TREND DOWN") and leader.get("atr"):
        entry, side = leader["price"], ("long" if regime == "TREND UP" else "short")
        stop = entry - leader["atr"] if side == "long" else entry + leader["atr"]
        shares = position_size(ACCOUNT_EQUITY, entry, stop, RiskLimits())
        lines.append(f"<li><b>Size:</b> {shares} shares of {leader['sym']} {side} for 1% risk "
                     f"(${ACCOUNT_EQUITY * 0.01:,.0f}) with a 1 ATR stop at {R.num(stop)}. "
                     f"Use the stop as the invalidation level.</li>")
    checks = []
    bps = _spread_bps(ds, leader["sym"])
    if bps is not None and bps > MAX_SPREAD_BPS:
        checks.append(f"spread {bps:.1f} bp is wide")
    if leader.get("range_used") is not None and leader["range_used"] >= 1.0:
        checks.append("today's range has already used a full ATR")
    if _div(leader):
        checks.append(f"RSI divergence on {leader['sym']} ({_div(leader)})")
    lines.append("<li><b>Stand aside if:</b> " + ("; ".join(checks) if checks else "none of the stand-aside checks fire")
                 + ".</li>")
    events, _ = load_events(events_path, ctx_day)
    high = [e for e in events if e.get("impact") == "High"]
    if high:
        e = high[0]
        lines.append(f"<li><b>Event risk:</b> no entries 5 minutes before or after {escape(e['time_ct'])} CT "
                     f"({escape(e['event'])}).</li>")
    lines.append("<li><b>Always:</b> no new entries in the first 5 minutes after the open; flat by 15:55 ET; "
                 "stop trading for the day after a 2% loss.</li>")
    return "<ul>" + "".join(lines) + "</ul>"


def _top_side(res, syms, side, n):
    """Top n setups on one side (BULLISH or BEARISH), same ranking and R/R filter as _top."""
    cands = [res[s] for s in syms if res[s]["ok"] and res[s]["bias_label"] == side and res[s]["setup"]
             and res[s]["setup"]["rr"] is not None and res[s]["setup"]["rr"] >= 1.0]
    cands.sort(key=lambda r: (-r.get("in_play", 0), -abs(r["bias"]), -r.get("conf", 0), -(r["rvol"] or 0), -(r["setup"]["rr"] or 0)))
    note = "" if len(cands) >= n else f"Only {len(cands)} {side.lower()} setup(s) qualify (R/R &ge; 1.0)."
    return cands[:n], note


def _rs_section(res, syms):
    """Relative strength: 20-session vs SPY, 30-minute vs QQQ, quadrant, and the 5 leaders and 5 laggards."""
    rows = RS.table_rows(res, syms)
    if not rows:
        return "<p>No relative strength data today.</p>"
    lead, lag = RS.leaders_laggards(rows, 5)
    hdr = ["Stock", "20d vs SPY", "30m vs QQQ", "Quadrant", "Percentile", "Bias"]

    def row(x):
        return [f"<b>{x['sym']}</b>", R.pct(x["rs20"]), R.pct(x["rs30"]), x["quad"] or R.NA,
                f"{x['pctile']}", R.bias({"bias_label": x["bias"], "bias": x["bias_score"]}) if x.get("bias") else R.NA]
    out = "<p><b>Leaders</b> (strongest 20-day outperformance vs SPY)</p>" + R.table(hdr, [row(x) for x in lead], left=1)
    out += "<p><b>Laggards</b></p>" + R.table(hdr, [row(x) for x in lag], left=1)
    out += ("<p><i>Quadrant: leading = outperforming on both horizons; improving = weak over 20 days but now beating QQQ; "
            "fading = strong over 20 days but now lagging QQQ; lagging = weak on both. Labels only, not a filter.</i></p>")
    return out


def _brief_body(agent, res, syms, bench, earn, ds, sday, ctx_day, events_path):
    if agent in ("super100", "ai100"):  # no Sectors section: index desk, plan, breadth, setups, watch, events
        out = "<h3>Index desk: SPY, QQQ, IWM, VIX</h3>" + _index_desk(res, ds, sday, events_path, ctx_day)
        out += "<h3>Breadth</h3><ul>" + "".join(_breadth(res, syms, ds, day_only=True)) + "</ul>"
        out += "<h3>Relative strength</h3>" + _rs_section(res, syms)
        bull, bull_note = _top_side(res, syms, "BULLISH", 5)  # bullish and bearish setups in separate lists
        bear, bear_note = _top_side(res, syms, "BEARISH", 5)
        out += "<h3>Top 5 Bullish setups</h3>" + _brief_setups(bull, bull_note)
        out += "<h3>Top 5 Bearish setups</h3>" + _brief_setups(bear, bear_note)
        out += "<h3>Watch</h3>" + _brief_watch(res, syms, earn, 2 if agent == "super100" else 3,
                                                rsi=None if agent == "super100" else (75, 25))
        out += "<h3>Events and calendar</h3>" + _brief_events(ctx_day, events_path)
        return out
    secs = modern_layout(agent)
    table, stats = _brief_sectors(res, secs)
    valid = [x for x in stats if x[1] is not None]
    tape = ""
    if valid:
        lead, lag = max(valid, key=lambda x: x[1]), min(valid, key=lambda x: x[1])
        tape = (f"<b>Leader:</b> {lead[0]['num']} {escape(lead[0]['name'])} {R.pct(lead[1])} &middot; "
                f"<b>laggard:</b> {lag[0]['num']} {escape(lag[0]['name'])} {R.pct(lag[1])}")
    n_top = 10 if agent == "super100" else 5
    top, note = _top(res, syms, n_top)
    out = "<h3>Market</h3><ul>" + "".join(_brief_market(res, bench, ds, sday) + _breadth(res, syms, ds, day_only=True)) + "</ul>"
    out += f"<h3>Top {n_top} setups</h3>" + _brief_setups(top, note)
    out += f"<h3>Sectors</h3>{table}<p>{tape}</p>"
    out += "<h3>Watch</h3>" + _brief_watch(res, syms, earn, 2 if agent == "super100" else 3,
                                            rsi=None if agent == "super100" else (75, 25))
    out += "<h3>Events and calendar</h3>" + _brief_events(ctx_day, events_path)
    return out


def _checklist(res, syms, stats, spy20, qqq20, k=10):
    ok = [res[s] for s in syms if res[s]["ok"] and s not in INVERSE]

    def names(rs, f=lambda r: r["sym"]):
        return ", ".join(f(r) for r in rs[:k]) + (f" (+{len(rs) - k} more)" if len(rs) > k else "") if rs else "none"
    hi52 = [r for r in ok if r.get("new_high") == "52w"]
    hi20 = [r for r in ok if r.get("new_high") == "20d"]
    hold = [r for r in ok if r.get("hold_821") == "holding"]
    lost = [r for r in ok if r.get("hold_821") == "lost"]
    bar = max(x for x in (spy20, qqq20) if x is not None) if (spy20 is not None or qqq20 is not None) else None
    outp = sorted([r for r in ok if bar is not None and r.get("ret20") is not None and r["ret20"] > bar],
                  key=lambda r: -r["ret20"])
    secs = sorted([x for x in stats if x[2] is not None], key=lambda x: -x[2])
    brk = sorted([r for r in ok if r.get("breakout")], key=lambda r: -(r.get("vol_exp") or 0))
    vexp = sorted([r for r in ok if (r.get("vol_exp") or 0) >= 1.3 or (r.get("rvol") or 0) >= 1.5],
                  key=lambda r: -max(r.get("vol_exp") or 0, r.get("rvol") or 0))
    items = [
        f"<b>1. Making new highs:</b> 52-week: {names(hi52)}; 20-day: {names(hi20)}",
        f"<b>2. Holding the 8/21 trend</b> (price &gt; daily EMA8 &gt; EMA21): {len(hold)}/{len(ok)} "
        f"&mdash; <span class=\"g\">holding</span> {names(hold)}; <span class=\"r\">lost EMA21</span> {names(lost)}",
        f"<b>3. Outperforming SPY / QQQ</b> (20-day return; SPY {R.pct(spy20, 1)}, QQQ {R.pct(qqq20, 1)}): "
        + names(outp, lambda r: f"{r['sym']} {R.pct(r['ret20'], 1)}"),
        "<b>4. Relative strength by sector</b> (avg 20-day return vs SPY): strongest "
        + (", ".join(f"{x[0]['num']} {escape(x[0]['name'])} {R.pct(x[2], 1)}" for x in secs[:3]) or "n/a")
        + "; weakest " + (", ".join(f"{x[0]['num']} {escape(x[0]['name'])} {R.pct(x[2], 1)}" for x in secs[-3:][::-1]) or "n/a"),
        "<b>5. Breaking out of a base</b> (20-day range &le; 5 ATR, price above its high): " + names(brk),
        "<b>6. Volume expanding</b> (5-day avg vol &ge; 1.3x 50-day, or RVOL &ge; 1.5): "
        + names(vexp, lambda r: f"{r['sym']} {max(r.get('vol_exp') or 0, r.get('rvol') or 0):.1f}x"),
    ]
    return "<ul>" + "".join(f"<li>{x}</li>" for x in items) + "</ul>"


def _write_parts(out, html, limit):
    """Split html on line boundaries into <=limit-char files so each can be `cat`-ed whole."""
    chunks, cur = [], ""
    for line in html.splitlines(keepends=True):
        if cur and len(cur) + len(line) > limit:
            chunks.append(cur)
            cur = ""
        cur += line
    chunks.append(cur)
    base = out[:-5] if out.endswith(".html") else out
    paths = []
    for i, c in enumerate(chunks, 1):
        path = f"{base}.part{i}.html"
        with open(path, "w") as f:
            f.write(c)
        paths.append(path)
    return paths


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--agent", required=True, choices=["mag7", "aisectors", "modern", "ai100", "super100"])
    ap.add_argument("--transcript", help="session transcript (.jsonl); default: newest")
    ap.add_argument("--data", help="directory of raw tool-result JSON files (instead of / in addition to transcript)")
    ap.add_argument("--now", help="override current time (ISO, CT if no offset)")
    ap.add_argument("--out", default="/tmp/report.html")
    ap.add_argument("--events", help="JSON list of today's dated policy / macro events with sources (Super 10)")
    ap.add_argument("--test", action="store_true", help="prefix subject with [TEST]")
    ap.add_argument("--part-chars", type=int, default=24000,
                    help="split the HTML into files of at most this many characters (on line breaks)")
    a = ap.parse_args(argv)
    ds = collect.Dataset()
    if a.data:
        collect.load_dir(a.data, ds)
    if a.transcript or not a.data:
        path = a.transcript or collect.latest_transcript()
        if path:
            collect.load_transcript(path, ds)
    title, html, missing, mode = build(a.agent, ds, now_ct(a.now), a.test, events_path=a.events)
    html = html.replace("</h3>", "</h3>\n").replace("</li>", "</li>\n").replace("</table>", "</table>\n")
    with open(a.out, "w") as f:
        f.write(html)
    parts = _write_parts(a.out, html, a.part_chars)
    print(json.dumps({"subject": title, "out": a.out, "parts": parts, "bytes": len(html), "mode": mode,
                      "missing": missing, "results_loaded": ds.sources}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
