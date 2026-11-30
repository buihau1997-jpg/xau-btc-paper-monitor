
import os
import json
from pathlib import Path
from datetime import datetime
from zoneinfo import ZoneInfo

import requests
import pandas as pd

# =====================================
# CAU HINH
# =====================================

BASE = "https://biquote.io/api"

SYMBOLS = {
    "XAUUSD": "VÀNG XAU/USD",
    "BTCUSD": "BITCOIN BTC/USD"
}

TIMEFRAMES = {
    "1h": "H1",
    "4h": "H4",
    "1d": "D1"
}

LIMITS = {
    "1h": 168,
    "4h": 180,
    "1d": 500
}

STATE_FILE = Path("state.json")
VN = ZoneInfo("Asia/Ho_Chi_Minh")
TIMEOUT = 25


# =====================================
# THOI GIAN
# =====================================

def current_vn_time():
    return datetime.now(VN).strftime(
        "%d/%m/%Y %H:%M:%S"
    ) + " (VN)"


def fmt_time(value):
    if pd.isna(value):
        return "Không xác định"

    return (
        value.to_pydatetime()
        .astimezone(VN)
        .strftime("%d/%m/%Y %H:%M")
        + " (VN)"
    )


# =====================================
# QUAN LY TRANG THAI
# =====================================

def load_state():

    default = {
        "last_bars": {},
        "last_reports": {}
    }

    if not STATE_FILE.exists():
        return default

    try:
        state = json.loads(
            STATE_FILE.read_text(encoding="utf-8")
        )

        state.setdefault("last_bars", {})
        state.setdefault("last_reports", {})

        return state

    except Exception as exc:
        print(f"Lỗi đọc state.json: {exc}")
        return default


def save_state(state):

    temp = STATE_FILE.with_suffix(".tmp")

    temp.write_text(
        json.dumps(
            state,
            ensure_ascii=False,
            indent=2
        ),
        encoding="utf-8"
    )

    temp.replace(STATE_FILE)


# =====================================
# LAY DU LIEU
# =====================================

def get_bars(symbol, interval, limit):

    url = f"{BASE}/{symbol}/ohlc"

    response = requests.get(
        url,
        params={
            "interval": interval,
            "limit": limit
        },
        timeout=TIMEOUT
    )

    response.raise_for_status()

    payload = response.json()
    bars = payload.get("bars", [])

    if not isinstance(bars, list):
        raise RuntimeError(
            "API không trả về danh sách nến."
        )

    closed = []

    for bar in bars:

        is_open = bar.get("isOpen", False)

        if isinstance(is_open, str):
            is_open = is_open.lower() in (
                "true", "1", "yes"
            )

        if not is_open:
            closed.append(bar)

    if len(closed) < 60:
        raise RuntimeError(
            f"Không đủ nến đóng: {symbol} {interval}"
        )

    df = pd.DataFrame(closed)

    required = [
        "openTime",
        "open",
        "high",
        "low",
        "close"
    ]

    for col in required:
        if col not in df.columns:
            raise RuntimeError(
                f"Thiếu dữ liệu {col}"
            )

    df["openTime"] = pd.to_datetime(
        df["openTime"],
        utc=True,
        errors="coerce"
    )

    for col in ["open", "high", "low", "close"]:
        df[col] = pd.to_numeric(
            df[col],
            errors="coerce"
        )

    df = df.dropna(subset=required)

    df = (
        df.sort_values("openTime")
        .drop_duplicates("openTime")
        .reset_index(drop=True)
    )

    if len(df) < 60:
        raise RuntimeError(
            "Dữ liệu hợp lệ không đủ 60 nến."
        )

    return df


# =====================================
# TINH CHI BAO
# =====================================

def add_indicators(df):

    d = df.copy()
    close = d["close"]

    # EMA20 va EMA50
    d["ema20"] = close.ewm(
        span=20,
        adjust=False
    ).mean()

    d["ema50"] = close.ewm(
        span=50,
        adjust=False
    ).mean()

    # RSI14
    delta = close.diff()

    gain = delta.clip(lower=0)
    loss = -delta.clip(upper=0)

    avg_gain = gain.ewm(
        alpha=1 / 14,
        adjust=False,
        min_periods=14
    ).mean()

    avg_loss = loss.ewm(
        alpha=1 / 14,
        adjust=False,
        min_periods=14
    ).mean()

    rs = avg_gain / avg_loss.replace(
        0,
        float("nan")
    )

    rsi = 100 - (100 / (1 + rs))

    rsi = rsi.mask(
        (avg_loss == 0) & (avg_gain > 0),
        100
    )

    rsi = rsi.mask(
        (avg_gain == 0) & (avg_loss > 0),
        0
    )

    rsi = rsi.mask(
        (avg_gain == 0) & (avg_loss == 0),
        50
    )

    d["rsi"] = rsi.fillna(50)

    # MACD
    ema12 = close.ewm(
        span=12,
        adjust=False
    ).mean()

    ema26 = close.ewm(
        span=26,
        adjust=False
    ).mean()

    d["macd"] = ema12 - ema26

    d["signal"] = d["macd"].ewm(
        span=9,
        adjust=False
    ).mean()

    # ATR14
    prev_close = close.shift(1)

    tr = pd.concat(
        [
            d["high"] - d["low"],
            (d["high"] - prev_close).abs(),
            (d["low"] - prev_close).abs()
        ],
        axis=1
    ).max(axis=1)

    d["atr"] = tr.ewm(
        alpha=1 / 14,
        adjust=False,
        min_periods=14
    ).mean()

    # Ho tro va khang cu
    d["support"] = (
        d["low"].shift(1).rolling(20).min()
    )

    d["resistance"] = (
        d["high"].shift(1).rolling(20).max()
    )

    return d


