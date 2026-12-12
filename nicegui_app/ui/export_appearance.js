// Image bytes never enter an emitted event, upload endpoint or preference.
const KEY = "sy.export-appearance.v1";
const HEX = /^#[0-9a-f]{6}$/i;

export function imageDimensions(buffer) {
  // Inspect bounded file headers before allocating a decoded bitmap.
  const v = new DataView(buffer), b = new Uint8Array(buffer);
  const tag = offset => String.fromCharCode(...b.slice(offset, offset + 4));
  const le24 = offset => b[offset] + b[offset + 1] * 256 + b[offset + 2] * 65536;
  let width, height;
  if (b.length >= 24 && v.getUint32(0) === 0x89504e47 && v.getUint32(4) === 0x0d0a1a0a && tag(12) === "IHDR") {
    width = v.getUint32(16); height = v.getUint32(20);
  } else if (b.length >= 30 && tag(0) === "RIFF" && tag(8) === "WEBP") {
    if (tag(12) === "VP8X") {width = le24(24) + 1; height = le24(27) + 1;}
    else if (tag(12) === "VP8L" && b[20] === 0x2f) {
      const packed = v.getUint32(21, true); width = (packed & 0x3fff) + 1; height = ((packed >>> 14) & 0x3fff) + 1;
    } else if (tag(12) === "VP8 " && b[23] === 0x9d && b[24] === 1 && b[25] === 0x2a) {
      width = v.getUint16(26, true) & 0x3fff; height = v.getUint16(28, true) & 0x3fff;
    }
  } else if (b[0] === 0xff && b[1] === 0xd8) {
    let offset = 2;
    while (offset + 4 <= b.length) {
      if (b[offset++] !== 0xff) break;
      while (b[offset] === 0xff) offset++;
      const marker = b[offset++];
      if (marker === 0xda || marker === 0xd9 || offset + 2 > b.length) break;
      if (marker === 0x01 || (marker >= 0xd0 && marker <= 0xd7)) continue;
      const size = v.getUint16(offset);
      if (size < 2 || offset + size > b.length) break;
      if ([0xc0, 0xc1, 0xc2].includes(marker) && size >= 8) {
        height = v.getUint16(offset + 3); width = v.getUint16(offset + 5); break;
      }
      offset += size;
    }
  }
  if (!Number.isInteger(width) || !Number.isInteger(height) || width < 1 || height < 1 || width * height > 16000000)
    throw new Error("Unsupported image or pixel limit exceeded.");
  return {width, height};
}

