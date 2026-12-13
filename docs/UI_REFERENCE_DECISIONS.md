# Critical use of visual references

The [design system](../Professional_Design_System.md) owns the current language and the [frontend architecture](FRONTEND_ARCHITECTURE.md) locates the components. Use this document to record why a reference helped, changed or was set aside.

## 13 December 2026 · A change of availability

A prefect who can serve on Wednesday may still be in a lesson until 16:00. Preserve a time or duty restriction through a whole-day change. Show the exact affected duties before submission, then show the Head who will cover each duty and which versions would change. Let the member lift an approved restriction at its source.

A single-line search input hid the selected name at 390 CSS pixels. Use wrapping text for the chosen duty and reserve the input for searching. Keep the reconnect message with the recovery action. Preserve inputs only while the original form survives. Clearing stale consent and checking the current arrangements are essential even after a brief interruption.

## 13 December 2026 · Type for a bilingual roster

A date, a room number and a name must be easy to distinguish while scanning down the same column. Read [Chinese Layout Requirements](https://www.w3.org/TR/clreq/) for region-specific character shapes and line breaking. Use Hong Kong Chinese fonts in the work area and keep the existing image and PDF font contract. In the reader, use a little more space around Scripture and keep punctuation with short phrases. The four-character wordmark gives the same family a small role in navigation.

[Adobe Source Sans 3](https://github.com/adobe-fonts/source-sans/tree/87b37a2daaed80fcb8e8ccb0085c4d72ddade12e) has legible numerals, room for lowercase text and a range of weights. Compare “Room 406 Homework Completion room” with Chinese names and a date at phone width. A variable version appeared too light in the Windows WebKit view. Two locally built static weights total 40,024 bytes and have equal digit advances. The narrowest 320 px check also prompted removal of an outer desktop frame and keeping a date with its version. No font request leaves the host.

The build input is `design_system/SourceSans3VF-Upright.ttf.woff2`. Retain the SIL Open Font License in `nicegui_app/assets/fonts/OFL-Source-Sans.txt` and the Noto licence. `scripts/build_web_font.py` uses fontTools to subset and rename the web fonts. Use `--check` after changing an input. Inspect actual glyphs, including names, on school devices when available. Browser emulation on a Windows host cannot establish font availability on an individual phone.

## 13 December 2026 · A practice week

In the 390 × 844 Chromium view the practice draft had 30 separate rows and its member column was off-screen. The new review opens the shared daily view with a week switch. The recorded document heights were 2,456 → 1,363 px with one draft and 2,536 → 844 px immediately after publication. The latter change also fixes the active draft list showing the published week. Measured with synthetic data in a separate local browser fixture. These figures describe layout, not task speed or installed acceptance.

## 13 December 2026 · Reading and the next action

- [W3C guidance on text presentation](https://www.w3.org/WAI/WCAG22/Understanding/visual-presentation.html) informed the reader’s line length, text enlargement and reflow. The window remains visible above the text at phone width. Tested reading, reflection and return with synthetic accounts. On WebKit a language switch after an in-page jump left a stale page. A document reload now applies the preference.
- [GOV.UK confirmation pages](https://design-system.service.gov.uk/patterns/confirmation-pages/) helped keep the next action with the receipt. The post-publication choice stays optional. In a simulated email run, two personal messages followed by the team option required one further message for three reachable members.
- [Web Share](https://www.w3.org/TR/web-share/) lets the user select a destination. A file preview must actually decode under the site's existing security policy. A download may work even when the preview is broken. Check cancellation, version expiry and the download path without treating a chooser hand-off as delivery.

## 12 December 2026 · Reduce the time to reach the task

| Observed problem | Decision and result | Boundary |
| --- | --- | --- |
| A wrapped utility bar pushed “生成草稿” below the fold. | Bring secondary controls together under one settings button. On the 390 × 844 test page the header occupied 57 px after the change, down from 152 px. The full action was visible. | One WebKit view with synthetic data. These are observations, not prescribed heights or a device benchmark. |
| A line of similar buttons mixed choosing a roster, changing task and creating a draft. | Use a segmented choice, an underlined task and a single filled command. Keep help next to the task title. | Check each renderer that shares the roster controls. Preserve labels and keyboard operation at narrow widths. |
| Friday candidates were hard to compare when names wrapped character by character. | Give names room, use shorter column labels and align counts in a single table. | Keep eligibility, rotation order and policy versions independent of display order. |
| The old return-cover label left members guessing who acts next. | Use 補當值. Explain who proposes the date and who takes the duty. Keep the previous term as a search alias. | A proposal, approval, publication and recorded completion are separate events. |
| A cover request showed a form even when nobody was eligible. | Keep the original duty visible. Provide a refresh and a way to change request type. Keep search available when a filter alone hides the candidates. | Checked empty and populated candidate lists for cover with and without a return duty in narrow and wide browser views. |
| On a 390 × 844 directory, repeated controls covered all the names. | Place search and weekday above the table. Show the active filter count and save actions only when relevant. The initial view now fits three full rows. | Synthetic operator view in WebKit. The table scrolls horizontally with names in view. Keep text legible at narrow widths. |
| A tap on a column header after search closed the suggestions and shifted the target 48 px before release. | Keep the target still during the press. Finish the click, then close the suggestions. Keep focus on the sorted header. | Checked a single press after search and both sort directions on name, year, class and role in mobile WebKit and desktop Chromium. |
| Returning to a roster or calendar required passing duplicated summaries and links. | Group related commands beside the current task. Let members reach their duties directly. On the narrow calendar keep month controls on the same line. | Inspected compact and wide synthetic views. Historical duties remain accessible. Keep the publishing decision explicit. |
| The label Calendar broke before its last letter on mobile. A link on an agreed return still invited a response. | Size the view toggle to its words. Use a neutral request link and let the request show which action remains. | English and Chinese labels use the same layout. The notification filter can still wrap at word boundaries. |
| A public maintenance screen needs a clear next step even when the app is offline. | Use the existing mark, a bilingual notice, a contact role and one retry link. No external assets or sign-in fields. | Rendering checked at 320, 390 and 1366 px. |


## Evaluating suggestions

Use a real task to decide whether a reference makes the current interface easier to use. Preserve applicable owner decisions and update the shared rule when a better approach replaces an earlier one.

## Geometry and hierarchy

- Use alignment and spacing to group related fields. Add dividers where the group
  boundary would otherwise be unclear; avoid extra cards inside settings panels.
- Keep borders visible where they identify an input or focus state. Thin/light
  borders and secondary text must remain legible in both themes.
- Reserve prominent action styling for the main action within a task group.
  Destructive actions and error states still need their own clear semantics.
- Status text must identify the state. A dot can supplement it, but colour alone
  must not carry the meaning or make an informational label look clickable.
- Use tabular digits where numeric comparison or changing values benefit. This
  does not replace column alignment, sensible number formatting or row headings.
- Concentric corner radii apply to genuinely nested offset contours. Uniform
  radii by component size are preferable to blindly subtracting spacing everywhere.
- Pill icons may start at the endcap centre, followed by optical adjustment.
  `r * (1 - pi/4)` is an area-derived average-width heuristic, not a proven visual
  padding rule or an Apple specification. Verify actual label/icon combinations.
- Balance short headings where useful; retain natural Chinese/English wrapping
  and user text scaling. Avoid global letter-spacing or forced line-break changes.

The ordinary service eligibility editor applies flat grouping, existing checkbox
and searchable-select controls, an on-demand person list, and contextual empty-pool
feedback. It adds neither decorative card layers nor coloured status pills.

## Source triage — 10 December 2026

These are homepage/content checks, not a claim to have inspected every example,
downloaded their assets or validated their code.

| Source | Verified purpose / useful direction | Adoption boundary |
| --- | --- | --- |
| [Seesaw](https://www.seesaw.website/) | Curated website inspiration, including productivity examples | Study hierarchy/navigation; a showcase does not prove operational usability. |
| [Fonts In Use](https://fontsinuse.com/) | Independent typography archive with education/institutional examples | Study hierarchy and type pairing. Keep current printable Chinese name coverage and verify font licences before importing fonts. |
| [Supahero](https://supahero.io/) | Hero-section library; homepage says it is now part of Screensdesign | Useful for public introductions, not a reason to add giant headers to task screens. |
| [Iconly](https://iconly.design/) | App/game/web icon showcase | Treat as icon inspiration. The page does not establish an installable, consistently licensed UI glyph library or the quoted 900+ count. |
| [Deck Gallery](https://www.deck.gallery/) | Curated decks/slides with report and guideline categories | Study report hierarchy and information grouping; slide layouts must be adapted for mobile, long tables and accessible PDF output. |
| [Topinspo](https://topinspo.design/) | Navigation to inspiration, tools, skills, vocabulary, components and prompts | Evaluate individual material on its merits; a listed skill is not automatically adopted or authorised to override project instructions. |

Rendered desktop/mobile alignment, wrapping, contrast and task continuity decide
whether a reference improves this product. A source's popularity is not acceptance
evidence.
