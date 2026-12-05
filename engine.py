"""Trading Desk paper engine (intraday, walk-forward replay).

Commands
  python3 -I engine.py gate                 -> JSON {mode, market, date, final}
  python3 -I engine.py urls DIR             -> reads DIR/state.json, prints one fetch URL per symbol
  python3 -I engine.py run DIR              -> reads DIR/state.json + DIR/bars_<SYM>.csv, writes DIR/out.json

Every run replays the whole session from the first bar with today's models and settings, so it is
idempotent and has no look-ahead: a signal on bar i's close is filled at bar i+1's open.
Bars CSV: header t,o,h,l,c,v  (t = bar start, unix seconds). Paper only; places no orders.
"""
import csv, json, math, sys, time
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

TZ = {"IN": ZoneInfo("Asia/Kolkata"), "US": ZoneInfo("America/New_York")}
IST = TZ["IN"]
# session: open, last entry signal bar start, square-off bar start (exit at its close)
SESSION = {"IN": ("09:15", "14:30", "15:00"), "US": ("09:30", "15:00", "15:30")}
CLOSE = {"IN": "15:30", "US": "16:00"}
CCY = {"IN": "₹", "US": "$"}
BAR = 900  # 15 minutes


def hm(s):
    h, m = s.split(":")
    return int(h) * 60 + int(m)


# ----------------------------------------------------------------------------- gate
def gate(now=None):
    now = now or datetime.now(IST)
    ist = now.astimezone(IST)
    ny = now.astimezone(TZ["US"])
    ti, tn = ist.hour * 60 + ist.minute, ny.hour * 60 + ny.minute
    if ist.weekday() < 5 and hm("08:30") <= ti < hm("09:30"):
        return {"mode": "NEWS", "market": "IN", "date": ist.date().isoformat(), "final": False}
    if ist.weekday() < 5 and hm("09:30") <= ti <= hm("17:00"):
        return {"mode": "RUN", "market": "IN", "date": ist.date().isoformat(), "final": ti >= hm("15:20")}
    if ny.weekday() < 5 and hm("08:00") <= tn < hm("09:45"):
        return {"mode": "NEWS", "market": "US", "date": ny.date().isoformat(), "final": False}
    if ny.weekday() < 5 and hm("09:45") <= tn <= hm("17:30"):
        return {"mode": "RUN", "market": "US", "date": ny.date().isoformat(), "final": tn >= hm("16:00")}
    return {"mode": "SKIP", "market": None, "date": None, "final": False}


# ----------------------------------------------------------------------------- indicators
def ema(vals, n):
    k, out, e = 2 / (n + 1), [], None
    for v in vals:
        e = v if e is None else v * k + e * (1 - k)
        out.append(e)
    return out


def vwap(bars):
    out, pv, vv = [], 0.0, 0.0
    for b in bars:
        tp = (b["h"] + b["l"] + b["c"]) / 3
        pv += tp * (b["v"] or 0)
        vv += b["v"] or 0
        out.append(pv / vv if vv else tp)
    return out


def rsi(closes, n):
    out = [None] * len(closes)
    if len(closes) <= n:
        return out
    gains = [max(closes[i] - closes[i - 1], 0) for i in range(1, len(closes))]
    losses = [max(closes[i - 1] - closes[i], 0) for i in range(1, len(closes))]
    ag, al = sum(gains[:n]) / n, sum(losses[:n]) / n
    for i in range(n, len(closes)):
        if i > n:
            ag = (ag * (n - 1) + gains[i - 1]) / n
            al = (al * (n - 1) + losses[i - 1]) / n
        out[i] = 100.0 if al == 0 else 100 - 100 / (1 + ag / al)
    return out


