"""Daily bars (2 years) for swing models -> data/<MKT>/daily/<SYM>.csv (t = date, o h l c v)."""
import json, time
from pathlib import Path
import pandas as pd
import yfinance as yf

def main():
    U = json.loads(Path("universe.json").read_text())
    log = {"ok": 0, "failed": []}
    for m in ("IN", "US"):
        out = Path(f"data/{m}/daily"); out.mkdir(parents=True, exist_ok=True)
        ys = lambda s: s if m == "US" else s + (".BO" if s in U.get("IN_BSE", []) else ".NS")
        syms = U[m]
        for i in range(0, len(syms), 40):
            chunk = syms[i:i + 40]
            try:
                df = yf.download([ys(s) for s in chunk], period="2y", interval="1d", group_by="ticker", auto_adjust=True, progress=False, threads=True)
            except Exception:
                log["failed"] += chunk; continue
            for s in chunk:
                try:
                    d = df[ys(s)].dropna(subset=["Open", "High", "Low", "Close"])
                    if d.empty: raise ValueError
                    pd.DataFrame({"t": d.index.strftime("%Y-%m-%d"), "o": d["Open"].round(2).values, "h": d["High"].round(2).values,
                                  "l": d["Low"].round(2).values, "c": d["Close"].round(2).values,
                                  "v": d["Volume"].fillna(0).astype("int64").values}).to_csv(out / f"{s}.csv", index=False)
                    log["ok"] += 1
                except Exception:
                    log["failed"].append(s)
            time.sleep(1)
    Path("data/daily_log.json").write_text(json.dumps(log))
    print("daily ok", log["ok"], "failed", log["failed"])
