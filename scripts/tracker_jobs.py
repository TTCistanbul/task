#!/usr/bin/env python3
"""
任務追蹤表的排程工作（GitHub Actions 執行）

  python scripts/tracker_jobs.py remind   # 每個工作日早上：寄到期／卡住／沒完成日提醒
  python scripts/tracker_jobs.py backup   # 每週：把 Firestore 匯出成 JSON，再加密
  python scripts/tracker_jobs.py ebs      # 只同步「業務執行管控表」的 EBS 截止日（remind 也會先做這步）

需要的 GitHub Secrets（Settings → Secrets and variables → Actions）：
  FIREBASE_SERVICE_ACCOUNT  Firebase 服務帳戶金鑰（整個 JSON 內容）
  EMAILJS_PRIVATE_KEY       （remind 用；Service／範本／Public Key 沿用打卡系統那組）
  BACKUP_PASSWORD           （backup 用；加密備份的密碼）
  REMIND_CC                 （可選）總表寄給誰，預設 evatzeng@taitra.org.tw

提醒的規則跟網頁上的「需要注意的任務」視窗一樣：
  已過期、今天到期、3 天內到期（同一封信）
EBS 截止日：從管控表的 Exhibition／Sourcing 分頁抓，存到 taskTracker/_ebs 給網頁顯示；
  總表信裡列出 14 天內（含已過 3 天內）的 EBS 截止日
"""
import datetime as dt
import json
import os
import re
import sys
from pathlib import Path

import requests

TRT = dt.timezone(dt.timedelta(hours=3))
ADMINS = {"evatzeng@taitra.org.tw", "tasha@taitra.org.tw"}
SITE = "https://ttcistanbul.github.io/task/"


def db():
    import firebase_admin
    from firebase_admin import credentials, firestore
    raw = os.environ.get("FIREBASE_SERVICE_ACCOUNT", "").strip()
    if not raw:
        sys.exit("::error::缺少 FIREBASE_SERVICE_ACCOUNT secret，請照 README-automation.md 設定")
    firebase_admin.initialize_app(credentials.Certificate(json.loads(raw)))
    return firestore.client()


def today():
    return dt.datetime.now(TRT).date()


def parse_due(text, ref):
    """跟網頁的 parseDueDate 一樣：MM/DD 或 DD.MM，沒寫年份就取離今天最近的那一年。"""
    if not text:
        return None
    m = re.search(r"(\d{1,2})/(\d{1,2})", text)
    if m:
        month, day = int(m[1]), int(m[2])
    else:
        m = re.search(r"(\d{1,2})\.(\d{1,2})", text)
        if not m:
            return None
        day, month = int(m[1]), int(m[2])
    cands = []
    for y in (ref.year - 1, ref.year, ref.year + 1):
        try:
            cands.append(dt.date(y, month, day))
        except ValueError:
            pass
    return min(cands, key=lambda d: abs((d - ref).days)) if cands else None


def due_date(t, ref):
    iso = t.get("deadlineDate") or ""
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", iso):
        return dt.date.fromisoformat(iso)
    return parse_due(t.get("deadline") or "", ref)


def ms(v):
    if v is None:
        return None
    if isinstance(v, (int, float)):
        return v
    if hasattr(v, "timestamp"):
        return v.timestamp() * 1000
    return None


