"""Fetches market data and writes data.json (run by GitHub Actions)."""
import json
from datetime import datetime, timezone, timedelta
import yfinance as yf
import requests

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

# ---------- Nifty option chain from NSE (nearest expiry) ----------
NSE = "https://www.nseindia.com"
HDRS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                  "(KHTML, like Gecko) Chrome/124.0 Safari/537.36",
    "Accept": "application/json, text/plain, */*",
    "Accept-Language": "en-US,en;q=0.9",
    "Referer": NSE + "/option-chain",
}

def nse_chain():
    s = requests.Session()
    s.headers.update(HDRS)
    s.get(NSE + "/option-chain", timeout=15)          # picks up the cookies NSE needs
    try:                                               # current API (needs an expiry)
        info = s.get(NSE + "/api/option-chain-contract-info?symbol=NIFTY", timeout=15).json()
        expiry = info["expiryDates"][0]
        j = s.get(NSE + "/api/option-chain-v3",
                  params={"type": "Indices", "symbol": "NIFTY", "expiry": expiry}, timeout=15).json()
    except Exception:                                  # older API, as a fallback
        j = s.get(NSE + "/api/option-chain-indices?symbol=NIFTY", timeout=15).json()
        expiry = j["records"]["expiryDates"][0]
    rec = j["records"]
    spot = float(rec.get("underlyingValue") or 0)
    rows = []
    for d in rec["data"]:
        if d.get("expiryDate", d.get("expiryDates", expiry)) != expiry:
            continue
        ce, pe = d.get("CE") or {}, d.get("PE") or {}
        rows.append({
            "strike": d["strikePrice"],
            "ceOI": ce.get("openInterest", 0), "ceChg": ce.get("changeinOpenInterest", 0),
            "ceLTP": ce.get("lastPrice", 0), "ceIV": ce.get("impliedVolatility", 0),
            "peOI": pe.get("openInterest", 0), "peChg": pe.get("changeinOpenInterest", 0),
            "peLTP": pe.get("lastPrice", 0), "peIV": pe.get("impliedVolatility", 0),
        })
    if not rows:
        raise ValueError("empty chain")
    rows.sort(key=lambda r: r["strike"])
    if spot:                                           # keep 30 strikes either side of spot
        i = min(range(len(rows)), key=lambda k: abs(rows[k]["strike"] - spot))
        rows = rows[max(0, i - 30): i + 31]
    return {"expiry": expiry, "spot": spot, "rows": rows}

oc = None
try:
    oc = nse_chain()
except Exception as e:
    missing.append("option chain")
    print("Failed: option chain", e)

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
    "oc": oc,
}
with open("data.json", "w") as f:
    json.dump(out, f, indent=2)
print(json.dumps(out, indent=2))
