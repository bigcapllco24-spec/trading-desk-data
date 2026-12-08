"""Swing paper engine (multi-day holds, long only, delivery). Same rules as lab.py's swing models.

    python3 -I swing.py run DIR REPO        reads DIR/state.json, writes DIR/out.json
    python3 -I swing.py replay DIR REPO N   rebuilds the book by replaying the last N trading days

state.json: {"market", "date", "models": [{id, name, type: "swing", params: {rule, ...}}], "book": <swing/<MKT> doc data or null>,
             "bookVersion": n|null, "capital": per-position amount}
Daily bars come from REPO/data/<MKT>/daily; if today's daily bar isn't collected yet it is built from today's 15-minute bars.
Signals use a day's close; entries fill at the next day's open; stops/targets are checked against each day's high/low.
Paper only. Places no orders.
"""
import csv, json, sys
from collections import defaultdict
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

TZ = {"IN": ZoneInfo("Asia/Kolkata"), "US": ZoneInfo("America/New_York")}
COST = {"IN": 0.25, "US": 0.2}           # % round trip (delivery STT + charges / fees + spread)
CCY = {"IN": "₹", "US": "$"}
MAX_POS = 5                              # per model


def sma(x, n, i):
    return sum(x[i - n + 1:i + 1]) / n if i >= n - 1 else None


def load(repo, mkt, today):
    out = {}
    d = Path(repo) / "data" / mkt / "daily"
    for p in sorted(d.glob("*.csv")):
        b = []
        for r in csv.DictReader(p.open()):
            try:
                b.append({"d": r["t"], "o": float(r["o"]), "h": float(r["h"]), "l": float(r["l"]), "c": float(r["c"]), "v": float(r["v"])})
            except (ValueError, KeyError):
                pass
        b = [x for x in b if x["d"] <= today]
        if b and b[-1]["d"] < today:   # build today's bar from 15-minute data if the daily file hasn't caught up
            q = Path(repo) / "data" / mkt / f"{p.stem}.csv"
            if q.exists():
                bars = []
                for r in csv.DictReader(q.open()):
                    dt_ = datetime.fromtimestamp(int(r["t"]), TZ[mkt])
                    if dt_.date().isoformat() == today:
                        bars.append(r)
                if len(bars) >= 20:
                    b.append({"d": today, "o": float(bars[0]["o"]), "h": max(float(x["h"]) for x in bars),
                              "l": min(float(x["l"]) for x in bars), "c": float(bars[-1]["c"]), "v": sum(float(x["v"]) for x in bars)})
        if len(b) >= 12:
            out[p.stem] = b
    return out


def feats(b, i):
    c, v = [x["c"] for x in b], [x["v"] for x in b]
    tr = [b[0]["h"] - b[0]["l"]] + [max(b[k]["h"] - b[k]["l"], abs(b[k]["h"] - b[k - 1]["c"]), abs(b[k]["l"] - b[k - 1]["c"])) for k in range(1, i + 1)]
    n = min(14, len(tr)); atr = sum(tr[-n:]) / n
    pv = v[max(0, i - 20):i]; av = sum(pv) / len(pv) if pv else 0
    rng = b[i]["h"] - b[i]["l"]
    return {"atrp": atr / c[i] * 100, "rv": v[i] / av if av else 0, "ret": (c[i] / c[i - 1] - 1) * 100,
            "gap": (b[i]["o"] / c[i - 1] - 1) * 100, "cp": (c[i] - b[i]["l"]) / rng if rng else 0.5,
            "r20": (c[i] / c[i - 20] - 1) * 100 if i >= 20 else None, "hi20": max(c[max(0, i - 20):i + 1]),
            "s5": sma(c, 5, i), "s100": sma(c, 100, i)}


