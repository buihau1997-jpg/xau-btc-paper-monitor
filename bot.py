
import os
import json
from pathlib import Path
from datetime import datetime, timezone, timedelta
from zoneinfo import ZoneInfo

import requests
import pandas as pd

# =====================================
# CAU HINH
# =====================================

BASE = "https://biquote.io/api"

SYMBOL = "XAUUSD"
ASSET_NAME = "VÀNG XAU/USD"

TIMEFRAMES = {
    "5m": "M5",
    "30m": "M30",
    "1h": "H1",
    "4h": "H4",
    "1d": "D1"
}

LIMITS = {
    "5m": 288,
    "30m": 192,
    "1h": 168,
    "4h": 180,
    "1d": 500
}

VN = ZoneInfo("Asia/Ho_Chi_Minh")
STATE_FILE = Path("state.json")
TIMEOUT = 25

# Vùng cảnh báo: 15% ATR H1, tối thiểu 1 USD
MIN_BUFFER = 1.0
ATR_FACTOR = 0.15

# Dữ liệu giá quá 5 phút không dùng để cảnh báo
MAX_QUOTE_AGE = 300


# =====================================
# THOI GIAN
# =====================================

def now_vn():
    return datetime.now(VN)


def time_text(dt=None):
    if dt is None:
        dt = now_vn()

    return dt.strftime("%d/%m/%Y %H:%M:%S") + " (VN)"


def parse_time(value):
    if not value:
        return None

    try:
        dt = pd.to_datetime(
            value,
            utc=True,
            errors="coerce"
        )

        if pd.isna(dt):
            return None

        return dt.to_pydatetime()

    except Exception:
        return None


def format_time(value):
    dt = parse_time(value)

    if dt is None:
        return "Không xác định"

    return dt.astimezone(VN).strftime(
        "%d/%m/%Y %H:%M:%S"
    ) + " (VN)"


# =====================================
# HTTP
# =====================================

def api_get(path, params=None):
    url = BASE + path

    response = requests.get(
        url,
        params=params,
        timeout=TIMEOUT
    )

    response.raise_for_status()

    return response.json()


# =====================================
# STATE
# =====================================

def load_state():

    default = {
        "last_daily_date": "",
        "active_alerts": {}
    }

    if not STATE_FILE.exists():
        return default

    try:
        state = json.loads(
            STATE_FILE.read_text(encoding="utf-8")
        )

        state.setdefault("last_daily_date", "")
        state.setdefault("active_alerts", {})

        return state

    except Exception as exc:
        print("Lỗi state:", exc)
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
# TELEGRAM
# =====================================

def telegram_send(message):

    token = os.getenv("TELEGRAM_BOT_TOKEN")
    chat_id = os.getenv("TELEGRAM_CHAT_ID")

    if not token or not chat_id:
        raise RuntimeError(
            "Thiếu TELEGRAM_BOT_TOKEN hoặc TELEGRAM_CHAT_ID"
        )

    url = (
        f"https://api.telegram.org/bot"
        f"{token}/sendMessage"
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

    if not response.json().get("ok"):
        raise RuntimeError("Telegram gửi thất bại")


# =====================================
# GIA VANG MOI NHAT
# =====================================

def get_live_price():

    tick = api_get(
        f"/{SYMBOL}",
        params={"allowStale": "true"}
    )

    price = pd.to_numeric(
        tick.get("mid"),
        errors="coerce"
    )

    if pd.isna(price):
        raise RuntimeError("Không có giá vàng hợp lệ")

    quote_time = parse_time(tick.get("timestamp"))

    age = tick.get("quoteAgeSeconds")

    if age is None and quote_time:
        age = (
            datetime.now(timezone.utc) - quote_time
        ).total_seconds()

    try:
        age = float(age) if age is not None else None
    except (TypeError, ValueError):
        age = None

    stale = tick.get("stale", False)

    if isinstance(stale, str):
        stale = stale.lower() in ("true", "1", "yes")

    fresh = (
        not stale
        and age is not None
        and age <= MAX_QUOTE_AGE
        and str(tick.get("marketState", "")).lower() != "closed"
    )

    return {
        "price": float(price),
        "time": tick.get("timestamp"),
        "age": age,
        "fresh": fresh,
        "market_state": tick.get("marketState", "unknown")
    }


# =====================================
# LAY NEN
# =====================================

def get_bars(interval, limit):

    data = api_get(
        f"/{SYMBOL}/ohlc",
        params={
            "interval": interval,
            "limit": limit
        }
    )

    bars = data.get("bars", [])

    if not isinstance(bars, list):
        raise RuntimeError("API không trả về danh sách nến")

    closed = [
        bar for bar in bars
        if not bar.get("isOpen", False)
    ]

    df = pd.DataFrame(closed)

    required = [
        "openTime",
        "open",
        "high",
        "low",
        "close"
    ]

    if not all(col in df.columns for col in required):
        raise RuntimeError("Thiếu dữ liệu OHLC")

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
            f"Không đủ nến {interval}: {len(df)}"
        )

    return df


