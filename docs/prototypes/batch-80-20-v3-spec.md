# Packet flow v3 — screen and endpoint spec

Hand this to implementers. It describes the **v3 HTML prototype** (`docs/prototypes/batch-80-20-v3.html` and `C:\Users\vikto\Downloads\customs_batch_prototype_v3.html`) and how it maps onto the live agentic flow under `/batch/flow`.

Language in the UI is Bulgarian. Copy below is the product wording, not a placeholder.

This is a **human-in-the-loop** workflow. AI output is a draft for review. It is not a legal decision, not a filing, and not a signed declaration. The exported XML is an **unsigned local draft**.

---

## Product rules (do not weaken)

- The reviewer files the declaration. The product assists.
- Never treat missing evidence as success. Use explicit statuses: `ready`, `needs_review`, `blocked`, `not_checked`.
- TARIC, origin, and customs value are **proposals**. Changing them requires a justification sheet and an auditable override.
- A.TR proves **free circulation**, not country of origin. Origin, A.TR, and country of dispatch are three separate facts.
- No draft without a readable commercial invoice (hard stop).
- Reviewer edits must go through append-only packet review commands (`docs/architecture/packet_review_commands.md`). Do not mutate OCR artifacts.
- Do not log filenames, parties, amounts, or document text at INFO or above.

---

## What v3 changes vs the live scan screen

The live FastHTML scan (`app/pages/batch_flow/scan.py`) still narrates a log. **v3 replaces that with a single centered document list.**

On the analysis screen the agent only:

1. OCR / classifies each file.
2. Lets the reviewer correct the document type.
3. Opens a document preview (double-click).

Extracted field values, TARIC, origin, and duty **do not appear here**. They appear later: on the diffs screen if there are issues, otherwise on the draft.

---

## Flow

```
Upload packet
    → mark primary commercial invoice
    → Analyze
        → Scan (classify + preview)
            → OCR hard stop (unreadable primary invoice)
            → Issues present  → Diffs (pick / flag) → Draft
            → No issues       → Draft
                → TARIC / origin / value sheets (optional)
                → Export unsigned XML (and optional Excel)
```

Happy path **skips** the diffs step. The stepper still shows «Различия» as skipped (`· няма`).

```mermaid
flowchart TD
  U[Документи / upload] --> A[Анализ / scan]
  A -->|primary invoice unreadable| O[OCR hard stop]
  O --> U
  A -->|no mismatches or missing fields| D[Чернова / draft]
  A -->|mismatches, missing fields, or unknown document| X[Различия / diffs]
  X --> D
  D --> E[Export XML / Excel]
```

---

## Shared chrome (every screen)