def signal(rule, p, b, i):
    if i < 8:
        return None
    f = feats(b, i)
    c = b[i]["c"]
    if rule == "gap_follow":
        ok = f["gap"] >= p["gap"] and f["rv"] >= p["rv"] and f["cp"] >= p["cp"] and f["ret"] > 0
    elif rule == "rebound":
        ok = f["ret"] <= -p["drop"] and f["rv"] >= p["rv"] and (not p.get("trend") or (f["s100"] and b[i - 1]["c"] > f["s100"]))
    elif rule == "momentum":
        ok = f["r20"] is not None and f["r20"] >= p["r20"] and c >= 0.97 * f["hi20"] and f["rv"] >= p["rv"]
    else:
        ok = False
    return f if ok else None


def step(book, data, models, mkt, day, cap, journal):
    """Advance the book by one trading day `day`."""
    by_model = {m["id"]: m for m in models}
    events = []
    # 1. fill pending entries at today's open
    still = []
    for pe in book["pending"]:
        b = data.get(pe["s"])
        i = next((k for k, x in enumerate(b or []) if x["d"] == day), None)
        if i is None:
            still.append(pe); continue
        e = b[i]["o"] * 1.0005
        qty = int(cap // e) if mkt == "IN" else round(cap / e, 4)
        if qty <= 0:
            continue
        pos = {"m": pe["m"], "s": pe["s"], "sig": pe["sig"], "in": day, "e": round(e, 2), "qty": qty,
               "stop": round(e * (1 - pe["slp"] / 100), 2), "tgt": round(e * (1 + pe["tpp"] / 100), 2) if pe["tpp"] else None,
               "hold": pe["hold"], "days": 0, "why": pe["why"]}
        book["open"].append(pos)
        events.append(f"BUY {pos['s']} @ {pos['e']} ({by_model.get(pos['m'], {}).get('name', pos['m'])})")
    book["pending"] = still
    # 2. manage open positions with today's bar
    keep = []
    for pos in book["open"]:
        b = data.get(pos["s"])
        i = next((k for k, x in enumerate(b or []) if x["d"] == day), None)
        if i is None:
            keep.append(pos); continue
        x = b[i]
        pos["days"] += 1
        m = by_model.get(pos["m"], {"params": {}})
        px = why = None
        if x["l"] <= pos["stop"]:
            px, why = min(pos["stop"], x["o"]), "stop"
        elif pos["tgt"] and x["h"] >= pos["tgt"]:
            px, why = max(pos["tgt"], x["o"]), "target"
        elif pos["days"] >= pos["hold"]:
            px, why = x["c"], "time"
        if m["params"].get("trail_atr") and px is None:
            f = feats(b, i)
            pos["stop"] = round(max(pos["stop"], x["c"] * (1 - m["params"]["trail_atr"] * f["atrp"] / 100)), 2)
        pos["last"] = x["c"]
        if px is not None:
            pnl_pct = (px / pos["e"] - 1) * 100 - COST[mkt]
            pnl = round(pnl_pct / 100 * pos["e"] * pos["qty"], 2)
            journal.append({**{k: pos[k] for k in ("m", "s", "sig", "in", "e", "qty", "days")}, "out": day, "x": round(px, 2),
                            "pct": round(pnl_pct, 2), "pnl": pnl, "exit": why})
            events.append(f"SELL {pos['s']} {pnl_pct:+.1f}% ({why})")
        else:
            keep.append(pos)
    book["open"] = keep
    # 3. new signals on today's close -> pending for tomorrow's open
    for m in models:
        p = m["params"]; rule = p["rule"]
        held = {q["s"] for q in book["open"] if q["m"] == m["id"]} | {q["s"] for q in book["pending"] if q["m"] == m["id"]}
        room = MAX_POS - len(held)
        if room <= 0:
            continue
        cands = []
        for s, b in data.items():
            if s in held or b[-1]["d"] != day and not any(x["d"] == day for x in b):
                continue
            i = next((k for k, x in enumerate(b) if x["d"] == day), None)
            if i is None:
                continue
            f = signal(rule, p, b, i)
            if f:
                cands.append((f["rv"], s, f))
        for rv, s, f in sorted(cands, reverse=True)[:room]:
            book["pending"].append({"m": m["id"], "s": s, "sig": day, "slp": round(p.get("sl_atr", 2) * f["atrp"], 2),
                                    "tpp": round(p.get("tp_atr", 0) * f["atrp"], 2), "hold": p["hold"],
                                    "why": f"{rule}: day {f['ret']:+.1f}%, gap {f['gap']:+.1f}%, volume {rv:.1f}x"})
    # 4. mark the day
    openpnl = sum((q.get("last", q["e"]) / q["e"] - 1) * q["e"] * q["qty"] for q in book["open"])
    book["curve"].append({"d": day, "realized": round(sum(j["pnl"] for j in journal), 2), "open": round(openpnl, 2)})
    return events


def empty():
    return {"open": [], "pending": [], "closed": [], "curve": []}


def finish(book, journal, mkt):
    book["closed"] = (book.get("closed", []) + journal)[-300:]
    book["curve"] = book["curve"][-250:]
    stats = defaultdict(lambda: {"n": 0, "pnl": 0.0, "wins": 0})
    for j in book["closed"]:
        s = stats[j["m"]]; s["n"] += 1; s["pnl"] = round(s["pnl"] + j["pnl"], 2); s["wins"] += j["pnl"] > 0
    book["stats"] = dict(stats)
    book["ccy"] = CCY[mkt]
    return book


def main():
    cmd, d, repo = sys.argv[1], Path(sys.argv[2]), Path(sys.argv[3])
    st = json.loads((d / "state.json").read_text())
    mkt, today = st["market"], st["date"]
    models = [m for m in st["models"] if m.get("enabled", True) and m.get("type") == "swing" and mkt in m.get("markets", [mkt])]
    cap = float(st.get("capital", 5000 if mkt == "IN" else 50))
    data = load(repo, mkt, today)
    journal, events = [], []
    if cmd == "replay":
        n = int(sys.argv[4]) if len(sys.argv) > 4 else 20
        days = sorted({x["d"] for b in data.values() for x in b if x["d"] <= today})[-n:]
        book = empty()
        for day in days:
            events = step(book, data, models, mkt, day, cap, journal)
        book["replayFrom"] = days[0]
    else:
        book = st.get("book") or empty()
        if book.get("asof") == today:
            print("already up to date for", today); (d / "out.json").write_text(json.dumps({"ops": [], "push": None, "summary": "swing: no change"})); return
        if not any(b[-1]["d"] == today for b in data.values()):
            msg = f"swing {mkt}: no price data for {today} yet"
            print(msg); (d / "out.json").write_text(json.dumps({"ops": [], "push": None, "summary": msg})); return
        events = step(book, data, models, mkt, today, cap, journal)
    book["asof"] = today
    book["updatedAt"] = datetime.now(TZ["IN"]).isoformat(timespec="seconds")
    book = finish(book, journal, mkt)
    op = {"op": "set", "path": f"swing/{mkt}", "data": book}
    if st.get("bookVersion"):
        op["ifVersion"] = st["bookVersion"]
    c = CCY[mkt]
    real = sum(j["pnl"] for j in journal)
    summary = f"swing {mkt} {today}: {len(book['open'])} open, {len(book['pending'])} buying next open, {len(journal)} closed {'in replay' if cmd == 'replay' else 'today'} ({c}{real:+,.0f})"
    push = ("Swing " + ("India" if mkt == "IN" else "US") + ": " + "; ".join(events[:4])) if events and cmd == "run" else None
    (d / "out.json").write_text(json.dumps({"ops": [op], "push": push, "summary": summary, "events": events}))
    print(summary)
    for e in events:
        print("  ", e)


if __name__ == "__main__":
    main()
