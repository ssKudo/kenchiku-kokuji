"""共通ユーティリティ: 元号・漢数字の正規化、告示IDの生成、HTTP取得。

告示の文書番号は資料によって表記が揺れる(例: 1024 / １０２４ / 千二十四 /
一〇二四)。ここで半角アラビア数字に統一し、(発出者, 西暦年, 番号) を
一意キーとして扱えるようにする。
"""
from __future__ import annotations

import json
import re
import time
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, urlopen

USER_AGENT = "kenchiku-kokuji/0.1 (public-source archive; polite crawler)"
DEFAULT_DOMAIN_PATH = Path(__file__).resolve().parents[2] / "config" / "domain.json"

ERA_OFFSET = {"明治": 1867, "大正": 1911, "昭和": 1925, "平成": 1988, "令和": 2018}
KANJI_DIGIT = {"〇": 0, "一": 1, "二": 2, "三": 3, "四": 4, "五": 5,
               "六": 6, "七": 7, "八": 8, "九": 9}
FULLWIDTH = str.maketrans("０１２３４５６７８９", "0123456789")


def kanji_to_int(s: str) -> int | None:
    """漢数字(千四百三十八など)・アラビア数字・混在を int に変換する。"""
    s = s.translate(FULLWIDTH).strip()
    if not s:
        return None
    if s.isdigit():
        return int(s)
    if not any(u in s for u in "十百千万") and all(c in KANJI_DIGIT for c in s):
        # 位取り表記(一〇二四 = 1024)
        return int("".join(str(KANJI_DIGIT[c]) for c in s))
    total, cur, seen = 0, 0, False
    for ch in s:
        if ch in KANJI_DIGIT:
            cur = KANJI_DIGIT[ch]
            seen = True
        elif ch == "十":
            total += (cur or 1) * 10
            cur = 0
            seen = True
        elif ch == "百":
            total += (cur or 1) * 100
            cur = 0
            seen = True
        elif ch == "千":
            total += (cur or 1) * 1000
            cur = 0
            seen = True
        elif ch == "万":
            total = (total + cur) * 10000
            cur = 0
            seen = True
        else:
            return None
    return total + cur if seen else None


def era_to_gregorian(era: str, year: int) -> int:
    return ERA_OFFSET[era] + year


def parse_era_date(text: str) -> str | None:
    """「令和8年10月30日」「平成30年9月10日」などを ISO 日付に変換する。"""
    text = text.translate(FULLWIDTH)
    m = re.search(r"(明治|大正|昭和|平成|令和)(元|\d+)年(\d+)月(\d+)日", text)
    if not m:
        return None
    y = 1 if m.group(2) == "元" else int(m.group(2))
    return f"{era_to_gregorian(m.group(1), y):04d}-{int(m.group(3)):02d}-{int(m.group(4)):02d}"


# 発出者の正規化キー
ISSUER_KEYS = [
    ("建設省", "kensetsu"),
    ("国土交通省", "mlit"),
    ("厚生労働省", "mhlw"),
    ("環境省", "env"),
    ("経済産業省", "meti"),
    ("総務省", "mic"),
    ("法務省", "moj"),
    ("農林水産省", "maff"),
    ("財務省", "mof"),
    ("文部科学省", "mext"),
    ("外務省", "mofa"),
    ("防衛省", "mod"),
    ("消防庁", "fdma"),
    ("自治省", "mha"),
    ("国家公安委員会", "npsc"),
]


def parse_notice_number(number_raw: str, date_iso: str | None) -> dict:
    """文書番号文字列から (issuer_key, year, number) を取り出す。

    例:
      "国土交通省告示第386号" + date 2019-03-20 -> mlit / 2019 / 386
      "平成30年国土交通省告示第1086号"          -> mlit / 2018 / 1086
      "建設省告示第千三百九十九号" + date       -> kensetsu / year / 1399
      "令和8年国土交通省告示第1316号"           -> mlit / 2026 / 1316
      "令和8年厚生労働省・国土交通省・環境省告示第2号" -> joint / 2026 / 2
      "昭和39年消防庁告示7"                     -> fdma / 1964 / 7
    """
    raw = number_raw.translate(FULLWIDTH)
    m = re.search(r"第([〇一二三四五六七八九十百千万\d]+)号", raw)
    if not m:
        m = re.search(r"告示(?:第)?([〇一二三四五六七八九十百千万\d]+)(?:号)?", raw)
    number = kanji_to_int(m.group(1)) if m else None

    year = None
    em = re.search(r"(明治|大正|昭和|平成|令和)(元|\d+)\.?年", raw)
    if em:
        y = 1 if em.group(2) == "元" else int(em.group(2))
        year = era_to_gregorian(em.group(1), y)
    elif date_iso:
        year = int(date_iso[:4])

    issuers = [key for name, key in ISSUER_KEYS if name in raw]
    if len(issuers) >= 2:
        issuer = "joint-" + "-".join(sorted(set(issuers)))
    elif issuers:
        issuer = issuers[0]
    else:
        issuer = "unknown"
    return {"issuer": issuer, "year": year, "number": number}


