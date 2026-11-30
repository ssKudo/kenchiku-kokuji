"""domain.json・AMEND_REF・官報本文切り出しのテスト。実行: python -m unittest discover tests"""
import datetime
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from urllib.error import HTTPError, URLError

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from kenchiku_kokuji.common import is_excluded, load_domain  # noqa: E402
from kenchiku_kokuji.source_kanpo import (  # noqa: E402
    _domain_match, _parse_entry_number, _parse_entry_numbers,
    _slice_notice_from_pages, extract_amend_targets, load_inventory)


class TestDomainConfig(unittest.TestCase):
    def test_load_domain_has_single_source_keys(self):
        domain = load_domain()
        for key in ("law_names", "org_keywords", "title_keywords",
                    "issuer_keywords", "exclude_keywords"):
            self.assertIn(key, domain)
            self.assertTrue(domain[key])
        self.assertIn("建築", domain["title_keywords"])
        self.assertIn("消防", domain["issuer_keywords"]["mic"])

    def test_noise_filtering_precision(self):
        domain = load_domain()
        # 港湾・航空・船舶・鉄道・車両などは除外される
        for title in (
            "港湾法の規定に基づく告示",
            "航空法施行規則の規定により指定する件",
            "船舶安全法の規定に基づく技術基準",
            "道路運送車両法に基づく型式指定",
            "鉄道事業法に基づく安全基準",
        ):
            self.assertTrue(is_excluded(title, domain), title)
            self.assertFalse(_domain_match(title, "mlit", domain, set()), title)

        # 「自動車の転回広場」のような正当な建築告示は除外されない
        legit = "建築基準法施行令第百四十四条の四の規定により定める自動車の転回広場に関する基準"
        self.assertFalse(is_excluded(legit, domain))
        self.assertTrue(_domain_match(legit, "mlit", domain, set()))

    def test_existing_notices_jsonl_loads_cleanly(self):
        ledger = Path(__file__).resolve().parents[1] / "data" / "notices.jsonl"
        if not ledger.exists():
            self.skipTest("data/notices.jsonl not present")
        lines = [line for line in ledger.read_text(encoding="utf-8").splitlines() if line.strip()]
        self.assertGreater(len(lines), 0)
        sample = json.loads(lines[0])
        self.assertIn("id", sample)
        self.assertIn("title", sample)


class TestAmendRef(unittest.TestCase):
    def test_arabic_era_year(self):
        targets = extract_amend_targets("平成30年国土交通省告示第1086号の一部を改正する件")
        self.assertEqual(targets, ["mlit-2018-1086"])

    def test_kanji_era_year_and_gannen(self):
        self.assertEqual(
            extract_amend_targets("昭和五十六年建設省告示第千百号の一部を改正する件"),
            ["kensetsu-1981-1100"],
        )
        self.assertEqual(
            extract_amend_targets("令和元年国土交通省告示第百号の一部を改正する件"),
            ["mlit-2019-100"],
        )

    def test_multi_target_amendment(self):
        title = (
            "昭和五十六年建設省告示第千百号及び"
            "平成十二年建設省告示第千四百六十一号の一部を改正する件"
        )
        self.assertEqual(
            extract_amend_targets(title),
            ["kensetsu-1981-1100", "kensetsu-2000-1461"],
        )

    def test_domain_match_tier2_multi_target(self):
        domain = load_domain()
        title = (
            "昭和五十六年建設省告示第千百号及び"
            "平成十二年建設省告示第千四百六十一号の一部を改正する件"
        )
        self.assertTrue(_domain_match(title, "mlit", domain, {"kensetsu-2000-1461"}))
        self.assertFalse(_domain_match(title, "mlit", domain, {"kensetsu-1970-1"}))

    def test_non_amendment_citation_ignored(self):
        self.assertEqual(
            extract_amend_targets("昭和五十六年建設省告示第千百号の規定に基づき定める件"),
            [],
        )


