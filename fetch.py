"""Fetches market cues, OHLCV technicals (EMA, RSI, MACD, ADX, ATR, BB, Supertrend, Volume)
and enriched Nifty option chain from NSE, writing data.json (run by GitHub Actions).
"""
import json
import math
from datetime import datetime, timezone, timedelta
import requests
import yfinance as yf

IST = timezone(timedelta(hours=5, minutes=30))
NIFTY_LOT_SIZE = 65  # NSE circular NSE/FAOP/70616 (effective Jan 2026 series onwards)

TICKERS = {
    "nifty": "^NSEI",
    "banknifty": "^NSEBANK",
    "vixlvl": "^INDIAVIX",
    "spx": "^GSPC",
    "ndq": "^IXIC",
    "nikkei": "^N225",
    "hsi": "^HSI",
    "kospi": "^KS11",
    "inr": "INR=X",
    "dxy": "DX-Y.NYB",
    "y10": "^TNX",
    "oil": "BZ=F",
    "gold": "GC=F",
}


def rnum(x, d=2):
    if x is None:
        return None
    try:
        v = float(x)
        if not math.isfinite(v):
            return None
        return round(v, d)
    except (TypeError, ValueError):
        return None


def last_two(symbol):
    h = yf.Ticker(symbol).history(period="10d")["Close"].dropna()
    if len(h) < 2:
        raise ValueError("not enough data")
    return float(h.iloc[-1]), float(h.iloc[-2])


def pct(symbol):
    a, b = last_two(symbol)
    return round((a - b) / b * 100, 2)


# ---------- Pure-Python technical indicator helpers ----------
def calc_ema_series(values, period):
    out = [None] * len(values)
    if len(values) < period or period <= 0:
        return out
    k = 2.0 / (period + 1.0)
    seed = sum(values[:period]) / period
    out[period - 1] = seed
    prev = seed
    for i in range(period, len(values)):
        prev = values[i] * k + prev * (1.0 - k)
        out[i] = prev
    return out


def calc_rsi_series(closes, period=14):
    """Wilder's smoothed RSI (matches TradingView)."""
    n = len(closes)
    out = [None] * n
    if n <= period:
        return out
    gains = [0.0] * n
    losses = [0.0] * n
    for i in range(1, n):
        diff = closes[i] - closes[i - 1]
        gains[i] = diff if diff > 0 else 0.0
        losses[i] = -diff if diff < 0 else 0.0
    avg_gain = sum(gains[1:period + 1]) / period
    avg_loss = sum(losses[1:period + 1]) / period
    out[period] = 100.0 if avg_loss == 0 else 100.0 - (100.0 / (1.0 + avg_gain / avg_loss))
    for i in range(period + 1, n):
        avg_gain = (avg_gain * (period - 1) + gains[i]) / period
        avg_loss = (avg_loss * (period - 1) + losses[i]) / period
        out[i] = 100.0 if avg_loss == 0 else 100.0 - (100.0 / (1.0 + avg_gain / avg_loss))
    return out


def calc_macd(closes, fast=12, slow=26, signal=9):
    ema_f = calc_ema_series(closes, fast)
    ema_s = calc_ema_series(closes, slow)
    macd_line = [
        (ema_f[i] - ema_s[i]) if (ema_f[i] is not None and ema_s[i] is not None) else None
        for i in range(len(closes))
    ]
    valid = [x for x in macd_line if x is not None]
    if len(valid) < signal:
        return None
    sig_valid = calc_ema_series(valid, signal)
    if sig_valid[-1] is None or sig_valid[-2] is None:
        return None
    line_now, line_prev = valid[-1], valid[-2]
    sig_now, sig_prev = sig_valid[-1], sig_valid[-2]
    hist_now, hist_prev = line_now - sig_now, line_prev - sig_prev
    cross = "none"
    if line_prev <= sig_prev and line_now > sig_now:
        cross = "bullish_cross"
    elif line_prev >= sig_prev and line_now < sig_now:
        cross = "bearish_cross"
    return {
        "line": rnum(line_now, 2),
        "signal": rnum(sig_now, 2),
        "hist": rnum(hist_now, 2),
        "hist_prev": rnum(hist_prev, 2),
        "cross": cross,
        "bias": "bull" if line_now > sig_now else "bear",
    }


