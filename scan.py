"""Movers scan: ranks every stock in the universe for 'in play' today. Writes data/scan.json.
score = |gap %| + |move since open %| scaled by relative volume. Pure arithmetic, no opinion."""
import json, datetime as dt
from pathlib import Path
from zoneinfo import ZoneInfo
import pandas as pd
TZ = {"IN": ZoneInfo("Asia/Kolkata"), "US": ZoneInfo("America/New_York")}

def features(df, tz):
    df = df.copy(); df["d"] = pd.to_datetime(df["t"], unit="s", utc=True).dt.tz_convert(tz).dt.date
    days = sorted(df["d"].unique())
    if len(days) < 2: return None
    g = {d: x for d, x in df.groupby("d")}
    today, prev = g[days[-1]], g[days[-2]]
    n = len(today)
    past = [g[d]["v"].iloc[:n].sum() for d in days[-11:-1] if len(g[d]) >= n]
    rvol = float(today["v"].sum() / (sum(past) / len(past))) if past and sum(past) > 0 else None
    o, c, pc = float(today["o"].iloc[0]), float(today["c"].iloc[-1]), float(prev["c"].iloc[-1])
    return {"date": str(days[-1]), "bars": n, "last": c, "gapPct": round((o / pc - 1) * 100, 2),
            "movePct": round((c / o - 1) * 100, 2), "dayPct": round((c / pc - 1) * 100, 2),
            "rangePct": round((today["h"].max() / today["l"].min() - 1) * 100, 2), "rvol": None if rvol is None else round(rvol, 2),
            "turnoverCr": round(float((today["c"] * today["v"]).sum()) / 1e7, 1)}

def main():
    out = {"at": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")}
    for m in ("IN", "US"):
        rows = []
        for p in sorted(Path(f"data/{m}").glob("*.csv")):
            try:
                f = features(pd.read_csv(p), TZ[m])
            except Exception:
                f = None
            if f:
                f["sym"] = p.stem
                f["score"] = round((abs(f["gapPct"]) + abs(f["movePct"])) * min(f["rvol"] or 1, 5), 2)
                rows.append(f)
        latest = max((r["date"] for r in rows), default=None)
        rows = sorted([r for r in rows if r["date"] == latest], key=lambda r: -r["score"])
        out[m] = {"date": latest, "top": rows[:15], "count": len(rows)}
    Path("data/scan.json").write_text(json.dumps(out, indent=1))
    print("scan", {m: [r["sym"] for r in out[m]["top"][:5]] for m in ("IN", "US")})

if __name__ == "__main__":
    main()
