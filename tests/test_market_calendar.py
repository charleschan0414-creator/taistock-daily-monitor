import unittest
from unittest.mock import Mock

from build_software_manifest import RELEASE_FILES
from taistock.market_calendar import (
    DGPA_CLOSURE,
    TPEX_HOLIDAY_2026,
    TWSE_HOLIDAY,
    TwseScheduleYearMismatch,
    market_session_status,
    parse_dgpa_taipei_closure,
    parse_twse_holiday,
)


class MarketCalendarTests(unittest.TestCase):
    def test_market_calendar_is_in_release_manifest(self):
        self.assertIn("taistock/market_calendar.py", RELEASE_FILES)

    def test_twse_schedule_distinguishes_holiday_from_trading_day_labels(self):
        payload = {
            "stat": "ok", "queryYear": "2026",
            "fields": ["日期", "名稱", "說明"],
            "data": [
                ["2026-01-02", "國曆新年開始交易日", "國曆新年開始交易。"],
                ["2026-02-11", "農曆春節前最後交易日", "2月12日及2月13日市場無交易。"],
                ["2026-02-12", "市場無交易，僅辦理結算交割作業", "市場無交易"],
                ["2026-10-26", "光復節補假", "依規定放假1日。"],
            ],
        }
        self.assertFalse(parse_twse_holiday(payload, "2026-01-02"))
        self.assertFalse(parse_twse_holiday(payload, "2026-02-11"))
        self.assertTrue(parse_twse_holiday(payload, "2026-02-12"))
        self.assertTrue(parse_twse_holiday(payload, "2026-10-26"))

    def test_mismatched_twse_year_uses_pinned_2026_stock_calendar(self):
        client = Mock()
        client.json.return_value = {
            "stat": "ok", "queryYear": 2027,
            "fields": ["日期", "名稱", "說明"],
            "data": [["2027-01-01", "開國紀念日", "依規定放假1日。"]],
        }
        self.assertEqual(market_session_status(client, "2026-12-25"), {
            "status": "closed", "date": "2026-12-25",
            "reason": "tpex_calendar_holiday", "source": TPEX_HOLIDAY_2026,
        })
        client.text.assert_not_called()
        client.text.return_value = (
            "<h2>115年12月3日天然災害停止上班及上課情形</h2>"
            "<tr><td>無停班停課訊息。</td></tr>"
        )
        self.assertEqual(market_session_status(client, "2026-12-03"), {
            "status": "open", "date": "2026-12-03",
            "reason": "official_sources_open", "sources": [TPEX_HOLIDAY_2026, DGPA_CLOSURE],
        })
        client.text.assert_called_once_with(DGPA_CLOSURE)
        with self.assertRaisesRegex(ValueError, "DGPA.*日期"):
            market_session_status(client, "2026-12-04")
        with self.assertRaises(TwseScheduleYearMismatch):
            market_session_status(client, "2025-12-03")

        # Non-year failures are not silently allowed through the fallback.
        client.json.return_value = {"stat": "error", "queryYear": 2027}
        with self.assertRaisesRegex(ValueError, "來源狀態異常"):
            market_session_status(client, "2026-12-03")

    def test_actual_row_year_is_verified_and_live_same_year_wins(self):
        client = Mock()
        holiday = ["2027-12-24", "行憲紀念日", "補假"]
        client.json.return_value = {
            "stat": "ok", "queryYear": 2026,
            "fields": ["日期", "名稱", "說明"],
            "data": [holiday],
        }
        with self.assertRaises(TwseScheduleYearMismatch):
            parse_twse_holiday(client.json.return_value, "2026-12-03")
        client.json.return_value["data"] = [["2026-12-03", "測試休市", "放假"]]
        self.assertEqual(market_session_status(client, "2026-12-03")["source"], TWSE_HOLIDAY)
        client.text.assert_not_called()

    def test_dgpa_requires_matching_date_and_taipei_full_day_stop_work(self):
        closed = """
        <h2>115年 10月 23日 天然災害停止上班及上課情形</h2>
        <tr><td headers="city_Name Taipei City"><font>臺北市</font></td>
        <td><font>今天停止上班、停止上課。</font></td></tr>
        """
        open_day = closed.replace("今天停止上班、停止上課。", "今天照常上班、照常上課。")
        afternoon_only = closed.replace("今天停止上班、停止上課。", "今天下午停止上班、停止上課。")
        morning = closed.replace("今天停止上班、停止上課。", "今天上午停止上班、停止上課。")
        self.assertTrue(parse_dgpa_taipei_closure(closed, "2026-10-23"))
        self.assertTrue(parse_dgpa_taipei_closure(morning, "2026-10-23"))
        self.assertFalse(parse_dgpa_taipei_closure(open_day, "2026-10-23"))
        self.assertFalse(parse_dgpa_taipei_closure(afternoon_only, "2026-10-23"))
        no_closure = """
        <h2>115年 10月 27日 天然災害停止上班及上課情形</h2>
        <table><tr><td>無停班停課訊息。</td></tr></table>
        """
        self.assertFalse(parse_dgpa_taipei_closure(no_closure, "2026-10-27"))
        ambiguous_no_closure = no_closure.replace("無停班停課訊息。", "無停班停課訊息仍在確認中。")
        duplicate_no_closure = no_closure.replace(
            "</table>", "<tr><td>無停班停課訊息。</td></tr></table>")
        conflicting_closure = no_closure.replace(
            "</table>", "<tr><td>臺北市</td><td>今天停止上班、停止上課。</td></tr></table>")
        with self.assertRaisesRegex(ValueError, "唯一臺北市"):
            parse_dgpa_taipei_closure(ambiguous_no_closure, "2026-10-27")
        with self.assertRaisesRegex(ValueError, "唯一臺北市"):
            parse_dgpa_taipei_closure(duplicate_no_closure, "2026-10-27")
        self.assertTrue(parse_dgpa_taipei_closure(conflicting_closure, "2026-10-27"))
        missing_taipei_without_clear_open_status = no_closure.replace("無停班停課訊息。", "資料更新中")
        with self.assertRaisesRegex(ValueError, "唯一臺北市"):
            parse_dgpa_taipei_closure(missing_taipei_without_clear_open_status, "2026-10-27")
        conflicting_markers_open = closed.replace(
            "今天停止上班、停止上課。", "今天停止上班，但照常上班。")
        conflicting_markers_pending = closed.replace(
            "今天停止上班、停止上課。", "今天停止上班，尚未宣布。")
        with self.assertRaisesRegex(ValueError, "無法判定"):
            parse_dgpa_taipei_closure(conflicting_markers_open, "2026-10-23")
        with self.assertRaisesRegex(ValueError, "無法判定"):
            parse_dgpa_taipei_closure(conflicting_markers_pending, "2026-10-23")
        with self.assertRaisesRegex(ValueError, "日期"):
            parse_dgpa_taipei_closure(closed, "2026-10-24")


if __name__ == "__main__":
    unittest.main()