def pending_days(t):
    since = t.get("pendingSince")
    if not since:
        hits = [e for e in (t.get("log") or []) if e.get("status") == "Pending"]
        since = hits[-1].get("at") if hits else ms(t.get("updatedAt"))
    if not since:
        return 0
    return int((dt.datetime.now(dt.timezone.utc).timestamp() * 1000 - since) // 86400000)


def classify(tasks, ref, zh=False):
    """回傳 {assignee: [(section, line), ...]}"""
    out = {}
    for t in tasks:
        if t.get("deleted") or t.get("status") == "Completed":
            continue
        who = t.get("assignee") or "?"
        title = (t.get("title") or t.get("titleEn") or "(未命名)") if zh else (t.get("titleEn") or t.get("title") or "(untitled)")
        if t.get("company"):
            title += f" ({t['company']})"
        d = due_date(t, ref)
        item = None
        if d is not None:
            days = (d - ref).days
            if days < 0:
                item = ("overdue", f"{title}: deadline {d:%d %b}, {-days} day(s) overdue")
            elif days == 0:
                item = ("today", f"{title}: due today")
            elif days <= 3:
                item = ("soon", f"{title}: deadline {d:%d %b}, in {days} day(s)")
        if item:
            out.setdefault(who, []).append(item)
    return out


# 提醒信只寄「快到期」和「逾期」，放在同一封信（等待中、沒有完成日只顯示在網頁上）
SECTION_EN = [("overdue", "Overdue"), ("today", "Due today"), ("soon", "Due within 3 days")]
SECTION_ZH = {"overdue": "已過期", "today": "今天到期", "soon": "3 天內到期"}


def body_for(items, sections):
    parts = []
    for key, name in sections:
        lines = [l for k, l in items if k == key]
        if lines:
            parts.append(f"{name}:\n" + "\n".join(f"  - {l}" for l in lines))
    return "\n\n".join(parts)


# 跟打卡系統、任務追蹤表網頁共用同一組 EmailJS（範本變數：to_email / subject / message）
EMAILJS_DEFAULTS = {"EMAILJS_SERVICE_ID": "service_qep2tda", "EMAILJS_TEMPLATE_ID": "template_2gfzp8m",
                    "EMAILJS_PUBLIC_KEY": "seKhelg0Z67Qbph9e"}


def ejs(k):
    return os.environ.get(k) or EMAILJS_DEFAULTS.get(k, "")


def send(to, subject, message):
    # 測試模式：所有信都改寄給總表收件人，主旨加 [測試]
    if os.environ.get("REMIND_TEST") == "true":
        real = to
        to = os.environ.get("REMIND_CC") or "evatzeng@taitra.org.tw"
        subject = f"[測試｜原收件人 {real}] {subject}"
    payload = {
        "service_id": ejs("EMAILJS_SERVICE_ID"),
        "template_id": ejs("EMAILJS_TEMPLATE_ID"),
        "user_id": ejs("EMAILJS_PUBLIC_KEY"),
        "accessToken": os.environ["EMAILJS_PRIVATE_KEY"],
        "template_params": {"to_email": to, "subject": subject, "message": message},
    }
    r = requests.post("https://api.emailjs.com/api/v1.0/email/send", json=payload, timeout=30)
    if r.status_code != 200:
        raise RuntimeError(f"EmailJS {r.status_code}: {r.text[:200]}")

EBS_DAYS_AHEAD = 14


def sync_ebs(client):
    """抓管控表 → 存進 taskTracker/_ebs。回傳 (items, 錯誤訊息)；抓不到時沿用上次存的資料"""
    from firebase_admin import firestore
    sys.path.insert(0, str(Path(__file__).parent))
    import ebs_sheet
    sid = os.environ.get("EBS_SHEET_ID") or ebs_sheet.SHEET_ID
    ref_doc = client.collection("taskTracker").document("_ebs")
    try:
        items, tabs = ebs_sheet.fetch_ebs(sid, today())
        ref_doc.set({"items": items, "tabs": tabs, "sheetUrl": ebs_sheet.sheet_url(sid),
                     "syncedAt": firestore.SERVER_TIMESTAMP, "error": ""})
        print("EBS 截止日：", "、".join(tabs))
        return items, ""
    except Exception as e:
        msg = f"EBS 截止日同步失敗：{e}"
        print("::warning::" + msg)
        try:
            ref_doc.set({"error": msg, "errorAt": firestore.SERVER_TIMESTAMP}, merge=True)
            old = ref_doc.get()
            return ((old.to_dict() or {}).get("items", []) if old.exists else []), msg
        except Exception:
            return [], msg


def ebs_lines(items, ref):
    """總表信用：已過 3 天內 ～ 14 天內的 EBS 截止日"""
    out = []
    for it in items:
        try:
            d = dt.date.fromisoformat(it["deadline"])
        except Exception:
            continue
        days = (d - ref).days
        if -3 <= days <= EBS_DAYS_AHEAD:
            when = "今天截止" if days == 0 else (f"已過 {-days} 天" if days < 0 else f"還有 {days} 天")
            pm = "、".join(it.get("pm") or [])
            line = f"{d:%m/%d}（{when}）[{it['kind']}] {it['name']}" + (f"｜{pm}" if pm else "")
            if it.get("note"):
                line += f"｜⚠ {it['note']}"
            out.append(line)
    return out


def ebs():
    sync_ebs(db())


def remind():
    missing = [k for k in ("EMAILJS_PRIVATE_KEY",) if not os.environ.get(k)]
    if missing:
        sys.exit(f"::error::缺少 secrets：{', '.join(missing)}，請照 README-automation.md 設定")
    ref = today()
    if ref.weekday() >= 5:
        print("週末不寄提醒")
        return
    client = db()
    ebs_items, ebs_err = sync_ebs(client)
    ebs_list = ebs_lines(ebs_items, ref)
    docs = list(client.collection("taskTracker").stream())
    members = next((d.to_dict().get("members", []) for d in docs if d.id == "_members"), [])
    emails = {m.get("name"): (m.get("email") or "").strip().lower() for m in members}
    tasks = [d.to_dict() for d in docs if not d.id.startswith("_")]
    by_person = classify(tasks, ref)
    by_person_zh = classify(tasks, ref, zh=True)   # 總表用中文標題

    sent, errors = [], []
    for name, items in by_person.items():
        to = emails.get(name, "")
        msg_items = items
        if not to or to in ADMINS or not msg_items:
            continue
        body = (f"Hi {name},\n\nGood morning! These tasks on the tracker need your attention today:\n\n"
                f"{body_for(msg_items, SECTION_EN)}\n\n"
                f"Please update the status (or the deadline, with a reason) in the tracker:\n{SITE}\n\nThank you!")
        try:
            send(to, f"[Task reminder] {len(msg_items)} task(s) need attention", body)
            sent.append(f"{name}（{len(msg_items)} 項）")
        except Exception as e:
            errors.append(f"{name}: {e}")

    # 給管理者的總表（中文）
    summary_to = os.environ.get("REMIND_CC") or "evatzeng@taitra.org.tw"
    if by_person or ebs_list or ebs_err:
        lines = []
        if ebs_list or ebs_err:
            lines.append(f"【EBS 申請截止（{EBS_DAYS_AHEAD} 天內）】")
            lines += [f"  - {x}" for x in ebs_list] or ["  （沒有）"]
            if ebs_err:
                lines.append(f"  ⚠ {ebs_err}")
            lines.append("")
        for name, items in sorted(by_person_zh.items()):
            lines.append(f"【{name}】")
            for key, zh in SECTION_ZH.items():
                l = [x for k, x in items if k == key]
                if l:
                    lines.append(f"  {zh}：")
                    lines += [f"    - {x}" for x in l]
            lines.append("")
        head = f"今天已寄提醒給：{'、'.join(sent) if sent else '（沒有人需要提醒）'}"
        if errors:
            head += "\n寄送失敗：" + "；".join(errors)
        try:
            send(summary_to, f"[任務追蹤表] {ref:%m/%d} 需要注意的任務總表",
                 head + "\n\n" + "\n".join(lines) + f"\n{SITE}")
        except Exception as e:
            errors.append(f"總表: {e}")
    print("已寄：", sent, "錯誤：", errors)
    if errors:
        sys.exit(1)


def backup():
    pw = os.environ.get("BACKUP_PASSWORD", "")
    if not pw:
        sys.exit("::error::缺少 BACKUP_PASSWORD secret，請照 README-automation.md 設定")
    client = db()

    def dump(col):
        return {d.id: d.to_dict() for d in client.collection(col).stream()}

    data = {"exported_at": dt.datetime.now(TRT).isoformat(),
            "taskTracker": dump("taskTracker"),
            "oneOnOne": dump("oneOnOne")}
    out = Path("backup-plain.json")
    out.write_text(json.dumps(data, ensure_ascii=False, indent=1, default=str), encoding="utf-8")
    n = len(data["taskTracker"]) - (1 if "_members" in data["taskTracker"] else 0)
    print(f"匯出 {n} 筆任務、{len(data['oneOnOne'])} 筆一對一面談")


if __name__ == "__main__":
    {"remind": remind, "backup": backup, "ebs": ebs}[sys.argv[1]]()
