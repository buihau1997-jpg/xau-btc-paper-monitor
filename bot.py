import os
import json
from pathlib import Path
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

import requests
import pandas as pd

# =====================================
# 1. CAU HINH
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
ALERT_DISTANCE = 10.0
RESET_DISTANCE = 20.0
MAX_QUOTE_AGE = 300
MAX_OBSERVATIONS = 500


# =====================================
# 2. THOI GIAN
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
        dt = pd.to_datetime(value, utc=True, errors="coerce")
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
# 3. HTTP API
# =====================================

def api_get(path, params=None):
    response = requests.get(
        BASE + path,
        params=params,
        timeout=TIMEOUT
    )
    response.raise_for_status()

    data = response.json()

    if not isinstance(data, dict):
        raise RuntimeError(f"API trả dữ liệu không hợp lệ: {path}")

    if data.get("error"):
        raise RuntimeError(str(data["error"]))

    return data


# =====================================
# 4. LUU TRANG THAI
# =====================================

def load_json(path, default):
    if not path.exists():
        return default

    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception as exc:
        print(f"Lỗi đọc {path}: {exc}")
        return default


def save_json(path, data):
    temp = path.with_suffix(".tmp")
    temp.write_text(
        json.dumps(data, ensure_ascii=False, indent=2),
        encoding="utf-8"
    )
    temp.replace(path)


def load_state():
    state = load_json(
        STATE_FILE,
        {
            "last_daily_date": "",
            "active_alerts": {},
            "alert_events": {}
        }
    )

    state.setdefault("last_daily_date", "")
    state.setdefault("active_alerts", {})
    state.setdefault("alert_events", {})

    return state


def load_observations():
    data = load_json(OBSERVATION_FILE, [])
    return data if isinstance(data, list) else []


# =====================================
# 5. TELEGRAM
# =====================================

def telegram_send(message):
    token = os.getenv("TELEGRAM_BOT_TOKEN")
    chat_id = os.getenv("TELEGRAM_CHAT_ID")

    if not token or not chat_id:
        raise RuntimeError(
            "Thiếu TELEGRAM_BOT_TOKEN hoặc TELEGRAM_CHAT_ID"
        )

    url = f"https://api.telegram.org/bot{token}/sendMessage"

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
        raise RuntimeError(f"Telegram gửi thất bại: {result}")


# =====================================
# 6. KIEM TRA GIA LIVE
# =====================================

def get_live_price(symbol):
    tick = api_get(
        f"/{symbol}",
        params={"allowStale": "true"}
    )

    price = pd.to_numeric(tick.get("mid"), errors="coerce")

    if pd.isna(price):
        raise RuntimeError(f"{symbol}: không có giá hợp lệ")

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
# 7. LAY NEN
# =====================================

def is_open_bar(value):
    if isinstance(value, str):
        return value.lower() in ("true", "1", "yes")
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
        raise RuntimeError(f"{symbol}: dữ liệu nến không hợp lệ")

    closed = [
        bar for bar in bars
        if not is_open_bar(bar.get("isOpen", False))
    ]

    df = pd.DataFrame(closed)

    required = ["openTime", "open", "high", "low", "close"]

    if not all(col in df.columns for col in required):
        raise RuntimeError(f"{symbol}: thiếu dữ liệu OHLC")

    df["openTime"] = pd.to_datetime(
        df["openTime"],
        utc=True,
        errors="coerce"
    )

    for col in ["open", "high", "low", "close"]:
        df[col] = pd.to_numeric(df[col], errors="coerce")

    df = df.dropna(subset=required)

    df = (
        df.sort_values("openTime")
        .drop_duplicates("openTime")
        .reset_index(drop=True)
    )

    if len(df) < 60:
        raise RuntimeError(
            f"{symbol} {interval}: không đủ nến ({len(df)})"
        )

    return df


# =====================================
# 8. CHI BAO KY THUAT
# =====================================

def add_indicators(df):
    d = df.copy()
    close = d["close"]

    d["ema20"] = close.ewm(span=20, adjust=False).mean()
    d["ema50"] = close.ewm(span=50, adjust=False).mean()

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
    d["rsi"] = (100 - 100 / (1 + rs)).fillna(50)

    ema12 = close.ewm(span=12, adjust=False).mean()
    ema26 = close.ewm(span=26, adjust=False).mean()

    d["macd"] = ema12 - ema26
    d["signal"] = d["macd"].ewm(span=9, adjust=False).mean()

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
# 9. PHAN TICH TUNG TAI SAN
# =====================================

def get_analysis(symbol):
    results = {}
    errors = []

    for interval, name in TIMEFRAMES.items():
        try:
            df = get_bars(symbol, interval, LIMITS[interval])
            df = add_indicators(df)
            row = df.iloc[-1]

            results[interval] = {
                "name": name,
                "row": row,
                "df": df,
                "status": classify(row)
            }

        except Exception as exc:
            errors.append(f"{name}: {exc}")

    return results, errors