# ----------------------------------------------------------------------------- signals
# each returns +1 (long), -1 (short) or 0 using only bars[0..i]
def sig_orb(bars, i, p, ind):
    n = int(p.get("range_bars", 1))
    if i < n:
        return 0
    hi = max(b["h"] for b in bars[:n])
    lo = min(b["l"] for b in bars[:n])
    c = bars[i]["c"]
    prev = [b["c"] for b in bars[n:i]]
    if c > hi and all(x <= hi for x in prev):
        return 1
    if c < lo and all(x >= lo for x in prev) and p.get("allow_short", True):
        return -1
    return 0


def sig_vwap_ema(bars, i, p, ind):
    f, s = int(p.get("fast", 3)), int(p.get("slow", 8))
    if i < s:
        return 0
    ef, es = ind[f"ema{f}"], ind[f"ema{s}"]
    c, vw = bars[i]["c"], ind["vwap"][i]
    if ef[i - 1] <= es[i - 1] and ef[i] > es[i] and c > vw:
        return 1
    if ef[i - 1] >= es[i - 1] and ef[i] < es[i] and c < vw and p.get("allow_short", True):
        return -1
    return 0


def sig_momentum(bars, i, p, ind):
    k = int(p.get("lookback", 2))
    if i < max(k, 3):
        return 0
    r = (bars[i]["c"] / bars[i - k]["c"] - 1) * 100
    avgv = sum((b["v"] or 0) for b in bars[:i]) / i
    surge = (bars[i]["v"] or 0) >= float(p.get("vol_mult", 1.5)) * avgv if avgv else False
    th = float(p.get("thresh_pct", 0.6))
    if r >= th and surge:
        return 1
    if r <= -th and surge and p.get("allow_short", True):
        return -1
    return 0


def sig_rsi_revert(bars, i, p, ind):
    n = int(p.get("rsi_n", 7))
    r = ind[f"rsi{n}"][i]
    if r is None:
        return 0
    if r < float(p.get("lo", 25)):
        return 1
    if r > float(p.get("hi", 75)) and p.get("allow_short", True):
        return -1
    return 0


SIGNALS = {"orb": sig_orb, "vwap_ema": sig_vwap_ema, "momentum": sig_momentum, "rsi_revert": sig_rsi_revert}
DEFAULT_MEMBERS = [("orb", {}), ("vwap_ema", {}), ("momentum", {}), ("rsi_revert", {})]


def sig_vote(bars, i, p, ind, models_by_id):
    votes = []
    for mid in p.get("members", []):
        m = models_by_id.get(mid)
        if m and m["type"] in SIGNALS:
            votes.append(SIGNALS[m["type"]](bars, i, m.get("params", {}), ind))
    need = int(p.get("min_votes", 2))
    if sum(1 for v in votes if v > 0) >= need:
        return 1
    if sum(1 for v in votes if v < 0) >= need and p.get("allow_short", True):
        return -1
    return 0


def indicators(bars, models):
    closes = [b["c"] for b in bars]
    ind = {"vwap": vwap(bars)}
    for m in models:
        p = m.get("params", {})
        for n in (int(p.get("fast", 3)), int(p.get("slow", 8))):
            ind.setdefault(f"ema{n}", ema(closes, n))
        n = int(p.get("rsi_n", 7))
        ind.setdefault(f"rsi{n}", rsi(closes, n))
    for n in (3, 8):
        ind.setdefault(f"ema{n}", ema(closes, n))
    ind.setdefault("rsi7", rsi(closes, 7))
    return ind


# ----------------------------------------------------------------------------- simulator
def tstr(t, market):
    return datetime.fromtimestamp(t, TZ[market]).strftime("%H:%M")