# =====================================
# PHAN LOAI XU HUONG
# =====================================

def classify(row):

    reasons = []

    if row["ema20"] > row["ema50"]:
        reasons.append("EMA20 nằm trên EMA50")

    elif row["ema20"] < row["ema50"]:
        reasons.append("EMA20 nằm dưới EMA50")

    else:
        reasons.append("EMA20 và EMA50 bằng nhau")

    if row["close"] > row["ema20"]:
        reasons.append("Giá đóng trên EMA20")

    elif row["close"] < row["ema20"]:
        reasons.append("Giá đóng dưới EMA20")

    else:
        reasons.append("Giá đóng bằng EMA20")

    if row["rsi"] > 50:
        reasons.append("RSI trên 50")

    elif row["rsi"] < 50:
        reasons.append("RSI dưới 50")

    else:
        reasons.append("RSI ở mức 50")

    if row["macd"] > row["signal"]:
        reasons.append("MACD trên Signal")

    elif row["macd"] < row["signal"]:
        reasons.append("MACD dưới Signal")

    else:
        reasons.append("MACD bằng Signal")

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
        status = "TĂNG"

    elif down:
        status = "GIẢM"

    else:
        status = "TRUNG LẬP"

    return status, reasons


# =====================================
# DINH DANG
# =====================================

def fmt_price(value):

    if pd.isna(value):
        return "Chưa đủ dữ liệu"

    return f"{float(value):,.2f}"


def rsi_description(value):

    if value >= 70:
        return "Động lượng cao, cần chú ý quá mua"

    if value <= 30:
        return "Động lượng thấp, cần chú ý quá bán"

    if value > 50:
        return "Động lượng nghiêng tăng"

    if value < 50:
        return "Động lượng nghiêng giảm"

    return "Động lượng trung tính"


def macd_description(row):

    if row["macd"] > row["signal"]:
        return "MACD cao hơn Signal"

    if row["macd"] < row["signal"]:
        return "MACD thấp hơn Signal"

    return "MACD bằng Signal"


# =====================================
# BAO CAO TUNG KHUNG
# =====================================

def make_timeframe_report(
    tf_name,
    row,
    bias,
    reasons
):

    reason_text = "\n".join(
        f"  • {reason}"
        for reason in reasons
    )

    return (
        f"📍 KHUNG {tf_name}\n"
        f"Trạng thái: {bias}\n"
        f"Giá đóng: {fmt_price(row['close'])}\n"
        f"Thời gian nến: {fmt_time(row['openTime'])}\n\n"

        f"EMA20: {fmt_price(row['ema20'])}\n"
        f"EMA50: {fmt_price(row['ema50'])}\n"

        f"RSI14: {float(row['rsi']):.1f}\n"
        f"  {rsi_description(row['rsi'])}\n"

        f"MACD: {fmt_price(row['macd'])}\n"
        f"Signal: {fmt_price(row['signal'])}\n"
        f"  {macd_description(row)}\n"

        f"ATR14: {fmt_price(row['atr'])}\n"
        f"Hỗ trợ: {fmt_price(row['support'])}\n"
        f"Kháng cự: {fmt_price(row['resistance'])}\n\n"

        f"Lý do phân loại:\n"
        f"{reason_text}"
    )


# =====================================
# TONG HOP BA KHUNG
# =====================================

