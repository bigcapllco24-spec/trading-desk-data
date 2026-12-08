"""Packs lab results + research notes into lab.json for the dashboard's Lab tab."""
import json
from pathlib import Path
L = lambda f: json.loads(Path(f).read_text())
ii, iu, si, su = L("lab_intraday_IN.json"), L("lab_intraday_US.json"), L("lab_swing_IN.json"), L("lab_swing_US.json")
NAMES = {"orb": "Opening-range breakout", "first_bar": "Gap-and-go / gap-fade", "vwap_pull": "Trend-day VWAP pullback", "vwap_ema": "VWAP + EMA trend",
         "momentum": "Momentum burst", "rsi_revert": "RSI snap-back", "gap_follow": "News gap-follow", "rebound": "Overreaction rebound",
         "breakout": "20/55-day breakout", "pullback": "Oversold pullback in uptrend"}
def fam(F, kind, mkt):
    out = []
    for k, v in F.items():
        pt = v["positiveTest"] / v["variants"]
        verdict = "Working" if pt >= 0.7 and v["medianTest"] > 0 else "Mixed" if pt >= 0.4 and v["medianTest"] > -0.05 else "Not working"
        nm = "20-day momentum leaders" if (kind == "Swing" and k == "momentum") else NAMES.get(k, k)
        out.append({"kind": kind, "mkt": mkt, "family": nm, "type": k, "variants": v["variants"], "positiveTest": v["positiveTest"],
                    "medianTest": v["medianTest"], "verdict": verdict})
    return sorted(out, key=lambda r: -r["medianTest"])
def slimtop(rows, n=10):
    return [{"desc": r.get("desc") or (NAMES.get(r["type"], r["type"]) + " " + json.dumps(r["params"])), "sel": r.get("sel", ""),
             "train": r["train"], "test": r["test"], "week": r.get("week") or r.get("month")} for r in rows[:n]]
