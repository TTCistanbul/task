#!/usr/bin/env python3
"""
買主需求雷達：每週一把「本週優先聯絡」的土耳其公司放進任務追蹤表

  python scripts/radar.py              # 抓新聞 → Gemini 判讀 → 比對買主資料庫 → 寫進 taskTracker
  python scripts/radar.py --dry-run    # 只印出會建立哪些任務，不寫入
  python scripts/radar.py --from data.json --dry-run   # 用已判讀好的訊號（測試用，跳過抓新聞和 Gemini）

任務長什麼樣子：
  - 每週一個大項「買主雷達 W52（12/21）」，每家公司一個子項（同一個 groupId）
  - 子項依「對應展覽」指派給該展的承辦人（從業務執行管控表的 PM 欄，taskTracker/_ebs）；找不到就給 Eva
    → 同一週的大項會出現在不同人的區塊裡，各自只看到自己那幾家
  - 沒點名公司的產業訊號（例如「某車廠擴產，去找它的供應商」）也給 Eva，一則一項
  - 同一家公司 30 天內只出現一次（不管手動跑幾次）

GitHub Secrets：
  FIREBASE_SERVICE_ACCOUNT          任務追蹤表（office-checkin-855a6），已經有了
  GEMINI_API_KEY                    Gemini（可沿用經濟日報那把）
  BUYER_FIREBASE_SERVICE_ACCOUNT    （可選）找買主資料庫（buyer-c7221）；沒有就不比對，任務上標「未比對」
"""
import datetime as dt
import json
import os
import re
import sys
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
from xml.etree import ElementTree as ET

TRT = dt.timezone(dt.timedelta(hours=3))
DEFAULT_OWNER = "Eva"
TOP = 10            # 每週最多幾家公司
REPEAT_DAYS = 30    # 同一家公司 30 天內只出現一次

# ---------- 1. 抓新聞（Google News RSS，最近 7 天） ----------
QUERIES = [
    "yatırım teşvik belgesi aldı",
    "KAP makine yatırımı",
    "kapasite artışı yeni fabrika",
    "otomotiv yan sanayi yatırım",
    "takım tezgahı yatırım",
    "ambalaj makine yatırımı",
    "plastik enjeksiyon yatırım",
    "enerji depolama tesis yatırım",
]


def fetch_news(days=7):
    out, seen = [], set()
    for q in QUERIES:
        url = "https://news.google.com/rss/search?" + urllib.parse.urlencode(
            {"q": f"{q} when:{days}d", "hl": "tr", "gl": "TR", "ceid": "TR:tr"})
        import time
        root = None
        for wait in (0, 10, 30, 60):          # Google News 偶爾回 503：等一下再試
            time.sleep(wait or 2)
            try:
                req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 (compatible; TTC-radar)"})
                root = ET.fromstring(urllib.request.urlopen(req, timeout=30).read())
                break
            except Exception as e:
                err = e
        if root is None:
            print(f"::warning::抓不到「{q}」：{err}")
            continue
        for it in root.iter("item"):
            title = (it.findtext("title") or "").strip()
            key = re.sub(r"\W+", "", title.lower())[:80]
            if not title or key in seen:
                continue
            seen.add(key)
            src = it.find("source")
            out.append({"title": title, "link": it.findtext("link") or "", "date": it.findtext("pubDate") or "",
                        "source": src.text if src is not None else "",
                        "text": re.sub(r"<[^>]+>", " ", it.findtext("description") or "")})
    print(f"新聞 {len(out)} 則")
    return out


# ---------- 2. Gemini 判讀 ----------
SHOWS = ["TIMTOS", "TAIPEI AMPA", "FOOD TAIPEI", "TAIPEI PACK", "TAITRONICS", "Energy Taiwan", "COMPUTEX",
         "Taipei Cycle", "Medical Taiwan", "TaiSPO", "DG Taiwan", "none"]
