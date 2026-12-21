"""正規化ロジックのテスト。実行: python -m unittest discover tests"""
import sys
import io
import unittest
from pathlib import Path
from unittest.mock import patch
from urllib.error import HTTPError

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from kenchiku_kokuji.common import (  # noqa: E402
    extract_kanpo_page, fetch, kanji_to_int, normalize_vertical_text,
    parse_era_date, parse_notice_number)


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


class _FakeRect:
    def __init__(self, x0, y0, x1, y1):
        self.x0, self.y0, self.x1, self.y1 = x0, y0, x1, y1
        self.width = x1 - x0
        self.height = y1 - y0


class _FakePage:
    def __init__(self, width, height, lines, rules=()):
        self.rect = _FakeRect(0, 0, width, height)
        self._lines = lines
        self._rules = rules

    def get_text(self, mode="text"):
        assert mode == "dict"
        return {"blocks": [{"type": 0, "lines": self._lines}]}

    def get_drawings(self):
        return [{"rect": _FakeRect(*r)} for r in self._rules]


def _span_line(x0, y0, x1, y1, text, size=8.0, direction=(0.0, 1.0)):
    return {
        "dir": direction,
        "bbox": (x0, y0, x1, y1),
        "spans": [{"bbox": (x0, y0, x1, y1), "size": size, "text": text}],
    }


