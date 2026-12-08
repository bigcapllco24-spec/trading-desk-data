"""Model lab: tests many intraday variants/combinations and swing models, walk-forward, and explains why.

    python3 lab.py intraday IN      -> lab_intraday_IN.json
    python3 lab.py swing IN|US      -> lab_swing_<MKT>.json

Intraday: engine.simulate on 15-minute bars (signal at a bar's close, fill at next open, costs + slippage).
Each variant is tried on several daily stock selections. Ranking uses the TRAIN days only; the reported
verdict comes from TEST days the variant never saw. Trade-level context (market direction, gap, rvol,
entry hour, side) is kept so we can say where a model works and where it doesn't.
Swing: daily bars, enter at next day's open, exits on stop / target / time / signal; delivery costs.
"""
import itertools, json, math, sys
from collections import defaultdict
from concurrent.futures import ProcessPoolExecutor
from datetime import datetime
from pathlib import Path

import engine

KIND = sys.argv[1] if len(sys.argv) > 1 else "intraday"
MKT = sys.argv[2] if len(sys.argv) > 2 else "IN"
CAP = 1e7
SET = {"capital": {MKT: CAP}, "goalPct": 4,
       "costs": {"IN": {"roundTripPct": 0.11, "slipPct": 0.05}, "US": {"roundTripPct": 0.2, "slipPct": 0.05}}}
G = {}


def stats(p):
    if not p:
        return {"n": 0, "avg": 0.0, "win": 0.0, "pf": 0.0, "t": 0.0, "tot": 0.0}
    n = len(p); mean = sum(p) / n
    sd = math.sqrt(sum((v - mean) ** 2 for v in p) / max(n - 1, 1))
    gw = sum(v for v in p if v > 0); gl = -sum(v for v in p if v <= 0)
    return {"n": n, "avg": round(mean, 4), "win": round(sum(v > 0 for v in p) / n * 100, 1),
            "pf": round(gw / gl, 2) if gl else 99.0, "t": round(mean / (sd / math.sqrt(n)), 2) if sd else 0.0, "tot": round(sum(p), 2)}


# ============================================================================ intraday
def load_intraday():
    O, C = engine.hm(engine.SESSION[MKT][0]), engine.hm(engine.CLOSE[MKT])
    data = {}
    for p in sorted(Path(f"data/{MKT}").glob("*.csv")):
        days = defaultdict(list)
        for ln in p.read_text().splitlines()[1:]:
            t, o, h, l, c, v = ln.split(",")
            t = int(t); d = datetime.fromtimestamp(t, engine.TZ[MKT]); m = d.hour * 60 + d.minute
            if O <= m < C:
                days[d.date().isoformat()].append({"t": t, "o": float(o), "h": float(h), "l": float(l), "c": float(c), "v": float(v)})
        days = {d: b for d, b in days.items() if len(b) >= 20 and engine.hm(engine.tstr(b[0]["t"], MKT)) == O}
        if len(days) >= 10:
            data[p.stem] = days
    return data