# =====================================
# CHI BAO
# =====================================

def add_indicators(df):

    d = df.copy()
    close = d["close"]

    d["ema20"] = close.ewm(
        span=20,
        adjust=False
    ).mean()

    d["ema50"] = close.ewm(
        span=50,
        adjust=False
    ).mean()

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

    rs = avg_gain / avg_loss.replace(0, float("nan"))

    d["rsi"] = (
        100 - 100 / (1 + rs)
    ).fillna(50)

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

    return d


# =====================================
# XU HUONG
# =====================================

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


def get_analysis():

    results = {}
    errors = []

    for interval, name in TIMEFRAMES.items():

        try:
            df = get_bars(
                interval,
                LIMITS[interval]
            )

            df = add_indicators(df)

            row = df.iloc[-1]

            results[interval] = {
                "name": name,
                "row": row,
                "status": classify(row)
            }

        except Exception as exc:
            errors.append(
                f"{name}: {exc}"
            )

    return results, errors


# =====================================
# VUNG HO TRO / KHANG CU
# =====================================

def get_price_zones(results):

    zones = []

    for interval in ("1h", "4h"):

        if interval not in results:
            continue

        df = get_bars(
            interval,
            LIMITS[interval]
        )

        # 20 nến đã đóng gần nhất
        recent = df.tail(20)

        support = float(recent["low"].min())
        resistance = float(recent["high"].max())

        zones.append({
            "key": f"SUPPORT_{interval}",
            "label": f"HỖ TRỢ {TIMEFRAMES[interval]}",
            "price": support,
            "type": "HỖ TRỢ"
        })

        zones.append({
            "key": f"RESISTANCE_{interval}",
            "label": f"KHÁNG CỰ {TIMEFRAMES[interval]}",
            "price": resistance,
            "type": "KHÁNG CỰ"
        })

    return zones


# =====================================
# CANH BAO KHI GIA CHAM VUNG
# =====================================