# =====================================
# 10. TINH VUNG THAM CHIEU
# =====================================

def get_price_zones(results):
    zones = []

    for interval, name in TIMEFRAMES.items():
        if interval not in results:
            continue

        df = results[interval]["df"]
        reference = df.iloc[:-1].tail(20)

        if len(reference) < 10:
            continue

        support = float(reference["low"].min())
        resistance = float(reference["high"].max())

        zones.extend([
            {
                "key": f"SUPPORT_{interval}",
                "label": f"HỖ TRỢ {name}",
                "price": support,
                "type": "support",
                "interval": interval
            },
            {
                "key": f"RESISTANCE_{interval}",
                "label": f"KHÁNG CỰ {name}",
                "price": resistance,
                "type": "resistance",
                "interval": interval
            }
        ])

    return zones


# =====================================
# 11. NHAN DIEN NEN TU CHOI / VUOT VUNG
# =====================================

def detect_candle_events(results, zones):
    events = []

    for zone in zones:
        interval = zone["interval"]
        df = results[interval]["df"]

        if len(df) < 2:
            continue

        previous = df.iloc[-2]
        candle = df.iloc[-1]

        level = zone["price"]
        close = float(candle["close"])
        high = float(candle["high"])
        low = float(candle["low"])
        previous_close = float(previous["close"])

        candle_time = candle["openTime"].isoformat()

        if zone["type"] == "resistance":

            if (
                high >= level
                and close < level
                and previous_close < level
            ):
                events.append({
                    "type": "rejection",
                    "zone": zone,
                    "close": close,
                    "time": candle_time
                })

            if previous_close <= level and close > level:
                events.append({
                    "type": "breakout",
                    "zone": zone,
                    "close": close,
                    "time": candle_time
                })

        elif zone["type"] == "support":

            if (
                low <= level
                and close > level
                and previous_close > level
            ):
                events.append({
                    "type": "rejection",
                    "zone": zone,
                    "close": close,
                    "time": candle_time
                })

            if previous_close >= level and close < level:
                events.append({
                    "type": "breakout",
                    "zone": zone,
                    "close": close,
                    "time": candle_time
                })

    return events


# =====================================
# 12. NHAT KY QUAN SAT
# =====================================

def record_observation(
    observations,
    symbol,
    live,
    zone,
    results,
    alert_type
):
    item = {
        "time": time_text(),
        "symbol": symbol,
        "asset": ASSETS[symbol],
        "observed_price": live["price"],
        "quote_time": live["time"],
        "zone": zone["label"],
        "reference_price": zone["price"],
        "distance": abs(live["price"] - zone["price"]),
        "alert_type": alert_type
    }

    for interval, name in TIMEFRAMES.items():
        item[f"{name}_status"] = (
            results[interval]["status"]
            if interval in results else "N/A"
        )

    observations.append(item)
    del observations[:-MAX_OBSERVATIONS]


# =====================================
# 13. BA LOAI CANH BAO
# =====================================