def make_id(issuer: str, year: int | None, number: int | None, fallback: str) -> str:
    if year is not None and number is not None:
        return f"{issuer}-{year}-{number}"
    return fallback


def load_domain(path: Path | None = None) -> dict:
    """ドメイン定義(config/domain.json)を読み込む。"""
    target = path or DEFAULT_DOMAIN_PATH
    return json.loads(target.read_text(encoding="utf-8"))


def is_excluded(text: str, domain: dict) -> bool:
    """非建築系ノイズの除外キーワードに該当するか判定する。"""
    return any(kw in text for kw in domain.get("exclude_keywords", []))


def strip_ws_with_map(raw: str) -> tuple[str, list[int]]:
    """空白除去済み文字列と、除去後インデックス→元文字列インデックスの対応表を返す。"""
    chars: list[str] = []
    pos_map: list[int] = []
    for i, ch in enumerate(raw):
        if not ch.isspace():
            chars.append(ch)
            pos_map.append(i)
    return "".join(chars), pos_map


def slice_raw_by_norm(raw: str, pos_map: list[int], norm_len: int,
                      start: int, end: int) -> str:
    """空白除去済みテキスト上の範囲 [start, end) を元テキストから改行保持で切り出す。"""
    if start >= norm_len or start >= end:
        return ""
    raw_start = pos_map[start]
    raw_end = pos_map[end] if end < norm_len else len(raw)
    return raw[raw_start:raw_end].strip()


def normalize_vertical_text(text: str) -> str:
    """縦書きPDF由来の「1文字1行」テキストを連続テキスト＋句点改行に正規化する。

    非空行が20行以上かつ長さ2文字以下の行が7割以上を占める場合のみ縦書き由来と判定し、
    それ以外（横書きの段落改行テキストなど）はそのまま返す。
    """
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    if len(lines) < 20:
        return text
    short_lines = sum(1 for line in lines if len(line) <= 2)
    if short_lines / len(lines) < 0.7:
        return text
    joined = "".join(lines)
    return re.sub(r"。(?![）」「』])", "。\n", joined).strip()


KANPO_SECTION_TITLES = frozenset({
    "国会事項", "人事異動", "叙位・叙勲", "叙位", "叙勲",
    "皇室事項", "官庁報告", "地方自治事項", "公告", "資料",
})