def simulate(model, sym, bars, ind, market, settings, news, models_by_id, last_closed):
    p = model.get("params", {})
    cap = float(settings["capital"][market])
    cost = settings["costs"][market]
    slip = float(cost.get("slipPct", 0.05)) / 100
    rt = float(cost.get("roundTripPct", 0.11)) / 100
    tp_pct, sl_pct = float(p.get("tp_pct", 1.5)), float(p.get("sl_pct", 0.75))
    max_trades = int(p.get("max_trades", 2))
    _, last_entry, squareoff = SESSION[market]
    nf = p.get("news_filter")
    nscore = (news.get(sym) or {}).get("score")

    trades, pos, pending = [], None, 0
    for i, b in enumerate(bars):
        bt = hm(tstr(b["t"], market))
        # 1. fill pending entry at this bar's open
        if pending and pos is None:
            d = pending
            px = b["o"] * (1 + slip * d)
            qty = math.floor(cap / px) if market == "IN" else round(cap / px, 4)
            if qty > 0:
                if model["type"] == "orb" and p.get("sl_mode", "range") == "range":
                    n = int(p.get("range_bars", 1))
                    edge = min(x["l"] for x in bars[:n]) if d > 0 else max(x["h"] for x in bars[:n])
                    sl_dist = min(abs(px - edge) / px * 100, float(p.get("max_sl_pct", 1.0)))
                    sl_dist = max(sl_dist, 0.2)
                else:
                    sl_dist = sl_pct
                pos = {"dir": d, "entry": px, "qty": qty, "entryT": b["t"],
                       "tp": px * (1 + d * tp_pct / 100), "sl": px * (1 - d * sl_dist / 100)}
            pending = 0
        # 2. manage open position within this bar
        if pos:
            d, exit_px, why = pos["dir"], None, None
            if d > 0 and b["l"] <= pos["sl"]:
                exit_px, why = min(pos["sl"], b["o"]), "stop"
            elif d < 0 and b["h"] >= pos["sl"]:
                exit_px, why = max(pos["sl"], b["o"]), "stop"
            elif p.get("tp_mode") == "vwap" and ((d > 0 and b["c"] >= ind["vwap"][i]) or (d < 0 and b["c"] <= ind["vwap"][i])) and b["t"] != pos["entryT"]:
                exit_px, why = b["c"], "back to VWAP"
            elif p.get("tp_mode") != "vwap" and d > 0 and b["h"] >= pos["tp"]:
                exit_px, why = max(pos["tp"], b["o"]), "target"
            elif p.get("tp_mode") != "vwap" and d < 0 and b["l"] <= pos["tp"]:
                exit_px, why = min(pos["tp"], b["o"]), "target"
            elif bt >= hm(squareoff):
                exit_px, why = b["c"], "square-off"
            if exit_px is not None:
                trades.append(close_trade(pos, exit_px * (1 - slip * d), b["t"] + BAR if why == "square-off" else b["t"], why, rt, market, sym, cap))
                pos = None
                continue
        # 3. new signal on this bar's close
        if pos is None and len(trades) < max_trades and bt <= hm(last_entry):
            if model["type"] == "vote":
                s = sig_vote(bars, i, p, ind, models_by_id)
            else:
                s = SIGNALS[model["type"]](bars, i, p, ind)
            if s and nf:
                need = float(nf.get("min_abs", 0.3))
                if nscore is None or abs(nscore) < need or (nscore > 0) != (s > 0):
                    s = 0
            pending = s
    if pos:  # still open at the latest bar
        last = bars[-1]["c"]
        t = close_trade(pos, last, bars[-1]["t"] + BAR, "open", rt, market, sym, cap)
        t["status"] = "open"
        trades.append(t)
    if pending and pos is None and bars and not last_closed:
        trades.append({"sym": sym, "status": "signal", "side": "BUY" if pending > 0 else "SELL",
                       "signalT": tstr(bars[-1]["t"] + BAR, market)})
    return trades


def close_trade(pos, exit_px, t_exit, why, rt, market, sym, cap):
    d = pos["dir"]
    gross = (exit_px - pos["entry"]) * pos["qty"] * d
    fees = pos["entry"] * pos["qty"] * rt
    pnl = gross - fees
    return {"sym": sym, "side": "BUY" if d > 0 else "SELL", "status": "closed",
            "entryT": tstr(pos["entryT"], market), "entry": round(pos["entry"], 2),
            "exitT": tstr(t_exit, market), "exit": round(exit_px, 2), "qty": pos["qty"],
            "pnl": round(pnl, 2), "pnlPct": round(pnl / cap * 100, 2), "reason": why}


