import os
import json
import time
from pathlib import Path
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

import requests
import pandas as pd

BASE = "https://biquote.io/api"
SYMBOLS = {"XAUUSD": "VÀNG XAU/USD", "BTCUSD": "BITCOIN BTC/USD"}
TIMEFRAMES = {"1h": "H1", "4h": "H4", "1d": "D1"}
LIMITS = {"1h": 168, "4h": 180, "1d": 500}
STATE_FILE = Path("state.json")
VN = ZoneInfo("Asia/Ho_Chi_Minh")


def load_state():
    if STATE_FILE.exists():
        try:
            return json.loads(STATE_FILE.read_text(encoding="utf-8"))
        except Exception:
            pass
    return {"last_bars": {}, "last_consensus": {}}


def save_state(state):
    STATE_FILE.write_text(
        json.dumps(state, ensure_ascii=False, indent=2),
        encoding="utf-8"
    )


def get_bars(symbol, interval, limit):
    url = f"{BASE}/{symbol}/ohlc"
    response = requests.get(
        url, params={"interval": interval, "limit": limit}, timeout=25
    )
    response.raise_for_status()
    payload = response.json()
    bars = payload.get("bars", [])
    # Chỉ dùng nến đã đóng; bỏ nến đang chạy.
    bars = [b for b in bars if not b.get("isOpen", False)]
    if len(bars) < 60:
        raise RuntimeError(
            f"Không đủ nến đóng cho {symbol} {interval}: {len(bars)}"
        )
    df = pd.DataFrame(bars)
    df["openTime"] = pd.to_datetime(df["openTime"], utc=True)
    for col in ["open", "high", "low", "close"]:
        df[col] = pd.to_numeric(df[col], errors="coerce")
    df = df.dropna(subset=["openTime", "high", "low", "close"])
    df = df.sort_values("openTime").drop_duplicates("openTime")
    return df.reset_index(drop=True)


def add_indicators(df):
    d = df.copy()
    close = d["close"]
    d["ema20"] = close.ewm(span=20, adjust=False).mean()
    d["ema50"] = close.ewm(span=50, adjust=False).mean()

    delta = close.diff()
    gain = delta.clip(lower=0)
    loss = -delta.clip(upper=0)
    avg_gain = gain.ewm(alpha=1/14, adjust=False, min_periods=14).mean()
    avg_loss = loss.ewm(alpha=1/14, adjust=False, min_periods=14).mean()
    rs = avg_gain / avg_loss.replace(0, float("nan"))
    d["rsi"] = 100 - (100 / (1 + rs))
    d["rsi"] = d["rsi"].fillna(50)

    ema12 = close.ewm(span=12, adjust=False).mean()
    ema26 = close.ewm(span=26, adjust=False).mean()
    d["macd"] = ema12 - ema26
    d["signal"] = d["macd"].ewm(span=9, adjust=False).mean()

    prev_close = close.shift(1)
    tr = pd.concat([
        d["high"] - d["low"],
        (d["high"] - prev_close).abs(),
        (d["low"] - prev_close).abs()
    ], axis=1).max(axis=1)
    d["atr"] = tr.ewm(alpha=1/14, adjust=False, min_periods=14).mean()

    # Hỗ trợ/kháng cự tham chiếu từ 20 nến trước, không dùng nến hiện tại.
    d["support"] = d["low"].shift(1).rolling(20).min()
    d["resistance"] = d["high"].shift(1).rolling(20).max()
    return d


def classify(row):
    up = (
        row["ema20"] > row["ema50"]
        and row["close"] > row["ema20"]
        and row["rsi"] >= 50
        and row["macd"] > row["signal"]
    )
    down = (
        row["ema20"] < row["ema50"]
        and row["close"] < row["ema20"]
        and row["rsi"] <= 50
        and row["macd"] < row["signal"]
    )
    if up:
        return "TĂNG"
    if down:
        return "GIẢM"
    return "TRUNG LẬP"


def fmt_price(value):
    if pd.isna(value):
        return "chưa đủ dữ liệu"
    return f"{float(value):,.2f}"


def fmt_time(value):
    return value.to_pydatetime().astimezone(VN).strftime("%d/%m/%Y %H:%M") + " (VN)"


def telegram_send(text):
    token = os.environ["TELEGRAM_BOT_TOKEN"]
    chat_id = os.environ["TELEGRAM_CHAT_ID"]
    url = f"https://api.telegram.org/bot{token}/sendMessage"
    response = requests.post(
        url,
        json={"chat_id": chat_id, "text": text, "disable_web_page_preview": True},
        timeout=25
    )
    response.raise_for_status()
    result = response.json()
    if not result.get("ok"):
        raise RuntimeError(f"Telegram trả lỗi: {result}")


