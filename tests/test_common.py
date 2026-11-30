"""正規化ロジックのテスト。実行: python -m unittest discover tests"""
import sys
import io
import unittest
from pathlib import Path
from unittest.mock import patch
from urllib.error import HTTPError

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from kenchiku_kokuji.common import (  # noqa: E402
    fetch, kanji_to_int, normalize_vertical_text, parse_era_date,
    parse_notice_number)


class TestNormalize(unittest.TestCase):
    def test_kanji(self):
        self.assertEqual(kanji_to_int("千四百三十八"), 1438)
        self.assertEqual(kanji_to_int("千二十四"), 1024)
        self.assertEqual(kanji_to_int("千百"), 1100)
        self.assertEqual(kanji_to_int("十"), 10)
        self.assertEqual(kanji_to_int("一〇二四"), 1024)
        self.assertEqual(kanji_to_int("１０２４"), 1024)
        self.assertEqual(kanji_to_int("386"), 386)
        self.assertIsNone(kanji_to_int(""))

    def test_era_date(self):
        self.assertEqual(parse_era_date("令和8年10月30日公布"), "2026-10-30")
        self.assertEqual(parse_era_date("平成31年1月1日"), "2019-01-01")
        self.assertEqual(parse_era_date("令和元年6月25日"), "2019-06-25")

    def test_number(self):
        p = parse_notice_number("国土交通省告示第386号", "2019-03-20")
        self.assertEqual((p["issuer"], p["year"], p["number"]), ("mlit", 2019, 386))
        p = parse_notice_number("平成30年国土交通省告示第1086号", None)
        self.assertEqual((p["issuer"], p["year"], p["number"]), ("mlit", 2018, 1086))
        p = parse_notice_number("建設省告示第千三百九十九号", "2000-12-01")
        self.assertEqual((p["issuer"], p["year"], p["number"]), ("kensetsu", 2000, 1399))
        p = parse_notice_number("令和8年厚生労働省・国土交通省・環境省告示第2号", None)
        self.assertEqual(p["year"], 2026)
        self.assertEqual(p["number"], 2)
        self.assertTrue(p["issuer"].startswith("joint-"))


class TestNormalizeVerticalText(unittest.TestCase):
    def test_vertical_one_char_per_line_is_joined_and_sentence_broken(self):
        sample = (
            "国土交通省告示第千三百五十三号"
            "建築基準法施行令（以下「令」という。）に基づき定める。"
            "令和八年十一月十八日国土交通大臣井林辰憲"
            "基準を次に掲げるものとする。「引用文。」『二重引用。』終わり。"
        )
        vertical = "\n".join(sample)
        normalized = normalize_vertical_text(vertical)
        self.assertIn("（以下「令」という。）に基づき定める。\n令和八年", normalized)
        self.assertIn("ものとする。「引用文。」『二重引用。』終わり。", normalized)
        self.assertNotIn("（以下「令」という。\n）", normalized)
        self.assertNotIn("「引用文。\n」", normalized)
        self.assertNotIn("『二重引用。\n』", normalized)
        self.assertNotIn("国\n土", normalized)

    def test_horizontal_paragraphs_preserved_unchanged(self):
        horizontal = "\n".join([f"第{i}条 建築基準法施行令の規定に基づき定める。" for i in range(1, 30)])
        self.assertEqual(normalize_vertical_text(horizontal), horizontal)

    def test_short_text_under_20_lines_preserved(self):
        short_vert = "\n".join("あいうえおかきくけこ")
        self.assertEqual(normalize_vertical_text(short_vert), short_vert)


class TestFetch404(unittest.TestCase):
    def test_http_404_raises_immediately_without_retry(self):
        err = HTTPError("https://example.com/404", 404, "Not Found", {}, io.BytesIO(b""))
        with patch("kenchiku_kokuji.common.urlopen", side_effect=err) as mock_open, \
                patch("kenchiku_kokuji.common.time.sleep") as mock_sleep:
            with self.assertRaises(HTTPError) as ctx:
                fetch("https://example.com/404", retries=2)
            self.assertEqual(ctx.exception.code, 404)
            self.assertEqual(mock_open.call_count, 1)
            mock_sleep.assert_not_called()

    def test_http_503_retries(self):
        err = HTTPError("https://example.com/503", 503, "Unavailable", {}, io.BytesIO(b""))
        with patch("kenchiku_kokuji.common.urlopen", side_effect=err) as mock_open, \
                patch("kenchiku_kokuji.common.time.sleep") as mock_sleep:
            with self.assertRaises(HTTPError) as ctx:
                fetch("https://example.com/503", retries=1)
            self.assertEqual(ctx.exception.code, 503)
            self.assertEqual(mock_open.call_count, 2)
            self.assertEqual(mock_sleep.call_count, 1)


class TestWebHeading(unittest.TestCase):
    def test_heading_with_enforcement_date(self):
        from kenchiku_kokuji.source_web import HEADING
        m = HEADING.search("【令和8年3月3日公布・令和8年5月29日施行】")
        self.assertIsNotNone(m)
        self.assertEqual(parse_era_date(m.group(1)), "2026-03-03")

    def test_parse_web_html_year_mismatch_does_not_clobber_sibling_entries(self):
        from kenchiku_kokuji.source_web import parse_web_html
        html = """
        <h3>【令和8年3月3日公布】</h3>
        <p>○再掲の告示（令和7年国土交通省告示第100号）<a href="/common/a.pdf">本文</a></p>
        <p>○当年の告示（令和8年国土交通省告示第200号）<a href="/common/b.pdf">本文</a></p>
        """
        recs = parse_web_html(html)
        by_id = {r["id"]: r for r in recs}
        self.assertIsNone(by_id["mlit-2025-100"]["date"])
        self.assertIn("heading year != notice year", by_id["mlit-2025-100"]["date_note"])
        self.assertEqual(by_id["mlit-2026-200"]["date"], "2026-03-03")
        self.assertEqual(by_id["mlit-2026-200"]["date_note"], "")


if __name__ == "__main__":
    unittest.main()