why = ii["why"]["champion"]
rep = {
 "built": "2026-12-08",
 "scope": {"IN": {"intraday": f"{ii['stocks']} stocks · {ii['days']} days ({ii['from']} to {ii['to']})", "swing": f"{si['stocks']} stocks · {si['from']} to {si['to']}"},
           "US": {"intraday": f"{iu['stocks']} stocks · {iu['days']} days ({iu['from']} to {iu['to']})", "swing": f"{su['stocks']} stocks · {su['from']} to {su['to']}"}},
 "counts": {"intradayIN": [ii["tested"], ii["eligible"], ii["positiveTest"]], "intradayUS": [iu["tested"], iu["eligible"], iu["positiveTest"]],
            "swingIN": [si["tested"], si["eligible"], si["positiveTest"]], "swingUS": [su["tested"], su["eligible"], su["positiveTest"]]},
 "families": fam(ii["families"], "Intraday", "IN") + fam(iu["families"], "Intraday", "US") + fam(si["families"], "Swing", "IN") + fam(su["families"], "Swing", "US"),
 "walk": {m: {k: {kk: vv for kk, vv in v.items() if kk in ("stats", "week", "green", "days", "daily")} for k, v in j["walk"].items()} for m, j in (("IN", ii), ("US", iu))},
 "walkPicks": ii["walk"]["top1"]["picks"][-8:],
 "pickNow": ii["pickNow"],
 "topIntradayIN": slimtop(ii["top"]), "combo": ii["combo"],
 "topSwingIN": slimtop(si["top"], 8), "topSwingUS": slimtop(su["top"], 8),
 "why": {"desc": why["desc"] + " · " + why["sel"], "buckets": why["buckets"]},
 "findings": [
  {"t": "Picking models weekly from past data works; picking the single best backtest doesn't", "b": "The variant with the best score on the first 60% of days lost money on the last 40% (it was fitted to luck). A selector that re-picks the best variant every week, using only data it would have had, made +0.34% a trade on 112 unseen trades in India (21 of 33 days green). That selector now runs as the 'Adaptive' model."},
  {"t": "India intraday: only breakouts on 'stocks in play' hold up", "b": "Opening-range breakouts on the 5 stocks with the most unusual opening volume, in the direction of the first 15 minutes, worked on unseen days (344 of 426 breakout variants positive). Trend-pullback, VWAP+EMA, momentum-burst and RSI models lost in every test."},
  {"t": "US intraday doesn't work for us", "b": "Every family lost on unseen days (only 90 of 825 variants positive, walk-forward −0.29% a trade). US costs, the wider spreads on volatile names and the November AI sell-off all hurt. US is now swing only."},
  {"t": "Swing (hold a few days) is where news pays", "b": "India: buy after a 2%+ gap on 2x volume that holds into the close, hold up to 10 days: +0.93% a trade on unseen data, 64 of 72 variants positive. US: buy the day after a 4%+ drop on heavy volume, hold 5 days: +1.1% a trade on 387 unseen trades. These are slower, bigger moves than intraday."},
  {"t": "What the trades say about timing", "b": "For the India intraday champion, entries before 10:30 made money and entries after 12:00 lost, and stocks with under 2x normal volume lost (−0.41% a trade). So the model now stops entering at 11:00 and only trades the top 5 by volume."},
  {"t": "A good story isn't a rule", "b": "DELL was the rebound model's worst trade: bought after the 20 Nov AI sell-off, but only after a 20% jump at the next open. A 'don't chase the gap' filter looked obvious; tested on 2 years it cut the US rebound edge from +1.1% to +0.6% a trade, so it was not adopted."}
 ],
 "news": [
  {"sym": "ANT (Anthropic)", "move": "−8.2% on Mon 7 Dec (126.00 → 115.68); +54% in the 8 sessions before",
   "why": "Fell with the AI chip sell-off: NVDA −5.7% the same day. On Fri 4 Dec it had already swung from an all-time high of $124 to $111 and back as payrolls contracted and chip stocks fell 7%. It listed on 19 Nov at $83.",
   "model": "No rule could trade it: it has 13 days of history and its post-IPO volumes make every later day look quiet. The adaptive intraday selector did catch one US breakout in it (+6.2% on 30 Nov).",
   "src": [["Tickeron, 4 Dec", "https://tickeron.com/blogs/why-is-anthropic-pbc-ant-stock-down-0-64-today-54298/"], ["Axios, IPO slide", "https://www.axios.com/2026/11/24/anthropic-stock-ipo-banks"]]},
  {"sym": "HPE", "move": "+22.8% in 5 days (rebound model's best trade)",
   "why": "Jumped 17% on 23 Nov in the Nvidia-led rally, then sold off after results despite a record AI backlog and raised guidance. The model bought the day after the drop.",
   "model": "Classic overreaction rebound: big drop, heavy volume, no change to the business.",
   "src": [["SiliconANGLE", "https://siliconangle.com/2026/11/23/hpes-stock-slides-despite-record-revenue-growth-and-upbeat-forecast/"], ["Finviz / Zacks", "https://finviz.com/news/427390/hpe-plunges-despite-raising-the-bar-for-2027"]]},
  {"sym": "DELL", "move": "−13.2% in 5 days (rebound model's worst trade)",
   "why": "Fell 11.9% on 20 Nov as NVDA dropped 13%; rose 20.5% on 23 Nov, then fell 11.8% on 24 Nov before record results. The model's entry came after the 20% jump.",
   "model": "Sector-wide sell-offs don't rebound on schedule. A filter for this was tested and rejected (see findings).",
   "src": [["Trefis", "https://www.trefis.com/stock/dell/articles2/628977/what-s-behind-dell-stock-s-fall/2026-11-25"], ["TradingKey, 20 Nov", "https://www.tradingkey.com/news/market-movers/262315975-market-movers-dell-20261120"]]},
  {"sym": "MANAPPURAM", "move": "−10.5% (gap-follow's worst India trade)",
   "why": "Bought after a gap-up on 5 Nov and held into Q2 results on 12–13 Nov: profit tripled, but gold-loan stress (Stage 2) jumped from 0.5% to 5% of gold AUM and the stock fell.",
   "model": "Holding a swing trade through results is a coin flip. Next improvement to test: skip or exit swing positions before a results date.",
   "src": [["Trendlyne / IDBI Capital", "https://trendlyne.com/posts/5949881/manappuram-finance-q2fy27-result-review"], ["Alice Blue", "https://aliceblueonline.com/news/manappuram-finance-q2-fy27-results-shares-fall-4-despite-pat-surge-clsa-upgrades-to-outperform"]]},
  {"sym": "MAHABANK", "move": "+9.4% in 7 days (one of gap-follow's best)",
   "why": "PSU banks rallied through November on strong Q2 results (Bank of Maharashtra net profit +41%; SBI's results on 3 Nov lifted the group).",
   "model": "Gap-follow works best when the news belongs to a sector move, not a one-off.",
   "src": [["5paisa, PSU banks 11 Nov", "https://www.5paisa.com/blog/why-nifty-psu-bank-stocks-are-rising-today-11-nov-2026"], ["JM Financial", "https://www.jmfinancialservices.in/market-news-and-insights/1739810"]]},
  {"sym": "TMCV", "move": "+4.7% on Fri 4 Dec, −2.1% Mon",
   "why": "November commercial-vehicle sales rose 18% (exports +128%), reported 1 Dec; brokerages positive on the GST cut for CVs.",
   "model": "Your watchlist breakout caught +₹151 of the Friday move; the swing model didn't trigger because volume was under 2x normal.",
   "src": [["HDFC Sky", "https://hdfcsky.com/news/tata-motors-commercial-vehicle-sales-growth"]]},
  {"sym": "ADANIPOWER · BHARATFORG (today)", "move": "Opening volume 55x and 42x normal on 8 Dec",
   "why": "No news report found yet. Volume that large in the first 15 minutes usually means a block deal (Adani Power has had promoter block deals before).",
   "model": "Both are top of today's in-play list, so the in-play and adaptive models are trading them.",
   "src": [["Earlier Adani Power block deal", "https://tradebrains.in/adani-power-bajaj-auto-and-5-other-stocks-witness-bulk-and-block-deals-worth-over-6500-cr/"]]}
 ]
}
Path("lab.json").write_text(json.dumps(rep, separators=(",", ":")))
print(len(json.dumps(rep)), [ (f["mkt"], f["kind"], f["family"], f["verdict"]) for f in rep["families"]])
