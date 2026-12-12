# Professional Design System

**Service Weave／服事經緯 · 2.6 · 2026-12-13**

**Status:** Active design source of truth

**適用範圍** 全站介面、共用元件、公開入口及輸出呈現。服務對象包括導學風紀、Head、顧問老師、管理員及交接人員。

**Canonical functional name:** `聖言中學導學風紀值班表生成系統`／`Sing Yin Study Prefect Duty Roster System`. `Service Weave／服事經緯` is the software product identity; shorter labels such as「值班表」只可用於已建立上下文的導航或頁面標題，不可成為另一個產品名稱。

---

## 1. Purpose

This document defines the visual and interaction standard for the local-first NiceGUI application. Its job is not to make a school system look fashionable. Its job is to help a 首席導學風紀 make a fair weekly decision calmly, understand its consequence, and hand the system to the next leader without depending on technical help.

The visual direction is inspired by the discipline behind contemporary iOS and Apple product experiences: clear hierarchy, precise type, considered materials, responsive feedback, and restraint. It is an original Sing Yin system. It must not copy Apple screens, assets, trademarks, liquid glass, or proprietary visual effects.

### Design thesis

> **A quiet school operations desk: one clear responsibility at a time, with enough evidence to act confidently.**

### 全站設計語言

使用者先要看清楚哪一更、輪到誰、目前狀態及下一步。工作中的資料、可做的操作和操作結果應當彼此靠近。以下做法隨實際使用問題修訂。當本節與歷年畫面範例有差異，以最新明確決定及本節為準。身份、權限、發布、私隱及資料保留要求繼續由相應業務規則管理。

| 使用情境 | 共用做法 | 選用原因及例外 |
| --- | --- | --- |
| 認路及切換頁面 | 保留現有圖標。桌面用固定位置的導覽列，手機收進同一組入口。標示所在頁面，常用的搜尋、語言和設定位置保持穩定。 | 頂部工具與內容分開，問卷等內頁沿用外層工具。窄屏可縮短文字，須保留可讀名稱和觸控範圍。獨立頁仍須有適用的離開方式。 |
| 調更及單次例外 | 以一更為單位列明日期、時段、崗位與本人須同意的例外。只在待回覆時突出回覆期限，之後顯示仍有效的處理期限。 | 減少把過去的回覆期限誤當為審核時限。申請處理記錄依次顯示動作、學校時間、結果及原因，原始時間、編號和處理來源移到追溯資料。時區未設定時標明 UTC。其他歷史紀錄逐頁沿用。 |
| 代崗與補當值 | 申請時寫明「須補當值」或「毋須補當值」。約定須補當值時，按雙方身分顯示誰提議日期、誰接替及下一步。 | 分開「待安排」「已安排」「已記錄完成」。已獲准但尚未發布的安排要標明何時生效。 |
| 選擇與執行 | 同一時間只選一項的更表類型用分段選擇。平行工作如「建立草稿」「草稿與歷史」「已發布更表」以文字和選取底線區別。當前任務的主操作用實色及動詞。 | 讓人分清選了甚麼、正在看哪一頁和按下去會發生甚麼。圖解、檢視和返回等較次要操作保持可找。重要後果在執行前說清楚。 |
| 處理當值 | Head 先看到可繼續的工作及待處理項目。風紀先看到下一次當值、時間、地點及需要回覆的通知。 | 桌面可並排，手機按任務次序排列。日期、對象和結果跟隨操作，關閉指引或取消時留在原工作。 |
| 申請互調或代崗 | 先顯示原有當值，再讓風紀選擇人選。沒有合資格人選時只顯示重新核對、改選申請方式及返回。 | 搜尋沒有結果時保留輸入及清除條件的途徑，與當日沒有人選的情況分開處理。 |
| 核對多人或多日資料 | 重複欄位共用表頭，姓名和崗位彼此對齊，數量用等寬數字。排序及篩選放在比較的資料附近。 | 窄屏先保留識別欄和關鍵資料，需要時在表內捲動。個人單次當值可用簡短清單。避免同一批人逐一重複欄名和卡框。 |
| 首屏及次要操作 | 用名稱、狀態及一個主要動作指出下一步。名單先露出人名，月曆先露出日期，更表先露出安排。篩選條件、待儲存修改出現時才顯示相應的清除或儲存操作。 | 有其他當值才提供展開入口。多項管理工作按用途分組。相同目的地只設一個明確入口。避免固定操作列或重複摘要佔去工作空間。 |
| 比較及排序 | 名單保留姓名欄，更表保留崗位欄。表頭用淡底色，長表可用深淺相間的行底色。按表頭即可排序，方向及焦點跟隨所選欄。 | 搜尋建議收起前，讓正在按下的目標完成這次點擊。切換排序時保留查詢。觸控或鍵盤都要能完成同一操作。 |
| 輸入及回饋 | 欄名有自己的空間，有值時收起佔位例子。結果及修正建議靠近操作。未讀、待批、停開等用文字表達，可輔以符號。 | 聚焦、輸入、回填、失焦及文字放大時都須讀到欄名和內容。儲存或發布結果以實際回覆為準。 |
| 色彩與層次 | 標準工作區用純白底，保留深色模式及個人選擇。標題、留白和對齊先分組，有需要才加細線或外框。 | 資料和決定區有實底。經文閱讀預設可用獨立圖像。輸出主題與網站外觀分開，正式更表保留風紀姓名原文及既定英文欄名。 |

### 如何改進這套設計

1. 從真實任務找出需要改善的一步，例如「手機打開更表時只露出半個生成按鈕」。先查哪些角色和頁面使用同一元件。
2. 修改共用做法及受影響的畫面。在本文件**直接修訂原規則**，記下取代甚麼、為何較好、影響範圍及例外。尚在比較的方案保留為提案，沿用規則的程式修正可直接連回該規則。
3. 沿受影響的操作看瀏覽器實際畫面，核對桌面及手機的排序、折行、焦點、觸控和遮擋。按改動抽看中英文、深淺色、放大及有關資料狀態。同步更新會誤導人的圖說、指引和驗證。區分已實作、已看過的畫面和待確認的範圍。

設計取捨及實例見[參考紀錄](docs/UI_REFERENCE_DECISIONS.md)。[設計變數](design_system/tokens.v1.json)管理共用數值，[前端架構](docs/FRONTEND_ARCHITECTURE.md)指明元件和載入位置，[用語指引](docs/DOMAIN_LANGUAGE.md)管理香港校務用字。第 11 節交代跨文件更新及適用的保護要求。

## 公開檢閱版

本版收錄共用原則、設計變數和[前端組合位置](docs/FRONTEND_ARCHITECTURE.md)。
應用相同元件時，先看使用者需要核對的資料和下一步，再選擇行距、欄寬與操作位置。
