# 當值主管編排 / Duty Supervisor

## 常規更表

新設定預設顯示 **Duty Supervisor**。已保存的名稱、歷史更表及 `assist_in_charge` 識別碼會保留。改名不會重排人選。

星期一至四按已設定的主管及候補次序安排。星期五預設先比較過往星期五的主管次數，再比較主管總次數，然後優先安排最久未在星期五當值的人。核對已發布更表的星期五人選時，主管總次數亦包括同一份更表內星期一至四的安排。已更正為「未有當值」的安排不計。條件相同才按組內次序決定。Head 可調整這三項的比較次序，或選擇按名單輪替。當日的可當值設定、獲批的時段及崗位限制仍然適用。

地點、人數、開放日和時段均按該份更表的規則決定。詳見[候補安排](SUPERVISOR_FALLBACK.md)及[公平編排與更正](ORDINARY_ALLOCATION.md)。

For regular rosters, Monday to Thursday follow the configured supervisors and their fallback order. The default Friday rotation favours fewer Fridays, then fewer total Supervisor duties, then the longest interval since the last Friday. When reviewing a published Friday duty, the total includes earlier Supervisor duties on that roster, excluding recorded non-service. Ties follow group order. The Head can reorder those priorities or choose list rotation. Existing duty names stay on their saved rosters.

## 舊版固定星期及每週靈活模式

下文說明較早的 `legacy_fixed_weekday` 及 `flexible_weekly` 模式。舊版的 **Assist. in charge**、固定房間及生成頁用語只適用於該版本。

## 首席導學風紀怎樣選擇

2026-09-09 開發候選修正：靈活模式的「上週安排」指之前最近一份仍有效的常規表，不要求日期連續。未發布時讀取已保存草稿；發布後讀取最新發布版本，包括替補及明確空缺，不回看原草稿。已撤回且未重建的表略過；明確重建後可以新草稿參與參考。正式／Guest 相同。這是輪換參考，不把未發布草稿計入正式服務分鐘，也不回寫既有發布歷史；尚未部署。

| 畫面名稱 | 穩定模式碼 | 適合情況 | 實際行為 |
|---|---|---|---|
| 固定星期模式 | `legacy_fixed_weekday` | 希望 AHP 長期在固定星期服務，方便建立穩定責任 | 在啟用 AHP 名單及可值班日不變時，同一人會在其固定星期重複當值。若本週已登記請假，系統會為該次當值尋找合資格替補；若沒有替補，生成會停止並清楚說明空缺。 |
| 每週靈活模式 | `flexible_weekly` | 希望合資格 AHP 的星期安排按週作可重現輪換 | 系統以週次作穩定輪換鍵，並在公平與可值班條件容許時優先避開個人上週相同星期；同一名單、可值班日、請假、上週安排及週次會重現同一結果，不會因重新整理頁面而隨機改變。 |

- 新週次在介面預設選擇「固定星期模式」，操作員可在生成前改為「每週靈活模式」。
- 重開或重新生成既有草稿時，介面讀取該週已保存的模式，不會靜默改回新週預設。
- 兩種模式都只會安排合資格、該日可值班且沒有請假的助理首席導學風紀。其他角色不可擔任 Assist. in charge。
- 在「導學風紀名單」編輯助理首席導學風紀時，可將「固定 Assist. 星期（舊制）」保留為自動穩定分配，或指定一個已選為可值班的星期。固定模式優先沿用指定星期；第一次以自動方式生成固定模式後，系統會保存可表達的一人一日對應，避免日後新增 AHP 時令原有人員整批換日。靈活模式忽略此欄。
- 模式碼是規則與資料庫的唯一輸入；繁中／英文名稱只供畫面顯示，不可作政策鍵值。
- 已保存的固定星期不會在背景自動移動。需要改日時，先在「導學風紀名單」為該 AHP 明確選擇另一個可值班日，或改回「自動穩定分配」後再生成；系統仍會阻止任何固定日與可值班日互相矛盾的設定。

## 相容資料

舊資料可能保留 `fixed_general_duty`／`fixedGeneralDuty`。它是固定星期模式的相容元資料，也是名單中「固定 Assist. 星期（舊制）」的穩定值；它永遠不能繞過職務或可值班日。一般導學風紀的舊值會原樣保留，但不會影響 Assist. in charge。

## Legacy modes in English

New weeks default to **Fixed-weekday mode** (`legacy_fixed_weekday`) in the UI. The same AHP repeats on a canonical weekday while the active AHP directory and availability remain unchanged. Recorded leave uses a qualified substitute for that duty this week; if none is available, generation stops with a clear vacancy explanation. **Flexible weekly mode** (`flexible_weekly`) uses a deterministic week key and, when fairness and availability permit, prefers to avoid each AHP's previous-week weekday. The same directory, availability, leave, previous-week assignments and week reproduce the same rotation. Existing weeks reopen with their persisted mode. Both modes enforce role, availability and leave policy; translated labels are never used as rule values.
