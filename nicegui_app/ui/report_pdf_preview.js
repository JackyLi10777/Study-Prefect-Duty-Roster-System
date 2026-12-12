const viewerAssets = '/assets/vendor/pdfjs/6.0.227/';

export default {
  props: ['url', 'filename', 'english', 'pageLabel'],
  data() {
    return {
      objectUrl: '', failed: false, previewFailed: false, rendering: true, page: 1, pageCount: 0,
      jobs: Vue.markRaw({controller: new AbortController(), load: null, render: null, document: null}),
    };
  },
  methods: {
    L(zh, en) {return this.english ? en : zh;},
    async renderPage(number) {
      const {document, controller} = this.jobs;
      this.rendering = true;
      try {
        const page = await document.getPage(number);
        if (controller.signal.aborted) return;
        const canvas = this.$refs.page;
        const viewport = page.getViewport({scale: 1.65});
        canvas.width = Math.ceil(viewport.width);
        canvas.height = Math.ceil(viewport.height);
        this.jobs.render = page.render({canvas, viewport});
        await this.jobs.render.promise;
        if (!controller.signal.aborted) this.page = number;
      } catch (_) {
        if (!controller.signal.aborted) this.previewFailed = true;
      } finally {
        this.jobs.render = null;
        if (!controller.signal.aborted) this.rendering = false;
      }
    },
  },
  async mounted() {
    const {controller} = this.jobs;
    let pdf;
    try {
      const response = await fetch(this.url, {
        credentials: 'same-origin',
        cache: 'no-store',
        headers: {Accept: 'application/pdf'},
        signal: controller.signal,
      });
      const type = (response.headers.get('Content-Type') || '').split(';')[0].trim().toLowerCase();
      if (!response.ok || type !== 'application/pdf') throw new Error('PDF unavailable');
      pdf = await response.blob();
      if (!pdf.size) throw new Error('Empty PDF');
    } catch (_) {
      if (!controller.signal.aborted) this.failed = true;
      return;
    }
    if (controller.signal.aborted) return;
    this.objectUrl = URL.createObjectURL(pdf);
    try {
      const viewer = await import(viewerAssets + 'pdf.min.mjs');
      const data = new Uint8Array(await pdf.arrayBuffer());
      if (controller.signal.aborted) return;
      viewer.GlobalWorkerOptions.workerSrc = viewerAssets + 'pdf.worker.min.mjs';
      this.jobs.load = viewer.getDocument({data, isEvalSupported: false, useWasm: false, enableXfa: false});
      const document = await this.jobs.load.promise;
      if (controller.signal.aborted) return;
      this.jobs.document = document;
      this.pageCount = document.numPages;
      await this.renderPage(1);
    } catch (_) {
      if (!controller.signal.aborted) {
        this.previewFailed = true;
        this.rendering = false;
      }
    }
  },
  beforeUnmount() {
    this.jobs.controller.abort();
    this.jobs.render?.cancel();
    this.jobs.load?.destroy().catch(() => {});
    if (this.objectUrl) URL.revokeObjectURL(this.objectUrl);
  },
  template: `
    <div class="w-full">
      <p v-if="failed" role="alert" data-testid="report-pdf-error">
        {{ L('未能載入 PDF。請關閉預覽，核對登入或重新生成報表。', 'Could not load the PDF. Close the preview and check your session or regenerate the report.') }}
      </p>
      <p v-else-if="!objectUrl" role="status">
        {{ L('正在載入 PDF…', 'Loading PDF…') }}
      </p>
      <template v-else>
        <div class="sy-report-pdf-actions">
          <a class="sy-native-action sy-report-pdf-download" :href="objectUrl" :download="filename" data-testid="report-pdf-download">
            {{ L('下載此 PDF', 'Download this PDF') }}
          </a>
          <a :href="objectUrl" target="_blank" rel="noopener" data-testid="report-pdf-open">
            {{ L('在新分頁開啟 PDF', 'Open PDF in a new tab') }}
          </a>
        </div>
        <p v-if="previewFailed" role="alert" data-testid="report-pdf-render-error">
          {{ L('頁面預覽未能顯示。可下載已生成的 PDF。', 'Could not display the page preview. You can download the generated PDF.') }}
        </p>
        <p v-else-if="rendering" role="status">{{ L('正在繪製 PDF 頁面…', 'Rendering PDF page…') }}</p>
        <div v-if="pageCount > 1 && !previewFailed" class="sy-report-pdf-actions">
          <button class="sy-native-action" type="button" :disabled="rendering || page === 1"
            @click="renderPage(page - 1)" data-testid="report-pdf-previous">{{ L('上一頁', 'Previous page') }}</button>
          <span aria-live="polite">{{ L('第 ' + page + ' 頁，共 ' + pageCount + ' 頁', 'Page ' + page + ' of ' + pageCount) }}</span>
          <button class="sy-native-action" type="button" :disabled="rendering || page === pageCount"
            @click="renderPage(page + 1)" data-testid="report-pdf-next">{{ L('下一頁', 'Next page') }}</button>
        </div>
      </template>
      <canvas v-show="!rendering && !previewFailed && pageCount > 0" ref="page" class="sy-report-pdf-page"
        role="img" :aria-label="pageLabel || L('業務報表 PDF 頁面', 'Business report PDF page')" data-testid="report-pdf-page"></canvas>
    </div>`,
};
