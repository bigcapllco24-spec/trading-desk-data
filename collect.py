"""Free price collector (runs in GitHub Actions). Yahoo 15-minute bars -> data/<MKT>/<SYM>.csv
    python collect.py history   # last 60 days (first run / weekly refresh)
    python collect.py intraday  # last 5 days merged in, plus scan.json (today's movers)
"""
import json, sys, time
from pathlib import Path
import pandas as pd
import yfinance as yf

mode = sys.argv[1] if len(sys.argv) > 1 else "intraday"
if mode == "daily":
    import daily; daily.main(); raise SystemExit
U = json.loads(Path("universe.json").read_text())
period = "60d" if mode == "history" else "5d"
log = {"mode": mode, "at": pd.Timestamp.utcnow().isoformat(), "ok": {}, "failed": {}}

def ysym(m, s):
    return s if m == "US" else s + (".BO" if s in U.get("IN_BSE", []) else ".NS")

for m in ("IN", "US"):
    Path(f"data/{m}").mkdir(parents=True, exist_ok=True)
    syms = U[m]
    for i in range(0, len(syms), 25):
        chunk = syms[i:i + 25]
        try:
            df = yf.download([ysym(m, s) for s in chunk], period=period, interval="15m", group_by="ticker",
                             auto_adjust=False, progress=False, threads=True)
        except Exception as e:
            for s in chunk: log["failed"][s] = str(e)[:80]
            continue
        for s in chunk:
            try:
                d = df[ysym(m, s)].dropna(subset=["Open", "High", "Low", "Close"])
                if d.empty: raise ValueError("no rows")
                out = pd.DataFrame({"t": d.index.tz_convert("UTC").as_unit("s").astype("int64"),
                                    "o": d["Open"].round(2).values, "h": d["High"].round(2).values, "l": d["Low"].round(2).values,
                                    "c": d["Close"].round(2).values, "v": d["Volume"].fillna(0).astype("int64").values})
                p = Path(f"data/{m}/{s}.csv")
                if p.exists():
                    out = pd.concat([pd.read_csv(p), out]).drop_duplicates("t", keep="last")
                out = out.sort_values("t")
                out = out[out["t"] >= out["t"].max() - 62 * 86400]
                out.to_csv(p, index=False)
                log["ok"][s] = len(out)
            except Exception as e:
                log["failed"][s] = str(e)[:80]
        time.sleep(1)
Path("data/collect_log.json").write_text(json.dumps(log, indent=1))
print(mode, "ok", len(log["ok"]), "failed", list(log["failed"]))
import scan; scan.main()