PROMPT = """You read Turkish business news for a Taiwanese trade office in Istanbul that finds Turkish buyers for Taiwanese products.
Below are numbered news items. Return ONLY a JSON array. Include an object ONLY for items where a Turkish company or industry
invests, expands, builds a plant or buys machines/equipment AND Taiwan could sell something into it. Skip politics, power cuts,
general economy, and items where Taiwan is a poor fit. Each object has these keys, using only facts stated in that item:
i            : the item number
company      : the Turkish company that invests or buys ("" if no single company is named)
web          : its website domain if stated, else ""
industry     : short Turkish industry name, then " · " and Traditional Chinese (e.g. "Ambalaj · 包裝")
what_tr      : what they invest in or buy, one short Turkish sentence
what_zh      : the same in Traditional Chinese
amount       : amount as written, else ""
taiwan_fit   : Taiwanese products that could be offered, in Traditional Chinese
show         : the best Taiwan trade show from this list: {shows}
priority     : true only for machine tools & metalworking, smart manufacturing, auto parts & EV supply chain, plastics & packaging machinery, green energy / storage / recycling
opener_tr    : one polite Turkish sentence a colleague can open a call or email with, referring to the news
opener_zh    : the same in Traditional Chinese
action_zh    : only when company is "": what the team should do, in Traditional Chinese
News items:
{items}"""


GEMINI_MODELS = [m for m in [os.environ.get("GEMINI_MODEL", "").strip(), "gemini-3.5-flash-lite", "gemini-flash-lite-latest", "gemini-flash-latest"] if m]


def gemini_json(prompt, key, state={}):
    """直接呼叫 Gemini REST API（不用 google-generativeai 套件，它跟 firebase-admin 的版本衝突）。
    依序試 GEMINI_MODELS，記住第一個能用的模型。"""
    models = [state["model"]] if state.get("model") else GEMINI_MODELS
    last = None
    for m in models:
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{m}:generateContent?key={urllib.parse.quote(key)}"
        body = json.dumps({"contents": [{"parts": [{"text": prompt}]}],
                           "generationConfig": {"responseMimeType": "application/json", "temperature": 0.2,
                                                **({"thinkingConfig": {"thinkingBudget": 0}} if "2.5" in m else {})}}).encode()
        req = urllib.request.Request(url, data=body, headers={"Content-Type": "application/json"})
        try:
            r = json.loads(urllib.request.urlopen(req, timeout=180).read())
        except urllib.error.HTTPError as e:
            msg = e.read().decode("utf-8", "ignore")
            hint = re.search(r'"message":\s*"([^"]{0,160})', msg)
            last = f"{m}: HTTP {e.code} {hint.group(1) if hint else msg[:160]}"
            print(f"  · {last}")
            if e.code in (400, 404, 429, 500, 503):  # 模型不存在／下架、額度用完、或暫時太忙 → 換下一個
                continue
            raise RuntimeError(last)
        state["model"] = m
        text = r["candidates"][0]["content"]["parts"][0]["text"]
        return json.loads(text)
    raise RuntimeError(f"沒有可用的 Gemini 模型：{last}")


BATCH = 15          # 每次送幾則新聞給 Gemini（免費額度有每分鐘次數限制，合併送比較省）
KEEP = re.compile(r"yat[ıi]r[ıi]m|fabrika|tesis|kapasite|te[sş]vik|makine|makina|hat|[üu]retim|kuruyor|al[ıi]m|ihracat|sipari[sş]", re.I)
DROP = re.compile(r"kesinti|erdo[gğ]an|se[cç]im|deprem|ma[cç]|futbol|faiz karar", re.I)


def classify(news):
    import time
    key = os.environ.get("GEMINI_API_KEY", "").strip()
    if not key:
        sys.exit("::error::缺少 GEMINI_API_KEY secret")
    news = [n for n in news if KEEP.search(n["title"]) and not DROP.search(n["title"])]
    print(f"關鍵字篩過後 {len(news)} 則")
    out = []
    for b in range(0, len(news), BATCH):
        chunk = news[b:b + BATCH]
        items = "\n".join(f"[{j}] {n['title']} — {n.get('text', '')[:400]}" for j, n in enumerate(chunk))
        res = None
        for attempt in range(4):
            try:
                res = gemini_json(PROMPT.format(shows=", ".join(SHOWS), items=items), key)
                break
            except Exception as e:
                if ("429" in str(e) or "503" in str(e)) and attempt < 3:
                    print(f"Gemini 額度用完或太忙，等 {30 * (attempt + 1)} 秒再試")
                    time.sleep(30 * (attempt + 1))
                    continue
                if isinstance(e, ValueError) and attempt == 0:   # Gemini 偶爾回傳壞掉的 JSON：再問一次
                    continue
                print(f"::warning::判讀失敗（第 {b // BATCH + 1} 批）：{str(e)[:200]}")
                break
        for c in (res if isinstance(res, list) else []):
            try:
                n = chunk[int(c.get("i"))]
            except Exception:
                continue
            if c.get("show") in ("", "none", None) or not c.get("taiwan_fit"):
                continue
            out.append({**n, **c})
        time.sleep(5)
    print(f"跟台灣有關的訊號 {len(out)} 則")
    return out


