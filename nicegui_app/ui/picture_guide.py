"""Shared, source-owned illustrations for help and in-place workflow guides."""
from functools import lru_cache
import json
from pathlib import Path

from nicegui import ui
from nicegui_app.ui.components import native_dialog
from nicegui_app.ui.html_safety import attr
from nicegui_app.ui.i18n import current_locale
from nicegui_app.ui.member_help_content import GUIDED_STEPS, ILLUSTRATIONS, TOPICS
from nicegui_app.ui.member_surface import L


_HELP_MANIFESTS = ("manifest.json", "walkthroughs.manifest.json", "copy-clarifications.manifest.json",
                   "home-controls.manifest.json", "task-guides.manifest.json", "task-guides-hk-copy.manifest.json",
                   "service-names.manifest.json", "policy-calendar.manifest.json", "return-duty.manifest.json")


@lru_cache(maxsize=1)
def illustration_metadata(root=None):
    root = root or Path(__file__).resolve().parents[1] / "assets/help"
    files = {}
    for name in _HELP_MANIFESTS:
        manifest = json.loads((root / name).read_text(encoding="utf-8"))
        for row in manifest["files"]:
            if row["file"] in files:
                raise ValueError("Duplicate help illustration filename")
            files[row["file"]] = dict(row, captureDate=manifest["captureDate"])
    return files


def illustration_source(name, english):
    file = f"{name}-{'en' if english else 'zh'}.png"
    item = illustration_metadata()[file]
    return f"/assets/help/{file}?v={item['sha256'][:16]}", item

# Exact zh-HK and English crop coordinates (left, top, width, height).
# These boxes are bound to the named task-guide screenshots in the asset manifest.
_MARKS = {
    'guide-head-calendar-rules': (
        (('儲存學年規則', 'Save year rules'), (0, 376, 256, 88), (0, 376, 333, 88)),
        (('規則生效日期', 'Rule effective dates'), (0, 16, 335, 88), (0, 16, 489, 88)),
    ),
    'guide-head-calendar-dates': (
        (('其餘日期使用的規則', 'Rules outside these periods'), (42, 288, 632, 112), (42, 334, 632, 112)),
        (('開始日期', 'Start date'), (42, 531, 304, 112), (42, 578, 304, 112)),
        (('結束日期', 'End date'), (370, 531, 304, 112), (370, 578, 304, 112)),
        (('使用規則', 'Use rules'), (42, 667, 304, 112), (42, 714, 304, 112)),
        (('儲存生效日期', 'Save effective dates'), (42, 925, 256, 88), (42, 972, 410, 88)),
        (('返回規則設定', 'Back to rule settings'), (250, 1029, 256, 88), (42, 1284, 440, 88)),
    ),
    'guide-head-calendar-review': (
        (('本週日期與規則摘要', "This week's dates and rules"), (0, 16, 577, 120), (0, 16, 694, 120)),
        (('生成草稿', 'Generate draft'), (0, 515, 287, 88), (0, 544, 437, 88)),
    ),
    "guide-head-draft": (
        (("保存修改", "Save changes"), (324, 106, 192, 88), (324, 106, 308, 88)),
        (("保存並核對發布", "Save and review publication"), (22, 226, 288, 88), (22, 226, 578, 88)),
    ),
    "guide-head-publish": (
        (("我已核對安排及上述例外", "I have reviewed the assignments and exceptions"),
         (52, 528, 435, 60), (52, 568, 628, 92)),
        (("確認發布", "Publish"), (42, 726, 632, 88), (42, 796, 632, 88)),
    ),
    "guide-head-download": (
        (("格式", "Format"), (48, 468, 620, 90), (48, 510, 620, 96)),
        (("下載此版本", "Download this version"), (48, 875, 224, 88), (48, 874, 494, 88)),
    ),
    "guide-member-inbox": (
        (("待處理", "Needs action"), (360, 16, 172, 88), (360, 17, 172, 102)),
        (("回覆代崗與補當值條件", "Respond to cover and return terms"),
         (34, 806, 368, 88), (34, 973, 573, 88)),
    ),
    "guide-member-review": (
        (("核對提案的勾選框", "Proposal confirmation checkbox"), (20, 46, 40, 40), (20, 50, 40, 40)),
        (("同意代崗與補當值條件", "Accept cover and return terms"), (0, 134, 384, 88), (0, 142, 505, 88)),
        (("不同意", "Decline"), (0, 246, 160, 88), (0, 254, 172, 88)),
    ),
    "guide-member-receipt": (
        (("返回原通知檢視", "Back to this inbox view"), (2, 275, 218, 89), (2, 297, 338, 51)),
        (("處理下一項", "Open next task"), (252, 275, 224, 89), (396, 297, 277, 51)),
    ),
}


def illustration(topic, english, *, full_size=True):
    for name, caption in ILLUSTRATIONS.get(topic, ()):
        url, item = illustration_source(name, english)
        text = caption[english]
        ui.label("Example with sample data" if english else "手機示例（模擬資料）").classes("text-sm")
        ui.element("img").props(f'src="{url}" alt="{attr(text)}" loading=lazy width={item["width"]} height={item["height"]}').style(
            "display:block;width:100%;max-width:390px;height:auto;border:1px solid var(--sy-line);border-radius:var(--sy-radius-control)")
        ui.label(text).classes("text-sm")
        if full_size:
            ui.link("Open full-size image" if english else "開啟原尺寸圖片", url, new_tab=True)


