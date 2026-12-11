
import os
import json
from pathlib import Path
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

import requests
import pandas as pd

# =====================================
# CAU HINH
# =====================================

BASE = "https://biquote.io/api"

ASSETS = {
    "XAUUSD": "VÀNG XAU/USD",
    "BTCUSD": "BITCOIN BTC/USD"
}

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
OBSERVATION_FILE = Path("observations.json")

TIMEOUT = 25

# Khoảng cách cảnh báo quanh vùng tham chiếu
ALERT_DISTANCE = 5.0

# Rời vùng trên 15 USD thì cho phép cảnh báo lại
RESET_DISTANCE = 15.0

MAX_QUOTE_AGE = 300
MAX_OBSERVATIONS = 500


# =====================================
# THOI GIAN
# =====================================

def now_vn():
    return datetime.now(VN)


def time_text(dt=None):
    dt = dt or now_vn()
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
    response = requests.get(
        BASE + path,
        params=params,
        timeout=TIMEOUT
    )

    response.raise_for_status()
    return response.json()


# =====================================
# LUU TRANG THAI
# =====================================

def load_json(path, default):
    if not path.exists():
        return default

    try:
        return json.loads(
            path.read_text(encoding="utf-8")
        )
    except Exception as exc:
        print(f"Lỗi đọc {path}:", exc)
        return default


def save_json(path, data):
    temp = path.with_suffix(".tmp")

    temp.write_text(
        json.dumps(
            data,
            ensure_ascii=False,
            indent=2
        ),
        encoding="utf-8"
    )

    temp.replace(path)


def load_state():
    state = load_json(
        STATE_FILE,
        {
            "last_daily_date": "",
            "active_alerts": {}
        }
    )

    state.setdefault("last_daily_date", "")
    state.setdefault("active_alerts", {})

    return state


def load_observations():
    data = load_json(OBSERVATION_FILE, [])

    if not isinstance(data, list):
        return []

    return data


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
# KIEM TRA DU LIEU GIA
# =====================================

def get_live_price(symbol):
    tick = api_get(
        f"/{symbol}",
        params={"allowStale": "true"}
    )

    price = pd.to_numeric(
        tick.get("mid"),
        errors="coerce"
    )

    if pd.isna(price):
        raise RuntimeError(
            f"{symbol}: không có giá hợp lệ"
        )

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

    market_state = str(
        tick.get("marketState", "unknown")
    ).lower()

    fresh = (
        not stale
        and age is not None
        and 0 <= age <= MAX_QUOTE_AGE
        and market_state != "closed"
    )

    return {
        "price": float(price),
        "time": tick.get("timestamp"),
        "age": age,
        "fresh": fresh,
        "market_state": market_state
    }


# =====================================
# LAY NEN
# =====================================

def is_open_bar(value):
    if isinstance(value, str):
        return value.lower() in (
            "true", "1", "yes"
        )

    return bool(value)


