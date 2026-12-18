"""
從「業務執行管控表」(Google Drive 上的 .xlsx) 抓 Exhibition / Sourcing 分頁的 EBS 截止日。

  - 檔案要設成「知道連結的人都能檢視」，GitHub Actions 才下載得到
  - 換年度的新檔：改環境變數 EBS_SHEET_ID（或改下面的預設值）
  - 欄位靠標題列找（Event／展覽名稱、Deadline／EBS Deadline、EBS Open、Event Date／展覽檔期、PM／承辦人／Colleague），
    所以欄位順序變了、中間插欄位都沒關係；分頁裡有好幾段表格、每段重複標題列也可以
  - 合併儲存格會先展開（同一格合併給好幾列的截止日，每列都拿得到），再把同日期的展覽合成一項
"""
import datetime as dt
import io
import re

import requests

SHEET_ID = "1aFR82hgzjJqA4_yOtLV1eD4qQs7UO1MI"


def sheet_url(sheet_id=SHEET_ID):
    return f"https://docs.google.com/spreadsheets/d/{sheet_id}/edit"


def download_xlsx(sheet_id=SHEET_ID):
    urls = [
        f"https://docs.google.com/spreadsheets/d/{sheet_id}/export?format=xlsx",
        f"https://drive.google.com/uc?export=download&id={sheet_id}",
    ]
    errs = []
    for u in urls:
        try:
            r = requests.get(u, timeout=60, allow_redirects=True)
            if r.status_code == 200 and r.content[:2] == b"PK":   # xlsx 是 zip 檔
                return r.content
            errs.append(f"{u} → HTTP {r.status_code}（{r.headers.get('content-type', '')}）")
        except Exception as e:
            errs.append(f"{u} → {e}")
    raise RuntimeError("下載不到管控表，請確認共用設定是「知道連結的人」：" + "；".join(errs))


# ---------- 日期 ----------
DATE_RES = [
    (re.compile(r"(\d{4})\s*[/\-.年]\s*(\d{1,2})\s*[/\-.月]\s*(\d{1,2})"), "ymd"),
    (re.compile(r"(\d{1,2})\s*月\s*(\d{1,2})\s*[日號号]?"), "md"),
    (re.compile(r"(?<![\d/])(\d{1,2})/(\d{1,2})(?![\d/])"), "md"),
]


def _dates_in(text):
    """回傳 [(位置, 年或 None, 月, 日), ...]，照出現順序"""
    hits, used = [], []
    for rx, kind in DATE_RES:
        for m in rx.finditer(text):
            if any(m.start() < e and m.end() > s for s, e in used):
                continue
            used.append((m.start(), m.end()))
            if kind == "ymd":
                hits.append((m.start(), int(m[1]), int(m[2]), int(m[3])))
            else:
                hits.append((m.start(), None, int(m[1]), int(m[2])))
    return sorted(hits)


def _mk(y, m, d):
    try:
        return dt.date(y, m, d)
    except ValueError:
        return None


def parse_event_start(v, year):
    """展覽／活動的開始日。沒寫年份就用分頁名稱的年份（例如 Exhibition 2027）"""
    if isinstance(v, dt.datetime):
        return v.date()
    if isinstance(v, dt.date):
        return v
    hits = _dates_in(str(v or ""))
    if not hits:
        return None
    _, y, m, d = hits[0]
    return _mk(y or year, m, d)


def parse_deadline(v, event, year):
    """
    回傳 (日期, 提醒文字)。
    - 沒寫年份：取「在活動開始日之前、最接近」的那一年（截止日一定在活動前）
    - 寫了年份但比活動早一年以上（例如 2026/2/26 對 2027/4 的展）：當作年份打錯，改成活動前那一年，並註記
    - 一格裡有好幾個日期（例如「2026/2/26 (2/12)」）：用第一個，其餘原文照樣顯示
    """
    typed = isinstance(v, (dt.date, dt.datetime))   # Excel 日期格：畫面上常不顯示年份，年份不對就默默修正
    if isinstance(v, dt.datetime):
        v = v.date()
    if isinstance(v, dt.date):
        hits = [(0, v.year, v.month, v.day)]
    else:
        hits = _dates_in(str(v or ""))
    if not hits:
        return None, ""
    _, y, m, d = hits[0]
    note = ""
    if y:
        got = _mk(y, m, d)
        if got and event and (event - got).days > 300:
            fixed = _guess_year(m, d, event, year)
            if fixed and fixed != got:
                if not typed:
                    note = f"表上寫 {got:%Y/%m/%d}，年份可能打錯，先當作 {fixed:%Y/%m/%d}"
                got = fixed
        return got, note
    return _guess_year(m, d, event, year), note


