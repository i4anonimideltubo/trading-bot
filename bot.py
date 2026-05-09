"""
==============================================================
  BITGET FUTURES TRADING BOT
  Strategia: EMA 9/21 + RSI + Volume
  Coin: BTC, SOL, ETH (auto-selezione)
  Leva: x3 normale | x5 segnale forte
  SL: 3% | TP: 7%
  Notifiche Telegram | Paper Trading
==============================================================
"""

import time
import hmac
import hashlib
import base64
import json
import requests
import logging
from datetime import datetime, timezone

# ─────────────────────────────────────────
#  CONFIGURAZIONE
# ─────────────────────────────────────────
BITGET_API_KEY      = "bg_436ee78614317aea0afe0e0eecc1ebfa"
BITGET_SECRET       = "ee3a7bd0ba0288b59f5e5b9193caf5cce3c7e868116cf60ad6f75c537c283825"
BITGET_PASSWORD     = "Elayouqwe2724"
TELEGRAM_TOKEN      = "8352084232:AAGYUWK5PRJWwuqZIRWB5FtlNN6vaEVk1_A"
TELEGRAM_CHAT_ID    = "920275113"

PAPER_TRADING       = True          # True = nessun ordine reale
BASE_URL            = "https://api.bitget.com"

COINS               = ["BTCUSDT", "SOLUSDT", "ETHUSDT"]
TIMEFRAME           = "1H"          # candele orarie
EMA_SHORT           = 9
EMA_LONG            = 21
RSI_PERIOD          = 14
RSI_OVERSOLD        = 35
RSI_OVERBOUGHT      = 65
VOLUME_MULT         = 1.3           # volume > media * questo valore = forte
LEVERAGE_NORMAL     = 3
LEVERAGE_STRONG     = 5
STOP_LOSS_PCT       = 0.03          # 3%
TAKE_PROFIT_PCT     = 0.07          # 7%
CAPITAL_PER_TRADE   = 100           # USDT per trade (paper)
LOOP_INTERVAL       = 60 * 60       # 1 ora in secondi

# ─────────────────────────────────────────
#  LOGGING
# ─────────────────────────────────────────
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    handlers=[
        logging.FileHandler("trading_bot.log"),
        logging.StreamHandler()
    ]
)
log = logging.getLogger(__name__)

# ─────────────────────────────────────────
#  STATO PAPER TRADING
# ─────────────────────────────────────────
paper_balance  = 1000.0   # USDT virtuali iniziali
paper_positions = {}       # symbol -> {side, entry, qty, sl, tp, leverage}

# ─────────────────────────────────────────
#  TELEGRAM
# ─────────────────────────────────────────
def send_telegram(msg: str):
    url = f"https://api.telegram.org/bot{TELEGRAM_TOKEN}/sendMessage"
    try:
        requests.post(url, data={"chat_id": TELEGRAM_CHAT_ID, "text": msg, "parse_mode": "HTML"}, timeout=10)
    except Exception as e:
        log.warning(f"Telegram error: {e}")

# ─────────────────────────────────────────
#  FIRMA BITGET
# ─────────────────────────────────────────
def _sign(timestamp: str, method: str, path: str, body: str = "") -> str:
    msg = f"{timestamp}{method.upper()}{path}{body}"
    mac = hmac.new(BITGET_SECRET.encode(), msg.encode(), hashlib.sha256)
    return base64.b64encode(mac.digest()).decode()

def _headers(method: str, path: str, body: str = "") -> dict:
    ts = str(int(datetime.now(timezone.utc).timestamp() * 1000))
    return {
        "ACCESS-KEY":        BITGET_API_KEY,
        "ACCESS-SIGN":       _sign(ts, method, path, body),
        "ACCESS-TIMESTAMP":  ts,
        "ACCESS-PASSPHRASE": BITGET_PASSWORD,
        "Content-Type":      "application/json",
        "locale":            "en-US",
    }

def bitget_get(path: str, params: dict = None) -> dict:
    url = BASE_URL + path
    r = requests.get(url, headers=_headers("GET", path), params=params, timeout=10)
    return r.json()

def bitget_post(path: str, payload: dict) -> dict:
    body = json.dumps(payload)
    url  = BASE_URL + path
    r = requests.post(url, headers=_headers("POST", path, body), data=body, timeout=10)
    return r.json()