# ---------- 3. 比對買主資料庫（找買主工具的 buyers） ----------
LEGAL = r"\b(sanayi+|sanayii|san|ticaret|tic|ve|ltd|sti|limited|sirketi|anonim|as|a\.s|makina|makine|ith|ihr|dis|ic|tek|teknolojileri)\b\.?"


def ckey(name):
    s = unicodedata.normalize("NFD", str(name or "").replace("ı", "i").replace("İ", "I")).encode("ascii", "ignore").decode().lower()
    return re.sub(r"[^a-z0-9]+", "", re.sub(LEGAL, " ", s))


def dom(web):
    w = re.sub(r"^https?://", "", str(web or "").lower()).replace("www.", "").split("/")[0]
    return w if "." in w else ""


def load_buyers():
    raw = os.environ.get("BUYER_FIREBASE_SERVICE_ACCOUNT", "").strip()
    if not raw:
        print("沒有 BUYER_FIREBASE_SERVICE_ACCOUNT：不比對買主資料庫")
        return None
    import firebase_admin
    from firebase_admin import credentials, firestore
    app = firebase_admin.initialize_app(credentials.Certificate(json.loads(raw)), name="buyer")
    docs = firestore.client(app).collection("buyers").stream()
    out = [{"company": d.get("company"), "web": d.get("web"), "grade": d.get("grade")} for d in (x.to_dict() for x in docs)]
    print(f"買主資料庫 {len(out)} 家")
    return out


def find_buyer(sig, buyers):
    k = ckey(sig.get("company"))
    if k:
        for b in buyers:
            if ckey(b["company"]) == k:
                return b
        if len(k) >= 4:
            for b in buyers:
                bk = ckey(b["company"])
                if bk and (k in bk or bk in k):
                    return b
    d = dom(sig.get("web"))
    if d:
        return next((b for b in buyers if dom(b.get("web")) == d), None)
    return None


# ---------- 4. 寫進任務追蹤表 ----------
def tracker():
    import firebase_admin
    from firebase_admin import credentials, firestore
    raw = os.environ.get("FIREBASE_SERVICE_ACCOUNT", "").strip()
    if not raw:
        sys.exit("::error::缺少 FIREBASE_SERVICE_ACCOUNT secret")
    if not any(a.name == "[DEFAULT]" for a in firebase_admin._apps.values()):
        firebase_admin.initialize_app(credentials.Certificate(json.loads(raw)))
    return firestore.client()


def owner_for(show, ebs_items):
    """依展覽找承辦人：管控表裡名稱含這個展的項目，第一位 PM"""
    s = (show or "").lower().replace("food taipei (taipei pack)", "taipei pack")
    words = [w for w in re.split(r"[^a-z0-9]+", s) if len(w) >= 4 and not w.isdigit() and w not in ("taipei", "taiwan")] or [s]
    for it in ebs_items:
        name = (it.get("name") or "").lower()
        if any(w in name for w in words) and it.get("pm"):
            return it["pm"][0]
    return DEFAULT_OWNER


