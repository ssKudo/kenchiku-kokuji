"""一次情報源3: 官報(インターネット版・無料公開分)。

直近90日分の官報は国立印刷局のサイトで無料公開されている。号ごとの
「目次」ページ /{YYYYMMDD}/{YYYYMMDD}.fullcontents.html から告示の
見出し(件名・発出者・番号・掲載ページ)を拾い、ドメインに合うものを
台帳に登録する。本文は号の全ページテキスト(PDFのOCR層)を
空白除去して正規化し、告示の見出し位置で切り出して取得する。

チェック済みの日付は data/kanpo_state.json に持ち、未チェック分だけを
処理する。無料窓(90日)より前には遡らない(有料検索サービスの領域)。
窓より短い間隔で回し続ける限り「今日から未来」の分は無料で蓄積できる。

目次での番号表記は「(国土交通一三一六)」のような略式が基本で、
「(同…)」は直前の発出者の略。改正告示は件名が「平成○年○○省告示
第○号の一部を改正する件」となり根拠法令名が出ないため、被改正告示が
台帳に既にある場合もドメイン内とみなす(第2ティア)。
"""
from __future__ import annotations

import datetime
import json
import re
import time
from pathlib import Path
from urllib.error import HTTPError
from urllib.parse import urljoin

from .common import (ERA_OFFSET, ISSUER_KEYS, extract_kanpo_page, fetch,
                     is_excluded, kanji_to_int, make_id,
                     normalize_vertical_text, parse_notice_number,
                     slice_raw_by_norm, strip_ws_with_map)

BASE = "https://www.kanpo.go.jp"
FREE_WINDOW_DAYS = 89
STATE_FILE = "kanpo_state.json"
JST = datetime.timezone(datetime.timedelta(hours=9))

ENTRY = re.compile(
    r'<a[^>]+href="([^"]+)"[^>]*>\s*<span class="text">(.*?)</span>\s*'
    r'<span class="date">(\d+)</span>', re.S)
FULL_LINK = re.compile(r'href="([^"]*full\d+f\.html)"')
NUMBER_PART = re.compile(r"[（(]([^）)]+)[）)]\s*$")
ABBREV = {
    "国土交通": ("mlit", "国土交通省"), "厚生労働": ("mhlw", "厚生労働省"),
    "農林水産": ("maff", "農林水産省"), "法務": ("moj", "法務省"),
    "総務": ("mic", "総務省"), "財務": ("mof", "財務省"),
    "経済産業": ("meti", "経済産業省"), "環境": ("env", "環境省"),
    "文部科学": ("mext", "文部科学省"), "外務": ("mofa", "外務省"),
    "防衛": ("mod", "防衛省"), "内閣府": ("cao", "内閣府"),
    "金融": ("fsa", "金融庁"), "消費者": ("caa", "消費者庁"),
    "こども家庭": ("cfa", "こども家庭庁"), "デジタル": ("digital", "デジタル庁"),
    "復興": ("reconstruction", "復興庁"), "公安": ("npa", "国家公安委員会"),
    "消防庁": ("fdma", "消防庁"),
}
_ISSUER_EXACT: dict[str, tuple[str, str]] = {}
for _ab, (_k, _f) in ABBREV.items():
    _ISSUER_EXACT[_ab] = (_k, _f)
    _ISSUER_EXACT[_f] = (_k, _f)
_KEY_TO_FULL: dict[str, str] = {k: f for k, f in ABBREV.values()} | {k: n for n, k in ISSUER_KEYS}
_KANPO_NUM_EXPR = re.compile(
    r"^(.+?)([〇一二三四五六七八九]+(?:[、,〜～]同?[〇一二三四五六七八九]+)*)$"
)

HEADING = re.compile(
    r"[一-龥ぁ-んァ-ヶー・]{2,24}(?:省|庁|局|委員会|府|院)告示第[〇一二三四五六七八九十百千]+号"
)
REF_NEXT = set("のにをはがへと、。）」』及等（")
SECTION_BOUNDARY = re.compile(
    r"(?:〇|[\ue880-\ue8ff]|官報)(?:国会事項|人事異動|叙位・叙勲|叙位|叙勲|皇室事項|官庁報告|地方自治事項|公告|資料)"
)
AMEND_REF = re.compile(
    r"(明治|大正|昭和|平成|令和)(元|[〇一二三四五六七八九十百千\d]+)年"
    r"([^、。\n（）()「」]{1,30}?)告示第([〇一二三四五六七八九十百千万\d]+)号"
)
KAN = "〇一二三四五六七八九"


