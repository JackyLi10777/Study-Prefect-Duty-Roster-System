# 服事經緯 · Service Weave

**聖言中學導學風紀值班表生成系統** · [English](README-EN.md) · [安全通報](SECURITY.md) · [MIT](LICENSE)

Head 可以按可當值日排更、核對例外及發布更表。風紀從通知查看自己的當值，按需要申請互調、代崗或補當值。顧問老師可以核對安排。每個人看到的資料和可執行的操作由現有權限決定。

> **本地交付進行中。** 2026 年 12 月 12 日核對時，舊網站顯示維護頁。新版尚無可交付的已安裝網址。勿將此狀態視為部署或校方啟用批准。

## 要做甚麼？

| 角色 | 常用操作 | 核對重點 |
| --- | --- | --- |
| Head | 更表 → 建立或開啟草稿 → 核對並發布 | 日期、崗位、可當值日、停開席位及待處理補當值 |
| 導學風紀 | 我的通知 → 開啟相關安排 → 我的當值 | 日期、時間、地點及是否已獲批准 |
| 顧問老師（已獲查閱權） | 查閱現行常規、CP 及自訂更表 | 日期、版本和已發布的安排 |
| 接任者 | 先以模擬資料熟習操作 | 能獨立排更、核對及處理更改後才交接 |

**公平安排** 以已發布安排計算次數及負擔。若 Head 核實某次實際未當值，可更正計算並保留原更表與更正紀錄。常規更表可分開設定星期一至四的主管和星期五的輪替次序，詳見[排更規則](docs/ROSTER_POLICY_MODES.md)。

**核對時數** Head 可在「業務報表」按服務篩選，在原頁預覽及下載同一份 PDF。已編排時數未核實出席。老師的更表查閱權只涵蓋現行已發布更表。

**個別時段** 假如星期三下午 3 時半至 4 時不能當值，即使其後把星期三改回可當值，這半小時仍會保留。只有本人恢復該時段，系統才會解除這項限制。如在調更生效前新增了與該更重疊的限制，須重新申請及確認。[查看排更示例](tests/test_effective_availability.py)

**校內登入** 學生使用 @syss.edu.hk，教職員使用 @singyin.edu.hk。驗證電郵後，系統按獲批的身份和權限開放相應功能。

**通知與分享** Head 可分享已儲存的草稿圖片，圖片會標明草稿。發布後可選擇只用站內通知。如已啟用電郵，亦可逐一通知全隊登入，或只寄個人安排給當值的風紀。風紀可在提交調更申請後，透過 WhatsApp 提醒對方登入回覆。寄出前可查看哪些風紀未能收到電郵，另行通知他們。練習時請勿把資料發給真實收件人。

**更表群組訊息** 在發布收據、已發布更表或「我的當值」按「分享更表」。Head 可直接修改英文訊息、複製或連同圖片分享。請 Head 協助調更必須在當值週前的星期六中午十二時前提出。其後請自行議定互調，再通知 Head。網上申請另有時限。

**發生中斷時** 如果看到「資料已儲存，但備份未完成」，先核對已儲存的版本及備份狀態。重複發布可能產生多餘版本。

## 程式碼和文件

| 位置 | 作用 |
| --- | --- |
| [`roster_policy`](packages/roster_policy/roster_policy/) | 定義可設定的排更規則 |
| [`roster_core`](packages/roster_core/roster_core/) | 計算人選、安排及公平負擔 |
| [業務流程](nicegui_app/services/) | 管理草稿、發布、調更、通知和匯出 |
| [操作介面](nicegui_app/ui/) | 手機和桌面共用 NiceGUI 操作流程 |
| [設計規範](Professional_Design_System.md) | 介面、用語及互動改動要同批更新 |
| [參與開發](CONTRIBUTING.md) | 公開範圍、檢查方法和分支規則 |

## 公開範圍

`main` 提供經檢閱的公開原始碼及文件，供閱讀和本機練習。實機版本須另按部署及驗收紀錄核對。合併到 `main` 不會啟用網站。

只用合成資料重現操作。請勿在公開 Issue 或提交中加入學生資料、真實更表、聯絡資料、資料庫、工作階段、備份或主機設定。安全問題請用 [GitHub 私密通報](https://github.com/JackyLi10777/Study-Prefect-Duty-Roster-System/security/advisories/new)。

## 在本機練習

使用 Windows x64、Python 3.15 及全新的 PowerShell 視窗。在這個分支的乾淨副本根目錄執行。若只需檢查排更規則，可先看[核心檢查](CONTRIBUTING.md)。

```powershell
py -3.15 -m venv .venv
.\.venv\Scripts\python.exe -m pip install --only-binary=:all: --require-hashes -r requirements.lock
$env:SING_YIN_APP_MODE = 'practice'
$env:SING_YIN_HOST = '127.0.0.1'
$env:SING_YIN_PORT = '8090'
$env:SING_YIN_LOCAL_MAINTENANCE = '1'
$env:SING_YIN_DATABASE_PATH = 'data/practice/runtime/practice.sqlite3'
$env:SING_YIN_BACKUP_DIR = 'data/practice/backups'
$env:SING_YIN_LOG_DIR = 'data/practice/logs'
.\.venv\Scripts\python.exe -B -X utf8 -m nicegui_app.launcher
```

開啟 http://127.0.0.1:8090/ 。按 Ctrl+C 停止。練習模式使用模擬資料，會在 `data/practice/` 保留修改。
演示模式使用臨時工作階段。兩者的資料保存方式不同。

本分支用公開的 NiceGUI 套件、練習用經文和產品標誌。完整實機驗收工具、私人發布紀錄、
主機設定、校徽、個人圖片及音樂檔案不隨附。部分依賴本機安裝、外部服務或設備的管理功能只供閱讀源碼。

## 作者及授權

本專案由李創杰與 Codex 兩位共創者共同完成。原創程式碼及文件採用 [MIT License](LICENSE)。分發時請保留版權及授權聲明。音樂、字型、學校標誌和第三方程式另有適用條款，詳見[來源及授權說明](NOTICE.md)。
