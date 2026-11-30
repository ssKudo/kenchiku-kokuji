"""obtain_text のページ直取りテスト。実行: python -m unittest discover tests"""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from kenchiku_kokuji.build import accept_page_text, decode_html, merge  # noqa: E402


def _page(title, body):
    return ("<html><head><title>国土交通省</title></head><body>"
            f"<h1>{title}</h1><p>{body}</p>"
            "<p>All Rights Reserved, Copyright (C) 2003, Ministry of Land, "
            "Infrastructure and Transport</p>"
            "</body></html>")


class TestAcceptPageText(unittest.TestCase):
    def test_short_notice_accepted(self):
        # 実測: kensetsu-1962-2754 のSGMLページは全文で約410字
        title = ("建設業法施行令第二十七条の七の規定による二級の技術検定に合格した"
                 "者について免除する一級の技術検定の実地試験")
        body = ("昭和三十七年十一月一日 建設省告示第二千七百五十四号 "
                "建設業法施行令第二十七条の七の規定により二級の技術検定に合格した"
                "者について免除する一級の技術検定の実地試験の一部は、検定種目を"
                "建設機械施工とする場合における二級の技術検定の実地試験において"
                "合格した科目に関するものとする。")
        text, how = accept_page_text(_page(title, body), title)
        self.assertEqual(how, "page_text_short")
        self.assertIn("建設機械施工", text)

    def test_long_page_unchanged(self):
        title = "なんらかの告示の件名"
        text, how = accept_page_text(_page(title, "あ" * 900), title)
        self.assertEqual(how, "page_text")

    def test_title_missing_rejected(self):
        html = _page("別の告示の件名", "x" * 300)
        text, how = accept_page_text(html, "求める告示の件名がここに入る")
        self.assertEqual((text, how), ("", "no_text_found"))

    def test_tiny_page_rejected(self):
        title = "短い件名"
        text, how = accept_page_text(_page(title, "短"), title)
        self.assertEqual((text, how), ("", "no_text_found"))


class TestDecodeHtml(unittest.TestCase):
    def test_shift_jis_page(self):
        # 実測: 国交省SGML原文ページは charset=shift_jis 宣言。
        # UTF-8決め打ちでは文字化けし、タイトル照合が効かず no_text_found になった。
        title = ("建築基準法施行令第百四十四条の四第一項第一号ハの規定により"
                 "国土交通大臣が定める自動車の転回広場に関する基準")
        html = ("<html><head><meta http-equiv=\"Content-Type\" "
                "content=\"text/html; charset=shift_jis\"></head><body>"
                f"<h1>{title}</h1><p>一 道の中心線からの水平距離が二メートルを"
                "こえる区域内において小型四輪自動車のうち最大なものが二台以上"
                "停車することができるものであること。</p></body></html>")
        text = decode_html(html.encode("shift_jis"), title)
        self.assertIn(title, text)
        self.assertIn("小型四輪自動車", text)

    def test_utf8_page_without_meta(self):
        title = "なんらかの告示の件名"
        html = f"<html><body><h1>{title}</h1><p>本文あいうえお。</p></body></html>"
        text = decode_html(html.encode("utf-8"), title)
        self.assertIn(title, text)


class TestHtmlNewlines(unittest.TestCase):
    def test_paragraphs_and_br_preserve_newlines(self):
        title = "建築基準法に基づく告示の件名テスト"
        html = (f"<html><body><h1>{title}</h1>"
                "<p>第一段落の本文。<br>改行後の本文。</p>"
                f"<p>{'あ' * 850}</p></body></html>")
        text, how = accept_page_text(html, title)
        self.assertEqual(how, "page_text")
        self.assertIn(f"{title}\n第一段落の本文。\n改行後の本文。\n", text)