def int_to_kanji(n: int) -> str:
    out = ""
    for dig, unit in ((1000, "千"), (100, "百"), (10, "十"), (1, "")):
        d, n = divmod(n, dig)
        if d:
            out += (KAN[d] if d > 1 or not unit else "") + unit
    return out or "〇"


def _contents_url(d: datetime.date) -> str:
    return f"{BASE}/{d:%Y%m%d}/{d:%Y%m%d}.fullcontents.html"


def _resolve_issuer_head(head: str) -> tuple[str, str] | None:
    """発出者略称・正式名・共管チェーンを (issuer_key, issuer_full) に解決する。"""
    head = head.strip()
    if not head:
        return None
    if "・" in head:
        parts = [p.strip() for p in head.split("・")]
        if not parts or not all(p in _ISSUER_EXACT for p in parts):
            return None
        keys = sorted({_ISSUER_EXACT[p][0] for p in parts})
        full = "・".join(_ISSUER_EXACT[p][1] for p in parts)
        key = keys[0] if len(keys) == 1 else "joint-" + "-".join(keys)
        return key, full
    return _ISSUER_EXACT.get(head)


def _expand_number_expr(expr: str, max_range: int = 20) -> list[int]:
    """カンマ列挙・範囲表記(〜/～)の漢数字列を int リストに展開する。"""
    nums: list[int] = []
    for part in re.split(r"[、,]", expr):
        if not part:
            continue
        if "〜" in part or "～" in part:
            bounds = re.split(r"[〜～]", part, maxsplit=1)
            s_num = kanji_to_int(bounds[0].lstrip("同"))
            e_num = kanji_to_int(bounds[1].lstrip("同"))
            if s_num is None:
                continue
            if e_num is not None and s_num <= e_num and (e_num - s_num) < max_range:
                nums.extend(range(s_num, e_num + 1))
            else:
                nums.append(s_num)
        else:
            n = kanji_to_int(part.lstrip("同"))
            if n is not None:
                nums.append(n)
    return nums


def _parse_entry_numbers(
    inner: str, last_issuer: tuple[str, str] | None
) -> tuple[list[tuple[str, str, int]], tuple[str, str] | None]:
    """目次の略式番号・複数/範囲表記・正式告示番号から
    ([(issuer_key, issuer_full, number), ...], new_last_issuer) を返す。

    未知の発出者（地方整備局など）に当たった場合は last_issuer を None に
    リセットし、直後の「(同…)」への誤帰属を防ぐ。"""
    inner = re.sub(r"\s+", "", inner)
    if "告示第" in inner:
        p = parse_notice_number(inner, None)
        if p["issuer"] == "unknown" or p["number"] is None:
            return [], None
        full = _KEY_TO_FULL.get(p["issuer"])
        if not full:
            head_part = inner.split("告示第", 1)[0]
            head_part = re.sub(
                r"^(?:明治|大正|昭和|平成|令和)(?:元|[〇一二三四五六七八九十百千万\d]+)年",
                "",
                head_part,
            )
            full = head_part or inner
        return [(p["issuer"], full, p["number"])], (p["issuer"], full)

    m = _KANPO_NUM_EXPR.match(inner)
    if not m:
        return [], last_issuer
    head, num_expr = m.group(1), m.group(2)
    if head == "同":
        if last_issuer is None:
            return [], None
        issuer = last_issuer
    else:
        issuer = _resolve_issuer_head(head)
        if issuer is None:
            return [], None
    nums = _expand_number_expr(num_expr)
    if not nums:
        return [], issuer
    return [(issuer[0], issuer[1], n) for n in nums], issuer


def _parse_entry_number(inner: str, last_issuer: tuple[str, str] | None):
    """目次の (国土交通一三一六) / (同一三一七) / (法務省告示第八百四十一号)
    から (issuer_key, issuer_full, number, last_issuer) を返す。"""
    entries, new_last = _parse_entry_numbers(inner, last_issuer)
    if not entries:
        return None, None, None, new_last
    key, full, number = entries[0]
    return key, full, number, new_last


def extract_amend_targets(text: str) -> list[str]:
    """改正件名・冒頭文から被改正告示IDのリストを抽出する（漢数字・複数対象対応）。"""
    idx = text.find("の一部を改正")
    if idx < 0:
        return []
    head = text[:idx]
    ids: list[str] = []
    for m in AMEND_REF.finditer(head):
        y = 1 if m.group(2) == "元" else kanji_to_int(m.group(2))
        if y is None:
            continue
        year = ERA_OFFSET[m.group(1)] + y
        num = kanji_to_int(m.group(4))
        ref_issuer = parse_notice_number(m.group(3) + "告示", None)["issuer"]
        if num is None or ref_issuer == "unknown":
            continue
        rid = make_id(ref_issuer, year, num, "")
        if rid and rid not in ids:
            ids.append(rid)
    return ids