def make_consensus(results):

    statuses = [
        results[x][1]
        for x in ("1h", "4h", "1d")
    ]

    up_count = statuses.count("TĂNG")
    down_count = statuses.count("GIẢM")
    neutral_count = statuses.count("TRUNG LẬP")

    if up_count == 3:
        status = "ĐỒNG THUẬN TĂNG"

    elif down_count == 3:
        status = "ĐỒNG THUẬN GIẢM"

    elif up_count > down_count:
        status = "NGHIÊNG TĂNG - CHƯA ĐỒNG THUẬN"

    elif down_count > up_count:
        status = "NGHIÊNG GIẢM - CHƯA ĐỒNG THUẬN"

    else:
        status = "CHƯA ĐỒNG THUẬN"

    return (
        f"📊 TỔNG HỢP BA KHUNG\n"
        f"H1: {statuses[0]}\n"
        f"H4: {statuses[1]}\n"
        f"D1: {statuses[2]}\n\n"

        f"Số khung nghiêng tăng: {up_count}/3\n"
        f"Số khung nghiêng giảm: {down_count}/3\n"
        f"Số khung trung lập: {neutral_count}/3\n\n"

        f"Đánh giá tổng hợp: {status}\n"
        f"Đây là mô tả mức độ đồng thuận, "
        f"không phải xác suất thị trường."
    )


# =====================================
# TELEGRAM
# =====================================

def telegram_send(message):

    token = os.getenv("TELEGRAM_BOT_TOKEN")
    chat_id = os.getenv("TELEGRAM_CHAT_ID")

    if not token or not chat_id:
        raise RuntimeError(
            "Thiếu TELEGRAM_BOT_TOKEN hoặc TELEGRAM_CHAT_ID."
        )

    url = (
        f"https://api.telegram.org/bot{token}/sendMessage"
    )

    response = requests.post(
        url,
        json={
            "chat_id": chat_id,
            "text": message,
            "disable_web_page_preview": True
        },
        timeout=TIMEOUT
    )

    response.raise_for_status()

    result = response.json()

    if not result.get("ok"):
        raise RuntimeError(
            "Telegram không xác nhận gửi thành công."
        )


# =====================================
# XU LY TUNG TAI SAN
# =====================================

def process_asset(symbol, asset_name, state):

    results = {}
    errors = []

    for interval, tf_name in TIMEFRAMES.items():

        try:
            df = get_bars(
                symbol,
                interval,
                LIMITS[interval]
            )

            df = add_indicators(df)

            row = df.iloc[-1]

            bias, reasons = classify(row)

            results[interval] = (
                row,
                bias,
                reasons
            )

        except Exception as exc:

            error = f"{symbol} {interval}: {exc}"

            errors.append(error)

            print(f"LỖI: {error}")

    if len(results) != 3:

        print(
            f"{asset_name}: không đủ dữ liệu "
            "ba khung, chưa gửi báo cáo."
        )

        return errors

    # Thoi diem lap bao cao
    report_time = current_vn_time()

    reports = []

    reports.append(
        f"📊 BẢN TIN PHÂN TÍCH MÔ PHỎNG\n"
        f"{asset_name}\n"
        f"Nguồn: BiQuote API\n"
        f"Thời điểm lập báo cáo: {report_time}\n"
        f"Chế độ: Cập nhật mỗi lần workflow chạy"
    )

    # Chi tiet cac khung
    for interval, tf_name in TIMEFRAMES.items():

        row, bias, reasons = results[interval]

        reports.append(
            make_timeframe_report(
                tf_name,
                row,
                bias,
                reasons
            )
        )

    # Tong hop
    reports.append(
        make_consensus(results)
    )

    reports.append(
        "⚠️ Dữ liệu tham khảo phục vụ học tập "
        "và theo dõi thị trường.\n"
        "Không phải khuyến nghị đầu tư hay giao dịch."
    )

    message = "\n\n━━━━━━━━━━━━━━\n\n".join(
        reports
    )

    # Gui Telegram
    telegram_send(message)

    # Luu thoi diem bao cao
    state["last_reports"][symbol] = report_time

    # Luu nen moi nhat
    for interval in TIMEFRAMES:

        key = f"{symbol}_{interval}"

        state["last_bars"][key] = (
            results[interval][0]["openTime"].isoformat()
        )

    save_state(state)

    print(
        f"Đã gửi báo cáo thành công: {asset_name}"
    )

    return errors


# =====================================
# CHUONG TRINH CHINH
# =====================================

def main():

    print(
        "BẮT ĐẦU KIỂM TRA: "
        + current_vn_time()
    )

    state = load_state()

    all_errors = []

    for symbol, asset_name in SYMBOLS.items():

        errors = process_asset(
            symbol,
            asset_name,
            state
        )

        all_errors.extend(errors)

    if all_errors:

        print("CẢNH BÁO: Có dữ liệu bị lỗi.")

        for error in all_errors:
            print(error)

    if len(all_errors) == len(SYMBOLS) * len(TIMEFRAMES):
        raise RuntimeError(
            "Không lấy được dữ liệu cho cả hai tài sản."
        )

    print(
        "HOÀN TẤT KIỂM TRA XAUUSD VÀ BTCUSD."
    )


if __name__ == "__main__":
    main()