# ─────────────────────────────────────────
#  DATI DI MERCATO
# ─────────────────────────────────────────
def get_candles(symbol: str, limit: int = 100) -> list:
    """Restituisce lista di candele [{time, open, high, low, close, volume}]"""
    path = "/api/v2/mix/market/candles"
    params = {
        "symbol":      symbol,
        "productType": "USDT-FUTURES",
        "granularity": TIMEFRAME,
        "limit":       str(limit),
    }
    resp = bitget_get(path, params)
    if resp.get("code") != "00000":
        log.error(f"Candles error {symbol}: {resp}")
        return []
    # formato: [ts, open, high, low, close, vol, quoteVol]
    candles = []
    for c in resp.get("data", []):
        candles.append({
            "time":   int(c[0]),
            "open":   float(c[1]),
            "high":   float(c[2]),
            "low":    float(c[3]),
            "close":  float(c[4]),
            "volume": float(c[5]),
        })
    return candles

def get_ticker_price(symbol: str) -> float:
    path = "/api/v2/mix/market/ticker"
    params = {"symbol": symbol, "productType": "USDT-FUTURES"}
    resp = bitget_get(path, params)
    try:
        return float(resp["data"][0]["lastPr"])
    except Exception:
        return 0.0

# ─────────────────────────────────────────
#  INDICATORI TECNICI
# ─────────────────────────────────────────
def ema(values: list, period: int) -> list:
    k = 2 / (period + 1)
    result = [None] * len(values)
    for i, v in enumerate(values):
        if i < period - 1:
            continue
        if result[i - 1] is None:
            result[i] = sum(values[i - period + 1:i + 1]) / period
        else:
            result[i] = v * k + result[i - 1] * (1 - k)
    return result

def rsi(closes: list, period: int = 14) -> float:
    if len(closes) < period + 1:
        return 50.0
    gains, losses = [], []
    for i in range(1, period + 1):
        diff = closes[-period - 1 + i] - closes[-period - 2 + i]
        (gains if diff >= 0 else losses).append(abs(diff))
    avg_gain = sum(gains) / period if gains else 0
    avg_loss = sum(losses) / period if losses else 0
    if avg_loss == 0:
        return 100.0
    rs = avg_gain / avg_loss
    return 100 - (100 / (1 + rs))

def compute_indicators(candles: list) -> dict:
    closes  = [c["close"]  for c in candles]
    volumes = [c["volume"] for c in candles]
    ema9    = ema(closes, EMA_SHORT)
    ema21   = ema(closes, EMA_LONG)
    rsi_val = rsi(closes, RSI_PERIOD)
    avg_vol = sum(volumes[-20:]) / 20 if len(volumes) >= 20 else sum(volumes) / len(volumes)
    last_vol = volumes[-1]
    return {
        "close":     closes[-1],
        "ema9":      ema9[-1],
        "ema21":     ema21[-1],
        "ema9_prev": ema9[-2] if len(ema9) >= 2 else None,
        "ema21_prev":ema21[-2] if len(ema21) >= 2 else None,
        "rsi":       rsi_val,
        "vol_ratio": last_vol / avg_vol if avg_vol else 1.0,
    }

# ─────────────────────────────────────────
#  LOGICA SEGNALE
# ─────────────────────────────────────────
def evaluate_signal(ind: dict) -> dict:
    """
    Ritorna: {signal: 'LONG'|'SHORT'|None, strong: bool, score: int}
    """
    score = 0
    side  = None

    # EMA crossover
    if (ind["ema9_prev"] is not None and ind["ema21_prev"] is not None):
        bullish_cross = ind["ema9_prev"] < ind["ema21_prev"] and ind["ema9"] > ind["ema21"]
        bearish_cross = ind["ema9_prev"] > ind["ema21_prev"] and ind["ema9"] < ind["ema21"]
        if bullish_cross:
            score += 2; side = "LONG"
        elif bearish_cross:
            score -= 2; side = "SHORT"
        elif ind["ema9"] > ind["ema21"]:
            score += 1; side = "LONG"
        else:
            score -= 1; side = "SHORT"

    # RSI
    if ind["rsi"] < RSI_OVERSOLD:
        score += 2
    elif ind["rsi"] > RSI_OVERBOUGHT:
        score -= 2

    # Volume
    if ind["vol_ratio"] >= VOLUME_MULT:
        score += 1

    strong = abs(score) >= 4
    if score >= 2:
        return {"signal": "LONG",  "strong": strong, "score": score}
    elif score <= -2:
        return {"signal": "SHORT", "strong": strong, "score": score}
    return {"signal": None, "strong": False, "score": score}