| Element | Behavior |
|---|---|
| Nav | Brand «Митнически асистент». Packet id + procedure (prototype: `INV-2026-0417 · Внос в България`). Pill: «Асистент — вие подавате декларацията». |
| Stepper | 1 Документи → 2 Анализ → 3 Различия → 4 Чернова. Current step is blue. Completed steps are green. On a no-issue draft, step 3 is muted and labelled `· няма`. |
| Footer | Left: hint. Right: secondary then primary. Disabled primary uses 50% opacity and `cursor: not-allowed` (`DESIGN.md`). |
| Prototype chips | Demo only. Do not ship. They switch canned scenarios (see [Acceptance scenarios](#acceptance-scenarios)). |

Visual tokens: Inter, Slate palette, 8px card radius, action `#2563EB`, warning `#FEF9C3` / `#854D0E`, inputs 6px radius, 1px `#E2E8F0`, focus `2px solid #2563EB`.

---

## Screens

### 1. Документи — upload packet

**Purpose.** Collect the whole packet in one go and name the commercial invoice that will drive goods lines.

**Route (live):** `GET /batch/flow`  
**Prototype screen id:** `upload`

#### UI

- Title: **Качете документите за пратката**
- Lead: whole packet at once; mark the commercial invoice; the rest is evidence; the agent will classify type.
- Left: drop zone «Пуснете PDF, изображения или Excel» · «до 50 файла» · button **Избери файлове**.
- Right: file list. Each row: radio, filename, page count + type, badge.

Badges:

- Primary → blue **Основна фактура**
- Supporting → grey **Поддържащ**
- Unclassified (unknown-doc scenario) → yellow **Неопределен**

#### Actions

| User action | Result |
|---|---|
| Drop / pick files | Add to session packet. Dedupe by filename + checksum. Enforce size / MIME / page caps (`docs/batch_security.md`). |
| Click a radio | That file becomes the primary invoice. |
| **Анализирай пакета** | Starts OCR + packet analysis. Goes to scan. Disabled until there is at least one file and a primary. |

Footer hint: `Основна фактура: {filename}`.

#### Endpoints (live)

| Method | Path | Role |
|---|---|---|
| `GET` | `/batch/flow` | Render upload (or resume current flow job). |
| `POST` | `/batch/flow/upload` | Multipart files. HTMX redirect back to `/batch/flow`. |
| `POST` | `/batch/flow/file/{file_id}/primary` | Set primary invoice. |
| `DELETE` | `/batch/flow/file/{file_id}` | Remove a file (live; not shown in the prototype). |
| `POST` | `/batch/flow/analyze` | Require files + primary. Start OCR. Redirect to `/batch/flow/scan`. |

#### v3 notes

- Prototype does not implement real upload or delete. Ship the live upload/delete behavior.
- Allowed types in the prototype copy: PDF, images, Excel. Keep existing validation.

---

### 2. Анализ — agent reads the packet

**Purpose.** Show progress while each file is classified. Let the reviewer correct type and open the source document. Do **not** collect TARIC or declaration values here.

**Route (live):** `GET /batch/flow/scan`  
**Prototype screen id:** `scan`

#### UI

- Title: **Агентът чете пакета**
- Lead: «Класифицира всеки файл. Сменете вида при нужда. Двоен клик отваря документа. Митническите предложения остават в черновата.»
- One centered card (`max-width: 800px`) **Обработка на документи**.
- Header right: `{done} / {total}` while running, then green **Готово**.
- Rows, in packet order:
  1. **Pending** — «Изчаква...»
  2. **Processing** — spinner + «OCR и анализ...»
  3. **Done** — green check + type dropdown.

Type dropdown (only when the row is done). Allowed values:

- Търговска фактура
- Проформа фактура
- Транспортна фактура
- Фактура за услуги
- Опаковъчен лист
- CMR
- Коносамент
- A.TR — свободно обращение
- Сертификат за произход
- Сертификат за анализ
- Неопределен

Tone: primary invoice = blue, supporting = grey, `Неопределен` = yellow.

#### Row interactions

| User action | Result |
|---|---|
| Double-click filename (or Enter on focused filename) | Open [document preview](#overlay-a-document-preview). |
| Change type in the dropdown | Persist reviewer reclassification. May restart schema extraction for that document. Does **not** accept TARIC. |

Footer hint: «Двоен клик отваря файла. Видът се сменя от етикета. TARIC не се приема тук.»

#### Gate after all files are done

**No issues** (comparison matrix has no mismatches / missing required fields / unknown docs that block draft):

- **No bottom banner.** Do not show a green “everything is fine” strip.
- Footer **Към черновата** is enabled → draft.

**Issues** (any of: field mismatches, missing required facts, unknown document):

- Yellow banner inside the card:
  - Copy example: «Сравнени 14 полета. 11 съвпадат. 3 се различават. 1 липсва.»
  - Unknown-doc extra: «1 документ е неопределен.»
  - Button **Към анализа на извлечени данни** → diffs.
- Footer **Към черновата** is **disabled** (visible, not clickable). The reviewer must go through diffs.

**OCR hard stop** (primary invoice unreadable): go to [OCR stop](#5-ocr-hard-stop) instead of showing Готово.

Secondary: **Назад** → upload.

#### Endpoints (live)

| Method | Path | Role |
|---|---|---|
| `GET` | `/batch/flow/scan` | Full scan page. |
| `GET` | `/batch/flow/scan/log` | Polling fragment. **v3 should poll a document-list fragment, not the old log panel.** |
| `POST` | `/batch/flow/ocr/retry` | Retry failed OCR. |

#### New / adapt for v3

| Method | Suggested path | Role |
|---|---|---|
| `GET` | `/batch/flow/scan/list` (or replace `/scan/log`) | HTMX fragment: file rows + banner + footer enablement. Poll until terminal. |
| `POST` | `/batch/flow/{job_id}/document/{document_id}/type` | Reviewer type override. Append `RECLASSIFY_DOCUMENT`. Body: `{ "document_type": "..." }`. |
| `GET` | `/batch/file/{id}/stream` (already exists) | Binary for the preview viewer. Prototype uses a facsimile; product must stream the real file. |

Scan phases already in `ScanView`: `ocr` · `finalizing` · `deciding` · `ready_diffs` · `ready_draft` · `blocked_ocr` · `blocked`. Map `ready_draft` → no banner + enabled draft CTA; `ready_diffs` → yellow banner + disabled draft CTA; `blocked_ocr` → OCR screen.

---

### 3. Различия — extracted-data analysis

**Purpose.** One list of mismatches and missing fields. The reviewer either picks a source value or continues with flags. This is **not** approval of a declaration.

**Route (live):** `GET /batch/flow/{job_id}/diffs`  
**Prototype screen id:** `diffs`

Shown only when the scan gate is `ready_diffs`.

#### UI

- Title example: **3 различия и 1 липсващо поле** (drive from matrix counts).
- Lead: «Изберете стойност за черновата или продължете с маркирани различия. Това не е одобрение на декларация.»
- Count badges: yellow различия · red липсва · green съвпадат · optional yellow неопределен документ.

Each conflict card:

1. Severity badge + one-line conflict.
2. Source cards (document · page · value · quote). Suggested sources are visually marked.
3. Radio choices «Използвай {value}» with source attribution. One suggested option.

Prototype conflict set (golden packet INV-2026-0417):

| Field | Conflict | Choices |
|---|---|---|
| Gross weight | Packing list 25 680 kg vs CMR 25 640 kg (0.16%) | 25 680 (invoice + packing list, suggested) / 25 640 (CMR) |
| Packages | Invoice/PL 20 pallets vs CMR 22 colli | 20 pallets (suggested) / 22 colli |
| Seller | Invoice short name vs A.TR legal name | Anatolia Chemicals A.Ş. (A.TR, suggested) / Anatolia Chemicals (invoice) |
| Insurance | Missing | No pick. Copy: customs value will use invoice + freight; reviewer can add insurance on the draft value sheet. |

Matching fields (no action): buyer, net weight, invoice value, incoterm, goods identity. Show as a compact «Съвпадат — без действие» list.

**Unknown document** (optional extra card):

- Default: **Остави като неопределен** — does not drive weight, parties, or value.
- Alt: **Ползвай като поддържащ транспорт** — participates in comparison, does not override the invoice.

#### Footer

| Button | Result |
|---|---|
| **Назад** | Scan (re-run or show completed list). |
| **Продължи с маркирани различия** | Draft with `flagged = true`. Open issues acknowledged, not resolved. Warn banner on draft. |
| **Към черновата** | Draft with current picks, `flagged = false`. |

#### Endpoints (live)

| Method | Path | Role |
|---|---|---|
| `GET` | `/batch/flow/{job_id}/diffs` | Full page. |
| `POST` | `/batch/flow/{job_id}/diffs/pick` | Form: `field_key`, `value`. Appends a review command. Returns diffs body. |
| `POST` | `/batch/flow/{job_id}/document/{document_id}/role` | Form: `role` = `ignore` \| `support`. `CONFIRM_DOCUMENT` / `document.role`. |
| `POST` | `/batch/flow/{job_id}/proceed` | Form: `mode` = `resolve` \| `flag`. Approves domain, resumes job, redirects to draft. |

Picks must update the draft projection (exporter, packages, gross, etc.) before the draft screen renders.

---

### 4. Чернова — draft declaration

**Purpose.** Review and lightly correct the assembled draft. TARIC / origin / value stay proposal sheets. Export is unsigned XML.

**Route (live):** `GET /batch/flow/{job_id}/draft`  
**Prototype screen id:** `draft`

#### Banners

| Condition | Banner |
|---|---|
| No diffs path | Blue: proposals are not a legal decision; click TARIC / origin / value for sources and manual change. |
| Diffs resolved | Green: differences applied; TARIC / origin / value remain proposals. |
| Continued with flags | Yellow: continued with marked differences; values below are the current picks; not filing approval. |
| Missing lodging office | Extra yellow: draft is ready; XML download waits for customs office of lodging (`BG003240` example). |

Lead: «Прегледайте основните полета. TARIC, произход и митническа стойност отварят обосновка. Експортът е неподписана XML чернова.»

#### Editable summary cards (v3 requirement)

All of these are **plain text inputs**. Reviewer may correct AI output without opening a sheet. Persist on change (blur or debounce), append `CORRECT_FACT` / `EDIT_GOODS_ROW` as appropriate. Do not re-render the whole page on each keystroke (cursor loss).

**Пратка**

| Label | Prototype default | Notes |
|---|---|---|
| Процедура | Внос · 40 00 | |
| Фактура | INV-2026-0417 · 14.08.2026 | |
| Инкотермс | FCA Istanbul | |
| Транспорт | Шосе · 34 ABC 198 | |

**Страни**

| Label | Prototype default | Notes |
|---|---|---|
| Износител | Anatolia Chemicals A.Ş. | After diffs, seed from seller pick. Optional provenance chip. |
| Вносител | Balkan Polymers AD | |
| Декларант | Като вносителя | |

**Стойности**

| Label | Prototype default | Notes |
|---|---|---|
| Фактура | EUR 21 985,00 | |
| Товар до граница | EUR 990,00 | |
| Застраховка | EUR 0,00 | Yellow «Не е намерена» when insurance was missing. |
| Учреждение | BG003240 | Always editable. Gates XML. |

Provenance chips on diffs path: green when resolved («От A.TR», «От фактурата», …), yellow when flagged («Непотвърдено име», …).

#### Line table

| Column | Editable? | Behavior |
|---|---|---|
| Ред | Yes | Narrow input. |
| Описание | Yes | Free text. |
| Количество | Yes | Stacked inputs: packages, net, gross. |
| TARIC | Click → sheet | 10-digit display `3904 10 00 25`. Not a plain input on the grid. |
| Произход | Click → sheet | e.g. `TR · Türkiye`. |
| Митническа стойност | Click → sheet | e.g. `EUR 22 975,00`. |
| Мита (ориентир) | Read-only | Prototype: `0% с A.TR` + «за проверка», or `6,5% МФН`. Never present as a legal rate. |

Footnote: «A.TR е отделно доказателство за свободно обращение. Не е държава на произход.»

#### Footer

- Hint: «Можете да експортирате без да отваряте панелите.»
- **Назад** → diffs if that step ran, else scan.
- **Изтегли XML чернова** → [export modal](#overlay-c-export).

#### Endpoints (live)

| Method | Path | Role |
|---|---|---|
| `GET` | `/batch/flow/{job_id}/draft` | Full page. |
| `GET` | `/batch/flow/{job_id}/draft/body` | Poll while decisions compute. |
| `GET` | `/batch/flow/{job_id}/sheet/{kind}/{line_number}` | `kind` = `taric` \| `origin` \| `value`. |
| `GET` | `/batch/flow/sheet/close` | Close sheet. |
| `POST` | `/batch/flow/{job_id}/line/{line_number}/override` | Manual TARIC (10 digits) / origin (ISO-2) / value. Audited override. |

#### New / adapt for v3

Live draft cards and line description/quantity are **read-only** today. v3 requires inline edit.

| Method | Suggested path | Role |
|---|---|---|
| `POST` | `/batch/flow/{job_id}/draft/field` | Header facts (procedure, invoice ref, incoterm, transport, parties, invoice/freight/insurance, lodging). `CORRECT_FACT`. |
| `POST` | `/batch/flow/{job_id}/line/{line_number}/goods` | Line number, description, packages, net, gross. `EDIT_GOODS_ROW`. Keep TARIC/origin/value on the existing override route. |

Alternatively reuse `POST /batch/flow/{job_id}/declaration/field` for lodging office (`BG415A/CUSDEC/LODGINGOFFICE/CustOfficeCode`). Do not invent a second lodging store.

---

### 5. OCR hard stop

**Purpose.** Block the draft when the primary commercial invoice cannot be read.

**Prototype screen id:** `ocr`  
**Live:** scan phase `blocked_ocr` (can stay on scan or be a dedicated page; v3 uses a dedicated page).

#### UI

- Title: **Основната фактура не може да се прочете**
- Lead: one of the few hard stops; the draft needs a readable commercial invoice.
- Red banner: OCR failed for the primary file; retry or upload another file; other documents may already be recognized.
- File list with **OCR неуспешен** on the invoice and **Разпознат** on the rest.

#### Footer

| Button | Result |
|---|---|
| **Опитай OCR отново** | `POST /batch/flow/ocr/retry` → back to scan. |
| **Качи друга фактура** | Upload. |

No path to draft from this screen.

---

## Overlays

### Overlay A. Document preview

Opened from scan (double-click / Enter). Modal, Escape / overlay click / **Затвори**.

- Header: filename.
- Zoom 75%–175% in 25% steps.
- Product: render the real file (`GET /batch/file/{id}/stream`). Prototype is a facsimile, not a live PDF.
- Do not extract or accept fields from this viewer.

### Overlay B. Justification sheets (draft)

Right sheet, 420px (full width under 900px). Badge always says the value is a proposal, not a decision.

**TARIC — Предложение за TARIC**

- 10-digit code, why-this-code source cards, rejected candidates with reason.
- Manual code input. Stored as the reviewer’s decision. No confidence threshold.
- Actions: **Запази** (close) · **Използвай кода** (`POST .../line/{n}/override`, `kind=taric`).

**Origin — Произход и A.TR**

- Three facts: country of origin, A.TR (free circulation, does **not** change origin), country of dispatch.
- Yellow warning: A.TR is not origin proof; 0% is a proposal and needs reviewer check.
- Manual ISO-2. **Използвай произхода**.

**Value — Митническа стойност**

- UCC Article 70 transaction value: invoice + freight to EU border + insurance (0 if absent).
- Ledger + source cards.
- Reviewer may type insurance / statistical value. Continuing without insurance is allowed.
- **Използвай стойността**.

### Overlay C. Export

Opened from draft **Изтегли XML чернова** → `GET /batch/flow/{job_id}/export/modal`.

**If lodging office is empty**

- Title: **XML чака 1 поле**
- Required: митническо учреждение (BG415A lodging office, not a “compatibility score”).
- **Назад към черновата** / **Попълни и изтегли XML** (save field, then reopen the ready modal).

**If ready**

- Title: **Неподписана XML чернова**
- Copy: file is a working draft for MISV / BG415A. Not signed, filed, or accepted.
- If flagged or diffs existed: yellow note that packet warnings stay in the review copy and **do not** block download.
- Show filename, TARIC, origin.
- **Отказ** · **Excel** · **Изтегли XML чернова**

| Method | Path | Role |
|---|---|---|
| `GET` | `/batch/flow/{job_id}/export/modal` | Modal HTML. |
| `GET` | `/batch/flow/modal/close` | Empty fragment. |
| `GET` | `/batch/flow/{job_id}/export/xml` | 303 → `/batch/export/{job_id}/xml`. |
| `GET` | `/batch/export/{job_id}/excel` | Review workbook (live). Prototype `alert`s a filename. |
| `POST` | `/batch/flow/{job_id}/declaration/field` | Persist lodging / other catalog fields. `reopen_export=true` reopens the modal. |

Full BG415A catalog remains `GET /batch/flow/{job_id}/declaration`. v3 does not require that page on the happy path; export from draft is enough.

---

## Suggested product routes (v3 target map)

Use existing `/batch/flow` routes where they already match. Add only the gaps.

| Screen / control | Method | Path | Exists? |
|---|---|---|---|
| Upload page | GET | `/batch/flow` | Yes |
| Upload files | POST | `/batch/flow/upload` | Yes |
| Set primary | POST | `/batch/flow/file/{file_id}/primary` | Yes |
| Delete file | DELETE | `/batch/flow/file/{file_id}` | Yes |
| Start analysis | POST | `/batch/flow/analyze` | Yes |
| Scan page | GET | `/batch/flow/scan` | Yes (rebuild UI) |
| Scan poll fragment | GET | `/batch/flow/scan/list` | **Replace `/scan/log`** |
| Retry OCR | POST | `/batch/flow/ocr/retry` | Yes |
| Reclassify type | POST | `/batch/flow/{job_id}/document/{document_id}/type` | **New** |
| Preview bytes | GET | `/batch/file/{id}/stream` | Yes |
| Diffs page | GET | `/batch/flow/{job_id}/diffs` | Yes |
| Pick value | POST | `/batch/flow/{job_id}/diffs/pick` | Yes |
| Unknown-doc role | POST | `/batch/flow/{job_id}/document/{document_id}/role` | Yes |
| Proceed to draft | POST | `/batch/flow/{job_id}/proceed` | Yes |
| Draft page | GET | `/batch/flow/{job_id}/draft` | Yes (make header/line goods editable) |
| Draft poll | GET | `/batch/flow/{job_id}/draft/body` | Yes |
| Edit header fact | POST | `/batch/flow/{job_id}/draft/field` | **New** (or reuse declaration/field) |
| Edit goods text/qty | POST | `/batch/flow/{job_id}/line/{line_number}/goods` | **New** |
| Open sheet | GET | `/batch/flow/{job_id}/sheet/{kind}/{line_number}` | Yes |
| Override TARIC/origin/value | POST | `/batch/flow/{job_id}/line/{line_number}/override` | Yes |
| Export modal | GET | `/batch/flow/{job_id}/export/modal` | Yes |
| Download XML | GET | `/batch/flow/{job_id}/export/xml` | Yes |
| Download Excel | GET | `/batch/export/{job_id}/excel` | Yes |

Every job-scoped GET/POST must use `_authorized_batch_job` (owner + tenant). UUID-only access is rejected by the route inventory test.

---

## Acceptance scenarios

Prototype chips are fixtures. Product tests should cover the same branches with golden packets (`docs/golden_packet_fixture_strategy.md`).

| Scenario | After scan | Draft / export |
|---|---|---|
| **Без различия** | No banner. Footer **Към черновата** enabled. Skip diffs. | Blue info banner. Header + line goods editable. XML allowed if lodging present. |
| **С различия** | Yellow banner + **Към анализа на извлечени данни**. Footer **Към черновата** disabled. | After picks or flag: draft with chips. Flag path shows warn banner. |
| **Неразпознат документ** | Same as diffs plus «1 документ е неопределен». | Unknown-doc card on diffs; default ignore. |
| **OCR неуспешен** | OCR page. No draft. | Retry or re-upload. |
| **XML: липсват полета** | Treat as diffs path for content. Lodging empty. | Draft editable; export modal blocks until lodging is filled; then unsigned XML. |

Also test: empty optional insurance, deterministic row order, no live LLM/OCR/TARIC in unit tests.

---

## Out of scope for this wedge

- Autonomous filing or signed XML.
- Changing TARIC on the scan screen.
- Semantic / fuzzy grouping of lines.
- Chatbot features.
- Shipping the prototype path chips.

---

## Files

| File | Role |
|---|---|
| `docs/prototypes/batch-80-20-v3.html` | Interaction source of truth for v3 UI. |
| `app/pages/batch_flow/` | Live FastHTML screens to update. |
| `app/pages/batch_flow/routes.py` | Live endpoints listed above. |
| `DESIGN.md` | Visual tokens. |
| `docs/architecture/packet_review_commands.md` | How reviewer edits are stored. |