export default {
  props: {defaults: String, serviceNames: Object, english: Boolean, mode: {type: String, default: "weekly"}},
  emits: ["appearance-change"],
  data() {
    return {value: JSON.parse(this.defaults), original: true, sequence: 0, acknowledged: -1, deliverySequence: -1,
      valid: true, error: "", notice: "", expanded: false, target: "primary", controlsOpen: false, controlsMounted: false,
      imageReady: false, imageGeneration: 0, eyedropper: null, canPickScreen: false};
  },
  computed: {
    styleName() {
      if (this.original) return this.L("預設款式", "Default");
      return {classic: this.L("經典彩色", "Classic color"), minimal: this.L("簡約留白", "Minimal"),
        banded: this.L("分組間色", "Banded"), excel_v5: this.L("Excel v5 參考款式", "Excel v5 reference")}[this.value.layout];
    },
    fields() {
      return [{key: "primary", name: this.L("主色", "Primary")},
        {key: "background", name: this.L("紙張底色", "Page")}, {key: "text", name: this.L("文字", "Text")},
        ...this.value.row_colors.map(([key]) => ({key, name: this.serviceNames[key]}))];
    },
    headerInk() {
      return this.contrast("#000000", this.value.primary) > this.contrast("#FFFFFF", this.value.primary)
        ? "#000000" : "#FFFFFF";
    },
    previewRows() {return this.mode === "report" ? [] : this.value.row_colors.filter(([key]) => key.startsWith("cp_") === (this.mode === "cp" || this.mode === "custom-cp"));},
    colorGroups() {
      return this.mode === "report" ? [{title:"", fields:this.fields.slice(0,3)},
        {title:this.L("共用週表崗位顏色（不影響報告）", "Shared roster post colors (not used in reports)"), fields:this.fields.slice(3)}]
        : [{title:"", fields:this.fields}];
    },
  },
  mounted() {
    this.canPickScreen = !!(window.isSecureContext && window.EyeDropper);
    try {
      const stored = localStorage.getItem(KEY);
      if (stored !== null) {
        if (stored.length > 4096) throw new Error();
        const parsed = JSON.parse(stored), expected = JSON.parse(this.defaults);
        if (!parsed || Object.keys(parsed).sort().join() !== Object.keys(expected).sort().join()
          || parsed.schemaVersion !== 1 || !["classic", "minimal", "banded", "excel_v5"].includes(parsed.layout)
          || !Array.isArray(parsed.row_colors) || parsed.row_colors.length !== expected.row_colors.length
          || parsed.row_colors.some(row => !Array.isArray(row) || row.length !== 2)
          || parsed.row_colors.map(row => row[0]).sort().join() !== expected.row_colors.map(row => row[0]).sort().join()) throw new Error();
        this.value = parsed; this.original = false;
        if (this.mode === "report" && parsed.layout === "excel_v5") {
          this.value = {...parsed, layout:"classic"};
          this.notice = this.L("Excel v5 只供值班表使用；報告保留經典款式，未覆寫偏好。", "Excel v5 is roster-only. The report uses Classic; saved preferences are unchanged.");
        }
      }
    } catch (_) {this.notice = this.L("未能讀取已存款式，請重新選擇；未覆寫原偏好。", "Saved style could not be read. Choose again; stored preferences were not overwritten.");}
    this.changed(false);
    this.closeHandler = () => this.releaseImage();
    this.$el.closest("dialog")?.addEventListener("close", this.closeHandler);
    this.deliveryHandler = event => {
      if (this.deliverySequence === this.sequence || !event.target.closest('[data-testid="pdf-delivery-ready"], [data-testid="roster-images-ready"]')) return;
      // Preset exports do not use the hidden custom palette.
      if (this.$el.getClientRects().length === 0) return;
      event.preventDefault(); event.stopImmediatePropagation();
      this.notice = this.L("款式已變更，請重新生成 PDF／圖片。", "Style changed. Generate PDF / images again.");
    };
    this.$el.closest("dialog")?.addEventListener("click", this.deliveryHandler, true);
  },
  beforeUnmount() {
    this.releaseImage();
    this.$el.closest("dialog")?.removeEventListener("close", this.closeHandler);
    this.$el.closest("dialog")?.removeEventListener("click", this.deliveryHandler, true);
  },
  methods: {
    L(zh, en) {return this.english ? en : zh;},
    toggleControls() {
      this.controlsOpen = !this.controlsOpen;
      if (this.controlsOpen) this.controlsMounted = true;
      else this.releaseImage();
    },
    color(key) {return ["primary", "background", "text"].includes(key) ? this.value[key] : this.value.row_colors.find(row => row[0] === key)[1];},
    pickerColor(key) {return HEX.test(this.color(key)) ? this.color(key) : "#000000";},
    togglePalette() {if (this.expanded) this.releaseImage(); this.expanded = !this.expanded;},
    setLayout(layout) {
      if (layout === "original") return this.reset();
      if (layout === "excel_v5") {this.releaseImage(); this.expanded = false;}
      this.value.layout = layout;
      this.changed();
    },
    setColor(key, value) {
      if (["primary", "background", "text"].includes(key)) this.value[key] = value.toUpperCase();
      else this.value.row_colors.find(row => row[0] === key)[1] = value.toUpperCase();
      this.changed();
    },
    contrast(a, b) {
      const luminance = color => {
        if (!HEX.test(color)) return NaN;
        return [1, 3, 5].map(i => parseInt(color.slice(i, i + 2), 16) / 255)
          .map(x => x <= .04045 ? x / 12.92 : ((x + .055) / 1.055) ** 2.4)
          .reduce((sum, x, i) => sum + x * [.2126, .7152, .0722][i], 0);
      };
      const x = luminance(a), y = luminance(b);
      return (Math.max(x, y) + .05) / (Math.min(x, y) + .05);
    },
    changed(custom = true) {
      if (custom) this.original = false;
      this.sequence++; this.error = "";
      if (this.fields.some(field => !HEX.test(this.color(field.key))))
        this.error = this.L("請輸入六位 HEX 色碼，例如 #147E76。", "Enter a six-digit HEX color, e.g. #147E76.");
      else if ([this.value.background, ...this.value.row_colors.map(row => row[1])]
        .some(color => this.contrast(this.value.text, color) < 4.5))
        this.error = this.L("文字與底色對比不足 4.5:1，請調深文字或調淺底色。", "Text contrast must reach 4.5:1. Adjust text or background colors.");
      this.valid = !this.error;
      const packet = this.snapshot();
      this.$el.dataset.exportAppearance = JSON.stringify(packet);
      const status = this.$el.closest("dialog")?.querySelector('[data-testid="head-export-status"]');
      if (status) status.dataset.exportOptionsRevision = String(Number(status.dataset.exportOptionsRevision || '0') + 1);
      this.$emit("appearance-change", packet);
    },
    snapshot() {return {sequence: this.sequence, appearance: this.original ? null : JSON.stringify(this.value)};},
    markDelivered(sequence) {if (sequence === this.sequence) this.deliverySequence = sequence;},
    acknowledge(sequence, valid) {
      if (sequence !== this.sequence) return;
      this.acknowledged = sequence;
      if (!valid && !this.error) this.error = this.L("款式未通過驗證，請重新選擇。", "Style validation failed. Choose again.");
      this.valid = valid;
    },
    reset() {this.value = JSON.parse(this.defaults); this.original = true; this.notice = ""; this.changed(false);},
    save() {
      if (!this.valid || this.acknowledged !== this.sequence) return;
      try {
        if (this.original) localStorage.removeItem(KEY);
        else localStorage.setItem(KEY, JSON.stringify(this.value));
        this.notice = this.L("已在此瀏覽器記住款式（不含名冊）。", "Style saved in this browser (no roster data).");
      } catch (_) {this.notice = this.L("瀏覽器未能記住款式，仍可在本頁使用。", "The browser could not remember this style. You can still use it on this page.");}
    },
    previewColor(key) {
      if (this.value.layout === "minimal" || (this.value.layout === "banded" && this.value.row_colors.map(row => row[0]).sort().indexOf(key) % 2)) return this.value.background;
      return this.color(key);
    },
    releaseImage() {
      this.imageGeneration++; this.imageReady = false;
      if (this.$refs.canvas) this.$refs.canvas.width = this.$refs.canvas.height = 0;
      if (this.$refs.file) this.$refs.file.value = "";
      this.eyedropper?.abort(); this.eyedropper = null;
    },
    async loadImage(event) {
      const file = event.target.files?.[0];
      this.releaseImage();
      if (!file) return;
      const generation = this.imageGeneration;
      let bitmap;
      try {
        if (!["image/jpeg", "image/png", "image/webp"].includes(file.type) || file.size > 5 * 1024 * 1024) throw new Error();
        imageDimensions(await file.arrayBuffer());
        if (generation !== this.imageGeneration) return;
        bitmap = await createImageBitmap(file);
        if (bitmap.width * bitmap.height > 16000000 || !bitmap.width || !bitmap.height) throw new Error();
        if (generation !== this.imageGeneration) return;
        const scale = Math.min(1, 1024 / Math.max(bitmap.width, bitmap.height));
        const canvas = this.$refs.canvas;
        canvas.width = Math.max(1, Math.round(bitmap.width * scale));
        canvas.height = Math.max(1, Math.round(bitmap.height * scale));
        const ctx = canvas.getContext("2d", {willReadFrequently: true});
        ctx.fillStyle = "#FFFFFF"; ctx.fillRect(0, 0, canvas.width, canvas.height);
        ctx.drawImage(bitmap, 0, 0, canvas.width, canvas.height);
        this.imageReady = true;
        this.notice = this.L("圖片只在本機；點選圖片為指定欄位取色。透明區以白色合成。", "Image stays local. Tap a pixel for the selected field. Transparency is composited on white.");
      } catch (_) {
        if (generation === this.imageGeneration) this.notice = this.L("無法讀取：請選 JPEG／PNG／WebP，≤5 MiB、≤1600 萬像素。", "Cannot read image: use JPEG / PNG / WebP, ≤5 MiB and ≤16 megapixels.");
      } finally {bitmap?.close();}
    },
    pickPixel(event) {
      if (!this.imageReady) return;
      const canvas = this.$refs.canvas, rect = canvas.getBoundingClientRect();
      const x = Math.min(canvas.width - 1, Math.max(0, Math.floor((event.clientX - rect.left) / rect.width * canvas.width)));
      const y = Math.min(canvas.height - 1, Math.max(0, Math.floor((event.clientY - rect.top) / rect.height * canvas.height)));
      const rgb = canvas.getContext("2d").getImageData(x, y, 1, 1).data;
      this.setColor(this.target, "#" + [...rgb].slice(0, 3).map(x => x.toString(16).padStart(2, "0")).join(""));
    },
    async pickScreen() {
      if (!this.canPickScreen || this.eyedropper) return;
      const controller = new AbortController(), generation = this.imageGeneration, target = this.target;
      this.eyedropper = controller;
      try {
        const result = await new EyeDropper().open({signal: controller.signal});
        if (generation === this.imageGeneration) this.setColor(target, result.sRGBHex);
      } catch (error) {
        if (error.name !== "AbortError") this.notice = this.L("吸管不可用，請用圖片取色或手動色碼。", "Screen picker unavailable. Use a local image or HEX input.");
      } finally {if (this.eyedropper === controller) this.eyedropper = null;}
    },
  },
  template: `<section class="sy-export-appearance" data-testid="export-appearance" style="width:100%;min-width:0;display:grid;gap:12px">
    <button class="sy-native-action sy-export-disclosure" type="button" data-testid="export-appearance-toggle" :aria-expanded="controlsOpen" @click="toggleControls">
      {{L('款式', 'Style')}} · {{styleName}} <span aria-hidden="true"></span>
    </button>
    <div v-if="controlsMounted" v-show="controlsOpen" style="display:grid;gap:12px;min-width:0">
    <label style="display:grid;gap:6px;font-weight:600">{{mode === 'report' ? L('報告 PDF 款式', 'Report PDF style') : L('PDF／圖片共用款式', 'Shared PDF / image style')}}
      <select class="sy-native-select" data-testid="export-layout" style="min-height:44px;font-size:16px" :value="original ? 'original' : value.layout"
        @change="setLayout($event.target.value)">
        <option value="original">{{L('預設款式', 'Default')}}</option><option value="classic">{{L('經典彩色', 'Classic color')}}</option>
        <option value="minimal">{{L('簡約留白', 'Minimal')}}</option><option value="banded">{{L('分組間色', 'Banded')}}</option>
        <option v-if="mode !== 'report'" value="excel_v5">{{L('Excel v5 參考款式', 'Excel v5 reference')}}</option>
      </select>
    </label>
    <div v-if="value.layout === 'excel_v5' && !original" data-testid="export-v5-preview" style="background:#f7fafc;color:#173b57;border:1px solid #c8d6e2">
      <div style="background:#173b57;color:white;padding:10px;text-align:center;font-weight:600">Study Prefect Duty Roster</div>
      <div style="background:#eaf2f8;padding:8px;text-align:center">{{L('日期來自所選版本', 'Dates from the selected version')}}</div>
      <div style="background:#245b86;color:white;padding:8px">Duty / Location</div>
      <p style="padding:10px;margin:0">{{L('固定 v5 配色；崗位、地點、日期、人名及狀態均沿用所選版本。其他款式可自訂顏色。', 'Fixed v5 palette. Posts, locations, dates, names and statuses use the selected version. Other layouts support custom colors.')}}</p>
    </div>
    <div v-if="!original && valid && value.layout !== 'excel_v5'" data-testid="export-style-preview" :style="{background:value.background,color:value.text,padding:'12px',border:'1px solid '+value.primary,borderRadius:'8px'}">
      <div :style="{background:value.layout === 'minimal' ? value.background : value.primary,color:value.layout === 'minimal' ? value.text : headerInk,padding:'8px',fontWeight:600}">{{mode === 'report' ? L('服務時數 · 配色示意', 'Service hours · color preview') : L('值班表 · 配色示意', 'Roster · color preview')}}</div>
      <div v-for="[key] in previewRows" :key="key" :style="{background:previewColor(key),padding:'6px',borderBottom:'1px solid '+value.primary}">{{fields.find(field => field.key === key).name}} · {{L('款式示意','Style preview')}}</div>
      <small>{{mode === 'report' ? L('總表與單人 PDF 共用主色、紙張底色及文字；崗位顏色只供週表使用，JSON 不含款式。', 'Summary and individual PDFs share primary, page and text colors. Post colors apply only to rosters; JSON has no styling.') : mode !== 'weekly' ? L('PDF 與逐頁明細圖套用同一配色；排版按尺寸調整。', 'One palette for PDF and paginated detail images; layout adapts to size.') : L('PDF、方形圖與明細圖套用同一配色；排版按尺寸調整。', 'One palette for PDF, square and detail images; layout adapts to size.')}}</small>
    </div>
    <button v-if="value.layout !== 'excel_v5'" class="sy-native-action sy-export-disclosure" type="button" data-testid="export-palette-toggle" :aria-expanded="expanded" @click="togglePalette">
      {{L('自訂顏色／圖片取色', 'Customize colors / pick from image')}} <span aria-hidden="true"></span>
    </button>
    <div v-if="expanded && value.layout !== 'excel_v5'" style="display:grid;gap:12px;min-width:0">
      <component v-for="group in colorGroups" :key="group.title" :is="group.title ? 'details' : 'div'">
      <summary v-if="group.title" style="min-height:44px;cursor:pointer;display:list-item;list-style-position:inside">{{group.title}}</summary>
      <div v-for="field in group.fields" :key="field.key" style="display:grid;grid-template-columns:minmax(0,1fr) 48px minmax(90px,110px);gap:8px;align-items:center;margin-bottom:12px">
        <label :for="'hex-'+$attrs.id+'-'+field.key">{{field.name}}</label>
        <input type="color" :aria-label="field.name" :value="pickerColor(field.key)" @input="setColor(field.key,$event.target.value)"
          :style="{backgroundColor:pickerColor(field.key),color:'transparent'}" style="width:48px;height:44px;padding:2px">
        <input :id="'hex-'+$attrs.id+'-'+field.key" :data-testid="'export-color-'+field.key" :value="color(field.key)" maxlength="7" spellcheck="false" autocomplete="off"
          @input="setColor(field.key,$event.target.value)" style="min-width:0;min-height:44px;width:100%;font-size:16px;border:1px solid #8c999d;border-radius:6px;padding:6px">
      </div>
      </component>
      <label style="display:grid;gap:6px">{{L('取色套用至', 'Apply picked color to')}}
        <select class="sy-native-select" data-testid="export-color-target" v-model="target" style="font-size:16px;min-height:44px"><option v-for="field in fields" :key="field.key" :value="field.key">{{field.name}}</option></select>
      </label>
      <label style="display:grid;gap:6px">{{L('本機圖片（不會上載）', 'Local image (not uploaded)')}}
        <input ref="file" type="file" data-testid="export-color-image" accept="image/jpeg,image/png,image/webp" @change="loadImage" style="max-width:100%;min-height:44px;font-size:16px">
      </label>
      <canvas ref="canvas" v-show="imageReady" data-testid="export-color-canvas" :aria-label="L('圖片取色；也可使用上方色碼欄位', 'Image color picker; HEX inputs above are also available')" @click="pickPixel" style="max-width:100%;height:auto;cursor:crosshair;touch-action:manipulation"></canvas>
      <button v-if="imageReady" class="sy-native-action" type="button" @click="releaseImage">{{L('清除圖片', 'Clear image')}}</button>
      <button v-if="canPickScreen" class="sy-native-action" type="button" @click="pickScreen">{{L('螢幕吸管', 'Screen eyedropper')}}</button>
    </div>
    <div style="display:flex;flex-wrap:wrap;gap:8px">
      <button class="sy-native-action" type="button" data-testid="export-style-save" :disabled="!valid || acknowledged !== sequence" @click="save">{{L('記住款式', 'Remember style')}}</button>
      <button class="sy-native-action sy-export-reset" type="button" data-testid="export-style-reset" @click="reset">{{L('恢復預設款式', 'Reset style')}}</button>
    </div>
    </div>
    <div v-if="error" role="alert" data-testid="export-appearance-error">{{error}}</div>
    <div v-if="notice" role="status" data-testid="export-appearance-notice">{{notice}}</div>
  </section>`.replace(/>\s+</g, "><"),
};
