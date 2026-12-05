"""Replays the last N trading days through the paper engine exactly as the agents would have run them
(prep + run, Rs 5,000 per trade, every model switched on) and adds the day docs to backtest.json."""
import json, sys, tempfile, datetime as dt, subprocess
from pathlib import Path
from zoneinfo import ZoneInfo
N = int(sys.argv[1]) if len(sys.argv) > 1 else 5
bt = json.loads(Path("backtest.json").read_text())
models = json.loads(Path("models.json").read_text())
for m in models: m["enabled"] = True
days = sorted({d["d"] for d in bt["models"][0]["daily"]})[-N:]
settings = {"watch": {"IN": [{"sym": s, "yahoo": s} for s in ["HDFCBANK", "TMPV", "TMCV", "NSDL"]], "US": []}, "capital": {"IN": 5000, "US": 50}, "goalPct": 4,
            "costs": {"IN": {"roundTripPct": 0.11, "slipPct": 0.05}, "US": {"roundTripPct": 0.2, "slipPct": 0.05}}}
out = []
for d in days:
    y, mo, da = map(int, d.split("-"))
    with tempfile.TemporaryDirectory() as t:
        st = {"market": "IN", "date": d, "final": True, "now": int(dt.datetime(y, mo, da, 16, 10, tzinfo=ZoneInfo("Asia/Kolkata")).timestamp()),
              "settings": settings, "models": models, "news": {}, "dayDoc": {}}
        Path(t, "state.json").write_text(json.dumps(st))
        subprocess.run([sys.executable, "-I", "engine.py", "prep", t, "."], check=True, capture_output=True)
        r = subprocess.run([sys.executable, "-I", "engine.py", "run", t], check=True, capture_output=True, text=True)
        doc = json.loads(Path(t, "out.json").read_text())["ops"][0]["data"]
        doc["replay"] = True; doc["updatedAt"] = d + "T16:10:00+05:30"
        out.append(doc); print(r.stdout.strip().splitlines()[0])
bt["replay"] = out
Path("backtest.json").write_text(json.dumps(bt, separators=(",", ":")))
tot = {}
for doc in out:
    for k, m in doc["models"].items(): tot[k] = round(tot.get(k, 0) + m["pnl"], 2)
print(tot, len(json.dumps(bt)))