def check_price_alert(live, results, state):

    if not live["fresh"]:
        print("Giá cũ hoặc thị trường đóng cửa: bỏ qua cảnh báo")
        return

    zones = get_price_zones(results)

    if "1h" not in results:
        return

    h1 = results["1h"]["row"]

    atr = float(h1["atr"])

    if pd.isna(atr):
        return

    buffer = max(
        MIN_BUFFER,
        atr * ATR_FACTOR
    )

    price = live["price"]

    active = state["active_alerts"]

    triggered = []

    # Kiểm tra từng vùng
    for zone in zones:

        level = zone["price"]
        distance = abs(price - level)

        # Mã vùng cố định theo loại và khung
        key = zone["key"]

        is_active = active.get(key, False)

        # Đã cảnh báo trước đó:
        # chỉ mở lại khi giá rời xa vùng
        if is_active:

            if distance > buffer * 3:
                active[key] = False

            continue

        # Giá tiến vào vùng
        if distance <= buffer:

            triggered.append(zone)

            active[key] = True

    if not triggered:
        return

    lines = [
        "🔔 CẢNH BÁO VÙNG GIÁ XAU/USD",
        "",
        f"Giá hiện tại: {price:,.2f}",
        f"Thời gian giá: {format_time(live['time'])}",
        f"Thời gian gửi: {time_text()}",
        "",
        "VÙNG GIÁ ĐƯỢC CHẠM:"
    ]

    for zone in triggered:

        lines.append(
            f"• {zone['label']}: {zone['price']:,.2f}"
        )

        lines.append(
            f"  Khoảng cách: "
            f"{abs(price - zone['price']):,.2f}"
        )

    lines.extend([
        "",
        f"Biên cảnh báo: ±{buffer:.2f}",
        f"Xu hướng H1: {results['1h']['status']}",
        f"Xu hướng H4: {results.get('4h', {}).get('status', 'Chưa có dữ liệu')}",
        "",
        "Trạng thái: CẦN THEO DÕI",
        "Đây là cảnh báo vùng kỹ thuật, không phải lệnh giao dịch."
    ])

    telegram_send("\n".join(lines))


# =====================================
# TIN TUC THI TRUONG
# =====================================

def get_news():

    try:
        data = api_get(
            "/news/market",
            params={
                "symbol": "XAUUSD",
                "language": "en",
                "country": "US",
                "maxResults": 8
            }
        )

        if isinstance(data, list):
            return data

        for key in ("items", "articles", "news", "data"):
            if isinstance(data.get(key), list):
                return data[key]

    except Exception as exc:
        print("Lỗi lấy tin tức:", exc)

    return []


def get_calendar():

    try:
        data = api_get(
            "/calendar/upcoming",
            params={
                "countries": "US,EU,GB,JP",
                "importance": "high",
                "limit": 30
            }
        )

        if isinstance(data, list):
            return data

        for key in ("items", "events", "data"):
            if isinstance(data.get(key), list):
                return data[key]

    except Exception as exc:
        print("Lỗi lịch kinh tế:", exc)

    return []


# =====================================
# DINH DANG TIN TUC
# =====================================

def news_text(item):

    title = (
        item.get("title")
        or item.get("headline")
        or item.get("name")
        or "Không có tiêu đề"
    )

    publisher = (
        item.get("publisher")
        or item.get("source")
        or "Nguồn chưa xác định"
    )

    published = (
        item.get("publishedDate")
        or item.get("publishedAt")
        or item.get("date")
        or ""
    )

    return (
        f"• {title}\n"
        f"  Nguồn: {publisher}"
        + (f" | {published}" if published else "")
    )


def calendar_text(item):

    name = (
        item.get("name")
        or item.get("title")
        or item.get("event")
        or "Sự kiện kinh tế"
    )

    country = (
        item.get("countryCode")
        or item.get("country")
        or ""
    )

    event_time = (
        item.get("time")
        or item.get("date")
        or item.get("timestamp")
        or ""
    )

    importance = (
        item.get("importance")
        or "Cao"
    )

    return (
        f"• {name} ({country})\n"
        f"  Thời gian: {event_time}\n"
        f"  Mức độ: {importance}"
    )


# =====================================
# BAN TIN 06:00
# =====================================

