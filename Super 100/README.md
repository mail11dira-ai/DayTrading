# Super 20 Stocks Research Agent

Research only - no orders. Named "Super 20 Stocks" (was "Super 10", before that "Super 100"; the agent key stays `super100`). Emails mail11dira@gmail.com Mon-Fri at 8:45 and 9:45 CT. Code:
`python3 -m research.plan --agent super100`, then `python3 -m research.report --agent super100`.

**Universe: 20 stocks** (updated 2026-11-27): GOOGL, AAPL, MSFT, META, AMZN, NVDA, AVGO, AMD, MU, MRVL, ASML,
VRT, COHR, CRWD, TSLA, SPCX, NBIS, PLTR, ANT, BABA. (2026-10-28 list: 12 stocks, the user's list only.) Nothing else is added and no day-trading screen is applied. Benchmarks SPY and QQQ.

| # | Sector | Tickers |
|---|---|---|
| 01 | Mega-cap Tech | GOOGL, AAPL, MSFT, META, AMZN, NVDA |
| 02 | Semiconductors | AVGO, AMD, MU, MRVL, ASML |
| 03 | AI Data Center Infrastructure | VRT, COHR |
| 04 | Cybersecurity | CRWD |
| 05 | Autos | TSLA |
| 06 | Space / Aerospace | SPCX |
| 07 | AI Cloud, Software & Platforms | NBIS, PLTR, ANT |
| 08 | China Internet & E-commerce | BABA |

**Email (short, Super 20 Stocks):** index desk for SPY, QQQ, IWM and VIX (levels, VWAP side, 30-min move, bias,
VIX-based expected range, prior high and low); index technicals (daily trend vs SMA 20/50/200, daily RSI and ATR,
today's range used, 5-min RSI and MACD, ADX and trend checks, TTM squeeze, RSI divergence, volume POC/VAH/VAL,
bid-ask spread); a rules-based day-trading plan (regime, leader index, divergence, key levels, 1-ATR-stop sizing for
the paper account, event risk, stand-aside checks); breadth; relative strength (20-day vs SPY, 30-minute vs QQQ, quadrant and percentile, 5 leaders and 5 laggards); top 5 bullish and top 5 bearish setups; watch list; events and calendar.
No Sectors section.

**Conventions (not validated out of sample):** regime labels use VWAP side, day direction and VIX (see `_playbook`
in `research/report.py`); spreads above 5 bp are flagged as wide; the 1-ATR stop and 1% risk use `src/risk.py`
limits on a $25,000 paper account. These are checklists that make the day's read explicit, not a proven edge.

## Session context and policy / macro (added 2026-11-11)
- **Session context** (calendar rules, no model calls): monthly options expiry, VIX expiry, quad witching with index
  rebalancing, month and quarter end, Monday and Friday risk.
- **Policy and macro events:** the agent searches the web (at most 3 searches) for today's dated US policy and macro
  events (Fed speakers, data releases with times, tariff or government actions, market-moving political headlines),
  writes them to a JSON file with a source link for each, and the script renders them. Items with no time, impact or
  source link are left out. Code: `research/events.py`; section added in `research/report.py` (`--events`).