def calc_atr_series(highs, lows, closes, period=14):
    """Wilder's ATR."""
    n = len(closes)
    out = [None] * n
    if n <= period:
        return out
    tr = [0.0] * n
    tr[0] = highs[0] - lows[0]
    for i in range(1, n):
        tr[i] = max(
            highs[i] - lows[i],
            abs(highs[i] - closes[i - 1]),
            abs(lows[i] - closes[i - 1]),
        )
    atr = sum(tr[1:period + 1]) / period
    out[period] = atr
    for i in range(period + 1, n):
        atr = (atr * (period - 1) + tr[i]) / period
        out[i] = atr
    return out


def calc_adx(highs, lows, closes, period=14):
    """Wilder's ADX, +DI, -DI."""
    n = len(closes)
    if n <= period * 2:
        return None
    tr = [0.0] * n
    pdm = [0.0] * n
    ndm = [0.0] * n
    for i in range(1, n):
        up = highs[i] - highs[i - 1]
        dn = lows[i - 1] - lows[i]
        pdm[i] = up if (up > dn and up > 0) else 0.0
        ndm[i] = dn if (dn > up and dn > 0) else 0.0
        tr[i] = max(
            highs[i] - lows[i],
            abs(highs[i] - closes[i - 1]),
            abs(lows[i] - closes[i - 1]),
        )
    atr = sum(tr[1:period + 1])
    p_sum = sum(pdm[1:period + 1])
    n_sum = sum(ndm[1:period + 1])
    dx_list = []
    pdi = ndi = 0.0
    for i in range(period + 1, n):
        atr = atr - (atr / period) + tr[i]
        p_sum = p_sum - (p_sum / period) + pdm[i]
        n_sum = n_sum - (n_sum / period) + ndm[i]
        pdi = 100.0 * p_sum / atr if atr > 0 else 0.0
        ndi = 100.0 * n_sum / atr if atr > 0 else 0.0
        dx = 100.0 * abs(pdi - ndi) / (pdi + ndi) if (pdi + ndi) > 0 else 0.0
        dx_list.append(dx)
    if len(dx_list) < period:
        return None
    adx = sum(dx_list[:period]) / period
    for dx in dx_list[period:]:
        adx = (adx * (period - 1) + dx) / period
    return {
        "adx": rnum(adx, 1),
        "plus_di": rnum(pdi, 1),
        "minus_di": rnum(ndi, 1),
    }


def calc_bollinger(closes, period=20, mult=2.0):
    if len(closes) < period:
        return None
    window = closes[-period:]
    mid = sum(window) / period
    var = sum((x - mid) ** 2 for x in window) / period
    sd = math.sqrt(var)
    upper = mid + mult * sd
    lower = mid - mult * sd
    bw = (upper - lower) / mid * 100.0 if mid else 0.0
    pct_b = (closes[-1] - lower) / (upper - lower) if upper != lower else 0.5
    return {
        "upper": rnum(upper, 2),
        "mid": rnum(mid, 2),
        "lower": rnum(lower, 2),
        "bandwidth_pct": rnum(bw, 2),
        "pct_b": rnum(pct_b, 2),
    }


def calc_supertrend(highs, lows, closes, period=10, mult=3.0):
    n = len(closes)
    atr = calc_atr_series(highs, lows, closes, period)
    if n <= period + 2:
        return None
    final_upper = [None] * n
    final_lower = [None] * n
    trend = [1] * n
    start = period
    for i in range(start, n):
        if atr[i] is None:
            continue
        hl2 = (highs[i] + lows[i]) / 2.0
        bu = hl2 + mult * atr[i]
        bl = hl2 - mult * atr[i]
        if i == start or final_upper[i - 1] is None:
            final_upper[i] = bu
            final_lower[i] = bl
            trend[i] = 1 if closes[i] >= bl else -1
            continue
        final_upper[i] = bu if (bu < final_upper[i - 1] or closes[i - 1] > final_upper[i - 1]) else final_upper[i - 1]
        final_lower[i] = bl if (bl > final_lower[i - 1] or closes[i - 1] < final_lower[i - 1]) else final_lower[i - 1]
        if trend[i - 1] == 1:
            trend[i] = -1 if closes[i] < final_lower[i] else 1
        else:
            trend[i] = 1 if closes[i] > final_upper[i] else -1
    direction = "bull" if trend[-1] == 1 else "bear"
    level = final_lower[-1] if direction == "bull" else final_upper[-1]
    return {"dir": direction, "level": rnum(level, 2)}


