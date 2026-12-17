# 服事經緯

**聖言中學導學風紀值班表生成系統**

[English](README-EN.md) · [參與開發](CONTRIBUTING.md) · [安全通報](SECURITY.md)

服事經緯（Service Weave）讓導學風紀隊按大家的可當值日排更。風紀可以查閱自己的安排，找同學互調或代崗，再跟進補當值。

新版可[在本機試用](#在本機試用)，校內網站有待啟用。

<details>
<summary><strong>新任 Head 安裝 Service Weave · 複製英文 AI 指令</strong></summary>

在新機開啟能執行本機指令的 AI Agent，複製下方整段英文。需使用 Windows x64、Git 和 Python 3.15。

```text
Set up Service Weave for the incoming Head Study Prefect on this Windows x64 PC. Install the code and start with an empty site. Leave the previous site untouched.

1. Use a new PowerShell window opened from the Start menu, free of site or practice settings. Leave any practice folder intact. Check Git and standard 64-bit CPython 3.15. Use a new local folder outside cloud sync. Clone https://github.com/JackyLi10777/Study-Prefect-Duty-Roster-System.git from main. If the school supplied a release commit, use that exact revision. Verify the origin, record the full commit SHA and read AGENTS.md and docs/HEAD_HANDOVER.md at that revision.
2. Review the setup scripts and lock files. Run these PowerShell commands one at a time from the repository root. If py is unavailable, use the verified Python 3.15 executable for the first command.
   py -3.15 -I -m venv .venv
   .\.venv\Scripts\python.exe -I -B scripts\install_windows.py
   .\.venv\Scripts\python.exe -I -B scripts\prepare_new_head.py
3. Require exit code 0 after each command. Check that pip check passed, the result is LOCAL_EMPTY, writeReady is true, anonymousHome is 403 and every reported count is zero. Confirm the temporary server stopped and git status --porcelain is empty.

Do not import data, backups, accounts, keys or .env files. Keep practice mode, external access and messaging off. Do not grant roles or change any live service. If a prerequisite is missing, the target already exists or a check fails, preserve it and report the next safe step. Keep authentication and hash verification enabled.

Report the commit, local folder, Python version and observed results without personal data or secrets. List school sign-in, Head activation and launch approval separately as pending.
```

[查看英文安裝及啟用指引](docs/HEAD_HANDOVER.md) · 校方安排首次登入。Head 啟用後可[一次匯入全隊名單](docs/MEMBER_COLLABORATION_GUIDE.md#registration)。

</details>

## 從排更到當值

**Head**　在「更表」開啟或建立草稿，核對人選、停開安排和待處理的補當值，再發布更表。[查看發布畫面](nicegui_app/assets/help/guide-head-publish-zh.png)

**導學風紀**　在「我的當值」查看時間和地點。要調更，選擇該次當值提出申請。收到同學的邀請，可在「我的通知」回覆。[查看通知示例](nicegui_app/assets/help/guide-member-inbox-zh.png)

**顧問老師**　獲授權後，可在「已發布更表」查看常規、CP 及自訂更表。

## 需要調更時

如需 Head 協助，請在**當值週之前的星期六中午十二時前**提出。過了時限，請私訊可當值的同學，議定互調後再通知 Head。

網上申請另有時限，請留意申請上的截止時間。送出後，可用 WhatsApp 提醒對方登入回覆。調更生效前，仍按現行更表當值。

## 分享更表

Head 可在發布後按「分享更表」，修改英文訊息，再複製或連同圖片分享到 WhatsApp。已儲存的草稿也可分享，圖片會標明「草稿」。

啟用電郵後，Head 可以逐一寄登入連結給全隊，或只把個人安排寄給當值的風紀。寄出前可查看哪些人需要另行通知。

## 排更時常見的問題

**星期三改回可當值，要重新申報不能當值的時段嗎？**

毋須。假如你已獲批星期三 15:30–16:00 未能當值，系統會保留這半小時的限制，直至你主動恢復該時段。若新增限制與待處理的調更重疊，須重新申請及確認。[查看例子](tests/test_effective_availability.py)

**當值次數和時數怎樣計？**

系統按已發布的安排計算當值次數和負擔。若某次實際未有當值，Head 可扣回該次的次數和負擔，原更表及更正紀錄會保留。「業務報表」列出編排時數，可按服務篩選，在同一頁預覽及下載 PDF。出席情況另行核實。

**看到「資料已儲存，但備份未完成」怎麼辦？**

先核對已儲存的版本，按畫面提示處理備份。毋須再發布一次。

## 在本機試用

使用 Windows x64 和 Python 3.15。在專案根目錄開啟新的 PowerShell 視窗，執行以下指令。

```powershell
py -3.15 -I -m venv .venv
.\.venv\Scripts\python.exe -I -B scripts\install_windows.py
$env:SING_YIN_APP_MODE = 'practice'
$env:SING_YIN_HOST = '127.0.0.1'
$env:SING_YIN_PORT = '8090'
$env:SING_YIN_LOCAL_MAINTENANCE = '1'
$env:SING_YIN_DATABASE_PATH = 'data/practice/runtime/practice.sqlite3'
$env:SING_YIN_BACKUP_DIR = 'data/practice/backups'
$env:SING_YIN_LOG_DIR = 'data/practice/logs'
$env:SING_YIN_SUPPORT_DIR = 'data/practice/support'
.\.venv\Scripts\python.exe -B -X utf8 -m nicegui_app.launcher
```

開啟[本機練習頁](http://127.0.0.1:8090/)。按 Ctrl+C 停止練習。這個入口讓你用模擬資料練習排更，改動保存在 `data/practice/`。如要切換角色，請使用另行配置的演示模式。

準備新站時，請從「開始」功能表另開 PowerShell，在新資料夾複製 GitHub 程式庫。原來的視窗仍有練習設定。

校內登入和電郵通知需另行設定。

## 程式碼與文件

- [排更規則](docs/ROSTER_POLICY_MODES.md)包含星期一至四的主管安排和星期五的輪替。規則定義見 [`roster_policy`](packages/roster_policy/roster_policy/)，人選及負擔計算見 [`roster_core`](packages/roster_core/roster_core/)。
- [操作介面](nicegui_app/ui/)採用 NiceGUI，手機和電腦共用同一套流程。[服務層](nicegui_app/services/)處理儲存、發布、調更、通知和匯出。
- [設計規範](Professional_Design_System.md) · [校內用語](docs/DOMAIN_LANGUAGE.md) · [分支與版本](docs/BRANCH_STRATEGY.md)

`main` 提供公開原始碼和本機練習所需的檔案。提交問題時請用模擬資料，學生資料、真實更表、登入資料及備份留在校內。安全問題請[私下通報](https://github.com/JackyLi10777/Study-Prefect-Duty-Roster-System/security/advisories/new)。

## 作者及授權

李創杰與 Codex 共同開發服事經緯。原創程式碼及文件採用 [MIT 授權](LICENSE)，分發時請保留版權及授權聲明。音樂、字型、學校標誌和第三方程式的條款見[來源及授權說明](NOTICE.md)。