class TestMerge(unittest.TestCase):
    def test_merge_deduplicates_and_enriches(self):
        inv1 = [{
            "id": "mlit-2025-100",
            "title": "短い件名",
            "date": "2025-04-01",
            "org": "",
            "document_url": "",
            "sources": [{"type": "excel", "page_url": "https://example.com/1"}],
            "attachments": [{"label": "別表1", "url": "https://example.com/a1.pdf"}],
        }]
        inv2 = [{
            "id": "mlit-2025-100",
            "title": "より詳細な建築基準法に基づく告示の件名",
            "date": "2025-04-01",
            "org": "住宅局",
            "document_url": "https://example.com/doc.pdf",
            "sources": [
                {"type": "excel", "page_url": "https://example.com/1"},
                {"type": "web", "page_url": "https://example.com/2"},
            ],
            "attachments": [
                {"label": "別表1", "url": "https://example.com/a1.pdf"},
                {"label": "別表2", "url": "https://example.com/a2.pdf"},
            ],
        }, {
            "id": "kensetsu-1970-1",
            "title": "古い告示",
            "date": "1970-01-10",
            "org": "建設省",
            "document_url": "https://example.com/old.html",
            "sources": [{"type": "excel", "page_url": "https://example.com/1"}],
            "attachments": [],
        }]
        merged = merge(inv1, inv2)
        self.assertEqual([r["id"] for r in merged], ["kensetsu-1970-1", "mlit-2025-100"])
        rec = merged[1]
        self.assertEqual(rec["title"], "より詳細な建築基準法に基づく告示の件名")
        self.assertEqual(rec["org"], "住宅局")
        self.assertEqual(rec["document_url"], "https://example.com/doc.pdf")
        self.assertEqual([s["type"] for s in rec["sources"]], ["excel", "web"])
        self.assertEqual(len(rec["attachments"]), 2)

    def test_merge_upgrades_kanpo_url_to_official_url(self):
        kanpo = [{
            "id": "mlit-2026-1353",
            "title": "地上部分の層間変形角を百五十分の一以内とすることを要しない建築物を定める件",
            "date": "2026-11-18",
            "org": "",
            "document_url": "https://www.kanpo.go.jp/20261118/20261118h01831/20261118h018310005f.html",
            "sources": [{"type": "kanpo", "page_url": "https://www.kanpo.go.jp/20261118/20261118.fullcontents.html"}],
            "attachments": [],
        }]
        web = [{
            "id": "mlit-2026-1353",
            "title": "地上部分の層間変形角を百五十分の一以内とすることを要しない建築物を定める件",
            "date": "2026-11-18",
            "org": "",
            "document_url": "https://www.mlit.go.jp/common/001999999.pdf",
            "sources": [{"type": "web", "page_url": "https://www.mlit.go.jp/jutakukentiku/build/jutakukentiku_house_tk_000096.html"}],
            "attachments": [],
        }]
        merged = merge(kanpo, web)
        self.assertEqual(merged[0]["document_url"], "https://www.mlit.go.jp/common/001999999.pdf")
        # 逆順でも非官報の公式URLは官報URLで上書きされない
        merged_rev = merge(web, kanpo)
        self.assertEqual(merged_rev[0]["document_url"], "https://www.mlit.go.jp/common/001999999.pdf")