def get_bars(symbol, interval, limit):
    data = api_get(
        f"/{symbol}/ohlc",
        params={
            "interval": interval,
            "limit": limit
        }
    )

    bars = data.get("bars", [])

    if not isinstance(bars, list):
        raise RuntimeError(
            f"{symbol}: dữ liệu nến không hợp lệ"
        )

    closed = [
        bar for bar in bars
        if not is_open_bar(
            bar.get("isOpen", False)
        )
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
        raise RuntimeError(
            f"{symbol}: thiếu dữ liệu OHLC"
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
            f"{symbol} {interval}: "
            f"không đủ nến ({len(df)})"
        )

    return df


# =====================================
# CHI BAO KY THUAT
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

    rs = avg_gain / avg_loss.replace(
        0, float("nan")
    )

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


# =====================================
# PHAN TICH TUNG TAI SAN
# =====================================

def get_analysis(symbol):
    results = {}
    errors = []

    for interval, name in TIMEFRAMES.items():
        try:
            df = get_bars(
                symbol,
                interval,
                LIMITS[interval]
            )

            df = add_indicators(df)
            row = df.iloc[-1]

            results[interval] = {
                "name": name,
                "row": row,
                "df": df,
                "status": classify(row)
            }

        except Exception as exc:
            errors.append(
                f"{name}: {exc}"
            )

    return results, errors


# =====================================
# VUNG GIA THAM CHIEU
# =====================================

def get_price_zones(results):
    zones = []

    for interval in ("1h", "4h"):
        if interval not in results:
            continue

        recent = results[interval]["df"].tail(20)

        support = float(recent["low"].min())
        resistance = float(recent["high"].max())

        zones.append({
            "key": f"SUPPORT_{interval}",
            "label": f"HỖ TRỢ {TIMEFRAMES[interval]}",
            "price": support
        })

        zones.append({
            "key": f"RESISTANCE_{interval}",
            "label": f"KHÁNG CỰ {TIMEFRAMES[interval]}",
            "price": resistance
        })

    return zones


# =====================================
# NHAT KY QUAN SAT
# =====================================

def record_observation(
    observations,
    symbol,
    live,
    zone,
    results
):
    observations.append({
        "time": time_text(),
        "symbol": symbol,
        "asset": ASSETS[symbol],
        "observed_price": live["price"],
        "quote_time": live["time"],
        "zone": zone["label"],
        "reference_price": zone["price"],
        "distance": abs(
            live["price"] - zone["price"]
        ),
        "h1_status": results.get(
            "1h", {}
        ).get("status", "N/A"),
        "h4_status": results.get(
            "4h", {}
        ).get("status", "N/A")
    })

    del observations[:-MAX_OBSERVATIONS]


# =====================================
# CANH BAO VUNG GIA
# =====================================

def check_price_alert(
    symbol,
    live,
    results,
    state,
    observations
):
    if not live["fresh"]:
        print(
            symbol,
            "giá cũ hoặc thị trường đóng cửa"
        )
        return

    zones = get_price_zones(results)

    if not zones:
        print(symbol, "chưa có vùng tham chiếu")
        return

    active = state["active_alerts"]
    price = live["price"]

    triggered = []

    for zone in zones:
        key = f"{symbol}_{zone['key']}"

        distance = abs(
            price - zone["price"]
        )

        if active.get(key, False):
            if distance > RESET_DISTANCE:
                active[key] = False

            continue

        if distance <= ALERT_DISTANCE:
            triggered.append(zone)

    if not triggered:
        return

    lines = [
        f"🔔 CẢNH BÁO VÙNG GIÁ {symbol}",
        ASSETS[symbol],
        "",
        f"Giá quan sát: {price:,.2f} USD",
        f"Thời gian giá: {format_time(live['time'])}",
        f"Thời gian nhận: {time_text()}",
        "",
        "CÁC VÙNG ĐANG ĐƯỢC THEO DÕI:"
    ]

    for zone in triggered:
        distance = abs(
            price - zone["price"]
        )

        lines.extend([
            f"• {zone['label']}: "
            f"{zone['price']:,.2f}",
            f"  Cách vùng: {distance:,.2f} USD"
        ])

    lines.extend([
        "",
        f"Ngưỡng cảnh báo: ±{ALERT_DISTANCE:.2f} USD",
        f"Xu hướng H1: {results.get('1h', {}).get('status', 'N/A')}",
        f"Xu hướng H4: {results.get('4h', {}).get('status', 'N/A')}",
        "",
        "Đây là cảnh báo quan sát vùng giá,",
        "không phải khuyến nghị giao dịch."
    ])

    # Chỉ đánh dấu đã cảnh báo sau khi Telegram gửi thành công
    telegram_send("\n".join(lines))

    for zone in triggered:
        key = f"{symbol}_{zone['key']}"
        active[key] = True

        record_observation(
            observations,
            symbol,
            live,
            zone,
            results
        )

    print(symbol, "đã gửi cảnh báo Telegram")


# =====================================
# TIN TUC VA LICH KINH TE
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
        print("Lỗi tin tức:", exc)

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

    return f"• {title} | {publisher}"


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

    return (
        f"• {name} ({country})\n"
        f"  Thời gian: {event_time}"
    )


# =====================================
# TOM TAT NHAT KY
# =====================================

def observation_summary(observations):
    today = now_vn().date()

    counts = {
        "XAUUSD": 0,
        "BTCUSD": 0
    }

    for item in observations:
        dt = parse_time(
            item.get("time")
        )

        # time_text lưu giờ VN, nên đọc trực tiếp theo ngày
        try:
            date_part = item["time"][:10]
            item_date = datetime.strptime(
                date_part,
                "%d/%m/%Y"
            ).date()

            if item_date == today:
                counts[item["symbol"]] += 1

        except Exception:
            continue

    return (
        f"XAU/USD: {counts['XAUUSD']} lần ghi nhận\n"
        f"BTC/USD: {counts['BTCUSD']} lần ghi nhận"
    )


# =====================================
# BAN TIN 06:00
# =====================================

def make_daily_report(
    market_data,
    errors,
    observations
):
    now = now_vn()

    lines = [
        "🌍 BẢN TIN THỊ TRƯỜNG",
        f"Ngày: {now.strftime('%d/%m/%Y')}",
        f"Thời điểm lập: {time_text()}",
        ""
    ]

    for symbol, asset in ASSETS.items():
        item = market_data.get(symbol)

        lines.extend([
            "━━━━━━━━━━━━━━",
            asset
        ])

        if not item:
            lines.append("Không lấy được dữ liệu giá.")
            continue

        live = item["live"]
        results = item["results"]

        lines.extend([
            f"Giá gần nhất: {live['price']:,.2f} USD",
            f"Thời gian dữ liệu: {format_time(live['time'])}",
            f"Trạng thái dữ liệu: "
            f"{'MỚI' if live['fresh'] else 'CẦN KIỂM TRA'}",
            "",
            "Xu hướng kỹ thuật:"
        ])

        for interval, name in TIMEFRAMES.items():
            if interval not in results:
                continue

            row = results[interval]["row"]

            lines.append(
                f"{name}: {results[interval]['status']} | "
                f"RSI {row['rsi']:.1f} | "
                f"EMA20 {row['ema20']:,.2f}"
            )

        lines.append("")

        try:
            for zone in get_price_zones(results):
                lines.append(
                    f"{zone['label']}: "
                    f"{zone['price']:,.2f}"
                )
        except Exception as exc:
            lines.append(f"Lỗi vùng giá: {exc}")

        if item["errors"]:
            lines.append("Lỗi dữ liệu:")
            lines.extend(item["errors"])

        lines.append("")

    lines.extend([
        "━━━━━━━━━━━━━━",
        "TIN TỨC KINH TẾ THẾ GIỚI"
    ])

    news = get_news()

    if news:
        for item in news[:6]:
            lines.append(news_text(item))
    else:
        lines.append("Chưa có dữ liệu tin tức.")

    lines.extend([
        "",
        "LỊCH KINH TẾ QUAN TRỌNG"
    ])

    calendar = get_calendar()

    if calendar:
        for item in calendar[:6]:
            lines.append(calendar_text(item))
    else:
        lines.append("Chưa có dữ liệu lịch kinh tế.")

    lines.extend([
        "",
        "NHẬT KÝ QUAN SÁT HÔM NAY",
        observation_summary(observations),
        "",
        "Lưu ý: Đây là dữ liệu quan sát kỹ thuật,",
        "không phải dự báo chắc chắn hoặc khuyến nghị giao dịch."
    ])

    if errors:
        lines.extend([
            "",
            "LỖI HỆ THỐNG:"
        ])
        lines.extend(errors)

    return "\n".join(lines)


# =====================================
# LICH BAN TIN
# =====================================

def should_send_daily(state):
    if os.getenv("GITHUB_EVENT_NAME", "") != "schedule":
        return False

    now = now_vn()

    # Gửi trong lần chạy theo lịch đầu tiên từ 06:00 trở đi
    if now.hour < 6:
        return False

    today = now.strftime("%Y-%m-%d")

    return state["last_daily_date"] != today


# =====================================
# CHUONG TRINH CHINH
# =====================================

def main():
    print("Bắt đầu:", time_text())

    state = load_state()
    observations = load_observations()

    market_data = {}
    all_errors = []

    # Theo dõi cả hai tài sản
    for symbol in ASSETS:
        print("Đang kiểm tra:", symbol)

        try:
            live = get_live_price(symbol)
        except Exception as exc:
            print("Lỗi giá", symbol, exc)
            all_errors.append(f"{symbol} giá: {exc}")
            continue

        results, errors = get_analysis(symbol)

        for error in errors:
            all_errors.append(
                f"{symbol} - {error}"
            )

        market_data[symbol] = {
            "live": live,
            "results": results,
            "errors": errors
        }

        if live["fresh"]:
            try:
                check_price_alert(
                    symbol,
                    live,
                    results,
                    state,
                    observations
                )
            except Exception as exc:
                print(
                    "Lỗi cảnh báo",
                    symbol,
                    exc
                )
                all_errors.append(
                    f"{symbol} cảnh báo: {exc}"
                )

    # Bản tin ngày
    if should_send_daily(state):
        if market_data:
            report = make_daily_report(
                market_data,
                all_errors,
                observations
            )

            telegram_send(report)

            state["last_daily_date"] = (
                now_vn().strftime("%Y-%m-%d")
            )

            print("Đã gửi bản tin ngày.")

        else:
            print("Không có dữ liệu, chưa gửi bản tin.")

    save_json(STATE_FILE, state)
    save_json(OBSERVATION_FILE, observations)

    print("Hoàn tất:", time_text())


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        print("LỖI CHƯƠNG TRÌNH:", exc)
        raise