# ----------------------------------------------------------------------------- io
def yahoo_rows(path):
    """Rows from a Yahoo chart JSON response saved verbatim."""
    txt = path.read_text()
    j = json.loads(txt[txt.find("{"): txt.rfind("}") + 1])
    r = j["chart"]["result"][0]
    q = r["indicators"]["quote"][0]
    for i, t in enumerate(r.get("timestamp") or []):
        vals = [q.get(k, [None])[i] if i < len(q.get(k, [])) else None for k in ("open", "high", "low", "close", "volume")]
        if None in vals[:4]:
            continue
        yield {"t": t, "o": vals[0], "h": vals[1], "l": vals[2], "c": vals[3], "v": vals[4] or 0}


def load_bars(d, market, date, final, now_ts, issues, sym):
    jpath, cpath = d / f"bars_{sym}.json", d / f"bars_{sym}.csv"
    if jpath.exists():
        try:
            src = list(yahoo_rows(jpath))
        except Exception as e:
            issues.append(f"{sym}: unreadable price file ({type(e).__name__})")
            return []
    elif cpath.exists():
        src = list(csv.DictReader(cpath.open()))
    else:
        issues.append(f"{sym}: no bars file")
        return []
    bars = []
    if True:
        for r in src:
            try:
                b = {k: float(r[k]) for k in ("o", "h", "l", "c")}
                b["t"] = int(float(r["t"]))
                b["v"] = float(r.get("v") or 0)
            except (TypeError, ValueError, KeyError):
                continue
            if datetime.fromtimestamp(b["t"], TZ[market]).date().isoformat() != date:
                continue
            if hm(tstr(b["t"], market)) >= hm(CLOSE[market]) or hm(tstr(b["t"], market)) < hm(SESSION[market][0]):
                continue  # closing auction / pre-open
            if b["t"] + BAR > now_ts:
                continue  # bar still forming
            if b["h"] < max(b["o"], b["c"]) - 1e-6 or b["l"] > min(b["o"], b["c"]) + 1e-6:
                issues.append(f"{sym}: bad bar at {tstr(b['t'], market)} (high/low don't contain open/close)")
                b["h"], b["l"] = max(b["h"], b["o"], b["c"]), min(b["l"], b["o"], b["c"])
            bars.append(b)
    bars.sort(key=lambda x: x["t"])
    dedup = []
    for b in bars:
        if dedup and b["t"] == dedup[-1]["t"]:
            continue
        if dedup and b["t"] - dedup[-1]["t"] > BAR * 3:
            issues.append(f"{sym}: gap in bars before {tstr(b['t'], market)}")
        dedup.append(b)
    if not dedup:
        issues.append(f"{sym}: no bars for {date} (stale data or market holiday)")
    return dedup