def check_price_alert(
    symbol,
    live,
    results,
    state,
    observations
):
    if not live["fresh"]:
        print(symbol, "giá cũ hoặc thị trường đóng cửa")
        return

    zones = get_price_zones(results)

    if not zones:
        print(symbol, "chưa có vùng tham chiếu")
        return

    active = state["active_alerts"]
    sent_events = state["alert_events"]
    price = live["price"]

    near_alerts = []
    candle_events = []

    # Loại 1: Giá tiến gần vùng tham chiếu
    for zone in zones:
        key = f"{symbol}_{zone['key']}"
        distance = abs(price - zone["price"])

        if active.get(key, False):
            if distance > RESET_DISTANCE:
                active[key] = False
                print(key, "đã rời vùng cảnh báo")
            continue

        if distance <= ALERT_DISTANCE:
            near_alerts.append({
                "key": key,
                "zone": zone,
                "distance": distance
            })

    # Loại 2 và 3: Nến từ chối hoặc đóng cửa vượt vùng
    detected = detect_candle_events(results, zones)

    for event in detected:
        zone = event["zone"]
        event_key = f"{symbol}_{zone['key']}_{event['type']}"
        event_id = event["time"]

        if sent_events.get(event_key) == event_id:
            continue

        candle_events.append({
            "event": event,
            "event_key": event_key,
            "event_id": event_id
        })

    if not near_alerts and not candle_events:
        print(symbol, "chưa có điều kiện cảnh báo")
        return

    lines = [
        "🔔 CẢNH BÁO QUAN SÁT THỊ TRƯỜNG",
        ASSETS[symbol],
        f"Giá hiện tại: {price:,.2f} USD",
        f"Thời gian giá: {format_time(live['time'])}",
        f"Thời gian nhận: {time_text()}",
        ""
    ]

    for alert in near_alerts:
        zone = alert["zone"]

        lines.extend([
            "🟡 GIÁ TIẾN GẦN VÙNG",
            f"Khung: {zone['label']}",
            f"Giá tham chiếu: {zone['price']:,.2f}",
            f"Giá hiện tại: {price:,.2f}",
            f"Cách vùng: {alert['distance']:,.2f} USD",
            ""
        ])

    for item in candle_events:
        event = item["event"]
        zone = event["zone"]

        if event["type"] == "rejection":
            title = "🟠 NẾN TỪ CHỐI VÙNG"
            description = (
                "Nến chạm hoặc xuyên vùng rồi "
                "đóng cửa trở lại phía bên kia."
            )
        else:
            title = "🔵 NẾN ĐÓNG CỬA VƯỢT VÙNG"
            description = (
                "Nến đã đóng cửa vượt qua mức tham chiếu."
            )

        lines.extend([
            title,
            f"Khung: {zone['label']}",
            f"Giá tham chiếu: {zone['price']:,.2f}",
            f"Giá đóng cửa: {event['close']:,.2f}",
            f"Thời gian nến: {format_time(event['time'])}",
            description,
            ""
        ])

    lines.extend([
        "NGƯỠNG THEO DÕI:",
        f"Tiến gần vùng: {ALERT_DISTANCE:.2f} USD",
        "",
        "Đây là cảnh báo quan sát kỹ thuật,",
        "không phải khuyến nghị mua hoặc bán."
    ])

    # Chỉ cập nhật trạng thái sau khi gửi Telegram thành công
    telegram_send("\n".join(lines))

    for alert in near_alerts:
        active[alert["key"]] = True

        record_observation(
            observations,
            symbol,
            live,
            alert["zone"],
            results,
            "NEAR"
        )

    for item in candle_events:
        event = item["event"]

        sent_events[item["event_key"]] = item["event_id"]

        record_observation(
            observations,
            symbol,
            live,
            event["zone"],
            results,
            event["type"].upper()
        )

    print(
        symbol,
        "đã gửi cảnh báo:",
        len(near_alerts),
        "tiến gần;",
        len(candle_events),
        "sự kiện nến."
    )


# =====================================
# 14. TIN TUC VA LICH KINH TE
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
# 15. TOM TAT NHAT KY
# =====================================

def observation_summary(observations):
    today = now_vn().date()

    counts = {
        "XAUUSD": 0,
        "BTCUSD": 0
    }

    for item in observations:
        try:
            date_part = item["time"][:10]
            item_date = datetime.strptime(
                date_part,
                "%d/%m/%Y"
            ).date()

            if item_date == today:
                symbol = item.get("symbol")
                if symbol in counts:
                    counts[symbol] += 1

        except Exception:
            continue

    return (
        f"XAU/USD: {counts['XAUUSD']} lần ghi nhận\n"
        f"BTC/USD: {counts['BTCUSD']} lần ghi nhận"
    )


# =====================================
# 16. BAN TIN 06:00
# =====================================

def make_daily_report(market_data, errors, observations):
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

        for zone in get_price_zones(results):
            lines.append(
                f"{zone['label']}: {zone['price']:,.2f}"
            )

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
        lines.extend(["", "LỖI HỆ THỐNG:"])
        lines.extend(errors)

    return "\n".join(lines)


# =====================================
# 17. LICH BAN TIN
# =====================================

def should_send_daily(state):
    if os.getenv("GITHUB_EVENT_NAME", "") != "schedule":
        return False

    now = now_vn()

    if now.hour < 6:
        return False

    today = now.strftime("%Y-%m-%d")

    return state["last_daily_date"] != today


# =====================================
# 18. CHUONG TRINH CHINH
# =====================================

def main():
    print("Bắt đầu:", time_text())

    state = load_state()
    observations = load_observations()

    market_data = {}
    all_errors = []

    for symbol in ASSETS:
        print("=" * 40)
        print("Đang kiểm tra:", symbol)

        try:
            live = get_live_price(symbol)

        except Exception as exc:
            print("Lỗi lấy giá", symbol, exc)
            all_errors.append(f"{symbol} giá: {exc}")
            continue

        results, errors = get_analysis(symbol)

        for error in errors:
            all_errors.append(f"{symbol} - {error}")

        market_data[symbol] = {
            "live": live,
            "results": results,
            "errors": errors
        }

        print(
            symbol,
            "giá:",
            live["price"],
            "dữ liệu mới:",
            live["fresh"]
        )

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
                print("Lỗi cảnh báo", symbol, exc)
                all_errors.append(
                    f"{symbol} cảnh báo: {exc}"
                )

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
            print("Không có dữ liệu, chưa gửi bản tin ngày.")

    save_json(STATE_FILE, state)
    save_json(OBSERVATION_FILE, observations)

    print("Hoàn tất:", time_text())


# =====================================
# 19. KHOI CHAY
# =====================================

if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        print("LỖI CHƯƠNG TRÌNH:", exc)
        raise