def _domain_match(title: str, issuer_key: str, domain: dict, known_ids: set) -> bool:
    if re.search(r"(省令|政令|府令|勅令)$", title):
        return False  # 目次には省令・政令も並ぶ。告示だけを対象とする
    if is_excluded(title, domain):
        return False
    if issuer_key == "mlit" or issuer_key.startswith("joint-"):
        if any(k in title for k in domain.get("law_names", [])):
            return True
        if any(k in title for k in domain.get("title_keywords", [])):
            return True
        if any(tid in known_ids for tid in extract_amend_targets(title)):
            return True
        return False
    issuer_kws = domain.get("issuer_keywords", {}).get(issuer_key, [])
    if issuer_kws and any(k in title for k in issuer_kws):
        return True
    if any(tid in known_ids for tid in extract_amend_targets(title)):
        return True
    return False


def _issue_pdf_url(sample_page_url: str, issue_dir: str) -> str:
    """号のページViewerから総ページ数を読み、全ページPDFのURLを組み立てる。
    例: .../20261030h01819/pdf/20261030h01819full00010032.pdf"""
    try:
        html = fetch(sample_page_url, retries=1).decode("utf-8", "ignore")
    except Exception:  # noqa: BLE001
        return ""
    text = re.sub(r"<[^>]+>", " ", html)
    m = re.search(r"/\s*(\d{1,4})\s*ページ", text) or re.search(r"/\s*(\d{1,4})", text)
    if not m:
        return ""
    total = int(m.group(1))
    day = issue_dir[:8]
    return f"{BASE}/{day}/{issue_dir}/pdf/{issue_dir}full0001{total:04d}.pdf"


def _slice_notice_from_pages(raw_pages: list[str], issuer_full: str, number: int) -> str:
    """ページ文字列群から見出し位置を空白除去テキストで特定し、本文を切り出す。"""
    raw_full = "\n".join(raw_pages)
    norm_full, pos_map = strip_ws_with_map(raw_full)
    target = f"{issuer_full}告示第{int_to_kanji(number)}号"

    idx = -1
    pos = 0
    while True:
        cand = norm_full.find(target, pos)
        if cand < 0:
            break
        after = cand + len(target)
        if (cand == 0 or norm_full[cand - 1] == "〇") and (
            after >= len(norm_full) or norm_full[after] not in REF_NEXT
        ):
            idx = cand
            break
        pos = cand + 1
    if idx < 0:
        idx = norm_full.find(target)
    if idx < 0:
        return ""

    search_from = idx + len(target)
    end = len(norm_full)
    for m in HEADING.finditer(norm_full, search_from):
        if m.start() > 0 and norm_full[m.start() - 1] == "〇" and (
            m.end() >= len(norm_full) or norm_full[m.end()] not in REF_NEXT
        ):
            end = min(end, m.start() - 1)
            break
    sm = SECTION_BOUNDARY.search(norm_full, search_from)
    if sm:
        end = min(end, sm.start())
    return normalize_vertical_text(slice_raw_by_norm(raw_full, pos_map, len(norm_full), idx, end))


def _slice_notice(pdf_bytes: bytes, issuer_full: str, number: int) -> str:
    import pymupdf

    doc = pymupdf.open(stream=pdf_bytes, filetype="pdf")
    target = f"{issuer_full}告示第{int_to_kanji(number)}号"
    # まず軽量なプレーンテキストで対象告示の掲載ページを特定し、必要ページのみ精密抽出する
    start_page = None
    for i in range(doc.page_count):
        norm_p = re.sub(r"\s+", "", doc[i].get_text())
        pos = 0
        while True:
            cand = norm_p.find(target, pos)
            if cand < 0:
                break
            after = cand + len(target)
            if (cand == 0 or norm_p[cand - 1] == "〇") and (
                after >= len(norm_p) or norm_p[after] not in REF_NEXT
            ):
                start_page = i
                break
            pos = cand + 1
        if start_page is not None:
            break

    if start_page is None:
        raw_pages = [extract_kanpo_page(doc[i]) for i in range(doc.page_count)]
        return _slice_notice_from_pages(raw_pages, issuer_full, number)

    # 開始ページから順に精密抽出し、次の告示見出しまたはセクション境界が出たら打ち切る
    selected: list[str] = []
    for i in range(start_page, doc.page_count):
        page_txt = extract_kanpo_page(doc[i])
        selected.append(page_txt)
        norm_cur = re.sub(r"\s+", "", "\n".join(selected))
        t_idx = norm_cur.find(target)
        if t_idx < 0:
            continue
        search_from = t_idx + len(target)
        if SECTION_BOUNDARY.search(norm_cur, search_from):
            break
        if any(
            m.start() > 0
            and norm_cur[m.start() - 1] == "〇"
            and (m.end() >= len(norm_cur) or norm_cur[m.end()] not in REF_NEXT)
            for m in HEADING.finditer(norm_cur, search_from)
        ):
            break
    return _slice_notice_from_pages(selected, issuer_full, number)