def run(d):
    d = Path(d)
    st = json.loads((d / "state.json").read_text())
    market, date, final = st["market"], st["date"], bool(st.get("final"))
    settings, news = st["settings"], st.get("news") or {}
    models = [m for m in st["models"] if m.get("enabled", True) and market in m.get("markets", ["IN", "US"])]
    models_by_id = {m["id"]: m for m in st["models"]}
    now_ts = int(st.get("now") or time.time())
    issues, symbols, per_model, last_ts = [], {}, {m["id"]: [] for m in models}, []
    for w in settings["watch"][market]:
        sym = w["sym"]
        bars = load_bars(d, market, date, final, now_ts, issues, sym)
        if not bars:
            continue
        o = bars[0]["o"]
        last_ts.append(bars[-1]["t"])
        symbols[sym] = {"open": round(o, 2), "last": round(bars[-1]["c"], 2),
                        "high": round(max(b["h"] for b in bars), 2), "low": round(min(b["l"] for b in bars), 2),
                        "chgPct": round((bars[-1]["c"] / o - 1) * 100, 2), "bars": len(bars),
                        "spark": [round(b["c"], 2) for b in bars]}
        ind = indicators(bars, models)
        for m in models:
            per_model[m["id"]] += simulate(m, sym, bars, ind, market, settings, news, models_by_id, final)

    goal = float(settings.get("goalPct", 4))
    out_models = {}
    for m in models:
        tr = per_model[m["id"]]
        done = [t for t in tr if t["status"] in ("closed", "open")]
        pnl = round(sum(t["pnl"] for t in done), 2)
        out_models[m["id"]] = {
            "name": m.get("name", m["id"]), "trades": tr, "pnl": pnl, "n": len(done),
            "wins": sum(1 for t in done if t["status"] == "closed" and t["pnl"] > 0),
            "losses": sum(1 for t in done if t["status"] == "closed" and t["pnl"] <= 0),
            "open": sum(1 for t in done if t["status"] == "open"),
            "goalHits": sum(1 for t in done if t["pnlPct"] >= goal),
        }
    last_t = max((b_last for b_last in last_ts), default=None)
    last_bar_end = tstr(last_t + BAR, market) if last_t else ""
    data = {
        "market": market, "date": date, "ccy": CCY[market], "final": final,
        "updatedAt": datetime.now(IST).isoformat(timespec="seconds"),
        "through": last_bar_end,
        "symbols": symbols, "models": out_models, "issues": issues,
        "capital": settings["capital"][market], "goalPct": goal,
    }
    ops = []
    if symbols:
        path = f"days/{market}-{date}"
        prev = st.get("dayDoc") or {}
        op = {"op": "set", "path": path, "data": data}
        if prev.get("version"):
            op["ifVersion"] = prev["version"]
        ops.append(op)

    c = CCY[market]
    ranked = sorted(out_models.items(), key=lambda kv: kv[1]["pnl"], reverse=True)
    total = round(sum(v["pnl"] for v in out_models.values()), 2)
    ntr = sum(v["n"] for v in out_models.values())
    summary = (f"{market} {date} through {data['through']}: {ntr} paper trades across {len(models)} models, "
               f"total {c}{total:+,.2f}" + (f"; best {ranked[0][1]['name']} {c}{ranked[0][1]['pnl']:+,.2f}" if ranked and ntr else "")
               + (f"; {len(issues)} data issue(s)" if issues else ""))
    push = None
    if final and symbols:
        hits = sum(v["goalHits"] for v in out_models.values())
        label = "India" if market == "IN" else "US"
        push = (f"{label} paper day {date}: {ntr} trades, total {c}{total:+,.0f}. "
                + (f"Best: {ranked[0][1]['name']} {c}{ranked[0][1]['pnl']:+,.0f}. " if ntr else "")
                + f"Trades reaching the {goal:g}% goal: {hits}.")
    if push is None and settings.get("pushMode") == "trades" and ntr and symbols:
        push = summary
    (d / "out.json").write_text(json.dumps({"ops": ops, "push": push, "summary": summary, "issues": issues}, indent=1))
    print(summary)
    for i in issues:
        print("ISSUE:", i)


def urls(d):
    st = json.loads((Path(d) / "state.json").read_text())
    buster = int(time.time())
    for w in st["settings"]["watch"][st["market"]]:
        print(w["sym"], f"https://query1.finance.yahoo.com/v8/finance/chart/{w['yahoo']}?interval=15m&range=1d&_={buster}")


if __name__ == "__main__":
    cmd = sys.argv[1] if len(sys.argv) > 1 else ""
    if cmd == "gate":
        print(json.dumps(gate()))
    elif cmd == "urls":
        urls(sys.argv[2])
    elif cmd == "run":
        run(sys.argv[2])
    else:
        sys.exit(__doc__)