class TestEntryNumberParsing(unittest.TestCase):
    def test_unknown_issuer_resets_last_issuer(self):
        mlit = ("mlit", "国土交通省")
        for expr in (
            "近畿地方整備局一一六",
            "関東地方整備局二五七、二五八",
            "関東地方整備局二三九〜二四三",
            "関東地方整備局告示第百号",
            "国土交通局一〇",
        ):
            entries, last = _parse_entry_numbers(expr, mlit)
            self.assertEqual(entries, [], expr)
            self.assertIsNone(last, expr)
            # 直後の「(同…)」は誤帰属されない
            k, f, n, last2 = _parse_entry_number("同二五九", last)
            self.assertEqual((k, f, n, last2), (None, None, None, None), expr)

    def test_exact_match_joint_fdma_and_expansion(self):
        entries, last = _parse_entry_numbers("消防庁三", None)
        self.assertEqual(entries, [("fdma", "消防庁", 3)])
        self.assertEqual(last, ("fdma", "消防庁"))

        entries, last = _parse_entry_numbers("総務・国土交通一", None)
        self.assertEqual(entries, [("joint-mic-mlit", "総務省・国土交通省", 1)])
        self.assertEqual(last, ("joint-mic-mlit", "総務省・国土交通省"))

        entries, last = _parse_entry_numbers("国土交通省一〇、一二〜一四", None)
        self.assertEqual(
            entries,
            [
                ("mlit", "国土交通省", 10),
                ("mlit", "国土交通省", 12),
                ("mlit", "国土交通省", 13),
                ("mlit", "国土交通省", 14),
            ],
        )
        self.assertEqual(last, ("mlit", "国土交通省"))

        entries, last = _parse_entry_numbers("同一五、一六", last)
        self.assertEqual(entries, [("mlit", "国土交通省", 15), ("mlit", "国土交通省", 16)])


class TestSliceNoticePreservesStructure(unittest.TestCase):
    def test_preserves_newlines_and_no_3page_or_12000_cap(self):
        long_para = "建築基準法施行令の規定により次のように定める。\n" + ("第一項の規定。\n" * 1800)
        self.assertGreater(len(long_para), 12000)
        pages = [
            "〇国土交通省告示\n第千三百十六号\n" + long_para[:4000],
            long_para[4000:8000],
            long_para[8000:12000],
            long_para[12000:],
            "〇総務省告示第三百号\n別の告示。",
        ]
        sliced = _slice_notice_from_pages(pages, "国土交通省", 1316)
        self.assertIn("\n", sliced)
        self.assertGreater(len(sliced), 12000)
        self.assertTrue(sliced.startswith("国土交通省告示\n第千三百十六号"))
        self.assertNotIn("総務省告示", sliced)

    def test_does_not_truncate_at_inline_citation_and_stops_at_bureau_or_section(self):
        pages = [
            "〇国土交通省告示第千三百五十二号\n"
            "建築基準法の規定に基づき、平成十一年建設省告示第千二百八十七号の一部を次のように改正する。\n"
            "令和八年十一月十七日\n国土交通大臣井林辰憲\n"
            "第一条 本文の続きがここにある。\n"
            "〇関東地方整備局告示第二百三十二号\n道路の区域を変更した。",
        ]
        sliced = _slice_notice_from_pages(pages, "国土交通省", 1352)
        self.assertIn("平成十一年建設省告示第千二百八十七号", sliced)
        self.assertIn("第一条 本文の続きがここにある。", sliced)
        self.assertNotIn("関東地方整備局告示", sliced)

    def test_stops_at_kana_agency_and_section_boundaries(self):
        p_kana = [
            "〇国土交通省告示第百号\n建築基準法に基づく本文。\n"
            "〇デジタル庁告示第一号\n別の機関の告示。"
        ]
        s_kana = _slice_notice_from_pages(p_kana, "国土交通省", 100)
        self.assertIn("建築基準法に基づく本文。", s_kana)
        self.assertNotIn("デジタル庁告示", s_kana)

        for marker in ("\ue88f人事異動", "官報国会事項", "〇公告", "\ue890官庁報告"):
            pages = [f"〇国土交通省告示第二百号\n建築基準法の本文。\n{marker}\n無関係な記事。"]
            sliced = _slice_notice_from_pages(pages, "国土交通省", 200)
            self.assertIn("建築基準法の本文。", sliced, marker)
            self.assertNotIn("無関係な記事", sliced, marker)

    def test_normalizes_vertical_one_char_per_line(self):
        body = (
            "〇国土交通省告示第千三百五十三号"
            "建築基準法施行令（以下「令」という。）の規定に基づき定める。"
            "令和八年十一月十八日国土交通大臣井林辰憲"
            "〇総務省告示第一号別の告示。"
        )
        vertical_page = "\n".join(body)
        sliced = _slice_notice_from_pages([vertical_page], "国土交通省", 1353)
        self.assertIn("国土交通省告示第千三百五十三号", sliced)
        self.assertIn("（以下「令」という。）の規定に基づき定める。\n令和八年", sliced)
        self.assertNotIn("総務省告示", sliced)


