# 前端架構與迭代契約 / Frontend architecture and iteration contract

**Status:** Active

**Owner** [Professional Design System](../Professional_Design_System.md) owns design decisions. This document maps them to the implementation.

**Scope:** Public Worker entrance, NiceGUI application shell, shared components, route families, responsive behaviour and motion.

## 改共用介面時從哪裏開始

| 介面 | 組合位置 | 核對範圍 |
| --- | --- | --- |
| 已登入的角色頁 | `nicegui_app/ui/member_surface.py` 組合 `trial_navigation.py`、`trial_navigation.css`、`trial_navigation.js` 及 `workbench_controls.css` | Head、風紀、顧問老師和管理員按各自權限取得入口。保留對話框、返回、鍵盤及手機操作。核對展開及收合時的圖示對齊、按鈕名稱和觸控範圍。 |
| 原有工作台 | `nicegui_app/ui/shell.py` 的 `page_shell`、`theme_markup.py` 及共用樣式 | 獨立工作台和 Guest 沿用自己的授權及選單。本機合成 operator 在指定情境使用角色導覽，單看這條路徑不足以代表原有入口。 |
| 跨頁模式與工作 | `nicegui_app/ui/roster_tasks.py`、`dated_rosters.py` 及呼叫相同元件的排表頁 | 檢查各入口是否實際載入所需樣式。用同一操作比較窄屏、寬屏、焦點和選取狀態。 |
| 設定與維護 | `policy_settings.py`、`roster_export_profiles.py`、`page_shared.py` 和 `page_routes/stewardship.py` | 修改一區後，切換至另一區再核對備份。確認取消重新載入後仍可繼續編輯。 |
| 主題及輸出 | `design_system/tokens.v1.json`、`scripts/generate_design_system_tokens.py`、[輸出外觀](EXPORT_APPEARANCE.md) | 共用數值改於來源並重新生成。網站和輸出各自遵從使用者選擇。 |
