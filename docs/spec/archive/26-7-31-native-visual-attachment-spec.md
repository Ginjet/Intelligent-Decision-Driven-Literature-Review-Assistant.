# Native PDF Visual Attachment Specification

Status: Completed

This specification was implemented by the preceding native visual attachment
plan. Follow-up work for page-range attachment consistency is tracked in the
new Chinese plan under `docs/plan/`.

## 1. Objective

Extend the native PDF parser so that it can provide deterministic image
locators and readable image assets to the existing PageIndex tree and evidence
workflow.

The native path is a low-cost fallback when MinerU is unavailable or too slow.
It does not need to reproduce MinerU's layout, table, chart, or equation
accuracy. It must, however, expose the same downstream evidence contract so an
Agent does not need parser-specific logic.

## 2. Current Architecture

The current native path has two independent stages:

```text
PyPDF2 text extraction
    -> page_index_flash() / pypdfium2 tree construction
    -> visual evidence attachment
```

The native tree builder is `page_index_flash`, while the MinerU flash tree
builder consumes normalized MinerU blocks. These trees are not expected to be
structurally identical.

The shared downstream contract is composed of:

- `structure` and its page-ranged nodes;
- `visual_index` and node `visual_refs`;
- `parsed_blocks`;
- `parsed_assets` and the asset manifest;
- page, node, and extracted-asset evidence references.

## 3. Goals

- Extract images that are explicitly present in digital PDFs.
- Preserve each image's physical page and PDF coordinate bounding box.
- Produce a readable asset for downstream VLM use.
- Bind nearby figure or table captions when they are available in the PDF text
  layer.
- Reuse the existing visual attachment and evidence APIs.
- Keep MinerU behavior unchanged.
- Keep the native path CPU-only and free of LLM calls.

## 4. Non-Goals

The native path will not:

- reproduce MinerU's tree hierarchy or node IDs;
- classify native visuals as `table`, `chart`, or `equation`;
- produce structured `table_body` content;
- infer vector-only chart boundaries;
- add a confidence or candidate visual type;
- add a second downstream API or parser-specific Agent workflow.

For vector-only charts, text/vector tables, scanned pages, or visuals that are
not exposed as embedded image blocks, the existing full-page rendering endpoint
remains the VLM fallback.

## 5. Design

### 5.1 Extraction boundary

Do not modify the internals of `index_tree/flash`. The image extraction belongs
to the native PDF parsing layer in `pdf_backend.py`.

`parse_pdf_pages()` passes `parsed_asset_staging` to
`parse_native_pdf_pages()`. The native parser then:

1. Keeps the existing PyPDF2 text extraction behavior.
2. Opens the same PDF with PyMuPDF for visual inspection.
3. Reads page image blocks and their displayed `bbox` values.
4. Normalizes valid coordinates to a four-number list.
5. Deduplicates image blocks with the same page and normalized bounding box.
6. Renders each retained bounding box from the page at the fixed native crop
   profile `png@200dpi`.
7. Creates the shared visual and asset records.

Rendering the page crop instead of copying the raw PDF image object ensures that
transparent masks, overlays, transforms, and compositing are represented as
they appear on the page.

### 5.2 Caption association

Caption extraction is deterministic and uses only the PDF text layer. It does
not call an LLM or OCR engine.

For each image bounding box, inspect text lines on the same page and prioritize
the nearest candidate in this order:

1. A caption below the image.
2. A caption above the image.
3. A caption with horizontal overlap or the same text column.

Recognized prefixes include `Figure`, `Fig.`, `Table`, `Figure`, and their
Chinese equivalents `图` and `表`. Adjacent lines in the same text column may
be joined into one caption when they are part of the same paragraph.

If no caption is found, `caption` is an empty string. A table title attached to
an embedded image does not change its native type; the visual remains
`type="image"`.

### 5.3 Asset staging

Asset publication follows the existing MinerU transaction pattern:

```text
temporary parser directory/_a
    -> render and stage native PNGs
    -> write manifest
    -> publish into caller-owned asset staging
```

The caller-owned staging directory must not receive partial native assets when
parsing fails. Asset IDs are generated with `stable_asset_id()` from a stable
native source reference, page, visual order, type, and bounding box.

When asset staging is not configured, the visual locator is still returned but
the corresponding asset metadata is marked unavailable with
`asset_staging_not_configured`. A render or staging failure produces an
unavailable asset record with a safe reason while preserving the visual
locator.

### 5.4 Native visual record