class TestLoadInventoryState(unittest.TestCase):
    def test_overlap_and_404_advances_but_5xx_halts_last_checked(self):
        domain = load_domain()
        with tempfile.TemporaryDirectory() as td:
            data_dir = Path(td)
            (data_dir / "kanpo_state.json").write_text(
                json.dumps({"last_checked": "2026-11-25"}), encoding="utf-8"
            )
            called_urls: list[str] = []

            def fake_fetch(url, retries=1, timeout=30):
                called_urls.append(url)
                if "20261125" in url:
                    return b"<html></html>"
                if "20261126" in url:
                    raise HTTPError(url, 404, "Not Found", {}, io.BytesIO(b""))
                if "20261127" in url:
                    raise HTTPError(url, 503, "Service Unavailable", {}, io.BytesIO(b""))
                return b"<html></html>"

            with patch("kenchiku_kokuji.source_kanpo.fetch", side_effect=fake_fetch), \
                    patch("kenchiku_kokuji.source_kanpo.time.sleep"):
                _, state = load_inventory(
                    data_dir, domain, set(), today=datetime.date(2026, 11, 28)
                )
            # 1日オーバーラップで 11-25 から再走査される
            self.assertTrue(any("20261125" in u for u in called_urls))
            # 11-26 (404 休刊日) までは進むが、11-27 (503) 以降は進めない
            self.assertEqual(state["last_checked"], "2026-11-26")

    def test_network_error_on_first_day_keeps_previous_last_checked(self):
        domain = load_domain()
        with tempfile.TemporaryDirectory() as td:
            data_dir = Path(td)
            (data_dir / "kanpo_state.json").write_text(
                json.dumps({"last_checked": "2026-11-25"}), encoding="utf-8"
            )

            def fake_fetch(url, retries=1, timeout=30):
                raise URLError("connection reset")

            with patch("kenchiku_kokuji.source_kanpo.fetch", side_effect=fake_fetch), \
                    patch("kenchiku_kokuji.source_kanpo.time.sleep"):
                _, state = load_inventory(
                    data_dir, domain, set(), today=datetime.date(2026, 11, 27)
                )
            self.assertEqual(state["last_checked"], "2026-11-25")

    def test_local_bureau_same_marker_not_misattributed_in_load_inventory(self):
        domain = load_domain()
        html = (
            '<a href="20261130h01838/20261130h018380006f.html">'
            '<span class="text">道路に関する件（関東地方整備局二五七、二五八）</span>'
            '<span class="date">6</span></a>'
            '<a href="20261130h01838/20261130h018380007f.html">'
            '<span class="text">都市計画に関する件（同二五九）</span>'
            '<span class="date">7</span></a>'
        ).encode("utf-8")
        with tempfile.TemporaryDirectory() as td:
            data_dir = Path(td)
            (data_dir / "kanpo_state.json").write_text(
                json.dumps({"last_checked": "2026-11-30"}), encoding="utf-8"
            )
            with patch("kenchiku_kokuji.source_kanpo.fetch", return_value=html), \
                    patch("kenchiku_kokuji.source_kanpo.time.sleep"):
                recs, state = load_inventory(
                    data_dir, domain, set(), today=datetime.date(2026, 11, 30)
                )
            self.assertEqual(recs, [])
            self.assertEqual(state["last_checked"], "2026-11-30")


if __name__ == "__main__":
    unittest.main()
