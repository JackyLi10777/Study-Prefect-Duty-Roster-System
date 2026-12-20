# Contributing / 參與開發

Work from a fresh branch based on [`main`](docs/BRANCH_STRATEGY.md).
Preserve the existing product mark. Explain the task, the user-visible change
and what you verified. Keep deployments, personal data, access settings and
device logs out of commits. Report vulnerabilities [privately](SECURITY.md).

從 `main` 另開工作分支，說明使用者要完成的操作、改動和已核對的結果。
如改動共用介面，請同步更新[設計規範](Professional_Design_System.md)，
以合成資料核對手機和桌面實際畫面。提交前檢查差異及檔案清單。

## Core and interface checks / 排更及介面檢查

Use a fresh checkout on Windows x64 with Python 3.15 and Git. The development
lock includes the application and pytest. Run these commands in PowerShell.

在新的開發目錄安裝程式和測試所需的套件。請在專案根目錄執行以下指令。

```powershell
python -I -m venv .venv
.\.venv\Scripts\python.exe -I -B scripts\install_windows.py --dev
.\.venv\Scripts\python.exe -B -m pytest -p no:cacheprovider
.\.venv\Scripts\python.exe -B scripts\check_repository_hygiene.py
git diff --check
```

The checks cover scheduling, availability, support receipts and repository hygiene. The source review excludes the private release toolchain, operational
records and host-specific checks. The curated branch has no automated deploy
step. See [README](README.md) to run the optional local practice app.