def render_guided_steps(topic, english, *, only=None, full_size=True):
    ui.add_css(Path(__file__).with_suffix(".css"))
    ui.label(L("試用畫面示例", "Trial screenshots")).classes("help-guide-caption")
    with ui.element("ol").classes("help-guide-steps"):
        for name, title, instruction, description in GUIDED_STEPS[topic]:
            if only is not None and name != only:
                continue
            url, item = illustration_source(name, english)
            width, height = item["width"], item["height"]
            marks = _MARKS[name]
            with ui.element("li").classes("help-guide-step").props(f'data-guide-step={name}'):
                with ui.element("div").classes("help-guide-content"):
                    with ui.element("div"):
                        ui.label(title[english]).classes("help-guide-title").props("role=heading aria-level=3")
                        ui.label(instruction[english])
                        with ui.element("ol").classes("help-guide-key"):
                            for label, _, _ in marks:
                                with ui.element("li"):
                                    ui.label(label[english])
                    with ui.element("figure").classes("help-guide-figure"):
                        with ui.element("div").classes("help-guide-image"):
                            ui.element("img").props(
                                f'src="{url}" alt="{attr(description[english])}" loading=lazy decoding=async '
                                f'width={width} height={height}')
                            for number, mark in enumerate(marks, 1):
                                x, y, w, h = mark[english + 1]
                                with ui.element("span").classes("help-guide-mark").props("aria-hidden=true").style(
                                        f"left:{x/width:.3%};top:{y/height:.3%};width:{w/width:.3%};height:{h/height:.3%}"):
                                    ui.label(str(number))
                        if full_size:
                            zoom = L("開啟原尺寸圖片", "Open full-size image")
                            ui.link(zoom, url, new_tab=True).props(f'aria-label="{attr(zoom + " · " + title[english])}"')


def picture_guide_button(topic, *, only=None):
    """An independent reading overlay within the current page or confirmation."""
    numbered = topic in GUIDED_STEPS
    label = L("查看圖片指引", "View picture guide")
    description = (L("按圖中編號核對按鈕。關閉後可在原處繼續。", "Match the numbered boxes to the controls. Close to continue where you left off.")
                   if numbered else L("關閉後可繼續填寫，已輸入的內容會保留。", "Close the guide to continue with your entries intact."))
    button = ui.button(label, icon="image").classes("min-h-11").props(
        "flat no-caps type=button aria-haspopup=dialog data-testid=picture-guide-open")
    with native_dialog(title=label,
            description=description,
            test_id="picture-guide-dialog") as modal:
        modal.classes("sy-picture-guide")
        close = ui.button(L("關閉指引", "Close guide")).classes("min-h-11 picture-guide-close").props(
            "flat no-caps type=button data-guide-focus data-testid=picture-guide-close")
        with ui.element("div").classes("picture-guide-scroll").props(
                f'tabindex=0 data-guide-focus aria-label="{attr(L("指引步驟", "Guide steps"))}"'):
            english = current_locale() == "en"
            if numbered:
                render_guided_steps(topic, english, only=only, full_size=False)
            else:
                ui.add_css(Path(__file__).with_suffix(".css"))
                body = next(text for key, _, _, text in TOPICS if key == topic)
                with ui.column().classes("w-full gap-3 picture-guide-example"):
                    illustration(topic, english, full_size=False)
                    ui.markdown(body[english]).classes("w-full guide-body")
    button.props(f'aria-controls=c{modal.id}')
    button.on("click", js_handler=f"""() => {{
        const dialog = document.getElementById('c{modal.id}');
        const trigger = document.getElementById('c{button.id}');
        if (!dialog?.isConnected || dialog.open || !trigger?.isConnected) return;
        const pageScroll = {{left:window.scrollX, top:window.scrollY, behavior:'instant'}};
        const scrollers = [];
        for (let node = trigger.parentElement; node; node = node.parentElement) {{
            if (node === document.scrollingElement) continue;
            if (node.scrollHeight > node.clientHeight || node.scrollWidth > node.clientWidth)
                scrollers.push([node, node.scrollLeft, node.scrollTop]);
        }}
        dialog.addEventListener('close', () => {{
            if (!trigger.isConnected || !trigger.getClientRects().length) return;
            trigger.focus({{preventScroll:true}});
            for (const [node, left, top] of scrollers)
                if (node.isConnected) node.scrollTo({{left, top, behavior:'instant'}});
            window.scrollTo(pageScroll);
        }}, {{once:true}});
        dialog.showModal();
        document.getElementById('c{close.id}')?.focus({{preventScroll:true}});
    }}""")
    close.on("click", js_handler=f"() => document.getElementById('c{modal.id}')?.close()")
    # Keep Escape in the native dialog so Quasar's window listener cannot
    # dismiss the publication confirmation behind it. The native default closes.
    modal.on("keydown", js_handler="""event => {
        if (event.key === 'Escape') event.stopPropagation();
        if (event.key !== 'Tab') return;
        const stops = event.currentTarget.querySelectorAll('[data-guide-focus]');
        const edge = event.shiftKey ? stops[0] : stops[stops.length - 1];
        if (document.activeElement === edge) {
            event.preventDefault();
            (event.shiftKey ? stops[stops.length - 1] : stops[0]).focus({preventScroll:true});
        }
    }""")