def load_inventory(data_dir: Path, domain: dict, known_ids: set,
                   today: datetime.date | None = None) -> tuple[list[dict], dict]:
    """(レコード列, 更新後の状態) を返す。状態の保存は呼び出し側が行う。"""
    today = today or datetime.datetime.now(JST).date()
    state_path = data_dir / STATE_FILE
    state = {"last_checked": None}
    if state_path.exists():
        state = json.loads(state_path.read_text(encoding="utf-8"))
    earliest = today - datetime.timedelta(days=FREE_WINDOW_DAYS)
    if state.get("last_checked"):
        # 当日午後の特別号外や早朝実行の取りこぼしを防ぐため前回当日から1日オーバーラップ
        start = datetime.date.fromisoformat(state["last_checked"])
        start = max(start, earliest)
    else:
        start = earliest

    records: list[dict] = []
    seen: set[str] = set()
    last_ok: datetime.date | None = None
    failed = False
    d = start
    while d <= today:
        url = _contents_url(d)
        try:
            html = fetch(url, retries=1).decode("utf-8", "ignore")
        except HTTPError as e:
            if e.code == 404:
                # 休刊日などは 404 が返るため正常通過扱い
                if not failed:
                    last_ok = d
            else:
                failed = True
            d += datetime.timedelta(days=1)
            continue
        except Exception:  # noqa: BLE001 - 通信エラー発生日以降は last_checked を進めない
            failed = True
            d += datetime.timedelta(days=1)
            continue

        last_issuer: tuple[str, str] | None = None
        matched: list[dict] = []
        for href, raw_title, page in ENTRY.findall(html):
            title = re.sub(r"\s+", " ", re.sub(r"<[^>]+>", "", raw_title)).strip()
            nm = NUMBER_PART.search(title)
            if not nm:
                continue
            entries, last_issuer = _parse_entry_numbers(nm.group(1), last_issuer)
            if not entries:
                continue
            clean_title = title[: nm.start()].strip()
            issue_dir = href.split("/")[0]
            for issuer_key, issuer_full, number in entries:
                if not _domain_match(clean_title, issuer_key, domain, known_ids):
                    continue
                rid = make_id(issuer_key, d.year, number, fallback=f"kanpo-{d:%Y%m%d}-{len(records)}")
                if rid in seen:
                    continue
                seen.add(rid)
                matched.append({
                    "id": rid, "title": clean_title,
                    "number_raw": f"{issuer_full}告示第{number}号",
                    "issuer": issuer_key, "year": d.year, "number": number,
                    "date": d.isoformat(),
                    "kind": "amendment" if "一部を改正" in clean_title else "enactment",
                    "org": "",
                    "sources": [{"type": "kanpo", "page_url": url}],
                    "document_url": urljoin(url, href),
                    "attachments": [],
                    "kanpo_issue": issue_dir, "kanpo_page": int(page),
                    "issuer_full": issuer_full,
                    "text_inline": "",
                })
        # 号ごとにPDFを1回だけ取得し、一致した告示の本文を切り出す
        day_ok = True
        by_issue: dict[str, list[dict]] = {}
        for rec in matched:
            by_issue.setdefault(rec["kanpo_issue"], []).append(rec)
        for issue_dir, recs in by_issue.items():
            pdf_url = _issue_pdf_url(recs[0]["document_url"], issue_dir)
            if not pdf_url:
                continue
            try:
                pdf_bytes = fetch(pdf_url, retries=1)
            except Exception:  # noqa: BLE001
                day_ok = False
                continue
            for rec in recs:
                rec["kanpo_pdf"] = pdf_url
                rec["text_inline"] = _slice_notice(pdf_bytes, rec["issuer_full"], rec["number"])
                time.sleep(0.1)
        for rec in matched:
            rec.pop("issuer_full", None)
            records.append(rec)
        if day_ok and not failed:
            last_ok = d
        elif not day_ok:
            failed = True
        d += datetime.timedelta(days=1)
        time.sleep(0.2)
    if last_ok is not None:
        prev = state.get("last_checked")
        if not prev or last_ok.isoformat() > prev:
            state["last_checked"] = last_ok.isoformat()
    return records, state


def save_state(data_dir: Path, state: dict) -> None:
    (data_dir / STATE_FILE).write_text(
        json.dumps(state, ensure_ascii=False, indent=1), encoding="utf-8")