Each retained native image produces a visual record compatible with the current
MinerU record shape:

```json
{
  "visual_id": "v0001",
  "type": "image",
  "page": 7,
  "page_idx": 6,
  "bbox": [96.3, 67.1, 217.8, 158.2],
  "caption": "Figure 3. ...",
  "footnote": "",
  "text": "",
  "table_body": "",
  "latex": "",
  "source_backend": "native",
  "img_path": "assets/...png",
  "needs_vlm": true,
  "search_text": "image Figure 3. ...",
  "warnings": []
}
```

The `table_body` field remains empty for native records. It is retained in the
shared record shape for MinerU compatibility, not because native parses tables.

### 5.5 Parsed blocks

The existing deterministic native text block for each page remains unchanged.
Each extracted image adds a block containing:

- `page`;
- a deterministic `block_id`;
- `content_type: "image"`;
- caption text, or an empty string;
- `asset_id` when an asset record exists;
- the image `bbox`.

This allows `/agent/evidence/pages` to expose both page text blocks and native
image asset references through its existing logic.

### 5.6 Tree attachment

After `page_index_flash()` builds the native tree, the existing
`enrich_tree_with_visual_evidence()` path attaches native visual records.

Native attachment initially uses page-range ownership. A visual reference is
attached to the deepest native node covering its physical page. The attached
reference contains the existing compact locator fields:

- `visual_id`;
- `type`;
- `page`;
- `caption`;
- `bbox`;
- `asset_id`, when available.

No downstream code may branch on `parser_info.parser` or
`parser_info.tree_builder` to read visuals.

## 6. Compatibility Invariants

The native result must satisfy the same invariants as a MinerU result:

1. Every visual ID is unique within one document.
2. Every visual page is within the parsed page count.
3. Every bounding box is either a valid four-number list or omitted.
4. Every available asset has a valid `asset_id`, manifest entry, and readable
   file.
5. Every attached visual uses the existing `visual_refs` shape.
6. Every node evidence response continues to return page refs and extracted
   asset refs using the existing endpoint contract.
7. Every parsed page response continues to return text, parsed blocks, and
   asset refs through the same `include` options.
8. The native tree may differ from MinerU in titles, hierarchy, node IDs, and
   page ranges, but all returned references must be valid for the native
   revision.

## 7. Table and Complex Visual Behavior

MinerU may provide both `table_body` and a table asset. Native does not attempt
to reproduce that behavior.

- An embedded table image is emitted as `type="image"` with its `bbox` and
  nearby table caption.
- A text/vector table produces no native visual asset or `table_body`.
- A VLM can use `/agent/evidence/rendered-pages` to inspect the complete page.

This keeps native output honest while preserving a complete visual fallback.

## 8. Tests

Add deterministic tests that generate a small digital PDF containing:

- one embedded image;
- a caption below the image;
- repeated references to the same image bounding box;
- a page without images.

The tests must verify:

- native `visual_index` count and fields;
- page and bounding box preservation;
- caption association;
- duplicate suppression;
- staged PNG existence and manifest metadata;
- unavailable metadata when staging is absent;
- image entries in `parsed_blocks`;
- attachment to a native Flash tree;
- page evidence and asset evidence through the existing service contracts.

Run the implementation against the existing digital PDFs in `reference/` and
record the image count, asset count, page coordinates, and representative crop
previews under `.local/artifacts/native-visual-evaluation/`.

Known expected limitations must be documented in the evaluation: vector-only
figures and text/vector tables may be absent from `visual_index` and remain
available through full-page rendering.

## 9. Observability and Performance

Native parsing remains GPU-free and makes no LLM calls. Record native visual
diagnostics in parser metadata for local evaluation:

- extracted image count;
- deduplicated image count;
- available asset count;
- unavailable asset count;
- native visual extraction elapsed time.

These diagnostics are internal parser metadata and do not add a public API
branch.

## 10. Implementation Order

1. Pass native asset staging through `parse_pdf_pages()`.
2. Implement PyMuPDF image-block extraction and page-crop rendering.
3. Implement deterministic asset IDs, staging, and manifest publication.
4. Add caption association.
5. Add native visual records and parsed image blocks.
6. Reuse the existing Flash tree attachment path.
7. Add unit and evidence-contract tests.
8. Run the digital PDF evaluation and inspect crop previews.

The implementation is complete when native documents can be navigated and
their available image assets can be read by the same downstream workflow used
for MinerU documents, without parser-specific Agent logic.