def make_report(asset_name, symbol, tf_name, row, bias):
    return (
        f"📊 BÁO CÁO MÔ PHỎNG – {asset_name}\n"
        f"Khung: {tf_name} | Nến đóng: {fmt_time(row['openTime'])}\n"
        f"Giá đóng: {fmt_price(row['close'])}\n"
        f"Trạng thái: {bias}\n\n"
        f"EMA20: {fmt_price(row['ema20'])}\n"
        f"EMA50: {fmt_price(row['ema50'])}\n"
        f"RSI14: {float(row['rsi']):.1f} "
        f"({'động lượng nghiêng tăng' if row['rsi'] > 50 else 'động lượng nghiêng giảm' if row['rsi'] < 50 else 'trung tính'})\n"
        f"MACD: {fmt_price(row['macd'])} | Signal: {fmt_price(row['signal'])}\n"
        f"ATR14: {fmt_price(row['atr'])} (độ biến động, không dự báo hướng)\n"
        f"Hỗ trợ tham chiếu: {fmt_price(row['support'])}\n"
        f"Kháng cự tham chiếu: {fmt_price(row['resistance'])}\n\n"
        f"Giải thích: EMA20/50 đo xu hướng; RSI đo động lượng; "
        f"MACD so sánh động lượng; ATR đo biên độ biến động; "
        f"hỗ trợ/kháng cự lấy từ 20 nến đã đóng trước đó.\n"
        f"⚠️ Dữ liệu tham khảo/mô phỏng, không phải khuyến nghị giao dịch."
    )


def make_paper_alert(asset_name, symbol, direction, h1row):
    entry = float(h1row["close"])
    atr = float(h1row["atr"])
    if direction == "TĂNG":
        sl, tp = entry - 1.5 * atr, entry + 3.0 * atr
        label = "KỊCH BẢN TĂNG GIẢ LẬP"
    else:
        sl, tp = entry + 1.5 * atr, entry - 3.0 * atr
        label = "KỊCH BẢN GIẢM GIẢ LẬP"
    return (
        f"🔔 {label} – {asset_name}\n"
        f"Đồng thuận H1 + H4 + D1: {direction}\n"
        f"Giá tham chiếu (nến H1 đóng): {fmt_price(entry)}\n"
        f"Mốc dừng giả lập: {fmt_price(sl)}\n"
        f"Mốc mục tiêu giả lập: {fmt_price(tp)}\n"
        f"ATR14 H1: {fmt_price(atr)}\n"
        f"Cách tính minh họa: 1.5 × ATR và 3 × ATR; "
        f"không tính spread, trượt giá hay phí.\n"
        f"⚠️ Chỉ là bài tập paper-trading, không dùng làm lệnh thật."
    )


def main():
    if not os.getenv("TELEGRAM_BOT_TOKEN") or not os.getenv("TELEGRAM_CHAT_ID"):
        raise RuntimeError("Thiếu TELEGRAM_BOT_TOKEN hoặc TELEGRAM_CHAT_ID trong Secrets.")

    state = load_state()
    state.setdefault("last_bars", {})
    state.setdefault("last_consensus", {})

    for symbol, asset_name in SYMBOLS.items():
        results = {}
        # Lấy và phân tích từng khung thời gian.
        for interval, tf_name in TIMEFRAMES.items():
            try:
                df = add_indicators(get_bars(symbol, interval, LIMITS[interval]))
                row = df.iloc[-1]
                bias = classify(row)
                results[interval] = (df, row, bias)

                key = f"{symbol}_{interval}"
                candle_id = row["openTime"].isoformat()
                if state["last_bars"].get(key) != candle_id:
                    telegram_send(make_report(asset_name, symbol, tf_name, row, bias))
                    state["last_bars"][key] = candle_id
                    save_state(state)
            except Exception as exc:
                print(f"Lỗi dữ liệu {symbol} {interval}: {exc}")

        # Chỉ đánh giá kịch bản tổng hợp khi có nến H1 mới.
        if all(x in results for x in ("1h", "4h", "1d")):
            h1_df, h1row, h1bias = results["1h"]
            _, _, h4bias = results["4h"]
            _, _, d1bias = results["1d"]
            consensus = (
                h1bias if h1bias == h4bias == d1bias and h1bias in ("TĂNG", "GIẢM")
                else "CHƯA ĐỒNG THUẬN"
            )
            h1_key = f"{symbol}_1h"
            h1_candle_id = h1row["openTime"].isoformat()
            consensus_key = f"{symbol}_consensus"
            if (
                state["last_bars"].get(h1_key) == h1_candle_id
                and state.get("last_consensus", {}).get(consensus_key) != consensus
            ):
                if consensus in ("TĂNG", "GIẢM"):
                    telegram_send(make_paper_alert(asset_name, symbol, consensus, h1row))
                else:
                    telegram_send(
                        f"ℹ️ {asset_name}: H1/H4/D1 chưa đồng thuận.\n"
                        f"H1: {h1bias} | H4: {h4bias} | D1: {d1bias}\n"
                        f"Trạng thái mô phỏng: CHỜ / KHÔNG KẾT LUẬN.\n"
                        f"Không tạo mốc giả lập mới."
                    )
                state.setdefault("last_consensus", {})[consensus_key] = consensus
                save_state(state)

    print("Hoàn tất lượt kiểm tra.")


if __name__ == "__main__":
    main()