def build_tasks(sigs, buyers, ebs_items, recent_keys, now, emails=None):
    emails = emails or {}
    monday = (now - dt.timedelta(days=now.weekday())).date()
    friday = monday + dt.timedelta(days=4)
    week = f"W{monday.isocalendar()[1]:02d}"
    gid = f"radar-{monday.isoformat()}"
    title = f"買主雷達 {week}（{monday.month}/{monday.day}）"
    title_en = f"Alıcı radarı {week} ({monday.day}.{monday.month:02d})"   # 同事看英文欄位，這裡放土文
    for s in sigs:
        b = find_buyer(s, buyers) if (buyers is not None and s.get("company")) else None
        s["_db"] = "未比對" if buyers is None else ("資料庫已有" + (f"（{b['grade']}）" if b and b.get("grade") else "") if b else "新開發候選")
        s["_score"] = (3 if s.get("company") else 0) + (2 if s.get("priority") else 0) + (1 if s.get("amount") else 0) \
                      + (1 if b and b.get("grade") in ("A", "B") else 0)
    named, seen = [], set(recent_keys)
    for s in sorted([x for x in sigs if x.get("company")], key=lambda x: -x["_score"]):
        k = ckey(s["company"])
        if k and k not in seen:
            seen.add(k)
            named.append(s)
    named.sort(key=lambda s: -s["_score"])
    named = named[:TOP]
    industry = [s for s in sigs if not s.get("company")][:3]
    base = int(now.timestamp() * 1000)
    tasks = []
    for i, s in enumerate(named + industry):
        who = owner_for(s.get("show"), ebs_items) if s.get("company") else DEFAULT_OWNER
        facts = "\n".join(x for x in [
            f"{s.get('what_zh', '')}" + (f"（{s['amount']}）" if s.get("amount") else ""),
            f"對應展覽：{s.get('show', '')}｜可推：{s.get('taiwan_fit', '')}",
            f"資料庫：{s['_db']}" if s.get("company") else s.get("action_zh", ""),
            f"新聞：{s.get('source', '')} {s.get('link', '')}",
        ] if x)
        facts_tr = "\n".join(x for x in [
            s.get("what_tr", ""), f"Fuar: {s.get('show', '')}", f"Haber: {s.get('source', '')} {s.get('link', '')}"] if x)
        tasks.append({
            "id": base + i, "groupId": gid, "assignee": who, "assigneeEmail": emails.get(who, ""), "radarKey": ckey(s.get("company")) or f"ind-{i}",
            "radarWeek": monday.isoformat(),
            "title": title, "titleEn": title_en,
            "company": s.get("company") or f"產業訊號：{s.get('industry', '')}",
            "contact": "", "phone": "",
            "status": "Not Started", "stars": 3 if s.get("priority") else 2, "waitingFor": "",
            "checkpoint": "", "checkpointDate": "", "deadline": "", "deadlineDate": friday.isoformat(),
            "currentStatus": "", "currentStatusEn": "",
            "proposedSolution": s.get("opener_zh", "") or s.get("action_zh", ""),
            "proposedSolutionEn": s.get("opener_tr", ""),
            "managerNotes": facts, "managerNotesEn": facts_tr,
            "log": [{"at": base, "by": "買主雷達", "status": "Not Started", "text": "每週買主雷達自動建立"}],
            "createdAt": base, "createdBy": "買主雷達",
        })
    return tasks


def main():
    args = sys.argv[1:]
    dry = "--dry-run" in args
    now = dt.datetime.now(TRT)
    if "--from" in args:
        sigs = json.load(open(args[args.index("--from") + 1], encoding="utf-8"))
    else:
        sigs = classify(fetch_news())
    buyers = load_buyers()
    client = None if dry and "--from" in args else tracker()
    ebs_items, recent, emails = [], set(), {}
    if client:
        m = client.collection("taskTracker").document("_members").get()
        emails = {x.get("name"): (x.get("email") or "").strip().lower() for x in ((m.to_dict() or {}).get("members", []) if m.exists else [])}
        e = client.collection("taskTracker").document("_ebs").get()
        ebs_items = (e.to_dict() or {}).get("items", []) if e.exists else []
        since = (now - dt.timedelta(days=REPEAT_DAYS)).date().isoformat()
        for d in client.collection("taskTracker").where("radarWeek", ">=", since).stream():
            recent.add(d.to_dict().get("radarKey"))
    tasks = build_tasks(sigs, buyers, ebs_items, recent, now, emails)
    for t in tasks:
        print(f"→ {t['assignee']:<8} {t['company'][:40]:<40} {t['managerNotes'].splitlines()[1][:60]}")
    if not tasks:
        print("本週沒有新的公司")
        return
    if dry:
        print(f"（dry-run）不寫入，共 {len(tasks)} 項")
        return
    from firebase_admin import firestore
    batch = client.batch()
    for t in tasks:
        batch.set(client.collection("taskTracker").document(str(t["id"])),
                  {**t, "updatedBy": "radar", "updatedAt": firestore.SERVER_TIMESTAMP})
    batch.commit()
    print(f"已建立 {len(tasks)} 項任務")


if __name__ == "__main__":
    main()