def context(data):
    """Per (sym, day): gap, first-bar rvol (vs prior 10 days), first-bar move; per day: market direction."""
    F, fb = {}, defaultdict(list)
    for s, days in data.items():
        ds = sorted(days)
        for i, d in enumerate(ds):
            if i < 3:
                continue
            b0 = days[d][0]; pc = days[ds[i - 1]][-1]["c"]
            hist = [days[x][0]["v"] for x in ds[max(0, i - 10):i]]
            av = sum(hist) / len(hist)
            F[(s, d)] = {"gap": (b0["o"] / pc - 1) * 100, "rvol": b0["v"] / av if av else 1.0,
                         "fb": (b0["c"] / b0["o"] - 1) * 100, "day": (days[d][-1]["c"] / b0["o"] - 1) * 100}
            fb[d].append(F[(s, d)]["fb"])
    M = {}
    for d, v in fb.items():
        v = sorted(v); med = v[len(v) // 2]
        M[d] = 1 if med > 0.05 else -1 if med < -0.05 else 0
    return F, M


def selections(F):
    byd = defaultdict(list)
    for (s, d), f in F.items():
        byd[d].append((s, f))
    def top(key, k):
        return {d: [s for s, _ in sorted(v, key=lambda x: -key(x[1]))[:k]] for d, v in byd.items()}
    return {"rvol5": top(lambda f: f["rvol"], 5), "rvol10": top(lambda f: f["rvol"], 10), "rvol20": top(lambda f: f["rvol"], 20),
            "gap10": top(lambda f: abs(f["gap"]), 10), "rvolgap10": top(lambda f: f["rvol"] * (abs(f["gap"]) + 0.3), 10),
            "all": {d: [s for s, _ in v] for d, v in byd.items()}}


def run_variant(args):
    vid, model, sel = args
    data, F, M, SEL = G["data"], G["F"], G["M"], G["SEL"]
    out = []
    for d, syms in SEL[sel].items():
        for s in syms:
            bars = data[s][d]
            ind = engine.indicators(bars, [model])
            f = F[(s, d)]
            ind["gap"], ind["rvol"], ind["mkt"] = f["gap"], f["rvol"], M[d]
            for t in engine.simulate(model, s, bars, ind, MKT, SET, {}, {}, True):
                if t["status"] == "closed":
                    out.append((d, s, round(t["pnl"] / CAP * 100, 4), t["side"], t["entryT"], t["reason"]))
    return vid, out


def init_intraday():
    G["data"] = load_intraday()
    G["F"], G["M"] = context(G["data"])
    G["SEL"] = selections(G["F"])


def variants():
    V = []
    base_exit = [{"tp_pct": 99}, {"tp_pct": 99, "trail_pct": 1.0}, {"tp_pct": 2.0}]
    # 1. opening range breakout family
    for rb, dirf, until, short, mkt, ex in itertools.product([1, 2, 4], [None, "first_bar"], ["11:00", "12:30"], [True, False], [False, True], base_exit):
        V.append(("orb", {"range_bars": rb, "dir_filter": dirf, "entry_until": until, "allow_short": short, "mkt_filter": mkt,
                          "max_sl_pct": 1.0, "max_trades": 1, **ex}))
    # 2. gap-and-go / gap-fade (direction of the opening bars)
    for rb, mm, gmin, gdir, mkt, ex in itertools.product([1, 2], [0.2, 0.5], [0.5, 1.5], ["with", "against"], [False, True], base_exit):
        V.append(("first_bar", {"range_bars": rb, "min_move_pct": mm, "gap_min": gmin, "gap_dir": gdir, "mkt_filter": mkt,
                                "max_sl_pct": 1.5, "max_trades": 1, **ex}))
    # 3. trend-day VWAP pullback
    for fr, mkt, ex in itertools.product([2, 4], [False, True], [{"sl_pct": 0.6, "tp_pct": 1.5}, {"sl_pct": 0.8, "tp_pct": 99, "trail_pct": 0.8}]):
        V.append(("vwap_pull", {"from_bar": fr, "mkt_filter": mkt, "entry_until": "13:30", "max_trades": 1, "sl_mode": "pct", **ex}))
    # 4. original models (benchmarks)
    V.append(("vwap_ema", {"fast": 3, "slow": 8, "tp_pct": 1.2, "sl_pct": 0.7, "max_trades": 2}))
    V.append(("momentum", {"lookback": 2, "thresh_pct": 0.6, "vol_mult": 1.5, "tp_pct": 1.5, "sl_pct": 0.75, "max_trades": 2}))
    V.append(("rsi_revert", {"rsi_n": 7, "lo": 25, "hi": 75, "tp_mode": "vwap", "sl_pct": 0.8, "max_trades": 2}))
    return V


def describe(typ, p):
    if typ == "orb":
        s = f"Breakout of the first {15 * p['range_bars']} min"
        s += ", in the opening direction" if p.get("dir_filter") else ""
    elif typ == "first_bar":
        s = f"{'Gap-and-go' if p['gap_dir'] == 'with' else 'Gap-fade'} (gap ≥{p['gap_min']}%, first {15 * p['range_bars']} min moves ≥{p['min_move_pct']}%)"
    elif typ == "vwap_pull":
        s = "Trend-day pullback to VWAP"
    else:
        return {"vwap_ema": "VWAP + EMA trend (original)", "momentum": "Momentum burst (original)", "rsi_revert": "RSI snap-back (original)"}[typ]
    if p.get("mkt_filter"):
        s += ", with the market"
    if p.get("allow_short") is False:
        s += ", long only"
    if p.get("entry_until"):
        s += f", entries until {p['entry_until']}"
    s += ", trailing stop" if p.get("trail_pct") else (", hold to close" if p.get("tp_pct", 0) >= 99 else f", target {p.get('tp_pct')}%")
    return s


SELMAP = {"rvol5": ("rvol", 5), "rvol10": ("rvol", 10), "rvol20": ("rvol", 20), "gap10": ("gap", 10), "rvolgap10": ("rvolgap", 10)}


def pick_now(rows):
    """The variant the adaptive model should trade next: best t-stat over ALL data so far (>=30 trades)."""
    c = [r for r in rows if r["all"]["n"] >= 30 and r["sel"] in SELMAP]
    if not c:
        return None
    r = max(c, key=lambda r: r["all"]["t"])
    rank, k = SELMAP[r["sel"]]
    return {"type": r["type"], "params": {**r["params"], "universe": "inplay", "rank": rank, "top_k": k},
            "desc": r["desc"], "sel": r["sel"], "all": r["all"], "week": r["week"]}


def lab_intraday():
    with ProcessPoolExecutor(initializer=init_intraday) as ex:
        init_intraday()
        data, F, M, SEL = G["data"], G["F"], G["M"], G["SEL"]
        dates = sorted({d for (_, d) in F})
        split = dates[int(len(dates) * 0.6)]
        week = dates[-5:]
        print(f"{MKT}: {len(data)} stocks, {len(dates)} days {dates[0]}..{dates[-1]}, train < {split} <= test")
        V = variants()
        jobs = []
        for i, (typ, p) in enumerate(V):
            sels = ["all", "rvol10"] if typ in ("vwap_ema", "momentum", "rsi_revert") else ["rvol5", "rvol10", "rvol20", "gap10", "rvolgap10"]
            for sel in sels:
                jobs.append((f"{i}|{sel}", {"id": f"v{i}", "type": typ, "params": dict(p)}, sel))
        res = {}
        for vid, out in ex.map(run_variant, jobs, chunksize=4):
            res[vid] = out
    rows = []
    for (vid, out), (_, model, sel) in zip(res.items(), jobs):
        tr = [x for x in out if x[0] < split]; te = [x for x in out if x[0] >= split]; wk = [x for x in out if x[0] in week]
        rows.append({"vid": vid, "type": model["type"], "params": model["params"], "sel": sel, "desc": describe(model["type"], model["params"]),
                     "train": stats([x[2] for x in tr]), "test": stats([x[2] for x in te]), "week": stats([x[2] for x in wk]),
                     "all": stats([x[2] for x in out]), "_trades": out})
    # walk-forward of the SELECTION PROCESS itself: every 5 days pick by past data only, trade the next 5 days
    def walk(k, min_n=30, fam=None):
        res_tr, picks = [], []
        for b0 in range(25, len(dates), 5):
            start, block = dates[b0], set(dates[b0:b0 + 5])
            cands = []
            for r in rows:
                if fam and r["type"] not in fam:
                    continue
                past = [x[2] for x in r["_trades"] if x[0] < start]
                if len(past) >= min_n:
                    cands.append((stats(past)["t"], r))
            cands.sort(key=lambda z: -z[0])
            chosen = [r for _, r in cands[:k]]
            picks.append({"from": start, "picked": [r["desc"] + " · " + r["sel"] for r in chosen[:3]]})
            seen = set()
            for x in sorted([x for r in chosen for x in r["_trades"] if x[0] in block], key=lambda z: (z[0], z[1], z[4])):
                if (x[0], x[1]) not in seen:
                    seen.add((x[0], x[1])); res_tr.append(x)
        byd = defaultdict(float)
        for x in res_tr:
            byd[x[0]] += x[2]
        return {"stats": stats([x[2] for x in res_tr]), "week": stats([x[2] for x in res_tr if x[0] in week]),
                "green": sum(v > 0 for v in byd.values()), "days": len(byd), "picks": picks,
                "daily": [{"d": d, "p": round(byd.get(d, 0), 4)} for d in dates[25:]],
                "trades": [{"d": x[0], "s": x[1], "p": x[2], "side": x[3], "in": x[4], "why": x[5]} for x in res_tr]}
    WF = {"top1": walk(1), "top5": walk(5), "top10": walk(10), "orb_top5": walk(5, fam={"orb"})}
    for k, v in WF.items():
        print(f"walk-forward {k:9}: {v['stats']}  green days {v['green']}/{v['days']}  last week {v['week']}")
    # selection on TRAIN only: enough trades, best t-stat
    elig = [r for r in rows if r["train"]["n"] >= 30]
    elig.sort(key=lambda r: -r["train"]["t"])
    top = elig[:25]
    pos_test = sum(1 for r in elig if r["test"]["avg"] > 0)
    # family summary: did the family hold up on test?
    fam = defaultdict(list)
    for r in elig:
        fam[r["type"]].append(r)
    families = {}
    for k, v in fam.items():
        v2 = sorted(v, key=lambda r: -r["train"]["t"])
        families[k] = {"variants": len(v), "positiveTest": sum(1 for r in v if r["test"]["avg"] > 0),
                       "bestTrainTest": v2[0]["test"], "bestTrainDesc": v2[0]["desc"], "bestTrainSel": v2[0]["sel"],
                       "medianTest": sorted(r["test"]["avg"] for r in v)[len(v) // 2]}
    # why: break the champion's (and benchmark's) trades down by context
    def why(r):
        b = defaultdict(list)
        for d, s, p, side, et, reason in r["_trades"]:
            f = F[(s, d)]
            dirn = 1 if side == "BUY" else -1
            b["market " + ("with trade" if M[d] == dirn else "against trade" if M[d] == -dirn else "flat")].append(p)
            b["gap " + ("< 0.5%" if abs(f["gap"]) < 0.5 else "0.5-2%" if abs(f["gap"]) < 2 else "> 2%")].append(p)
            b["rvol " + ("< 2x" if f["rvol"] < 2 else "2-5x" if f["rvol"] < 5 else "> 5x")].append(p)
            b["entry " + ("before 10:30" if et < "10:30" else "10:30-12:00" if et < "12:00" else "after 12:00")].append(p)
            b["side " + side].append(p)
            b["exit " + reason].append(p)
        return {k: stats(v) for k, v in sorted(b.items())}
    champ = top[0]
    bench = next((r for r in rows if r["type"] == "vwap_ema" and r["sel"] == "all"), None)
    orig = [r for r in rows if r["type"] in ("vwap_ema", "momentum", "rsi_revert")]
    # combos: run the top 6 by train together, 1 position per stock-day (first signal wins), equal weight
    combo_ids = [r["vid"] for r in top[:6]]
    seen, ctr = set(), []
    allc = sorted([(x, r["vid"]) for r in top[:6] for x in r["_trades"]], key=lambda z: (z[0][0], z[0][1], z[0][4]))
    for x, vid in allc:
        k = (x[0], x[1])
        if k in seen:
            continue
        seen.add(k); ctr.append(x)
    combo = {"members": [r["desc"] + " · " + r["sel"] for r in top[:6]],
             "train": stats([x[2] for x in ctr if x[0] < split]), "test": stats([x[2] for x in ctr if x[0] >= split]),
             "week": stats([x[2] for x in ctr if x[0] in week])}
    def slim(r, k=None):
        d = {k2: v for k2, v in r.items() if k2 != "_trades"}
        return d
    out = {"market": MKT, "stocks": len(data), "days": len(dates), "from": dates[0], "to": dates[-1], "split": split, "week": week,
           "tested": len(rows), "eligible": len(elig), "positiveTest": pos_test,
           "top": [slim(r) for r in top], "families": families, "combo": combo,
           "originals": [slim(r) for r in orig],
           "walk": WF,
           "pickNow": pick_now(rows),
           "why": {"champion": {"desc": champ["desc"], "sel": champ["sel"], "buckets": why(champ)},
                   "benchmark": {"desc": bench["desc"] if bench else "", "sel": "all", "buckets": why(bench) if bench else {}}},
           "champTrades": [{"d": x[0], "s": x[1], "p": x[2], "side": x[3], "in": x[4], "why": x[5]} for x in champ["_trades"]]}
    Path(f"lab_intraday_{MKT}.json").write_text(json.dumps(out))
    print(f"tested {len(rows)} variant×selection, {len(elig)} with >=30 train trades, {pos_test} positive on test")
    for r in top[:12]:
        print(f"  {r['sel']:9} {r['desc'][:78]:78} train {r['train']['avg']:+.3f}% n={r['train']['n']:4} t={r['train']['t']:+.1f} | TEST {r['test']['avg']:+.3f}% n={r['test']['n']:4} t={r['test']['t']:+.1f} | wk {r['week']['avg']:+.3f}% n={r['week']['n']}")
    print("families:", json.dumps({k: (v["variants"], v["positiveTest"], v["medianTest"]) for k, v in families.items()}))
    print("combo:", combo["train"], combo["test"], combo["week"])


# ============================================================================ swing (daily bars)
def load_daily():
    data = {}
    for p in sorted(Path(f"data/{MKT}/daily").glob("*.csv")):
        rows = [ln.split(",") for ln in p.read_text().splitlines()[1:]]
        b = [{"d": r[0], "o": float(r[1]), "h": float(r[2]), "l": float(r[3]), "c": float(r[4]), "v": float(r[5])} for r in rows if r[4]]
        if len(b) >= 12:
            data[p.stem] = b
    return data


def sma(x, n):
    out, s = [None] * len(x), 0.0
    for i, v in enumerate(x):
        s += v
        if i >= n:
            s -= x[i - n]
        if i >= n - 1:
            out[i] = s / n
    return out


def atr(b, n=14):
    tr = [b[0]["h"] - b[0]["l"]] + [max(b[i]["h"] - b[i]["l"], abs(b[i]["h"] - b[i - 1]["c"]), abs(b[i]["l"] - b[i - 1]["c"])) for i in range(1, len(b))]
    return sma(tr, n)


def rsi_list(c, n):
    out = [None] * len(c)
    g = l = 0.0
    for i in range(1, len(c)):
        ch = c[i] - c[i - 1]
        if i <= n:
            g += max(ch, 0); l += max(-ch, 0)
            if i == n:
                g /= n; l /= n
                out[i] = 100 if l == 0 else 100 - 100 / (1 + g / l)
        else:
            g = (g * (n - 1) + max(ch, 0)) / n; l = (l * (n - 1) + max(-ch, 0)) / n
            out[i] = 100 if l == 0 else 100 - 100 / (1 + g / l)
    return out


def swing_signals(b, typ, p, X):
    """Return list of (i_signal, stop_pct, target_pct, max_hold, exit_rule) for long entries at b[i+1] open."""
    c, v = [x["c"] for x in b], [x["v"] for x in b]
    sig = []
    for i in range(min(60, max(8, len(b) // 3)), len(b) - 1):
        a = X["atr"][i] or (sum(x["h"] - x["l"] for x in b[max(0, i - 7):i + 1]) / len(b[max(0, i - 7):i + 1]))
        atrp = a / c[i] * 100
        av = X["v20"][i - 1] or (sum(v[max(0, i - 6):i]) / len(v[max(0, i - 6):i]))
        rv = v[i] / av if av else 0
        ret = (c[i] / c[i - 1] - 1) * 100
        gap = (b[i]["o"] / c[i - 1] - 1) * 100
        rng = b[i]["h"] - b[i]["l"]
        closepos = (c[i] - b[i]["l"]) / rng if rng else 0.5
        trend = X["s50"][i] and c[i] > X["s50"][i]
        ok = False
        if typ == "breakout":       # close at a new N-day high on volume
            if i < p["n"]:
                continue
            hh = max(x["h"] for x in b[i - p["n"]:i])
            ok = c[i] > hh and rv >= p["rv"] and (not p.get("trend") or trend)
        elif typ == "gap_follow":   # big gap up on heavy volume that holds into the close (news-type move)
            ok = gap >= p["gap"] and rv >= p["rv"] and closepos >= p["cp"] and ret > 0
        elif typ == "pullback":     # short-term oversold in an uptrend
            ok = X["s200"][i] and c[i] > X["s200"][i] and X["rsi2"][i] is not None and X["rsi2"][i] < p["rsi"]
        elif typ == "rebound":      # sharp one-day drop in an otherwise healthy stock
            ok = ret <= -p["drop"] and rv >= p["rv"] and (not p.get("trend") or (X["s100"][i] and c[i - 1] > X["s100"][i]))
        elif typ == "momentum":     # strong 20-day move, near the high, on rising volume
            if i < 20:
                continue
            r20 = (c[i] / c[i - 20] - 1) * 100
            ok = r20 >= p["r20"] and c[i] >= 0.97 * max(c[i - 20:i + 1]) and rv >= p["rv"]
        if ok:
            sig.append((i, p.get("sl_atr", 2) * atrp, p.get("tp_atr", 0) * atrp, p["hold"], p.get("exit")))
    return sig


def swing_run(args):
    typ, p = args
    data = G["daily"]
    rt = 0.25 if MKT == "IN" else 0.2  # % round trip: delivery STT+charges (IN) / fees+spread (US)
    trades = []
    for s, b in data.items():
        X = G["X"][s]
        busy = -1
        for i, slp, tpp, hold, ex in swing_signals(b, typ, p, X):
            if i <= busy or i + 1 >= len(b):
                continue
            if p.get("max_entry_gap") is not None and (b[i + 1]["o"] / b[i]["c"] - 1) * 100 > p["max_entry_gap"]:
                continue  # the move already happened before we could buy
            e = b[i + 1]["o"] * 1.0005
            stop = e * (1 - slp / 100); tgt = e * (1 + tpp / 100) if tpp else None
            j, px, why = i + 1, None, None
            while j < len(b):
                x = b[j]
                if x["l"] <= stop:
                    px, why = min(stop, x["o"]), "stop"; break
                if tgt and x["h"] >= tgt:
                    px, why = max(tgt, x["o"]), "target"; break
                if ex == "sma5" and X["s5"][j] and x["c"] > X["s5"][j] and j > i + 1:
                    px, why = x["c"], "back above 5-day avg"; break
                if p.get("trail_atr"):
                    stop = max(stop, x["c"] - p["trail_atr"] * (X["atr"][j] or 0))
                if j - (i + 1) + 1 >= hold:
                    px, why = x["c"], "time"; break
                j += 1
            if px is None:
                px, why, j = b[-1]["c"], "open", len(b) - 1
            pnl = (px / e - 1) * 100 - rt
            trades.append({"s": s, "in": b[i + 1]["d"], "out": b[j]["d"], "e": round(e, 2), "x": round(px, 2), "p": round(pnl, 3),
                           "days": j - i, "why": why, "sig": b[i]["d"]})
            busy = j
    return typ, p, trades


def init_swing():
    G["daily"] = load_daily()
    G["X"] = {}
    for s, b in G["daily"].items():
        c = [x["c"] for x in b]; v = [x["v"] for x in b]
        G["X"][s] = {"atr": atr(b), "v20": sma(v, 20), "s5": sma(c, 5), "s50": sma(c, 50), "s100": sma(c, 100), "s200": sma(c, 200), "rsi2": rsi_list(c, 2)}


def lab_swing():
    V = []
    for n, rv, tr, sl, h, trail in itertools.product([20, 55], [1.5, 2.5], [False, True], [2, 3], [10, 20], [0, 3]):
        V.append(("breakout", {"n": n, "rv": rv, "trend": tr, "sl_atr": sl, "hold": h, "trail_atr": trail}))
    for g, rv, cp, sl, h, tp in itertools.product([2, 4], [2, 3], [0.5, 0.75], [1.5, 2.5], [3, 5, 10], [0, 3]):
        V.append(("gap_follow", {"gap": g, "rv": rv, "cp": cp, "sl_atr": sl, "hold": h, "tp_atr": tp}))
    for r, h, sl in itertools.product([5, 10, 20], [5, 10], [2, 3]):
        V.append(("pullback", {"rsi": r, "hold": h, "sl_atr": sl, "exit": "sma5"}))
    for d, rv, tr, h, sl in itertools.product([4, 7], [1.5, 3], [False, True], [3, 5], [2, 3]):
        V.append(("rebound", {"drop": d, "rv": rv, "trend": tr, "hold": h, "sl_atr": sl}))
    for r20, rv, h, sl, trail in itertools.product([15, 25], [1.0, 1.5], [10, 20], [2, 3], [0, 2.5]):
        V.append(("momentum", {"r20": r20, "rv": rv, "hold": h, "sl_atr": sl, "trail_atr": trail}))
    with ProcessPoolExecutor(initializer=init_swing) as ex:
        init_swing()
        dates = sorted({x["d"] for b in G["daily"].values() for x in b})
        split = dates[int(len(dates) * 0.67)]
        last_month = dates[-21]; last_week = dates[-5]
        res = list(ex.map(swing_run, V, chunksize=4))
    rows = []
    for typ, p, tr in res:
        rows.append({"type": typ, "params": p, "train": stats([t["p"] for t in tr if t["in"] < split]),
                     "test": stats([t["p"] for t in tr if t["in"] >= split]), "month": stats([t["p"] for t in tr if t["in"] >= last_month]),
                     "avgDays": round(sum(t["days"] for t in tr) / len(tr), 1) if tr else 0, "_tr": tr})
    elig = [r for r in rows if r["train"]["n"] >= 40]
    elig.sort(key=lambda r: -r["train"]["t"])
    fam = defaultdict(list)
    for r in elig:
        fam[r["type"]].append(r)
    families = {k: {"variants": len(v), "positiveTest": sum(1 for r in v if r["test"]["avg"] > 0),
                    "medianTest": sorted(r["test"]["avg"] for r in v)[len(v) // 2],
                    "best": {kk: vv for kk, vv in sorted(v, key=lambda r: -r["train"]["t"])[0].items() if kk != "_tr"}} for k, v in fam.items()}
    best = {k: sorted(v, key=lambda r: -r["train"]["t"])[0] for k, v in fam.items()}
    recent = {k: sorted([t for t in r["_tr"] if t["in"] >= last_month], key=lambda t: t["in"])[-40:] for k, r in best.items()}
    # what would each best model hold right now (signal on the last bar)?
    now = {}
    for k, r in best.items():
        now[k] = [{"s": t["s"], "in": t["in"], "e": t["e"], "x": t["x"], "p": t["p"], "days": t["days"]} for t in r["_tr"] if t["why"] == "open"]
    out = {"market": MKT, "stocks": len(G["daily"]), "from": dates[0], "to": dates[-1], "split": split, "tested": len(rows), "eligible": len(elig),
           "positiveTest": sum(1 for r in elig if r["test"]["avg"] > 0),
           "top": [{k: v for k, v in r.items() if k != "_tr"} for r in elig[:20]], "families": families, "recent": recent, "openNow": now}
    Path(f"lab_swing_{MKT}.json").write_text(json.dumps(out))
    print(f"{MKT} swing: {len(G['daily'])} stocks {dates[0]}..{dates[-1]} split {split}; tested {len(rows)}, eligible {len(elig)}, positive on test {out['positiveTest']}")
    for r in elig[:12]:
        print(f"  {r['type']:10} {json.dumps(r['params'])[:90]:90} train {r['train']['avg']:+.2f}% n={r['train']['n']:4} t={r['train']['t']:+.1f} | TEST {r['test']['avg']:+.2f}% n={r['test']['n']:4} win {r['test']['win']}% | month {r['month']['avg']:+.2f}% n={r['month']['n']} | {r['avgDays']}d")
    print("families:", json.dumps({k: (v["variants"], v["positiveTest"], v["medianTest"]) for k, v in families.items()}))


if __name__ == "__main__":
    lab_intraday() if KIND == "intraday" else lab_swing()
