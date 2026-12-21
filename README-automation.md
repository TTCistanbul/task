# 任務追蹤表：自動提醒信與每週備份的設定

兩個自動化都跑在 GitHub Actions 上（不用開電腦）：

| 排程 | 做什麼 |
|---|---|
| 每個工作日 08:13（Türkiye 時間） | 同事各自收到自己「已過期／今天到期／3 天內到期」的英文提醒（同一封信）；Eva 收到中文總表 |
| 每週日 22:17 | 把所有任務和一對一面談匯出、加密，存到 `backups` 分支（保留最近 26 份） |

要先在 repo 的 **Settings → Secrets and variables → Actions → New repository secret** 加入下面這些。

## 1. Firebase 服務帳戶（兩個都要）

1. Firebase 主控台 → 專案 `office-checkin-855a6` → 齒輪 → **專案設定** → **服務帳戶**
2. 按 **產生新的私密金鑰**，會下載一個 JSON 檔
3. 新增 secret：名稱 `FIREBASE_SERVICE_ACCOUNT`，內容貼上 **整個 JSON 檔的文字**
4. 貼完就把下載的 JSON 檔刪掉（它等於整個資料庫的萬用鑰匙）

## 2. EmailJS（提醒信用）

沿用打卡系統那組 EmailJS（同一個 Service 和範本，已經有 `{{to_email}}` `{{subject}}` `{{message}}`），只要再做兩件事：

1. EmailJS → **Account → Security**：勾選 **Allow EmailJS API for non-browser applications**（不勾的話 GitHub 寄不出去）
2. 新增 secret `EMAILJS_PRIVATE_KEY`：EmailJS → Account → General 的 **Private Key**
3. （可選）`REMIND_CC`：總表要寄給誰，預設 evatzeng@taitra.org.tw

EmailJS 免費版每月 200 封，打卡系統的請假通知也算在內。提醒信每個工作日最多 5 封（同事各 1 封＋總表），沒有快到期或逾期任務的人當天不會收到信。如果一個月快用完，EmailJS 會寄信警告。

## 3. 備份密碼

新增 secret `BACKUP_PASSWORD`，設一個夠長的密碼，**另外記在安全的地方**。忘記密碼的話，備份就打不開了。

### 要還原時怎麼解密

在 `backups` 分支下載某一天的 `.enc` 檔，用終端機：

```
openssl enc -d -aes-256-cbc -pbkdf2 -iter 200000 -in task-backup-2026-12-07.json.enc -out backup.json
```

輸入密碼後就會得到 `backup.json`。

## 4. 測試

設好 secrets 後，到 **Actions** 分頁，分別點 **Daily task reminder**、**Weekly encrypted backup** → **Run workflow** 手動跑一次。

## 5. 更新 Firestore 規則

網頁的「人物」面板裡，有更新過的 taskTracker 規則（多了：同事不能改主管備註、進度紀錄只能增加不能刪除）。請複製後貼到 Firebase 主控台 → Firestore → 規則，然後發布。

## 4. EBS 截止日（業務執行管控表）

每個工作日早上的提醒流程會先去下載「2027 Project Schedule-業務執行管控表」，從 **Exhibition 2027**、**Sourcing 2027** 分頁抓 EBS 截止日，存到 Firebase 的 `taskTracker/_ebs`：

- 網頁上（只有 Eva、Tasha 看得到）會多一塊「EBS 申請截止」，列出已過 3 天內～30 天內的截止日，可展開看全部
- 總表信裡會多一段「EBS 申請截止（14 天內）」
- 要馬上更新：Actions → **Sync EBS deadlines** → Run workflow
- 管控表必須維持「知道連結的人都能檢視」，不然抓不到（抓不到時網頁會顯示警告，並沿用上次的資料）
- 明年換新檔：在 repo secrets 加 `EBS_SHEET_ID`（試算表網址 /d/ 後面那串），網頁上的連結也要改 `index.html` 裡的 `EBS_SHEET`
- 截止日欄位沒寫年份（例如 1/15）→ 取活動開始日之前最近的那一年；寫了年份但比活動早一年以上（例如 2026/2/26 對 2027 年 4 月的展）→ 當作打錯並在網頁上標 ⚠

## 5. 買主雷達（每週一）

每週一早上，`scripts/radar.py` 會抓土耳其最近 7 天的投資、擴廠、買機器新聞（Google News），用 Gemini 判讀，再把「本週優先聯絡」的公司建成任務：

- 一週一個大項「買主雷達 W52（12/21）」，每家公司一個子項，到期日是那週五
- 子項依對應展覽，指派給管控表上該展的承辦人（PM 欄，同步在 `taskTracker/_ebs`）；找不到就給 Eva
- 同事看到的標題、開場白、備註都是土耳其文（放在英文欄位）；你和 Tasha 看到中文；新聞摘要、可推的台灣產品、資料庫比對結果放在主管備註
- 同一家公司 30 天內只出現一次；沒點名公司的產業訊號給 Eva

要加的 secrets：

- `GEMINI_API_KEY`：可以沿用經濟日報（TTCistanbul/news）那把
- `BUYER_FIREBASE_SERVICE_ACCOUNT`（可選）：找買主工具的 Firebase 專案 `buyer-c7221` → 專案設定 → 服務帳戶 → 產生新的私密金鑰，貼上整個 JSON。沒有就不比對，任務上會寫「未比對」

測試：Actions → **Weekly buyer radar** → Run workflow（預設 dry-run，只在紀錄裡印出會建立哪些任務）。確認沒問題再取消勾選 dry-run 跑一次，或等週一自動執行。