def extract_kanpo_page(page) -> str:
    """官報PDF 1ページを読み順（段ごと上→下、縦書きは右→左）に復元してテキスト化する。

    官報PDFでは箇条書きや大見出し（「国会事項」「人事異動」「官庁報告」等）が
    本文とは別の描画ストリームに置かれるため、単純な page.get_text() では本文欠落や
    大見出しの前後入れ替わりが起きる。本関数は水平の段区切り罫線と各スパンの座標・
    文字方向を使って本来の読み順を復元し、欄外ヘッダ（令和○年…官報）を除外する。
    """
    w, h = page.rect.width, page.rect.height
    d = page.get_text("dict")
    v_chars = 0
    h_chars = 0
    spans: list[dict] = []
    for b in d.get("blocks", []):
        if b.get("type") != 0:
            continue
        for ln in b.get("lines", []):
            dx, dy = ln["dir"]
            is_vert = abs(dy) > abs(dx)
            for s in ln.get("spans", []):
                t = s.get("text", "")
                if not t.strip():
                    continue
                x0, y0, x1, y1 = s["bbox"]
                if y1 < 60.0:
                    continue  # 欄外ランニングヘッダ（日付・号数・官報・ページ番号）を除外
                if is_vert:
                    v_chars += len(t.strip())
                else:
                    h_chars += len(t.strip())
                spans.append({
                    "x0": x0, "y0": y0, "x1": x1, "y1": y1,
                    "xc": (x0 + x1) / 2.0, "yc": (y0 + y1) / 2.0,
                    "size": float(s.get("size", 0.0)),
                    "is_vert": is_vert,
                    "text": t,
                })
    if not spans:
        return ""

    # 横書き優位ページは通常の読み順（上→下、左→右）を保ちつつヘッダ除外・大見出し標識付与
    if v_chars <= h_chars:
        out: list[str] = []
        for b in d.get("blocks", []):
            if b.get("type") != 0:
                continue
            for ln in b.get("lines", []):
                if ln["bbox"][3] < 60.0:
                    continue
                ln_spans = [s for s in ln.get("spans", []) if s.get("text", "").strip()]
                if not ln_spans:
                    continue
                txt = "".join(s["text"] for s in ln_spans).strip()
                max_sz = max(float(s.get("size", 0.0)) for s in ln_spans)
                nt = re.sub(r"\s+", "", txt)
                if nt in KANPO_SECTION_TITLES and max_sz >= 11.0:
                    out.append(f"〇{nt}")
                else:
                    out.append(txt)
        return "\n".join(out)

    # ページ幅の7.5割以上を占める水平段区切り罫線から大段境界を動的検出
    # (一部官報PDFは page.rect の幅・高さが転置されているため、実際の描画領域基準で判定する)
    content_min_x = min(s["x0"] for s in spans)
    content_max_x = max(s["x1"] for s in spans)
    content_w = max(content_max_x - content_min_x, 1.0)
    content_max_y = max(s["y1"] for s in spans)

    all_hrules: list[tuple[float, float, float, float]] = []
    for dr in page.get_drawings():
        r = dr["rect"]
        if r.height < 3.0 and 160.0 < r.y0 < content_max_y - 120.0 and r.width >= 100.0:
            all_hrules.append((float(r.y0), float(r.x0), float(r.x1), float(r.width)))

    major_ys = [y for y, _x0, _x1, rw in all_hrules if rw >= content_w * 0.75]
    cuts: list[float] = []
    for y in sorted(major_ys):
        if not cuts or y - (cuts[-1] - 2.0) > 20.0:
            cuts.append(y + 2.0)

    def _band_of(yc: float) -> int:
        for bi, c in enumerate(cuts):
            if yc < c:
                return bi
        return len(cuts)

    by_band: list[list[dict]] = [[] for _ in range(len(cuts) + 1)]
    for sp in spans:
        by_band[_band_of(sp["yc"])].append(sp)

    def _emit_region(region_spans: list[dict]) -> list[str]:
        if not region_spans:
            return []
        v_raw = [s for s in region_spans if s["is_vert"]]
        h_raw = [s for s in region_spans if not s["is_vert"]]
        region_v_chars = sum(len(s["text"].strip()) for s in v_raw)
        region_h_chars = sum(len(s["text"].strip()) for s in h_raw)

        # 領域内が横書き優位なら、全スパンを横書き行（y昇順・x昇順）として復元する
        if region_h_chars >= region_v_chars:
            all_h = sorted(region_spans, key=lambda s: (s["yc"], s["x0"]))
            h_lines: list[dict] = []
            for sp in all_h:
                if not h_lines or abs(sp["yc"] - h_lines[-1]["yc"]) > 4.5:
                    h_lines.append({"yc": sp["yc"], "spans": [sp]})
                else:
                    h_lines[-1]["spans"].append(sp)
            res_h: list[str] = []
            for ln in h_lines:
                ln["spans"].sort(key=lambda s: s["x0"])
                txt = "".join(s["text"] for s in ln["spans"]).strip()
                max_sz = max(s["size"] for s in ln["spans"])
                nt = re.sub(r"\s+", "", txt)
                if nt in KANPO_SECTION_TITLES and max_sz >= 11.0:
                    txt = f"〇{nt}"
                res_h.append(txt)
            return res_h

        v_spans: list[dict] = list(v_raw)
        h_spans: list[dict] = []
        for sp in h_raw:
            # 同一列（xc ± 4.5pt）に縦書きスパンがあり、かつ右隣に連続する横書きスパンが無い
            # 短いスパンだけを縦中横として縦書き列に合流させる
            same_y_h = any(
                other is not sp and abs(other["yc"] - sp["yc"]) <= 4.5 and other["x0"] >= sp["x1"] - 2.0
                for other in h_raw
            )
            on_vert_col = any(abs(vs["xc"] - sp["xc"]) <= 4.5 for vs in v_raw)
            if (
                not same_y_h
                and on_vert_col
                and (sp["x1"] - sp["x0"] <= 18.0)
                and len(sp["text"].strip()) <= 4
            ):
                v_spans.append(sp)
            else:
                h_spans.append(sp)

        items: list[tuple[float, list[str]]] = []

        # 縦書き列を x_center 降順（右→左）にクラスタリング
        v_spans.sort(key=lambda s: (-s["xc"], s["y0"]))
        v_cols: list[dict] = []
        for sp in v_spans:
            if not v_cols or abs(sp["xc"] - v_cols[-1]["xc"]) > 4.5:
                v_cols.append({"xc": sp["xc"], "x1": sp["x1"], "spans": [sp]})
            else:
                v_cols[-1]["spans"].append(sp)
                v_cols[-1]["x1"] = max(v_cols[-1]["x1"], sp["x1"])
        for col in v_cols:
            col["spans"].sort(key=lambda s: (s["y0"], s["x0"]))
            txt = "".join(s["text"] for s in col["spans"]).strip()
            max_sz = max(s["size"] for s in col["spans"])
            nt = re.sub(r"\s+", "", txt)
            if nt in KANPO_SECTION_TITLES and max_sz >= 11.0:
                txt = f"〇{nt}"
            items.append((col["x1"], [txt]))

        # 同じ段内に横書きブロックが混在する場合は上→下、左→右で結合して右端位置に配置
        if h_spans:
            h_spans.sort(key=lambda s: (s["yc"], s["x0"]))
            h_lines: list[dict] = []
            for sp in h_spans:
                if not h_lines or abs(sp["yc"] - h_lines[-1]["yc"]) > 4.5:
                    h_lines.append({"yc": sp["yc"], "x1": sp["x1"], "spans": [sp]})
                else:
                    h_lines[-1]["spans"].append(sp)
                    h_lines[-1]["x1"] = max(h_lines[-1]["x1"], sp["x1"])
            block_x1 = max(ln["x1"] for ln in h_lines)
            block_texts: list[str] = []
            for ln in h_lines:
                ln["spans"].sort(key=lambda s: s["x0"])
                txt = "".join(s["text"] for s in ln["spans"]).strip()
                max_sz = max(s["size"] for s in ln["spans"])
                nt = re.sub(r"\s+", "", txt)
                if nt in KANPO_SECTION_TITLES and max_sz >= 11.0:
                    txt = f"〇{nt}"
                block_texts.append(txt)
            items.append((block_x1, block_texts))

        items.sort(key=lambda it: -it[0])
        res: list[str] = []
        for _, lines in items:
            res.extend(lines)
        return res

    out_lines: list[str] = []
    for bi, band in enumerate(by_band):
        if not band:
            continue
        band_top = cuts[bi - 1] if bi > 0 else 60.0
        band_bottom = cuts[bi] if bi < len(cuts) else content_max_y + 10.0
        # 2段通し大段の片側だけが部分水平罫線で上下2段に割られているレイアウトに対応
        partial_rules = [
            (ry, rx0, rx1, rw)
            for ry, rx0, rx1, rw in all_hrules
            if rw >= content_w * 0.45
            and rw < content_w * 0.75
            and (band_top + 120.0) < ry < (band_bottom - 120.0)
        ]
        if (band_bottom - band_top) > 260.0 and partial_rules:
            ry, rx0, rx1, _ = max(partial_rules, key=lambda r: r[3])
            right_spans = [s for s in band if s["xc"] > rx1 + 2.0]
            mid_upper = [s for s in band if (rx0 - 2.0) <= s["xc"] <= (rx1 + 2.0) and s["yc"] < ry + 2.0]
            mid_lower = [s for s in band if (rx0 - 2.0) <= s["xc"] <= (rx1 + 2.0) and s["yc"] >= ry + 2.0]
            left_spans = [s for s in band if s["xc"] < rx0 - 2.0]
            for region in (right_spans, mid_upper, mid_lower, left_spans):
                out_lines.extend(_emit_region(region))
        else:
            out_lines.extend(_emit_region(band))
    return "\n".join(out_lines)


def extract_kanpo_pages(pdf_bytes: bytes) -> list[str]:
    """官報PDFバイト列から各ページの読み順復元済みテキスト列を返す。"""
    import pymupdf

    doc = pymupdf.open(stream=pdf_bytes, filetype="pdf")
    return [extract_kanpo_page(doc[i]) for i in range(doc.page_count)]


def fetch(url: str, timeout: int = 30, retries: int = 2) -> bytes:
    """礼儀正しい取得: 明示的なUA、リトライは控えめに。HTTP 404 はリトライせず即送出。"""
    last: Exception | None = None
    for attempt in range(retries + 1):
        try:
            req = Request(url, headers={"User-Agent": USER_AGENT})
            with urlopen(req, timeout=timeout) as resp:
                return resp.read()
        except HTTPError as e:
            if e.code == 404:
                raise
            last = e
            if attempt < retries:
                time.sleep(2 * (attempt + 1))
        except Exception as e:  # noqa: BLE001 - 呼び出し側で status に記録する
            last = e
            if attempt < retries:
                time.sleep(2 * (attempt + 1))
    raise last  # type: ignore[misc]