def _guess_year(m, d, event, year):
    ref = event or dt.date(year, 6, 30)
    cands = [c for c in (_mk(ref.year - 1, m, d), _mk(ref.year, m, d)) if c]
    before = [c for c in cands if c <= ref]
    return max(before) if before else (min(cands) if cands else None)


# ---------- 表格 ----------
COLS = {
    "name": [r"^event$", r"展覽名稱", r"exhibition name"],
    "date": [r"event date", r"展覽檔期", r"exhibition date"],
    "open": [r"ebs open"],
    "deadline": [r"deadline", r"截止"],
    "pm": [r"^pm$", r"承辦人", r"colleague"],
    "category": [r"^category$"],
}


def _norm(v):
    return re.sub(r"\s+", " ", str(v or "")).strip()


def _header_map(row):
    found = {}
    for i, v in enumerate(row):
        t = _norm(v).lower()
        if not t:
            continue
        for key, pats in COLS.items():
            if key not in found and any(re.search(p, t) for p in pats):
                found[key] = i
                break
    return found if "name" in found and "deadline" in found else None


def filled_rows(ws):
    """讀出整張分頁，合併儲存格的值複製到每一格"""
    rows = [list(r) for r in ws.iter_rows(values_only=True)]
    for rng in ws.merged_cells.ranges:
        v = ws.cell(rng.min_row, rng.min_col).value
        for r in range(rng.min_row, rng.max_row + 1):
            for c in range(rng.min_col, rng.max_col + 1):
                if r - 1 < len(rows):
                    row = rows[r - 1]
                    while len(row) < c:
                        row.append(None)
                    row[c - 1] = v
    return rows


def parse_sheet(rows, kind, year, today):
    hdr, items = None, []
    for row in rows:
        h = _header_map(row)
        if h:
            hdr = h
            continue
        if not hdr:
            continue
        get = lambda k: row[hdr[k]] if k in hdr and hdr[k] < len(row) else None
        name = _norm(get("name"))
        raw_dl = get("deadline")
        if not name or raw_dl in (None, ""):
            continue
        event = parse_event_start(get("date"), year)
        dl, note = parse_deadline(raw_dl, event, year)
        if not dl:
            continue
        op, _ = parse_deadline(get("open"), event, year) if get("open") not in (None, "") else (None, "")
        raw_txt = f"{dl.month}/{dl.day}" if isinstance(raw_dl, (dt.date, dt.datetime)) else _norm(raw_dl)
        items.append({
            "kind": kind,
            "name": name,
            "eventDate": event.isoformat() if event else "",
            "eventText": _norm(get("date")) if not isinstance(get("date"), (dt.date, dt.datetime)) else event.isoformat(),
            "deadline": dl.isoformat(),
            "deadlineText": raw_txt,
            "ebsOpen": op.isoformat() if op else "",
            "pm": [p for p in [_norm(get("pm"))] if p],
            "category": _norm(get("category")),
            "note": note,
        })
    # 同一個截止日＋同一個活動日 → 合成一項（合併儲存格展開後會有好幾列）
    merged = {}
    for it in items:
        k = (it["kind"], it["deadline"], it["eventDate"])
        if k not in merged:
            merged[k] = dict(it, names=[it["name"]])
        else:
            m = merged[k]
            if it["name"] not in m["names"]:
                m["names"].append(it["name"])
            for p in it["pm"]:
                if p not in m["pm"]:
                    m["pm"].append(p)
    out = []
    for m in merged.values():
        m["name"] = " / ".join(m.pop("names"))
        out.append(m)
    return out


def fetch_ebs(sheet_id=SHEET_ID, today=None, content=None):
    from openpyxl import load_workbook
    today = today or dt.date.today()
    wb = load_workbook(io.BytesIO(content or download_xlsx(sheet_id)), data_only=True)
    items, tabs = [], []
    for ws in wb.worksheets:
        title = ws.title.strip()
        low = title.lower()
        kind = "Exhibition" if low.startswith("exhibition") else "Sourcing" if low.startswith("sourcing") else None
        if not kind:
            continue
        y = re.search(r"(20\d{2})", title)
        year = int(y[1]) if y else today.year
        got = parse_sheet(filled_rows(ws), kind, year, today)
        tabs.append(f"{title}（{len(got)} 項）")
        items += got
    if not tabs:
        raise RuntimeError("管控表裡找不到 Exhibition／Sourcing 分頁")
    items.sort(key=lambda x: (x["deadline"], x["kind"], x["name"]))
    return items, tabs
