"""Official Taiwan market-session checks for planned and disaster closures."""
from __future__ import annotations

import html
import re
from datetime import date
from urllib.parse import urlencode

from .data import parse_tpex_quotes, parse_twse_quotes

TWSE_QUOTES = "https://openapi.twse.com.tw/v1/exchangeReport/STOCK_DAY_ALL"
TPEX_QUOTES = "https://www.tpex.org.tw/openapi/v1/tpex_mainboard_daily_close_quotes"

TWSE_HOLIDAY = "https://www.twse.com.tw/rwd/zh/holidaySchedule/holidaySchedule"
TPEX_HOLIDAY_2026 = "https://www.tpex.org.tw/storage/eb_data/11411/114007545811-1.pdf"
# Weekday stock market closures from the official ROC 115 TPEx annual notice above.
# Weekends are handled separately; exclude dates specific to bond systems.
_TPEX_2026_STOCK_CLOSED = frozenset(date.fromisoformat(day) for day in (
    "2026-01-01", "2026-02-12", "2026-02-13", "2026-02-16", "2026-02-17",
    "2026-02-18", "2026-02-19", "2026-02-20", "2026-02-27", "2026-04-03",
    "2026-04-06", "2026-05-01", "2026-06-19", "2026-09-25", "2026-09-28",
    "2026-10-09", "2026-10-26", "2026-12-25",
))
DGPA_CLOSURE = "https://www.dgpa.gov.tw/typh/daily/nds.html"


def latest_official_quote_date(client):
    """Return the latest common TWSE/TPEx quote date, or fail closed."""
    twse_dates = {row.date for row in parse_twse_quotes(client.json(TWSE_QUOTES))}
    tpex_dates = {row.date for row in parse_tpex_quotes(client.json(TPEX_QUOTES))}
    if len(twse_dates) != 1 or len(tpex_dates) != 1 or twse_dates != tpex_dates:
        raise ValueError(
            f"上市與上櫃最新官方行情日期不一致：TWSE={sorted(twse_dates)} TPEx={sorted(tpex_dates)}")
    return twse_dates.pop()


def _date(value):
    try:
        return date.fromisoformat(str(value))
    except (TypeError, ValueError) as exc:
        raise ValueError("市場開休市日期無效") from exc


class TwseScheduleYearMismatch(ValueError):
    """TWSE returned a calendar that belongs to a different year."""


def parse_twse_holiday(payload, target_date):
    """Return True only for a matching TWSE row that explicitly has no trading."""
    target = _date(target_date)
    if not isinstance(payload, dict) or str(payload.get("stat", "")).lower() != "ok":
        raise ValueError("TWSE市場開休市來源狀態異常")
    fields = payload.get("fields")
    rows = payload.get("data")
    if fields != ["日期", "名稱", "說明"] or not isinstance(rows, list):
        raise ValueError("TWSE市場開休市來源欄位異常")
    expected_years = {str(target.year - 1911), str(target.year)}
    query_year = str(payload.get("queryYear"))
    if re.fullmatch(r"[0-9]{2,4}", query_year) is None or not rows:
        raise ValueError("TWSE市場開休市來源年份或資料列缺失")
    if query_year not in expected_years:
        raise TwseScheduleYearMismatch("TWSE市場開休市來源年份不一致")
    matched = []
    for row in rows:
        if not isinstance(row, list) or len(row) != 3:
            raise ValueError("TWSE市場開休市來源資料列異常")
        row_day = _date(row[0])
        if row_day.year != target.year:
            raise TwseScheduleYearMismatch("TWSE市場開休市來源年份不一致")
        if row_day == target:
            matched.append(row)
    if len(matched) > 1:
        raise ValueError("TWSE市場開休市來源日期重複")
    if not matched:
        return False
    # The note on the last trading day can describe closures on subsequent dates.
    name = str(matched[0][1])
    text = " ".join(str(value) for value in matched[0][1:])
    if "開始交易" in name or "最後交易" in name:
        return False
    if "市場無交易" in text or "放假" in text or "補假" in text:
        return True
    raise ValueError("TWSE市場開休市來源無法判定是否交易")


def _plain_text(fragment):
    without_tags = re.sub(r"<[^>]+>", " ", fragment)
    return "".join(html.unescape(without_tags).split())


def parse_dgpa_taipei_closure(page, target_date):
    """Return whether DGPA says Taipei City stops work for the full day."""
    target = _date(target_date)
    if not isinstance(page, str) or not page.strip():
        raise ValueError("DGPA天然災害來源為空")
    plain = _plain_text(page)
    roc = target.year - 1911
    if f"{roc}年{target.month}月{target.day}日天然災害停止上班及上課情形" not in plain:
        raise ValueError("DGPA天然災害來源日期不一致")
    rows = re.findall(r"<tr\b[^>]*>[\s\S]*?</tr>", page, flags=re.IGNORECASE)
    row_texts = [_plain_text(row) for row in rows]
    taipei = [text for text in row_texts if "臺北市" in text]
    no_closure = [text for text in row_texts if text == "無停班停課訊息。"]
    if len(no_closure) == 1 and not taipei:
        return False
    if len(taipei) != 1:
        raise ValueError("DGPA天然災害來源缺少唯一臺北市資料")
    text = taipei[0]
    closes_full_day = "今天停止上班" in text or "上午停止上班" in text
    signals_open = any(marker in text for marker in ("照常上班", "尚未宣布", "未達停止上班"))
    if closes_full_day and signals_open:
        raise ValueError("DGPA臺北市停止上班狀態無法判定")
    if "下午停止上班" in text and "上午停止上班" not in text:
        return False
    if closes_full_day:
        return True
    if signals_open:
        return False
    raise ValueError("DGPA臺北市停止上班狀態無法判定")


def market_session_status(client, target_date):
    """Determine closure from weekends, TWSE schedule, then current DGPA notice."""
    target = _date(target_date)
    if target.weekday() >= 5:
        return {"status": "closed", "date": target.isoformat(),
                "reason": "weekend", "source": "calendar"}
    query = urlencode({"response": "json", "queryYear": str(target.year - 1911)})
    holiday_url = f"{TWSE_HOLIDAY}?{query}"
    holiday = client.json(holiday_url)
    calendar_source = TWSE_HOLIDAY
    holiday_reason = "twse_holiday"
    try:
        planned_closure = parse_twse_holiday(holiday, target.isoformat())
    except TwseScheduleYearMismatch:
        if target.year != 2026:
            raise
        # TWSE can default to the newly published subsequent year. Use only
        # the pinned official 2026 stock calendar, never another year's rows.
        planned_closure = target in _TPEX_2026_STOCK_CLOSED
        calendar_source = TPEX_HOLIDAY_2026
        holiday_reason = "tpex_calendar_holiday"
    if planned_closure:
        return {"status": "closed", "date": target.isoformat(),
                "reason": holiday_reason, "source": calendar_source}
    page = client.text(DGPA_CLOSURE)
    if parse_dgpa_taipei_closure(page, target.isoformat()):
        return {"status": "closed", "date": target.isoformat(),
                "reason": "taipei_disaster_stop_work", "source": DGPA_CLOSURE}
    return {"status": "open", "date": target.isoformat(),
            "reason": "official_sources_open", "sources": [calendar_source, DGPA_CLOSURE]}