def make_daily_report(live, results, errors):

    now = now_vn()

    lines = [
        "🌍 BẢN TIN VÀNG THẾ GIỚI",
        "XAU/USD",
        f"Ngày: {now.strftime('%d/%m/%Y')}",
        f"Thời điểm lập: {time_text()}",
        "",
        "1. GIÁ VÀNG",
        f"Giá gần nhất: {live['price']:,.2f}",
        f"Thời gian dữ liệu: {format_time(live['time'])}",
        f"Tuổi dữ liệu: {live['age']} giây"
        if live["age"] is not None
        else "Tuổi dữ liệu: Không xác định",
        f"Trạng thái: {'MỚI' if live['fresh'] else 'CẦN KIỂM TRA ĐỘ MỚI'}",
        "",
        "2. XU HƯỚNG KỸ THUẬT"
    ]

    for interval, name in TIMEFRAMES.items():

        if interval in results:

            item = results[interval]
            row = item["row"]

            lines.append(
                f"{name}: {item['status']} | "
                f"RSI {row['rsi']:.1f} | "
                f"EMA20 {row['ema20']:,.2f}"
            )

    statuses = [
        results[x]["status"]
        for x in results
    ]

    up = statuses.count("TĂNG")
    down = statuses.count("GIẢM")

    if up > down:
        daily_trend = "NGHIÊNG TĂNG"

    elif down > up:
        daily_trend = "NGHIÊNG GIẢM"

    else:
        daily_trend = "CHƯA RÕ XU HƯỚNG"

    lines.extend([
        "",
        f"Đánh giá kỹ thuật: {daily_trend}",
        "",
        "3. TIN TỨC TÀI CHÍNH THẾ GIỚI"
    ])

    news = get_news()

    if news:

        for item in news[:6]:
            lines.append(news_text(item))

    else:
        lines.append(
            "Chưa lấy được tin tức mới từ nguồn dữ liệu."
        )

    lines.extend([
        "",
        "4. LỊCH KINH TẾ QUAN TRỌNG"
    ])

    calendar = get_calendar()

    if calendar:

        for item in calendar[:6]:
            lines.append(calendar_text(item))

    else:
        lines.append(
            "Chưa có dữ liệu lịch kinh tế phù hợp."
        )

    lines.extend([
        "",
        "5. VÙNG GIÁ KỸ THUẬT ĐÁNG CHÚ Ý"
    ])

    try:
        zones = get_price_zones(results)

        for zone in zones:
            lines.append(
                f"• {zone['label']}: {zone['price']:,.2f}"
            )

    except Exception as exc:
        lines.append(f"Không tính được vùng giá: {exc}")

    lines.extend([
        "",
        "LƯU Ý:",
        "Tin tức và lịch kinh tế được tổng hợp từ nguồn API.",
        "Chưa có dữ liệu DXY/lợi suất Mỹ thì không tự suy đoán.",
        "Xu hướng là đánh giá tham khảo, không phải dự báo chắc chắn.",
        "Không phải khuyến nghị mua bán."
    ])

    if errors:
        lines.extend([
            "",
            "CẢNH BÁO DỮ LIỆU:",
            *[f"• {e}" for e in errors]
        ])

    return "\n".join(lines)


# =====================================
# LICH BAN TIN
# =====================================

def should_send_daily(state):

    now = now_vn()

    event = os.getenv(
        "GITHUB_EVENT_NAME",
        ""
    )

    # Chỉ gửi trong lần chạy theo lịch,
    # không gửi bản tin ngày khi bấm chạy thủ công.
    if event != "schedule":
        return False

    # Cho phép đến trễ trong khoảng 06h-08h59
    if not (6 <= now.hour <= 8):
        return False

    today = now.strftime("%Y-%m-%d")

    return state["last_daily_date"] != today


# =====================================
# CHUONG TRINH CHINH
# =====================================

def main():

    print("Bắt đầu:", time_text())

    state = load_state()

    # Lấy giá
    try:
        live = get_live_price()

    except Exception as exc:
        print("Không lấy được giá:", exc)
        live = None

    # Lấy phân tích kỹ thuật
    results, errors = get_analysis()

    # Cảnh báo khi giá chạm vùng
    if live and live["fresh"]:

        try:
            check_price_alert(
                live,
                results,
                state
            )

        except Exception as exc:
            print("Lỗi cảnh báo vùng giá:", exc)

    # Bản tin 06:00
    if should_send_daily(state):

        if live is None:
            print("Không có giá, chưa gửi bản tin ngày.")

        else:
            report = make_daily_report(
                live,
                results,
                errors
            )

            telegram_send(report)

            state["last_daily_date"] = (
                now_vn().strftime("%Y-%m-%d")
            )

            print("Đã gửi bản tin 06:00")

    save_state(state)

    print("Hoàn tất:", time_text())


if __name__ == "__main__":
    main()
