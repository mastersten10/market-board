"""Fetches market data and writes data.json (run by GitHub Actions)."""
import json
from datetime import datetime, timezone, timedelta
import yfinance as yf

TICKERS = {
    "nifty": "^NSEI", "vixlvl": "^INDIAVIX",
    "spx": "^GSPC", "ndq": "^IXIC",
    "nikkei": "^N225", "hsi": "^HSI", "kospi": "^KS11",
    "inr": "INR=X", "dxy": "DX-Y.NYB", "y10": "^TNX",
    "oil": "BZ=F", "gold": "GC=F",
}

def last_two(symbol):
    h = yf.Ticker(symbol).history(period="10d")["Close"].dropna()
    if len(h) < 2:
        raise ValueError("not enough data")
    return float(h.iloc[-1]), float(h.iloc[-2])

def pct(symbol):
    a, b = last_two(symbol)
    return round((a - b) / b * 100, 2)

raw, missing = {}, []
for key, sym in TICKERS.items():
    try:
        if key == "nifty":
            raw[key] = round(last_two(sym)[0], 2)
        elif key == "vixlvl":
            raw[key] = round(last_two(sym)[0], 2)
            raw["vix"] = pct(sym)
        elif key == "y10":
            a, b = last_two(sym)
            if a > 20:  # some feeds quote yield x10
                a, b = a / 10, b / 10
            raw[key] = round((a - b) * 100, 1)  # basis points
        else:
            raw[key] = pct(sym)
    except Exception as e:
        missing.append(key)
        print("Failed:", key, sym, e)

asia = [raw[k] for k in ("nikkei", "hsi", "kospi") if k in raw]
values = {k: raw[k] for k in ("spx", "ndq", "inr", "dxy", "y10", "vix", "oil", "gold") if k in raw}
if asia:
    values["asia"] = round(sum(asia) / len(asia), 2)

ist = timezone(timedelta(hours=5, minutes=30))
out = {
    "updated": datetime.now(ist).strftime("%d %b %Y, %I:%M %p IST"),
    "nifty_close": raw.get("nifty"),
    "vix_level": raw.get("vixlvl"),
    "values": values,
    "missing": missing,
}
with open("data.json", "w") as f:
    json.dump(out, f, indent=2)
print(json.dumps(out, indent=2))
