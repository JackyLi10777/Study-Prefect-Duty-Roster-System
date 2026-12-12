# Service Weave · 服事經緯

## 原始碼授權 / Source licence

**SPDX-License-Identifier: MIT** · [LICENSE](LICENSE)

原創程式碼及隨附文件按 MIT 條款發布。再分發程式或其主要部分時，請連同版權及授權聲明一併保留。
MIT 授權不涵蓋學生資料、運行紀錄、學校標誌的使用許可或另有授權的第三方素材。
請在加入其他學校的資料前，按該校的程序另行取得授權。

The MIT terms cover the project's original code and accompanying documentation.
Keep the copyright and permission notices with copies or substantial portions.
Rights to use school insignia, operational data and third-party works are separate.
Consult the applicable licences and notices before redistributing those assets.

## Project credits / 專案署名

I am **LI Chuangjie Jacky (李創杰)**, Head Study Prefect for 2026–2027. I
worked with Codex on the NiceGUI rebuild and earlier releases. Codex and
I are the only two co-creators. The work is presented under **Study Prefect
Team · Service Weave co-creation**; this is a project credit, not a separate
office, department, rank, or contractor team.

我是 **李創杰**，2026–2027 年度首席導學風紀。過往的 NiceGUI 重構及已發布版本，
**只由我與 Codex 兩位共創者共同完成**。作品以 **Study Prefect Team／導學風紀組 ·
Service Weave 系統共創** 呈現；這是項目署名，不是另一個辦公室、部門、職級或外判團隊。

This notice records project authorship and context. It does not modify or
restrict the MIT License in `LICENSE`. Third-party music, fonts, school identity
materials, and other externally originating media retain their own applicable
terms and are not relicensed by the project’s MIT License.

此聲明只記錄專案的共創來源與脈絡，不會修改或限制 `LICENSE` 內的 MIT License。第三方
音樂、字體、學校識別素材及其他外來媒體仍適用其各自條款，不會因本專案採用 MIT License
而被重新授權。

The local interaction layer includes GSAP 3.13.0 under its published Standard
“no charge” license. The versioned distribution file and npm package metadata
are retained in `nicegui_app/assets/vendor/`; the application loads that file
from its own localhost origin and does not depend on a runtime CDN request.

本機互動層使用 GSAP 3.13.0，並依其公布的 Standard “no charge” license
使用。版本化程式及 npm 套件資料保存在 `nicegui_app/assets/vendor/`；網站只從
本機 localhost 載入，不會在運行時依賴 CDN。

業務報表頁面用 Apache-2.0 授權的 Mozilla PDF.js 6.0.227 在瀏覽器內顯示 PDF。
Business report previews use Mozilla PDF.js 6.0.227 under Apache-2.0.
The local distribution, license and hashes are in `nicegui_app/assets/vendor/pdfjs/6.0.227/`.

The professional-source native-port work records external design references in
`design_system/external_design_sources.v1.json`. IBM Carbon (Apache-2.0) informs the
productive／expressive motion taxonomy; Motion Primitives and the selected Codrops
RotatingOnScrollAnimations example (MIT) inform neutral interaction behaviour; React
Bits (MIT + Commons Clause) is a limited concept reference; MotionSites.ai remains
moodboard-only because no reusable source grant was verified. No source catalogue,
React／Tailwind runtime, upstream media, font, icon, Lenis code, tracking endpoint or
remote asset from those references is distributed by this product. Exact revisions,
license hashes, source-archive hashes, asset decisions and removal procedures are in
the versioned ledger; raw checkouts stay outside the product repository and release
inputs.

「專業來源原生移植」工作以 `design_system/external_design_sources.v1.json` 記錄
外部設計參考。IBM Carbon（Apache-2.0）只提供 productive／expressive 動效分類；
Motion Primitives 及指定 Codrops RotatingOnScrollAnimations 示例（MIT）只提供中性
互動行為參考；React Bits（MIT + Commons Clause）只作有限概念參考；因未核實可重用
原始碼授權，MotionSites.ai 只作 moodboard。本產品不分發上述來源的元件目錄、
React／Tailwind runtime、媒體、字體、圖標、Lenis 程式、追蹤端點或遠端資產。精確
revision、授權雜湊、來源封存雜湊、資產裁決及移除方式均寫入版本化清單；原始 checkout
留在產品倉庫及發布輸入之外。

The shared control family and public gateway include substantially rewritten
interaction patterns adapted from Uiverse.io under the MIT License. References
include adamgiebl's “massive-insect-65” button, andrew-demchenk0's
“afraid-squid-51” button, Jay-9527's “weak-dingo-78” switch, Gautammsharma's
“massive-rabbit-40” checkbox, Lanicet's “fluffy-otter-43” progress track,
Li-Deheng's “shy-moth-10” Arrow Flow Button, and JkHuger's “little-falcon-22”
loader. Production versions use local semantic tokens, scoped Quasar／gateway
selectors, keyboard and touch states, real busy／disabled／progress semantics,
and reduced-motion fallbacks. No Uiverse runtime dependency or remote asset is
loaded.

共用控制元件及公開入口採用若干經大幅重寫的 Uiverse.io 互動概念，並依 MIT
License 使用。參考來源包括 adamgiebl 的「massive-insect-65」按鈕、
andrew-demchenk0 的「afraid-squid-51」按鈕、Jay-9527 的
「weak-dingo-78」切換器、Gautammsharma 的「massive-rabbit-40」勾選框、
Lanicet 的「fluffy-otter-43」進度軌道、Li-Deheng 的「shy-moth-10」Arrow
Flow Button，以及 JkHuger 的「little-falcon-22」載入元件。正式版本改用本專案
語意色彩變數、限定 Quasar／入口類別、鍵盤／觸控狀態、真實 busy／disabled／
progress 語意及 reduced-motion 後備；運行時不會載入 Uiverse 依賴或遠端素材。

## Public source selection / 公開檢閱版

The source selection includes locally hosted Source Sans 3 and Noto fonts. The licence
texts are [OFL-Source-Sans](nicegui_app/assets/fonts/OFL-Source-Sans.txt) and
[OFL-Noto-CJK](nicegui_app/assets/fonts/OFL-Noto-CJK.txt). The SWText builds are derived from Source Sans 3. The SWMark and SWReading builds
use Noto Serif HK. These fonts remain under the SIL Open Font License.
The optional audio player and its import code are included without recordings. The practice
readings are original paraphrases with references. This selection omits the
private reading library, school crest files and personal profile images.
The software mark stands in for the crest in practice previews.

本機字型 SWText 源自 Source Sans 3，SWMark 和 SWReading 源自 Noto Serif HK，沿用 SIL Open Font License。經文示例為按經意另寫的練習文字。
並無附帶錄音、原有經文資料庫、校徽檔案或個人照片。練習預覽以產品標誌代替校徽。