# ─────────────────────────────────────────
#  SELEZIONE COIN MIGLIORE
# ─────────────────────────────────────────
def pick_best_coin() -> tuple:
    """Restituisce (symbol, signal_dict, indicators) del migliore"""
    best = None
    best_score = 0
    best_ind = None
    for symbol in COINS:
        candles = get_candles(symbol, limit=100)
        if len(candles) < EMA_LONG + 5:
            continue
        ind = compute_indicators(candles)
        sig = evaluate_signal(ind)
        if sig["signal"] and abs(sig["score"]) > abs(best_score):
            best = (symbol, sig)
            best_score = sig["score"]
            best_ind = ind
    if best:
        return best[0], best[1], best_ind
    return None, {"signal": None, "strong": False, "score": 0}, {}

# ─────────────────────────────────────────
#  PAPER TRADING
# ─────────────────────────────────────────
def paper_open(symbol: str, side: str, price: float, leverage: int):
    global paper_balance
    if symbol in paper_positions:
        log.info(f"[PAPER] Posizione già aperta su {symbol}, skip.")
        return
    qty = (CAPITAL_PER_TRADE * leverage) / price
    sl  = price * (1 - STOP_LOSS_PCT)   if side == "long" else price * (1 + STOP_LOSS_PCT)
    tp  = price * (1 + TAKE_PROFIT_PCT) if side == "long" else price * (1 - TAKE_PROFIT_PCT)
    paper_positions[symbol] = {"side": side, "entry": price, "qty": qty, "sl": sl, "tp": tp, "leverage": leverage}
    paper_balance -= CAPITAL_PER_TRADE
    msg = (f"📄 <b>[PAPER] APERTURA {side.upper()}</b>\n"
           f"🪙 {symbol} | Prezzo: {price:.4f}\n"
           f"⚡ Leva: x{leverage} | Qty: {qty:.4f}\n"
           f"🛑 SL: {sl:.4f} | 🎯 TP: {tp:.4f}\n"
           f"💰 Saldo virtuale: {paper_balance:.2f} USDT")
    log.info(msg.replace("<b>","").replace("</b>",""))
    send_telegram(msg)

def paper_check_positions():
    global paper_balance
    to_close = []
    for symbol, pos in paper_positions.items():
        price = get_ticker_price(symbol)
        if price == 0:
            continue
        hit_sl = (pos["side"] == "long"  and price <= pos["sl"]) or \
                 (pos["side"] == "short" and price >= pos["sl"])
        hit_tp = (pos["side"] == "long"  and price >= pos["tp"]) or \
                 (pos["side"] == "short" and price <= pos["tp"])
        if hit_sl or hit_tp:
            reason = "✅ TP" if hit_tp else "❌ SL"
            pnl_pct = TAKE_PROFIT_PCT if hit_tp else -STOP_LOSS_PCT
            if pos["side"] == "short":
                pnl_pct = -pnl_pct
            pnl = CAPITAL_PER_TRADE * pnl_pct * pos["leverage"]
            paper_balance += CAPITAL_PER_TRADE + pnl
            msg = (f"{reason} <b>[PAPER] CHIUSURA {pos['side'].upper()}</b>\n"
                   f"🪙 {symbol} | Prezzo: {price:.4f}\n"
                   f"📈 PnL: {pnl:+.2f} USDT\n"
                   f"💰 Saldo virtuale: {paper_balance:.2f} USDT")
            log.info(msg.replace("<b>","").replace("</b>",""))
            send_telegram(msg)
            to_close.append(symbol)
    for s in to_close:
        del paper_positions[s]

