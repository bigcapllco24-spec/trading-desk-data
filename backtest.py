"""Backtest + tune the Trading Desk models on collected 15-minute data.

    python3 backtest.py IN            # baseline models, stock-selection test, tuning with walk-forward
    python3 backtest.py US

Uses the exact paper engine (engine.simulate): signal on a bar's close, fill at the next bar's open,
costs + slippage included. Results are % of capital per trade (capital set high so share rounding
doesn't distort; at Rs 5,000 per trade stocks priced above Rs 5,000 can't be bought at all).
Tuning: parameters are chosen on the first 2/3 of days (train) and judged on the last 1/3 (test).
"""
import itertools, json, math, sys
from collections import defaultdict
from concurrent.futures import ProcessPoolExecutor
from datetime import datetime
from pathlib import Path

import engine

MKT = sys.argv[1] if len(sys.argv) > 1 else "IN"
CAP = 1e7
SET = {"capital": {MKT: CAP}, "goalPct": 4,
       "costs": {"IN": {"roundTripPct": 0.11, "slipPct": 0.05}, "US": {"roundTripPct": 0.2, "slipPct": 0.05}}}
OPEN = engine.hm(engine.SESSION[MKT][0]); CLOSE = engine.hm(engine.CLOSE[MKT])
DATA = None


def load():
    data = {}
    for p in sorted(Path(f"data/{MKT}").glob("*.csv")):
        days = defaultdict(list)
        for ln in p.read_text().splitlines()[1:]:
            t, o, h, l, c, v = ln.split(",")
            t = int(t); d = datetime.fromtimestamp(t, engine.TZ[MKT])
            m = d.hour * 60 + d.minute
            if m < OPEN or m >= CLOSE:
                continue
            days[d.date().isoformat()].append({"t": t, "o": float(o), "h": float(h), "l": float(l), "c": float(c), "v": float(v)})
        days = {d: b for d, b in days.items() if len(b) >= 20}
        if len(days) >= 5:
            data[p.stem] = days
    return data


def day_features(data):
    """Per (sym, date): gap %, first-bar relative volume, first-bar range % — all known by the end of bar 1."""
    F = {}
    for s, days in data.items():
        ds = sorted(days)
        for i, d in enumerate(ds):
            if i == 0:
                continue
            b0 = days[d][0]; pc = days[ds[i - 1]][-1]["c"]
            hist = [days[x][0]["v"] for x in ds[max(0, i - 10):i]]
            av = sum(hist) / len(hist) if hist else 0
            F[(s, d)] = {"gap": (b0["o"] / pc - 1) * 100, "rvol": b0["v"] / av if av else 1.0,
                         "rng": (b0["h"] / b0["l"] - 1) * 100, "price": b0["o"]}
    return F


def run_model(args):
    model, models, keys = args
    mby = {m["id"]: m for m in models}
    out = []
    for s, d in keys:
        bars = DATA[s][d]
        ind = engine.indicators(bars, models + [model])
        for t in engine.simulate(model, s, bars, ind, MKT, SET, {}, mby, True):
            if t["status"] == "closed":
                out.append((d, s, t["pnl"] / CAP * 100, t["reason"], t["side"]))
    return out


def stats(tr, ndays=None):
    if not tr:
        return {"n": 0, "avg": 0, "win": 0, "tot": 0, "pf": 0, "green": 0, "days": 0, "dd": 0, "t": 0}
    p = [x[2] for x in tr]
    byd = defaultdict(float)
    for x in tr:
        byd[x[0]] += x[2]
    gw = sum(v for v in p if v > 0); gl = -sum(v for v in p if v <= 0)
    eq = peak = dd = 0.0
    for d in sorted(byd):
        eq += byd[d]; peak = max(peak, eq); dd = min(dd, eq - peak)
    mean = sum(p) / len(p)
    sd = math.sqrt(sum((v - mean) ** 2 for v in p) / max(len(p) - 1, 1))
    return {"n": len(p), "avg": mean, "win": sum(v > 0 for v in p) / len(p) * 100, "tot": sum(p),
            "pf": gw / gl if gl else 99, "green": sum(v > 0 for v in byd.values()), "days": len(byd), "dd": dd,
            "t": mean / (sd / math.sqrt(len(p))) if sd else 0}


def line(name, s):
    return (f"{name:34} n={s['n']:5d}  avg/trade {s['avg']:+.3f}%  win {s['win']:4.1f}%  PF {s['pf']:.2f}  "
            f"total {s['tot']:+7.1f}%  green days {s['green']}/{s['days']}  maxDD {s['dd']:.1f}%  t={s['t']:+.1f}")


GRIDS = {
    "orb": {"range_bars": [1, 2], "tp_pct": [1.5, 4.0, 99], "max_sl_pct": [0.5, 1.0], "allow_short": [True, False], "max_trades": [1],
            "entry_until": ["10:30", "12:00", "14:30"], "dir_filter": [None, "first_bar"]},
    "vwap_ema": {"fast": [3, 5], "slow": [8, 13], "tp_pct": [1.2, 2.0], "sl_pct": [0.5, 0.8], "max_trades": [1, 2]},
    "momentum": {"lookback": [1, 2, 4], "thresh_pct": [0.6, 1.0, 1.5], "vol_mult": [1.5, 2.5], "tp_pct": [1.5, 99], "sl_pct": [0.5, 0.8], "entry_until": ["11:00", "14:30"]},
    "rsi_revert": {"rsi_n": [7, 14], "lo": [15, 25], "hi": [75, 85], "sl_pct": [0.5, 0.8, 1.2], "max_trades": [1, 2]},
}