def calc_volume_stats(volumes, closes, source):
    if not volumes or not any(v and v > 0 for v in volumes):
        return None
    # Use last bar with positive volume (skip trailing zero bar if market just opened)
    idx = len(volumes) - 1
    if volumes[idx] <= 0 and idx > 0 and volumes[idx - 1] > 0:
        idx -= 1
    valid_prev = [v for v in volumes[max(0, idx - 20):idx] if v and v > 0]
    last_v = float(volumes[idx])
    avg20 = (sum(valid_prev) / len(valid_prev)) if valid_prev else None
    rvol = (last_v / avg20) if (avg20 and avg20 > 0) else None
    # OBV over last 15 bars
    obv = 0.0
    obv_series = [0.0]
    for i in range(1, len(closes)):
        if closes[i] > closes[i - 1]:
            obv += volumes[i]
        elif closes[i] < closes[i - 1]:
            obv -= volumes[i]
        obv_series.append(obv)
    obv_trend = "flat"
    if len(obv_series) >= 10:
        recent = obv_series[-1] - obv_series[-10]
        if recent > 0:
            obv_trend = "rising"
        elif recent < 0:
            obv_trend = "falling"
    return {
        "source": source,
        "last": int(round(last_v)),
        "avg20": int(round(avg20)) if avg20 else None,
        "rvol": rnum(rvol, 2),
        "obv_trend": obv_trend,
    }


def ema_alignment(price, e9, e20, e50, e200):
    pts = 0
    checks = []
    if e9 is not None:
        checks.append(price > e9)
    if e9 is not None and e20 is not None:
        checks.append(e9 > e20)
    if e20 is not None and e50 is not None:
        checks.append(e20 > e50)
    if e50 is not None and e200 is not None:
        checks.append(e50 > e200)
    if not checks:
        return "Mixed"
    pts = sum(1 for c in checks if c)
    if pts == len(checks):
        return "Strong Bullish"
    if pts >= len(checks) - 1 and (e20 is None or price >= e20):
        return "Bullish"
    if pts == 0:
        return "Strong Bearish"
    if pts <= 1 and (e20 is None or price <= e20):
        return "Bearish"
    return "Mixed"


def df_to_series(df, fmt_time):
    opens, highs, lows, closes, vols, times = [], [], [], [], [], []
    for ts, row in df.iterrows():
        c = row.get("Close")
        if c is None or (isinstance(c, float) and not math.isfinite(c)):
            continue
        t_obj = ts.to_pydatetime()
        if t_obj.tzinfo is None:
            t_obj = t_obj.replace(tzinfo=IST)
        else:
            t_obj = t_obj.astimezone(IST)
        times.append(t_obj.strftime(fmt_time))
        opens.append(float(row.get("Open", c)))
        highs.append(float(row.get("High", c)))
        lows.append(float(row.get("Low", c)))
        closes.append(float(c))
        v = row.get("Volume", 0)
        vols.append(float(v) if (v is not None and math.isfinite(float(v)) and float(v) > 0) else 0.0)
    return times, opens, highs, lows, closes, vols