class TestExtractKanpoPage(unittest.TestCase):
    def test_reorders_out_of_order_stream_and_marks_section_boundaries(self):
        from kenchiku_kokuji.source_kanpo import _slice_notice_from_pages

        # 実際の官報PDF(20261210h01846 p7)と同様に、箇条書きと大見出しが
        # PDFストリームの先頭に配置された状態を再現する
        lines = [
            # 第2段の箇条書き(1420号本文)と大見出しがストリーム先頭にある
            _span_line(541, 252, 549, 340, "一代表者の氏名の変更"),
            _span_line(526, 264, 534, 336, "変更前旧氏名"),
            _span_line(510, 264, 518, 336, "変更後新氏名"),
            _span_line(396, 312, 410, 382, "国会事項", size=14.0),
            _span_line(527, 680, 541, 750, "人事異動", size=14.0),
            # 欄外ランニングヘッダ(除外対象)
            _span_line(88, 44, 457, 54, "令和\ue892年\ue88b\ue88c月\ue88b\ue88a日木曜日第\ue88b\ue892\ue88e\ue890号官報", size=10.0, direction=(1.0, 0.0)),
            # 第1段の1420号見出しと発令文
            _span_line(152, 68, 160, 240, "〇国土交通省告示第千四百二十号"),
            _span_line(136, 68, 144, 240, "マンションの管理の適正化の推進に関する法律の規定に基づき公示する。"),
            _span_line(120, 68, 128, 200, "令和八年十二月十日国土交通大臣井林辰憲"),
            # 第2段の国会事項本文・第4段の人事異動本文がストリーム末尾にある
            _span_line(350, 252, 358, 420, "衆議院議案提出無関係な記事。"),
            _span_line(490, 620, 498, 790, "内閣特命全権大使本官を免ずる。"),
        ]
        rules = [(46, 241, 549, 241.5), (46, 425, 549, 425.5), (46, 609, 549, 609.5)]
        page = _FakePage(595, 842, lines, rules)
        text = extract_kanpo_page(page)
        self.assertNotIn("木曜日", text)
        self.assertIn("〇国会事項", text)
        sliced = _slice_notice_from_pages([text], "国土交通省", 1420)
        self.assertIn("一代表者の氏名の変更", sliced)
        self.assertIn("変更後新氏名", sliced)
        self.assertNotIn("国会事項", sliced)
        self.assertNotIn("衆議院", sliced)
        self.assertNotIn("特命全権大使", sliced)

    def test_two_tier_spanning_band_not_split_without_divider_rule(self):
        # 上2段通し(y=241の段区切り罫線なし)では長い縦書き列が分断されない
        lines = [
            _span_line(500, 68, 508, 220, "〇国土交通省告示第千三百九十四号"),
            _span_line(484, 68, 492, 235, "土地区画整理法の規定により"),
            _span_line(484, 255, 492, 420, "縦覧に供するため告示する。"),
            _span_line(468, 68, 476, 200, "一縦覧開始の日令和八年十二月四日"),
        ]
        rules = [(46, 425, 549, 425.5), (46, 609, 549, 609.5)]
        page = _FakePage(595, 842, lines, rules)
        text = extract_kanpo_page(page)
        self.assertIn("土地区画整理法の規定により縦覧に供するため告示する。", text)

    def test_landscape_vertical_section_header_combined_and_marked(self):
        # 横向きページ(842x595)の縦書き「公」「告」(14pt)も結合して境界化する
        lines = [
            _span_line(88, 44, 457, 54, "令和\ue892年官報", size=10.0, direction=(1.0, 0.0)),
            _span_line(527, 128, 541, 142, "公", size=14.0),
            _span_line(527, 184, 541, 198, "告", size=14.0),
            _span_line(482, 90, 492, 207, "相続財産清算人の選任", size=9.0),
        ]
        page = _FakePage(842, 595, lines)
        text = extract_kanpo_page(page)
        self.assertIn("〇公告", text)
        self.assertNotIn("令和\ue892年", text)

    def test_transposed_rect_and_partial_divider_rule(self):
        from kenchiku_kokuji.source_kanpo import _slice_notice_from_pages

        # page.rect が 842x595 と転置され、かつ右端が2段通し・左半分に部分段罫線があるケース
        lines = [
            _span_line(500, 68, 508, 400, "右端の二段通し記事。"),
            _span_line(350, 68, 358, 220, "〇国土交通省告示第千百六十八号"),
            _span_line(334, 68, 342, 220, "都市計画事業の事業計画を承認した。"),
            _span_line(350, 255, 358, 410, "〇国土交通省告示第千百七十一号"),
            _span_line(334, 255, 342, 410, "砂防法の土地を指定する。"),
            _span_line(350, 440, 358, 600, "三段目の別記事。"),
            _span_line(350, 630, 358, 780, "四段目の別記事。"),
        ]
        rules = [
            (46, 241, 406, 241.5),   # 左側のみ部分段区切り線(幅360)
            (46, 425, 549, 425.5),   # 全幅段区切り線(幅503)
            (46, 609, 549, 609.5),   # 全幅段区切り線(幅503)
        ]
        page = _FakePage(842, 595, lines, rules)
        text = extract_kanpo_page(page)
        sliced = _slice_notice_from_pages([text], "国土交通省", 1168)
        self.assertIn("都市計画事業の事業計画を承認した。", sliced)
        self.assertNotIn("千百七十一号", sliced)
        self.assertNotIn("砂防法", sliced)

    def test_horizontal_line_leading_short_spans_not_split_as_tatechuyoko(self):
        from kenchiku_kokuji.source_kanpo import _slice_notice_from_pages

        # 縦書き表と横書き告示が混在しても、横書き行の先頭2文字スパン("〇国"等)が
        # 縦中横と誤認されて引きちぎられないこと
        lines = [
            _span_line(46, 80, 62, 90, "〇国", direction=(1.0, 0.0)),
            _span_line(62, 80, 220, 90, "土交通省告示第三百九十七号", direction=(1.0, 0.0)),
            _span_line(46, 100, 56, 110, "建", direction=(1.0, 0.0)),
            _span_line(56, 100, 260, 110, "築基準法の規定に基づき改正する。", direction=(1.0, 0.0)),
            # 同じページの下段に縦書きの文字量が多いケースを再現
            _span_line(500, 440, 508, 600, "縦書きの別表セル内容が長く続く文字列のダミーデータ" * 3, direction=(0.0, 1.0)),
        ]
        rules = [(46, 425, 549, 425.5)]
        page = _FakePage(595, 842, lines, rules)
        text = extract_kanpo_page(page)
        sliced = _slice_notice_from_pages([text], "国土交通省", 397)
        self.assertIn("国土交通省告示第三百九十七号", sliced)
        self.assertIn("建築基準法の規定に基づき改正する。", sliced)


if __name__ == "__main__":
    unittest.main()