class TestBuildUpgradeAndRepair(unittest.TestCase):
    def test_build_upgrades_kanpo_cache_when_official_url_arrives_and_pops_inline(self):
        import json
        import tempfile
        from unittest.mock import patch
        from kenchiku_kokuji.build import build

        with tempfile.TemporaryDirectory() as td:
            data_dir = Path(td)
            texts_dir = data_dir / "texts"
            texts_dir.mkdir()
            (texts_dir / "mlit-2026-1353.txt").write_text("官報キャッシュ本文", encoding="utf-8")
            old_rec = {
                "id": "mlit-2026-1353",
                "title": "テスト告示",
                "date": "2026-11-18",
                "document_url": "https://www.kanpo.go.jp/20261118/test.html",
                "sources": [{"type": "kanpo", "page_url": "https://www.kanpo.go.jp/20261118/toc.html"}],
                "attachments": [],
                "text_file": "texts/mlit-2026-1353.txt",
                "text_chars": 8,
                "text_sha256": "oldhash",
                "text_how": "kanpo_article",
            }
            (data_dir / "notices.jsonl").write_text(
                json.dumps(old_rec, ensure_ascii=False) + "\n", encoding="utf-8"
            )
            upgraded_input = [{
                **old_rec,
                "document_url": "https://www.mlit.go.jp/common/001999999.pdf",
                "text_inline": "不要なインライン本文",
            }]
            with patch("kenchiku_kokuji.build.obtain_text", return_value=("公式PDF全文" * 200, "pdf")), \
                    patch("kenchiku_kokuji.build.time.sleep"):
                out = build(upgraded_input, data_dir)
            self.assertEqual(out[0]["text_how"], "pdf")
            self.assertEqual(out[0]["text_status"], "ok")
            self.assertNotIn("text_inline", out[0])
            self.assertEqual(
                (texts_dir / "mlit-2026-1353.txt").read_text(encoding="utf-8"),
                "公式PDF全文" * 200,
            )

    def test_build_keeps_kanpo_cache_when_upgrade_fetch_fails(self):
        import json
        import tempfile
        from unittest.mock import patch
        from kenchiku_kokuji.build import build

        with tempfile.TemporaryDirectory() as td:
            data_dir = Path(td)
            texts_dir = data_dir / "texts"
            texts_dir.mkdir()
            (texts_dir / "mlit-2026-1353.txt").write_text("官報キャッシュ本文", encoding="utf-8")
            old_rec = {
                "id": "mlit-2026-1353",
                "title": "テスト告示",
                "date": "2026-11-18",
                "document_url": "https://www.kanpo.go.jp/20261118/test.html",
                "sources": [{"type": "kanpo", "page_url": "https://www.kanpo.go.jp/20261118/toc.html"}],
                "attachments": [],
                "text_file": "texts/mlit-2026-1353.txt",
                "text_chars": 8,
                "text_sha256": "oldhash",
                "text_how": "kanpo_article",
            }
            (data_dir / "notices.jsonl").write_text(
                json.dumps(old_rec, ensure_ascii=False) + "\n", encoding="utf-8"
            )
            upgraded_input = [{
                **old_rec,
                "document_url": "https://www.mlit.go.jp/common/001999999.pdf",
                "text_inline": "残ってはいけない",
            }]
            with patch("kenchiku_kokuji.build.obtain_text", return_value=("", "fetch_error:URLError")):
                out = build(upgraded_input, data_dir)
            self.assertEqual(out[0]["text_how"], "kanpo_article")
            self.assertNotIn("text_inline", out[0])
            self.assertEqual(
                (texts_dir / "mlit-2026-1353.txt").read_text(encoding="utf-8"),
                "官報キャッシュ本文",
            )

    def test_repair_and_prune_merges_missing_number_duplicates(self):
        from kenchiku_kokuji.build import repair_and_prune
        from kenchiku_kokuji.common import load_domain

        domain = load_domain()
        recs = [
            {
                "id": "excel-291",
                "title": "建築基準法施行令第七十六条第二項の規定に基づく基準",
                "number_raw": "建設省告示第百十号",
                "issuer": "kensetsu",
                "year": 1971,
                "number": None,
                "date": "1971-01-29",
                "org": "国土交通省住宅局",
                "document_url": "https://www.mlit.go.jp/a.pdf",
                "sources": [{"type": "excel", "page_url": "https://www.mlit.go.jp/notice/"}],
                "attachments": [],
                "text_file": "texts/excel-291.txt",
                "text_chars": 3198,
                "text_sha256": "aaa",
                "text_how": "pdf",
            },
            {
                "id": "kensetsu-1971-110",
                "title": "建築基準法施行令第七十六条第二項の規定に基づく基準",
                "number_raw": "建設省告示第百十号",
                "issuer": "kensetsu",
                "year": 1971,
                "number": 110,
                "date": "1971-01-29",
                "org": "建設省",
                "document_url": "https://www.mlit.go.jp/a.pdf",
                "sources": [{"type": "ndl", "page_url": "https://hourei.ndl.go.jp/1"}],
                "attachments": [],
                "text_file": "texts/kensetsu-1971-110.txt",
                "text_chars": 3160,
                "text_sha256": "bbb",
                "text_how": "pdf",
            },
        ]
        cleaned = repair_and_prune(recs, domain)
        self.assertEqual([r["id"] for r in cleaned], ["kensetsu-1971-110"])
        self.assertEqual(cleaned[0]["number"], 110)
        self.assertEqual(cleaned[0]["text_file"], "texts/kensetsu-1971-110.txt")


if __name__ == "__main__":
    unittest.main()