def build_tf_summary(df, fmt_time, keep_bars=90, volume_proxy_symbol=None, source_label="^NSEI"):
    if df is None or len(df) < 30:
        return None
    times, opens, highs, lows, closes, vols = df_to_series(df, fmt_time)
    if len(closes) < 30:
        return None

    vol_source = source_label
    vol_for_bars = list(vols)
    # ^NSEI frequently returns 0 volume from Yahoo Finance; enrich with NIFTYBEES.NS proxy when needed
    if not any(v > 0 for v in vols[-20:]) and volume_proxy_symbol:
        try:
            pdf = yf.Ticker(volume_proxy_symbol).history(
                period="1y" if fmt_time == "%Y-%m-%d" else "1mo",
                interval="1d" if fmt_time == "%Y-%m-%d" else "60m",
            )
            if pdf is not None and len(pdf) > 0:
                pt, _, _, _, pc, pv = df_to_series(pdf, fmt_time)
                pmap = dict(zip(pt, pv))
                mapped = [pmap.get(t, 0.0) for t in times]
                if any(v > 0 for v in mapped[-20:]):
                    vol_for_bars = mapped
                    vol_source = f"{volume_proxy_symbol} (volume proxy)"
                    proxy_closes = pc
                    proxy_vols = pv
                else:
                    proxy_closes = proxy_vols = None
            else:
                proxy_closes = proxy_vols = None
        except Exception as e:
            print("Volume proxy failed:", volume_proxy_symbol, e)
            proxy_closes = proxy_vols = None
    else:
        proxy_closes = proxy_vols = None

    e9 = calc_ema_series(closes, 9)
    e20 = calc_ema_series(closes, 20)
    e50 = calc_ema_series(closes, 50)
    e200 = calc_ema_series(closes, 200)
    rsi = calc_rsi_series(closes, 14)
    atr = calc_atr_series(highs, lows, closes, 14)
    macd = calc_macd(closes)
    adx = calc_adx(highs, lows, closes, 14)
    bb = calc_bollinger(closes, 20, 2.0)
    st = calc_supertrend(highs, lows, closes, 10, 3.0)

    if proxy_vols is not None and proxy_closes is not None:
        vol_stats = calc_volume_stats(proxy_vols, proxy_closes, vol_source)
    else:
        vol_stats = calc_volume_stats(vol_for_bars, closes, vol_source)

    price = closes[-1]
    prev_c = closes[-2]
    chg_pct = ((price - prev_c) / prev_c * 100.0) if prev_c else 0.0
    atr_last = atr[-1]
    swing_hi = max(highs[-20:]) if len(highs) >= 20 else max(highs)
    swing_lo = min(lows[-20:]) if len(lows) >= 20 else min(lows)

    start = max(0, len(closes) - keep_bars)
    bars = []
    for i in range(start, len(closes)):
        bars.append({
            "t": times[i],
            "o": rnum(opens[i], 2),
            "h": rnum(highs[i], 2),
            "l": rnum(lows[i], 2),
            "c": rnum(closes[i], 2),
            "v": int(round(vol_for_bars[i])) if vol_for_bars[i] > 0 else 0,
            "e9": rnum(e9[i], 2),
            "e20": rnum(e20[i], 2),
            "e50": rnum(e50[i], 2),
            "e200": rnum(e200[i], 2),
            "rsi": rnum(rsi[i], 1),
        })

    return {
        "source": source_label,
        "vol_source": vol_source,
        "as_of": times[-1],
        "close": rnum(price, 2),
        "prev_close": rnum(prev_c, 2),
        "chg_pct": rnum(chg_pct, 2),
        "ema": {
            "9": rnum(e9[-1], 2),
            "20": rnum(e20[-1], 2),
            "50": rnum(e50[-1], 2),
            "200": rnum(e200[-1], 2),
        },
        "ema_align": ema_alignment(price, e9[-1], e20[-1], e50[-1], e200[-1]),
        "rsi14": rnum(rsi[-1], 1),
        "rsi14_prev": rnum(rsi[-2], 1),
        "macd": macd,
        "atr14": rnum(atr_last, 2),
        "atr_pct": rnum((atr_last / price * 100.0) if (atr_last and price) else None, 2),
        "adx": adx,
        "bollinger": bb,
        "supertrend": st,
        "volume": vol_stats,
        "swing_high_20": rnum(swing_hi, 2),
        "swing_low_20": rnum(swing_lo, 2),
        "bars": bars,
    }


# ---------- Fetch macro tickers ----------
raw, missing = {}, []
for key, sym in TICKERS.items():
    try:
        if key in ("nifty", "banknifty"):
            a, b = last_two(sym)
            raw[key] = round(a, 2)
            raw[f"{key}_chg"] = round((a - b) / b * 100, 2)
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

# ---------- Fetch OHLC & Technical Indicators ----------
ohlc = None
technicals = {}
now_ist = datetime.now(IST)

