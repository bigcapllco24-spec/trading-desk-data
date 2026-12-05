"""Builds backtest.json for the dashboard from results_IN.json / results_US.json and a Rs 5,000-per-trade replay."""
import json
from collections import defaultdict
from pathlib import Path
import engine, backtest as bt

bt.MKT = "IN"; bt.OPEN = engine.hm(engine.SESSION["IN"][0]); bt.CLOSE = engine.hm(engine.CLOSE["IN"])
CAP = 5000
SET = {"capital": {"IN": CAP}, "goalPct": 4, "costs": {"IN": {"roundTripPct": 0.11, "slipPct": 0.05}}}
data = bt.load(); F = bt.day_features(data)
dates = sorted({d for (_, d) in F})
R = json.loads(Path("results_IN.json").read_text()); RU = json.loads(Path("results_US.json").read_text())
split = R["split"]; models = json.loads(Path("models.json").read_text()); mby = {m["id"]: m for m in models}
WATCH = ["HDFCBANK", "TMPV", "TMCV", "NSDL"]
byd = defaultdict(list)
for (s, d), f in F.items():
    byd[d].append((f["rvol"], s))
rank = {d: [s for _, s in sorted(v, reverse=True)] for d, v in byd.items()}

def replay(mid):
    m = mby[mid]; p = m["params"]; out = []
    for d in dates:
        syms = rank[d][:p["top_k"]] if p.get("universe") == "inplay" else [s for s in WATCH if (s, d) in F]
        for s in syms:
            bars = data[s][d]; ind = engine.indicators(bars, models)
            for t in engine.simulate(m, s, bars, ind, "IN", SET, {}, mby, True):
                if t["status"] == "closed":
                    out.append({"d": d, "s": s, "side": t["side"], "in": t["entryT"], "inPx": t["entry"], "out": t["exitT"], "outPx": t["exit"],
                                "qty": t["qty"], "pnl": t["pnl"], "why": t["reason"], "rvol": round(F[(s, d)]["rvol"], 1)})
    return out

def pack(mid):
    tr = replay(mid); daily = defaultdict(float); stock = defaultdict(lambda: [0, 0.0])
    for t in tr:
        daily[t["d"]] += t["pnl"]; stock[t["s"]][0] += 1; stock[t["s"]][1] += t["pnl"]
    def st(x):
        n = len(x); w = sum(1 for t in x if t["pnl"] > 0); tot = sum(t["pnl"] for t in x)
        dd = defaultdict(float)
        for t in x: dd[t["d"]] += t["pnl"]
        return {"n": n, "win": round(w / n * 100) if n else 0, "total": round(tot, 2), "avg": round(tot / n, 2) if n else 0,
                "green": sum(v > 0 for v in dd.values()), "days": len(dd), "best": round(max(dd.values(), default=0), 2), "worst": round(min(dd.values(), default=0), 2)}
    return {"id": mid, "name": mby[mid]["name"], "note": mby[mid]["note"],
            "daily": [{"d": d, "pnl": round(daily.get(d, 0), 2)} for d in dates],
            "stocks": sorted([{"s": s, "n": n, "pnl": round(p, 2)} for s, (n, p) in stock.items()], key=lambda x: -x["pnl"]),
            "trades": tr, "all": st(tr), "train": st([t for t in tr if t["d"] < split]), "test": st([t for t in tr if t["d"] >= split]),
            "week": st([t for t in tr if t["d"] in dates[-5:]])}

def rnd(s): return {k: (round(v, 3) if isinstance(v, float) else v) for k, v in s.items()}
FEED = {
 "orb15": ("Keep, but only on stocks in play", "On every stock it loses 0.09% a trade after costs. On the 5 to 10 stocks with unusual opening volume it is close to break-even, and with the direction filter, a noon cut-off and a wide target it turned positive on unseen days. That tuned version now runs as 'In-play breakout'."),
 "goal4": ("Keep the idea: let winners run", "Holding for +4% or the close beat the +1.5% target everywhere. Almost no trade reaches +4% (the average winner is under 1%), so 4% is a ceiling, not a daily expectation."),
 "vwap_trend": ("Switched off", "Lost money in every test: 34% wins, and no setting out of 32 was profitable on unseen days. EMA crosses on 15-minute bars arrive after the move; costs take the rest."),
 "momentum": ("Switched off", "Chasing a 0.6%+ burst lost 0.19% a trade. By the time a 15-minute bar confirms the burst, the entry is late. Would need 1 to 5 minute data to test properly."),
 "rsi_revert": ("Switched off", "The worst model: profit factor 0.35. Fading strong intraday moves in large caps means standing in front of trend days. No setting out of 48 worked."),
 "ensemble": ("Switched off", "Voting among losing models still loses. Rebuild only if two or more members show an edge."),
 "news_orb": ("Running forward only", "Cannot be backtested (no history of news scores). It now trades stocks the news radar flags, in the news direction, with the same tuned exit rules."),
}
out = {"built": "2026-12-05", "market": "IN", "stocks": R["stocks"], "days": R["days"], "from": R["from"], "to": R["to"], "split": split, "capital": CAP,
       "week": dates[-5:],
       "scorecard": [{"id": i, "name": mby[i]["name"], "all": rnd(R["baseline"][i]) if i in R["baseline"] else None,
                      "week": rnd(R["lastweek"][i]) if i in R["lastweek"] else None,
                      "inplay": rnd(R["selection"]["top 5 by relative volume"][i]) if i in R["baseline"] else None,
                      "verdict": FEED[i][0], "feedback": FEED[i][1]} for i in ["orb15", "goal4", "vwap_trend", "momentum", "rsi_revert", "ensemble", "news_orb"]],
       "tuned": {k: {"params": v["params"], "train": rnd(v["train"]), "test": rnd(v["test"]), "settings": v["settings"], "positiveOnTest": v["positiveOnTest"]} for k, v in R["tuned"].items()},
       "models": [pack("inplay5"), pack("inplay10"), pack("orb15"), pack("goal4")],
       "us": {"stocks": RU["stocks"], "days": RU["days"], "baseline": {k: rnd(v) for k, v in RU["baseline"].items()},
              "tuned": {k: {"test": rnd(v["test"]), "settings": v["settings"], "positiveOnTest": v["positiveOnTest"]} for k, v in RU["tuned"].items()}}}
Path("backtest.json").write_text(json.dumps(out, separators=(",", ":")))
for m in out["models"]:
    print(m["id"], "all", m["all"], "\n   train", m["train"], "\n   test", m["test"], "\n   week", m["week"], "\n   top", m["stocks"][:3], "bottom", m["stocks"][-2:])
print(len(json.dumps(out)), "bytes")
