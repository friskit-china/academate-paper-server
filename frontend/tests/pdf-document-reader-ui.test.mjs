import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import test from "node:test";

const source = await readFile(
  new URL("../app/papers/[paperId]/paper-detail-client.tsx", import.meta.url),
  "utf8",
);

test("embedded PDF blocks use the manifest asset and expose page navigation", () => {
  assert.match(source, /block\.block_type === "PDF_DOCUMENT"/);
  assert.match(source, /function PDFDocumentReader/);
  assert.match(source, /Previous PDF page/);
  assert.match(source, /Next PDF page/);
  assert.match(source, /#page=\$\{page\}/);
  assert.match(source, /PDF continuous reader/);
  assert.match(source, /page_width_points/);
  assert.match(source, /page_height_points/);
  assert.match(source, /pdf-document-viewport-adaptive/);
  assert.match(source, /aspectRatio: contentAspectRatio/);
});

test("outline reuses parser numbering for root sections and appendices", () => {
  assert.match(source, /item\.parent_id === null && item\.display_number/);
  assert.match(source, /className="outline-number"/);
});

test("PDF-only papers use a dedicated reader mode without structured AI panels", () => {
  assert.match(source, /source\.source_type === "ARXIV_PDF"/);
  assert.match(source, /source\.source_type === "EXPANDED_SOURCE"/);
  assert.match(source, /本篇文章无LaTeX源代码，无法进行结构化理解，仅供只读阅读/);
  assert.match(source, /!isPdfOnly \? <PaperVisualMap/);
  assert.match(source, /!isPdfOnly && readingMode === "bilingual"/);
  assert.match(source, /isPdfOnly \? "reading-workspace-pdf-only"/);
  assert.match(source, /mode=\{isPdfOnly \? "original" : readingMode\}/);
  assert.match(source, /document_mode === "pdf-only"/);
});

test("PDF-only notice follows metadata assets and precedes the reading workspace", () => {
  const sourceAssets = source.indexOf('id="paper-source-assets"');
  const notice = source.indexOf('className="pdf-only-notice"');
  const readingWorkspace = source.indexOf('aria-label="Parsed paper content"');

  assert.ok(sourceAssets >= 0);
  assert.ok(notice > sourceAssets);
  assert.ok(readingWorkspace > notice);
});

test("PDF figures render natively with adaptive aspect-ratio frames and image fallback", async () => {
  const styles = await readFile(new URL("../app/styles.css", import.meta.url), "utf8");
  assert.match(source, /function assetDimensions/);
  assert.match(source, /--pdf-aspect-ratio/);
  assert.match(source, /figure-pdf-frame figure-pdf-adaptive/);
  assert.match(source, /#page=1&toolbar=0&navpanes=0&scrollbar=0&view=Fit/);
  assert.match(source, /function pdfPreviewImageUrl/);
  assert.match(source, /preview=image/);
  assert.match(source, /打开原始 PDF/);
  assert.match(styles, /\.figure-pdf-frame\.figure-pdf-adaptive/);
  assert.match(styles, /width:\s*min\(100%,\s*calc\(680px \* var\(--pdf-aspect-ratio/);
  assert.match(styles, /\.pdf-document-viewport-adaptive\s*\{[^}]*padding:\s*0/);
});

test("rendered LaTeX tables use live vector SVG objects with adaptive dimensions", async () => {
  const styles = await readFile(new URL("../app/styles.css", import.meta.url), "utf8");
  assert.match(source, /function svgAssetDimensions/);
  assert.match(source, /className="svg-vector-frame"/);
  assert.match(source, /type="image\/svg\+xml"/);
  assert.match(source, /className="media-lightbox-svg-frame"/);
  assert.match(styles, /\.svg-vector-frame\s*\{/);
  assert.match(styles, /\.media-lightbox-svg-frame\s*\{/);
});