try:
    df_d = yf.Ticker("^NSEI").history(period="18mo", interval="1d").dropna(subset=["Close"])
    if len(df_d) >= 2:
        t_list, o_list, h_list, l_list, c_list, _ = df_to_series(df_d, "%Y-%m-%d")
        today_str = now_ist.strftime("%Y-%m-%d")
        # During live market hours today's bar is partial -> previous completed session is iloc[-2]
        # Before market open (or on weekends/holidays) iloc[-1] IS the latest completed session
        is_partial_today = (t_list[-1] == today_str) and (now_ist.hour < 15 or (now_ist.hour == 15 and now_ist.minute < 35))
        p_idx = -2 if (is_partial_today and len(c_list) >= 2) else -1
        ohlc = {
            "prev_date": t_list[p_idx],
            "prev_open": rnum(o_list[p_idx], 2),
            "prev_high": rnum(h_list[p_idx], 2),
            "prev_low": rnum(l_list[p_idx], 2),
            "prev_close": rnum(c_list[p_idx], 2),
            "last_date": t_list[-1],
            "last_open": rnum(o_list[-1], 2),
            "last_high": rnum(h_list[-1], 2),
            "last_low": rnum(l_list[-1], 2),
            "last_close": rnum(c_list[-1], 2),
            "week_high": rnum(max(h_list[-5:]), 2),
            "week_low": rnum(min(l_list[-5:]), 2),
            "is_partial_today": is_partial_today,
        }
    daily_tech = build_tf_summary(
        df_d, "%Y-%m-%d", keep_bars=90, volume_proxy_symbol="NIFTYBEES.NS", source_label="^NSEI"
    )
    if daily_tech:
        technicals["daily"] = daily_tech
except Exception as e:
    missing.append("nifty daily technicals")
    print("Failed: nifty daily technicals", e)

try:
    df_h = yf.Ticker("^NSEI").history(period="1mo", interval="60m").dropna(subset=["Close"])
    intra_tech = build_tf_summary(
        df_h, "%d %b %H:%M", keep_bars=75, volume_proxy_symbol="NIFTYBEES.NS", source_label="^NSEI (1H)"
    )
    if intra_tech:
        technicals["intraday"] = intra_tech
except Exception as e:
    missing.append("nifty 1h technicals")
    print("Failed: nifty 1h technicals", e)

try:
    df_bn = yf.Ticker("^NSEBANK").history(period="6mo", interval="1d").dropna(subset=["Close"])
    bn_tech = build_tf_summary(df_bn, "%Y-%m-%d", keep_bars=0, volume_proxy_symbol=None, source_label="^NSEBANK")
    if bn_tech:
        bn_tech.pop("bars", None)
        technicals["banknifty"] = bn_tech
except Exception as e:
    print("BankNifty summary skipped:", e)


# ---------- Nifty option chain from NSE (nearest expiry) ----------
NSE = "https://www.nseindia.com"
HDRS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
    ),
    "Accept": "application/json, text/plain, */*",
    "Accept-Language": "en-US,en;q=0.9",
    "Referer": NSE + "/option-chain",
}


def nse_chain():
    s = requests.Session()
    s.headers.update(HDRS)
    s.get(NSE + "/option-chain", timeout=15)  # picks up NSE cookies
    expiries = []
    try:  # current API (requires expiry)
        info = s.get(NSE + "/api/option-chain-contract-info?symbol=NIFTY", timeout=15).json()
        expiries = info.get("expiryDates") or []
        expiry = expiries[0]
        j = s.get(
            NSE + "/api/option-chain-v3",
            params={"type": "Indices", "symbol": "NIFTY", "expiry": expiry},
            timeout=15,
        ).json()
    except Exception:  # older API fallback
        j = s.get(NSE + "/api/option-chain-indices?symbol=NIFTY", timeout=15).json()
        expiries = j["records"].get("expiryDates") or []
        expiry = expiries[0]

    rec = j["records"]
    spot = float(rec.get("underlyingValue") or 0)
    nse_ts = rec.get("timestamp")
    rows = []
    for d in rec["data"]:
        if d.get("expiryDate", d.get("expiryDates", expiry)) != expiry:
            continue
        ce, pe = d.get("CE") or {}, d.get("PE") or {}
        rows.append({
            "strike": d["strikePrice"],
            "ceOI": int(round(float(ce.get("openInterest") or 0))),
            "ceChg": int(round(float(ce.get("changeinOpenInterest") or 0))),
            "ceVol": int(round(float(ce.get("totalTradedVolume") or 0))),
            "ceLTP": rnum(ce.get("lastPrice") or 0, 2) or 0,
            "ceChgLTP": rnum(ce.get("change") or 0, 2) or 0,
            "ceIV": rnum(ce.get("impliedVolatility") or 0, 2) or 0,
            "ceBid": rnum(ce.get("bidprice") or 0, 2) or 0,
            "ceAsk": rnum(ce.get("askPrice") or 0, 2) or 0,
            "peOI": int(round(float(pe.get("openInterest") or 0))),
            "peChg": int(round(float(pe.get("changeinOpenInterest") or 0))),
            "peVol": int(round(float(pe.get("totalTradedVolume") or 0))),
            "peLTP": rnum(pe.get("lastPrice") or 0, 2) or 0,
            "peChgLTP": rnum(pe.get("change") or 0, 2) or 0,
            "peIV": rnum(pe.get("impliedVolatility") or 0, 2) or 0,
            "peBid": rnum(pe.get("bidprice") or 0, 2) or 0,
            "peAsk": rnum(pe.get("askPrice") or 0, 2) or 0,
        })
    if not rows:
        raise ValueError("empty chain")
    rows.sort(key=lambda r: r["strike"])
    total_ce = sum(r["ceOI"] for r in rows)
    total_pe = sum(r["peOI"] for r in rows)
    pain = lambda s: sum(r["ceOI"] * max(0, s - r["strike"]) + r["peOI"] * max(0, r["strike"] - s) for r in rows)
    summary = {
        "spot": rnum(spot, 2),
        "ceOI": total_ce,
        "peOI": total_pe,
        "pcr": rnum(total_pe / total_ce, 2) if total_ce else None,
        "sup": max(rows, key=lambda r: r["peOI"])["strike"],
        "res": max(rows, key=lambda r: r["ceOI"])["strike"],
        "mp": min((r["strike"] for r in rows), key=pain),
    }
    if spot:  # keep 30 strikes either side of spot
        i = min(range(len(rows)), key=lambda k: abs(rows[k]["strike"] - spot))
        rows = rows[max(0, i - 30): i + 31]
    return {
        "summary": summary,
        "expiry": expiry,
        "expiries": expiries[:4],
        "timestamp": nse_ts,
        "lot_size": NIFTY_LOT_SIZE,
        "spot": rnum(spot, 2),
        "rows": rows,
    }


