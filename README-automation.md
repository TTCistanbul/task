# 任務追蹤表：自動提醒信與每週備份的設定

兩個自動化都跑在 GitHub Actions 上（不用開電腦）：

| 排程 | 做什麼 |
|---|---|
| 每個工作日 08:13（Türkiye 時間） | 同事各自收到自己「已過期／今天到期／3 天內／等待超過 7 天」的英文提醒；Eva 收到中文總表（多一區「沒有預計完成日」） |
| 每週日 22:17 | 把所有任務和一對一面談匯出、加密，存到 `backups` 分支（保留最近 26 份） |

要先在 repo 的 **Settings → Secrets and variables → Actions → New repository secret** 加入下面這些。

## 1. Firebase 服務帳戶（兩個都要）

1. Firebase 主控台 → 專案 `office-checkin-855a6` → 齒輪 → **專案設定** → **服務帳戶**
2. 按 **產生新的私密金鑰**，會下載一個 JSON 檔
3. 新增 secret：名稱 `FIREBASE_SERVICE_ACCOUNT`，內容貼上 **整個 JSON 檔的文字**
4. 貼完就把下載的 JSON 檔刪掉（它等於整個資料庫的萬用鑰匙）

## 2. EmailJS（提醒信用）

1. EmailJS → **Email Templates** → 新增一個範本：
   - To Email 欄位填 `{{to_email}}`
   - Subject 填 `{{subject}}`
   - 內容只放 `{{message}}`
2. EmailJS → **Account → Security**：勾選 **Allow EmailJS API for non-browser applications**（不勾的話 GitHub 寄不出去）
3. 新增 4 個 secrets：
   - `EMAILJS_SERVICE_ID`：Email Services 裡的 Service ID
   - `EMAILJS_TEMPLATE_ID`：剛剛新範本的 Template ID
   - `EMAILJS_PUBLIC_KEY`：Account → General 的 Public Key
   - `EMAILJS_PRIVATE_KEY`：Account → General 的 Private Key
4. （可選）`REMIND_CC`：總表要寄給誰，預設 evatzeng@taitra.org.tw

EmailJS 免費版每月 200 封，請假通知也算在內。3 位同事＋總表，每個工作日最多 4 封，一個月約 90 封。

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