def main():
    global DATA
    DATA = load()
    F = day_features(DATA)
    dates = sorted({d for (_, d) in F})
    split = dates[int(len(dates) * 2 / 3)]
    print(f"{MKT}: {len(DATA)} stocks, {len(dates)} days ({dates[0]} to {dates[-1]}), train < {split} <= test\n")
    allk = sorted(F)
    models = json.loads(Path("models.json").read_text())
    base = [m for m in models if m["id"] != "news_orb"]
    res = {"market": MKT, "stocks": len(DATA), "days": len(dates), "from": dates[0], "to": dates[-1], "split": split}

    # selections: which stocks are "in play" each day (decided after the first 15-minute bar)
    def topk(key, k):
        byd = defaultdict(list)
        for (s, d) in allk:
            byd[d].append((key(F[(s, d)]), s))
        return sorted((s, d) for d, v in byd.items() for _, s in sorted(v, reverse=True)[:k])
    SEL = {"all stocks": allk,
           "top 10 by relative volume": topk(lambda f: f["rvol"], 10),
           "top 5 by relative volume": topk(lambda f: f["rvol"], 5),
           "top 10 by |gap|": topk(lambda f: abs(f["gap"]), 10),
           "top 5 by rvol x |gap|": topk(lambda f: f["rvol"] * (abs(f["gap"]) + 0.2), 5)}

    with ProcessPoolExecutor() as ex:
        print("== 1. Current models, every stock, every day")
        outs = list(ex.map(run_model, [(m, models, allk) for m in base]))
        res["baseline"] = {}
        for m, tr in zip(base, outs):
            s = stats(tr); res["baseline"][m["id"]] = s; print(line(m["name"], s))
        # last week only
        wk = dates[-5:]
        print(f"\n== 2. Same, last 5 trading days only ({wk[0]} to {wk[-1]})")
        res["lastweek"] = {}
        for m, tr in zip(base, outs):
            s = stats([x for x in tr if x[0] in wk]); res["lastweek"][m["id"]] = s; print(line(m["name"], s))

        print("\n== 3. Does picking 'stocks in play' help? (each model, by selection)")
        res["selection"] = {}
        base_tr = dict(zip([m["id"] for m in base], outs))
        for name, keys in SEL.items():
            ks = set(keys); res["selection"][name] = {}
            print(f"-- {name}")
            for m in base:
                tr = [x for x in base_tr[m["id"]] if (x[1], x[0]) in ks]
                s = stats(tr); res["selection"][name][m["id"]] = s; print("  " + line(m["name"], s))

        print("\n== 4. Tuning (chosen on train days, judged on unseen test days)")
        res["tuned"] = {}
        for sel_name in ("all stocks", "top 10 by relative volume", "top 5 by relative volume"):
            keys = SEL[sel_name]
            for typ, grid in GRIDS.items():
                names = list(grid)
                combos = [dict(zip(names, v)) for v in itertools.product(*grid.values())]
                proto = next(m for m in models if m["type"] == typ and "news_filter" not in m.get("params", {}))
                cands = [{**proto, "id": f"{typ}_{i}", "params": {**proto.get("params", {}), **c}} for i, c in enumerate(combos)]
                outs2 = list(ex.map(run_model, [(c, models, keys) for c in cands], chunksize=2))
                scored = []
                for c, tr in zip(cands, outs2):
                    a = stats([x for x in tr if x[0] < split]); b = stats([x for x in tr if x[0] >= split])
                    scored.append((a, b, c))
                ok = [x for x in scored if x[0]["n"] >= 40]
                if not ok:
                    continue
                ok.sort(key=lambda x: -x[0]["t"])
                a, b, c = ok[0]
                pos_test = sum(1 for x in ok if x[1]["avg"] > 0)
                tag = f"{typ} | {sel_name}"
                print(f"-- {tag}: best on train of {len(ok)} settings; {pos_test}/{len(ok)} settings were positive on test")
                print("   params", {k: c["params"][k] for k in names})
                print("   " + line("train", a)); print("   " + line("TEST (unseen)", b))
                res["tuned"][tag] = {"params": {k: c["params"][k] for k in names}, "train": a, "test": b,
                                     "settings": len(ok), "positiveOnTest": pos_test,
                                     "top5": [{"params": {k: x[2]["params"][k] for k in names}, "train_avg": x[0]["avg"], "train_t": x[0]["t"],
                                               "test_avg": x[1]["avg"], "test_t": x[1]["t"], "test_n": x[1]["n"]} for x in ok[:5]]}
                for x in ok[1:4]:
                    print(f"   next: train {x[0]['avg']:+.3f}% (t={x[0]['t']:+.1f}) -> test {x[1]['avg']:+.3f}% n={x[1]['n']} (t={x[1]['t']:+.1f})  {[x[2]['params'][k] for k in names]}")
    Path(f"results_{MKT}.json").write_text(json.dumps(res, indent=1))


if __name__ == "__main__":
    main()