# ─────────────────────────────────────────
#  TRADING REALE (Bitget API)
# ─────────────────────────────────────────
def set_leverage(symbol: str, leverage: int):
    payload = {
        "symbol":      symbol,
        "productType": "USDT-FUTURES",
        "marginCoin":  "USDT",
        "leverage":    str(leverage),
    }
    resp = bitget_post("/api/v2/mix/account/set-leverage", payload)
    log.info(f"Set leverage {leverage}x on {symbol}: {resp.get('msg')}")

def place_order(symbol: str, side: str, price: float, leverage: int):
    """Apre ordine market con SL/TP"""
    set_leverage(symbol, leverage)
    qty = round((CAPITAL_PER_TRADE * leverage) / price, 4)
    sl  = round(price * (1 - STOP_LOSS_PCT)   if side == "long" else price * (1 + STOP_LOSS_PCT), 4)
    tp  = round(price * (1 + TAKE_PROFIT_PCT) if side == "long" else price * (1 - TAKE_PROFIT_PCT), 4)
    payload = {
        "symbol":         symbol,
        "productType":    "USDT-FUTURES",
        "marginMode":     "crossed",
        "marginCoin":     "USDT",
        "size":           str(qty),
        "side":           "buy" if side == "long" else "sell",
        "tradeSide":      "open",
        "orderType":      "market",
        "presetStopSurplusPrice": str(tp),
        "presetStopLossPrice":    str(sl),
    }
    resp = bitget_post("/api/v2/mix/order/place-order", payload)
    if resp.get("code") == "00000":
        msg = (f"🚀 <b>ORDINE REALE {side.upper()}</b>\n"
               f"🪙 {symbol} | Prezzo: {price:.4f}\n"
               f"⚡ Leva: x{leverage} | Qty: {qty}\n"
               f"🛑 SL: {sl} | 🎯 TP: {tp}")
    else:
        msg = f"⚠️ Errore ordine {symbol}: {resp.get('msg')}"
    log.info(msg.replace("<b>","").replace("</b>",""))
    send_telegram(msg)

# ─────────────────────────────────────────
#  LOOP PRINCIPALE
# ─────────────────────────────────────────
def run():
    log.info("=" * 50)
    log.info(f"  BOT AVVIATO | Paper Trading: {PAPER_TRADING}")
    log.info("=" * 50)
    send_telegram(f"🤖 <b>Bot avviato</b>\nModalità: {'📄 Paper Trading' if PAPER_TRADING else '💰 Live Trading'}\nMonete: {', '.join(COINS)}\nTimeframe: {TIMEFRAME}")

    while True:
        try:
            now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            log.info(f"--- Ciclo [{now}] ---")

            # 1. Controlla posizioni paper aperte
            if PAPER_TRADING and paper_positions:
                paper_check_positions()

            # 2. Seleziona la migliore coin
            symbol, sig, ind = pick_best_coin()

            if not symbol or not sig["signal"]:
                log.info("Nessun segnale valido in questo ciclo.")
                time.sleep(LOOP_INTERVAL)
                continue

            leverage = LEVERAGE_STRONG if sig["strong"] else LEVERAGE_NORMAL
            price    = ind["close"]
            side     = sig["signal"].lower()

            log.info(f"Segnale: {sig['signal']} su {symbol} | Score: {sig['score']} | Forte: {sig['strong']}")
            log.info(f"  EMA9={ind['ema9']:.2f} EMA21={ind['ema21']:.2f} RSI={ind['rsi']:.1f} VolRatio={ind['vol_ratio']:.2f}")

            # 3. Esegui trade
            if PAPER_TRADING:
                if symbol not in paper_positions:
                    paper_open(symbol, side, price, leverage)
                else:
                    log.info(f"[PAPER] Posizione già attiva su {symbol}, attendo.")
            else:
                place_order(symbol, side, price, leverage)

        except KeyboardInterrupt:
            log.info("Bot fermato dall'utente.")
            send_telegram("🛑 Bot fermato.")
            break
        except Exception as e:
            log.error(f"Errore nel ciclo principale: {e}", exc_info=True)
            send_telegram(f"⚠️ Errore bot: {e}")

        log.info(f"Attendo {LOOP_INTERVAL // 60} minuti...")
        time.sleep(LOOP_INTERVAL)


if __name__ == "__main__":
    run()