oc = None
try:
    oc = nse_chain()
except Exception as e:
    missing.append("option chain")
    print("Failed: option chain", e)

if oc is None:
    try:
        with open("data.json", encoding="utf-8") as f:
            old = json.load(f).get("oc")
        if old and datetime.strptime(old["expiry"], "%d-%b-%Y").date() >= now_ist.date():
            oc = old
    except Exception as e:
        print("No previous option chain:", e)

asia = [raw[k] for k in ("nikkei", "hsi", "kospi") if k in raw]
values = {k: raw[k] for k in ("spx", "ndq", "inr", "dxy", "y10", "vix", "oil", "gold") if k in raw}
if asia:
    values["asia"] = round(sum(asia) / len(asia), 2)

out = {
    "updated": now_ist.strftime("%d %b %Y, %I:%M %p IST"),
    "updated_iso": now_ist.isoformat(),
    "nifty_close": raw.get("nifty"),
    "nifty_chg": raw.get("nifty_chg"),
    "banknifty_close": raw.get("banknifty"),
    "banknifty_chg": raw.get("banknifty_chg"),
    "vix_level": raw.get("vixlvl"),
    "values": values,
    "ohlc": ohlc,
    "technicals": technicals if technicals else None,
    "missing": missing,
    "oc": oc,
}
with open("data.json", "w", encoding="utf-8") as f:
    json.dump(out, f, indent=2)

# ---------- Daily history (one entry per trading day and expiry) ----------
if oc and oc.get("summary"):
    try:
        with open("history.json", encoding="utf-8") as f:
            hist = json.load(f)
    except FileNotFoundError:
        hist = {}
    try:
        day = datetime.strptime(oc["timestamp"].split()[0], "%d-%b-%Y").strftime("%Y-%m-%d")
        hist[f"{day}|{oc['expiry']}"] = {"date": day, "exp": oc["expiry"], **oc["summary"]}
        with open("history.json", "w", encoding="utf-8") as f:
            json.dump(hist, f, indent=1)
    except (KeyError, TypeError, ValueError, AttributeError) as e:
        print("History not updated:", e)

print(
    f"Wrote data.json | updated={out['updated']} | "
    f"daily={'yes' if 'daily' in technicals else 'no'} | "
    f"1h={'yes' if 'intraday' in technicals else 'no'} | "
    f"oc={'yes (' + str(len(oc['rows'])) + ' strikes)' if oc else 'no'} | "
    f"missing={missing}"
)
