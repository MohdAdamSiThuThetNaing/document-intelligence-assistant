# AI Document Intelligence, Research and Report Generation Platform

A web application that turns a set of project documents into **verified answers, research and a
professional feasibility report**. It reads PDF (including scanned pages, by OCR), Word, Excel and
CSV files; works out which document is current, where documents conflict and what is missing;
recalculates spreadsheets with a deterministic finance engine; researches official statistics
(Australian Bureau of Statistics) kept separate from the project's own figures; answers questions
with citations down to the page, section, cell range or data row; and writes a nine-section
feasibility assessment with charts and tables that can be edited section by section, versioned
and downloaded as PDF or Word.

Built by **Si Thu Thet Naing (Adam)** for the AEC Group / Nutrition Depot technical assignments.
The second assignment extends the Document Intelligence Assistant of the first (demo of the first
version: https://youtu.be/349MQXlqb5E) with the fictional Regional Sports and Visitor Precinct
documents (Toowoomba, Queensland).

**Demo video (second assignment):** https://youtu.be/zGM2bY0Shjo · **Architecture:**
[`docs/architecture.png`](docs/architecture.png) · **Test results:** [`docs/TEST_RESULTS.md`](docs/TEST_RESULTS.md)
· **Generated report:** [`docs/report/`](docs/report/)

## Contents

1. [Assignment requirements and where they are met](#1-assessment-requirements-and-where-they-are-met)
2. [System architecture and database schema](#2-system-architecture)
3. [Processing pipelines](#3-processing-pipeline)
4. [Practical scenario: the precinct feasibility assessment](#4-practical-scenario-the-precinct-feasibility-assessment)
5. [Setup and running locally](#5-setup-and-running-locally)
6. [Using the application and demo script](#6-using-the-application)
7. [Technical decisions](#7-technical-decisions)
8. [Testing and evaluation](#8-testing-and-evaluation)
9. [Known limitations](#9-known-limitations)
10. [Outstanding work and recommended improvements](#10-outstanding-work-and-recommended-improvements)
11. [Project structure and API](#11-project-structure-and-api)

---

## 1. Assessment requirements and where they are met

Each requirement of the brief is listed with where it is implemented. Production reliability
(background jobs, retries, recovery, logging) is in [Section 5, Background jobs](#background-jobs) and
security in [Section 5, Security model](#security-model).

### 1.1 Document processing

| Requirement                             | Implementation                                                                                                                                                                                                             | Code                                                 |
| --------------------------------------- | -------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- | ---------------------------------------------------- |
| PDF, Word, Excel and CSV uploads        | Upload by click or drag and drop; `.pdf`, `.docx`, `.xlsx` and `.csv` accepted, duplicates rejected by SHA-256 hash                                                                                                                         | `app/main.py`, `app/ingestion/pipeline.py`           |
| Native text extraction                  | PyMuPDF reads the PDF text layer as layout blocks and detects tables; python-docx reads Word paragraphs, heading styles and tables in order                                                                                | `app/ingestion/extract.py`                           |
| OCR for scanned documents               | Each PDF page is checked; pages without a text layer are rendered at 300 dpi and read with Tesseract OCR; table columns and headings are rebuilt from the word positions, and each page's OCR confidence is recorded. Mixed PDFs are handled page by page                                                                              | `extract.py` → `_ocr_page`, `ocr_layout.py`         |
| Text normalisation                      | Unicode NFKC, ligatures, smart quotes, words hyphenated across lines, whitespace; numbered headings detected in OCR text                                                                                                   | `extract.py` → `normalise_text`, `_split_paragraphs` |
| Structured information extraction       | Gemini returns a JSON profile (title, type, approval status, version, date, summary) and key facts (budget, completion period, project manager, …). **A fact is kept only if its verbatim quote is found in the document** | `pipeline.py` → `profile_document`                   |
| Document metadata and source references | Stored per document; every chunk keeps its page range and section heading; every fact keeps its quote, page and section                                                                                                    | `app/schema.sql`                                     |
| Document classification | A document type from a fixed list (brief, proposal, approval, financial model, dataset, risk register, consultation, requirements …), approval status and version label, chosen at temperature 0 | `pipeline.py` |
| Table extraction and structured data | Native PDF tables, Word tables, OCR'd tables rebuilt from word positions, Excel and CSV rows with headers and exact cell ranges; parsed cells kept for calculations | `extract.py`, `ocr_layout.py`, `tabular.py` |
| Version identification and relationships | References between documents ("supersedes the proposal dated …") are extracted with quotes; the workspace analysis links documents and ranks superseded versions last | `app/analysis.py`, [Section 3.1b](#31b-document-relationships-conflicts-and-gaps) |
| Conflicting and missing information | The workspace analysis lists conflicting values (each with its document and quote, and which applies) and missing or unconfirmed items | `app/analysis.py` |
| Replacement, deletion and reindexing | Replace (new version supersedes the old, history kept), remove, reindex one or all documents from the stored original file | [Section 3.1c](#31c-replace-delete-and-reindex) |

### 1.2 RAG and knowledge retrieval

| Requirement                                   | Implementation                                                                                                                                                                                             | Code                                             |
| --------------------------------------------- | ---------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- | ------------------------------------------------ |
| Chunking and vector embeddings                | Structure-aware chunks (~1,200 chars, ~200 overlap, headings start chunks, tables kept whole), embedded with `gemini-embedding-001` (768-d, normalised)                                                    | `app/ingestion/chunking.py`, `app/llm.py`        |
| Vector storage and semantic search            | PostgreSQL + pgvector with an HNSW cosine index                                                                                                                                                            | `app/schema.sql`                                 |
| Relevant information retrieval                | Hybrid search: vector similarity + PostgreSQL full-text search, merged with Reciprocal Rank Fusion, with a relevance threshold and per-document diversity                                                  | `app/rag/retrieve.py`                            |
| Answers grounded in the documents             | The model answers only from numbered sources and must cite each statement                                                                                                                                  | `app/rag/answer.py`                              |
| Accurate source references                    | Every citation shows document, approval status, page/section and a verbatim quote; the quote is **verified in code** against the cited passage. A quote of a finance-engine result may be reworded only if every figure in it (at least two) is in the engine's result; such quotes are labelled "figures match" | `app/rag/grounding.py`                           |
| Prevention of unsupported answers             | (1) No relevant evidence → "not found" without calling the model. (2) The model must return `not_found` when sources are silent. (3) If no citation can be verified, the answer is replaced by "not found" | `answer.py`, `grounding.py`                      |
| Conflicting information and document versions | A document register ranks documents by authority (approved > proposed/draft, then newer date). Conflicts are returned as structured data: each value, its source, and which one applies and why            | `retrieve.py` → `document_register`, `answer.py` |
| Acknowledging unavailable information         | `information_gaps` list and a "Not available in the documents" panel                                                                                                                                       | `answer.py`, `app/static/app.js`                 |

### 1.2a Agents, model routing and external research

| Requirement | Implementation | Code |
| --- | --- | --- |
| Question routing | Each question is routed to the evidence it needs: document passages always; deterministic calculations (C sources) for scenario, surplus, growth or CAGR questions; workspace analysis (A sources) for conflicts, versions and gaps; external research (E sources) when the question asks for outside context or the user turns it on. The route is shown under each answer | `app/rag/router.py`, `app/rag/answer.py` |
| Model routing | Every model call names its task. Short tasks (question rewriting, reranking, dataset choice) use `GEMINI_FAST_MODEL`; answers use `GEMINI_CHAT_MODEL`; reports, analysis and research planning use `GEMINI_REASONING_MODEL` (or the chat model if it is empty). The model actually used is shown with each answer | `app/llm.py` → `model_for` |
| Research agent | A background job: (1) plans up to four questions official statistics can answer, from the documents; (2) searches the ABS Data API catalogue, lets the model pick the dataset, reads its structure and builds the query for the places named; (3) downloads the latest observations and adds calculated CAGR lines; (4) writes findings that must quote a source, and **drops any finding whose quote is not in the retrieved data** | `app/research/agent.py`, `app/research/abs.py` |
| Credible sources only | Fetching is limited to HTTPS on an allowlist of government and tourism domains (`RESEARCH_ALLOWED_DOMAINS`); IP addresses, localhost and redirects off the list are refused; size and time are capped. Users can add a page from an allowed site | `app/research/http.py` |
| Kept separate from the project documents | External sources are stored in their own table, numbered E1, E2 ..., labelled External in the UI, and the answer rules say they give context only and never replace a project figure. A question about the project alone does not see them | `app/schema.sql`, `answer.py` |
| No unexpected cost | ABS is free. Gemini web search grounding can be billed, so it is off unless `RESEARCH_WEB_SEARCH=gemini` | `app/config.py` |

### 1.2b Financial and numerical analysis

| Requirement | Implementation | Code |
| --- | --- | --- |
| Interpret Excel and CSV | Cells, formulas and Excel's saved values; CSV with delimiter and encoding detection | `app/ingestion/tabular.py` |
| Deterministic calculations | Own formula evaluator recalculates the workbook (no model arithmetic); checked against Excel's saved values (69 of 69 on the precinct model) | `app/finance/formula.py`, `engine.py` |
| Historical analysis, percentage change, growth | Year-on-year change and CAGR for every numeric data-table column | `engine.py` → `analyse_table` |
| Revenue, expenditure, projections | Every multi-year workbook row (revenue, costs, surplus …) recalculated, with totals for additive rows only | `engine.py` → `analyse_workbook` |
| Downside, base and upside scenarios | The scenario switch is found from `CHOOSE()` in the formulas and each scenario recalculated | `engine.py` → `find_scenarios` |
| Missing data | Blank values stay missing (never zero); growth is not computed across a gap; the basis of every CAGR is stated | `engine.py`, `tabular.py` |
| Charts and tables | Financials tab; report charts and tables built only from the engine's numbers | `app/static/app.js`, `app/reports.py` |
| Assumptions and limitations | Stated by the report's financial section from the model's own notes; the engine reports unsupported functions and blank inputs | `reports.py`, `engine.py` |
| Accurate with new data | Nothing is tied to a file: a new workbook or CSV is recalculated the same way when uploaded | — |

### 1.3 Feasibility report generation and editing

| Requirement | Implementation | Code |
| --- | --- | --- |
| Required sections | Executive summary, project background and scope, research findings, historical visitor analysis, financial feasibility analysis, scenario comparisons, risk assessment, technical and compliance considerations, recommendations, then grouped references. The structure is fixed; every word of content is generated from the evidence | `app/reports.py` → `SECTIONS` |
| Dynamically generated | Each section is written by the model from one evidence pool: document passages (S), facts (F), finance-engine results (C), workspace analysis (A) and external research (E). Seven sections are written in parallel; the recommendations and the executive summary are written last, from the others. Every citation quote is verified | `generate_report`, `gather_evidence` |
| Charts, graphs and tables | The model cannot write a chart: it picks from a catalogue the finance engine builds from the current spreadsheets and data tables (a line chart per data-table column, a scenario chart per multi-year workbook row, a values table, a scenario totals table). The numbers are snapshotted into the version. The historical and scenario sections always get the engine's chart and table | `build_catalogue`, `_resolve_visuals` |
| Conversational editing | A request ("Rewrite the executive summary for senior management", "Expand the risk assessment", "Add a comparison chart") first goes to a planner that names the affected sections; only those are rewritten, with fresh evidence (so a newly uploaded spreadsheet is used). Every other section is copied unchanged. "Ask to change" limits a request to one section. Runs as a background job | `plan_edit`, `revise_report` |
| Manual editing | "Edit text" changes a section by hand; citations whose markers remain are kept, unknown markers are flagged | `edit_section_text` |
| Versions | Every generation, edit and restore is a stored version with the request and the sections it changed. Older versions can be viewed, exported and restored (a restore is a new version; nothing is deleted). Existing source ids keep their meaning across versions | `report_versions` table, `merge_pool` |
| Suggested questions | Built from the workspace, with no model call and no fixed list: a stated budget or delivery period, a supersedes relation, a conflict, a workbook scenario switch, a data-table series, a risk register, research findings, an open gap. New documents bring new suggestions | `app/suggestions.py` |
| Export | PDF (reportlab) and Word (python-docx) with a cover page, contents, numbered sections, figures (matplotlib), tables with source captions and grouped references; also Markdown. Any version can be exported | `app/report_export.py` |

### 1.4 Deliverables

| Deliverable | Where |
| --- | --- |
| Updated GitHub repository with complete source code | This repository (`feature/research-platform` branch) |
| Working application, reproducible locally | [Section 5](#5-setup-and-running-locally) (Docker or macOS) |
| Technical architecture diagram | [Section 2](#2-system-architecture), `docs/architecture.png` / `.svg` (source `docs/architecture.dot`) |
| README with installation and configuration | [Section 5](#5-setup-and-running-locally) and the configuration table |
| Database schema and processing pipelines | [Section 2](#database-schema) (tables), [Section 3](#3-processing-pipeline) (pipelines), `app/schema.sql` |
| PDF and Word versions of the feasibility report | `docs/report/` (generated by the application from the eight documents) |
| Automated testing results | `docs/TEST_RESULTS.md` (all automated tests by testing area); answer quality with Gemini is measured by the evaluation harness ([Section 8.1b](#81b-evaluation-on-the-eight-precinct-documents)) |
| Short demonstration video | Link at the top of this file; script in [Section 6](#demo-script-screen-recording) |
| Known limitations, outstanding work, recommended improvements | [Sections 9 and 10](#9-known-limitations) |

### 1.5 Production reliability, security and interface

| Area of the brief | Where |
| --- | --- |
| Background processing, progress, retries, cancellation, recovery, logging | [Background jobs](#background-jobs): PostgreSQL queue, heartbeats, exponential backoff, job logs in the Processing panel |
| Error handling and meaningful messages | Gemini errors translated into plain messages, permanent vs temporary errors, failed jobs show their error and can be retried |
| Data persistence and secure key management | All state in PostgreSQL; API keys and JWT secret only in `.env` (excluded from git) |
| Authentication, roles, workspace isolation, server-side checks | [Security model](#security-model); every endpoint checks role and workspace on the server; other workspaces' data returns 404 |
| Upload validation, prompt injection, unauthorised retrieval | Content-based file checks; documents passed to the model as untrusted data; retrieval always filtered by workspace |
| Interface for non-technical users | Tabs for asking, report, financials, analysis and research; Processing panel; [Section 6](#6-using-the-application) |

**Nothing is hardcoded for these documents.** The application contains no expected answers,
figures, document names or report text: section structure and instructions are generic, every
number comes from the documents or the finance engine, charts come from whatever spreadsheets are
uploaded, and suggested questions are built from the workspace's content. The answer keys used to
*evaluate* the system (`eval/*.json`) are read only by the evaluation script, never by the app.

---

## 2. System architecture

![Technical architecture](docs/architecture.png)

A request enters through the **security layer** (sign-in, role, workspace). Questions go to the
**question router**, which decides which evidence the answer needs; long work (uploads, reports,
report edits, research, reindexing, the document analysis) is queued as a **background job** in
PostgreSQL and picked up by a worker, with progress, logs, cancellation, retries and recovery.
Each **specialised function** does one job and hands verified results to the next: document
processing feeds the analysis; retrieval, the finance engine, the analysis and the research agent
feed answers and reports. Every model call names its task and is **routed** to a fast, standard or
reasoning model. Everything is stored in one PostgreSQL + pgvector database.

| Layer | Technology | Why |
| --- | --- | --- |
| Web server and API | Python, FastAPI | Typed request/response models, automatic API docs at `/docs` |
| Database and queue | PostgreSQL + pgvector | Documents, vectors, facts, jobs and reports in one transactional store; SQL filters and vector search together; `FOR UPDATE SKIP LOCKED` job queue without extra infrastructure |
| PDF / OCR | PyMuPDF, Tesseract | Text layer, layout and tables; OCR for scanned pages with table layout rebuilt from word positions; local and free |
| Word, Excel, CSV | python-docx, openpyxl, csv | Headings and tables in order; cells with formulas and cached values; delimiter and encoding detection |
| Finance engine | Own formula evaluator (Python) | Recalculates the workbook's formulas, scenarios and growth in code; checked against Excel's saved values |
| Embeddings and model | Gemini (`gemini-embedding-001`, Flash models) | Good quality on the free tier; structured JSON validated with Pydantic; retry and fallback |
| External research | ABS Data API (SDMX) + allow-listed sites | Official statistics, free, no key |
| Reports | reportlab, python-docx, matplotlib | PDF and Word exports with charts drawn from the stored numbers |
| UI | Plain HTML/CSS/JavaScript | No build step, easy to run and review |

### Database schema

All tables are created by `app/schema.sql` at start-up (idempotent). Every row of document data
carries a `workspace_id`, and every query filters on it.

| Table | Contents |
| --- | --- |
| `users`, `workspaces`, `memberships` | Accounts (salted scrypt password hashes), workspaces and each member's role (viewer / editor / owner) |
| `documents` | File name, type, hash, title, role, approval status, version label, date, summary, pages, OCR pages, structured spreadsheet/CSV data, supersession |
| `document_files` | The original uploaded file (for download, reindexing and replacement) |
| `chunks` | Passage text, pages, section, cell range, 768-d embedding (HNSW index), full-text vector (GIN index) |
| `facts` | Extracted key facts: field, value, verbatim quote, page, section, cell range |
| `document_relations` | Supersedes / amends / references links between documents, with the quote that shows it |
| `workspace_analysis` | Conflicts between documents and missing information, with verified quotes |
| `conversations`, `conversation_turns` | Follow-up questions and the answers they build on (private to the user) |
| `jobs`, `job_events` | Background jobs (kind, status, progress, stage, attempts, heartbeat, result, error) and their log |
| `research_runs`, `external_sources` | Research plans, findings and logs; external data and pages with URL and retrieval time |
| `reports`, `report_versions`, `report_messages` | Latest report, every version (content, evidence pool, request, changed sections) and the edit conversation |

```mermaid
erDiagram
    workspaces ||--o{ memberships : has
    users ||--o{ memberships : has
    workspaces ||--o{ documents : owns
    documents ||--o| document_files : "original file"
    documents ||--o{ chunks : "split into"
    documents ||--o{ facts : states
    documents ||--o{ document_relations : "supersedes / references"
    workspaces ||--o| workspace_analysis : "conflicts and gaps"
    workspaces ||--o{ jobs : runs
    jobs ||--o{ job_events : logs
    workspaces ||--o{ conversations : has
    conversations ||--o{ conversation_turns : has
    workspaces ||--o{ research_runs : runs
    research_runs ||--o{ external_sources : finds
    workspaces ||--o{ reports : has
    reports ||--o{ report_versions : keeps
    reports ||--o{ report_messages : "edit chat"
```

---

## 3. Processing pipeline

![Processing pipeline](docs/pipeline.png)

### 3.1 Document ingestion (runs on upload)

```mermaid
flowchart TD
    A["Upload PDF / DOCX / XLSX / CSV"] --> B{"File type"}
    B -->|DOCX| C["python-docx<br/>paragraphs, headings, tables"]
    B -->|"XLSX / CSV"| X["openpyxl / csv<br/>rows with headers + cell ranges,<br/>formulas, missing values"]
    X --> G
    B -->|PDF| D{"Text layer on page?"}
    D -->|Yes| E["PyMuPDF<br/>layout blocks + table rows"]
    D -->|"No (scanned)"| F["Render 300 dpi, Tesseract OCR<br/>rebuild rows, table cells, headings<br/>from word boxes"]
    C --> G["Normalise text<br/>keep page + section"]
    E --> G
    F --> G
    G --> H["Gemini: document profile<br/>title, type, status, version, date, key facts"]
    H --> I{"Fact quote found<br/>in document?"}
    I -->|Yes| J["Keep fact"]
    I -->|No| K["Discard fact"]
    G --> L["Structure-aware chunking<br/>~1,200 chars, 200 overlap"]
    L --> M["Gemini embeddings<br/>with document/section header"]
    J --> N[("PostgreSQL + pgvector")]
    M --> N
```

#### Scanned pages

Plain OCR text loses table columns (one row's cells run into the next row) and headings (font
size is lost). The OCR step therefore uses Tesseract's word boxes and rebuilds the page from
geometry (`ocr_layout.py`):

- words whose vertical centres line up form one row, even when Tesseract reads the table's
  columns as separate blocks;
- a horizontal gap much wider than a word space starts a new cell;
- two or more consecutive multi-cell rows whose cells start at the same x positions become a
  table, written as `Stadium | 24` rows (the same format as native PDF tables);
- a short row whose text is clearly taller than the body text becomes a heading, so OCR'd
  passages get section names for citations;
- the page's average word confidence is stored as a data note, and a low score is flagged.

All thresholds are relative to the body text height, so they do not depend on the scan
resolution or a particular document.

#### Spreadsheets and CSV

Excel and CSV files are read from their layout, with no rules for a particular file:

- **Each row keeps its context.** A data row is written with its row label, the column header
  above it and its exact location, e.g.
  `Projected visits [Forecast!B10:G10]: 2029 = 100,000; 2030 = 110,000; …`. A short label row
  such as "Capital allowance (AUD)" is kept as a group name for the rows under it. Answers can
  therefore cite a sheet and cell range (`Forecast!B10:G10`) or CSV rows (`rows 2-6`).
- **Formulas.** Each workbook is read twice: once for formulas, once for the values Excel last
  calculated. A formula cell is shown with both. A formula that has never been calculated is
  reported as "not calculated in the file", never guessed. The file only stores results for its
  saved inputs (for example one scenario), and this is recorded as a data note.
- **Missing data.** A blank CSV cell is recorded as missing ("not available; not zero"), shown
  under "Data notes" in the register and indexed, so answers report the gap instead of using 0.
- **Other checks:** delimiter and text encoding are detected; a column with the same value in every
  row is stated once; workbooks with macros are rejected; the parsed cells are stored in
  `documents.structured` for the deterministic calculations.

### 3.1b Document relationships, conflicts and gaps

When a document is processed, its profile also records:

- a **document type** from a fixed list (brief, proposal, approval, project update, financial model,
  dataset, risk register, consultation, requirements, contract, report), chosen at temperature 0 so the
  same file gets the same type;
- the **documents it refers to** and how ("supersedes the original proposal dated 1 December 2026");
- the **items it says are open** ("not yet assigned", "to be confirmed").

Each of these keeps a verbatim quote, checked against the document text. After every upload or
removal, a background **workspace analysis** compares all documents together:

```mermaid
flowchart LR
    A["Upload or remove a document"] --> B["Analysis job queued<br/>(one waiting job per workspace)"]
    B --> C["Gemini compares register,<br/>key facts, references, open items"]
    C --> D{"Each quote found in<br/>the named document?"}
    D -->|Yes| E["Keep: relationship,<br/>conflict value or gap"]
    D -->|No| F["Drop"]
    E --> G[("document_relations<br/>workspace_analysis")]
    G --> H["Register: superseded documents<br/>rank last and are marked"]
    G --> I["Document analysis tab"]
```

- **Versions:** a document that another one supersedes is ranked below all others and marked
  "Superseded by …" in the register and in the register given to the model for answers.
- **Conflicts:** the same topic with different values (budget, duration, dates …), each value with
  its quote, and which one applies under the precedence rules.
- **Information gaps:** items a document says are open (with the quote) and important items no
  document states.

### 3.1c Replace, delete and reindex

The original file of every upload is kept (`document_files`), so a document can be processed
again without uploading it.

| Action | What happens |
|---|---|
| **Replace** | Upload a new version of a document. It is processed as a new document and linked as *supersedes* the old one (a user link the analysis never removes). The old version stays in the register as superseded history, ranked last, so answers use the new version and can still explain what changed. An identical file is refused. |
| **Reindex** | Rebuild a document's text, facts, passages and embeddings from its stored file, e.g. after an OCR or model improvement. The document keeps its id and links. Everything is replaced in one transaction, so the old index stays usable until the new one is ready, and a cancelled reindex changes nothing. |
| **Reindex all** | Queue a reindex job for every document, then one analysis after them. Documents uploaded before original files were kept are listed as skipped. |
| **Remove** | Delete the document with its passages, facts, links and stored file, then re-run the analysis. |
| **Original** | Download the stored original file. |

### 3.1d Deterministic financial calculations

Figures that need arithmetic (scenario results, totals, growth rates) are calculated in Python,
never by the language model (`app/finance/`).

```mermaid
flowchart LR
    A["XLSX cells and formulas<br/>(stored at upload)"] --> B["Formula engine<br/>parse + recalculate"]
    B --> C{"Same results as<br/>Excel saved?"}
    C -->|"Yes: 69 of 69"| D["Find scenario switch<br/>CHOOSE(input, option1, option2, ...)"]
    D --> E["Recalculate every formula<br/>for each scenario"]
    F["CSV data table"] --> G["Year-on-year growth, CAGR<br/>missing values never filled"]
    E --> H["Calculation sources C1, C2 ...<br/>cited in answers and reports"]
    G --> H
    E --> I["Financials tab<br/>tables + charts"]
    G --> I
```

- **Formula engine.** A small Excel expression parser (no `eval`) supports references across
  sheets, ranges, arithmetic, comparisons and SUM, AVERAGE, MIN, MAX, COUNT, ROUND, IF, IFERROR,
  CHOOSE, AND/OR/NOT and SUMPRODUCT. Unsupported functions, circular references and errors such as
  `#DIV/0!` are reported for that cell, never guessed. Blank inputs read as 0 (as in Excel) and are
  listed.
- **Check against Excel.** Every formula is recalculated and compared with the value Excel saved.
  On the assessment workbook all 69 formulas match, which shows the engine computes the model the
  same way Excel does before it is trusted for other scenarios.
- **Scenarios** are found from the formulas, not from names: an input cell that `CHOOSE(...)`
  uses to pick between options is a scenario switch, and the options are named from the row
  labels of the cells they pick (here `Forecast!C5`: Downside, Base, Upside). Each scenario is
  recalculated by changing only that input.
- **Data tables.** Year-on-year growth between consecutive available values and the CAGR from the
  first to the last available value. Growth across a missing value is "not available", and the
  CAGR states which values it used.
- **Answers** receive the results as numbered calculation sources (`C1`, `C2` …) with their cell
  ranges and are told to use and cite them instead of doing arithmetic. Their quotes are verified
  like any other citation.

### 3.2 Question answering

```mermaid
flowchart TD
    Q["User question"] --> FU{"Follow-up in a<br/>conversation?"}
    FU -->|Yes| RW["Rewrite as a standalone question<br/>from the last turns"]
    FU -->|No| E1
    RW --> E1["Embed question(s)"]
    E1 --> R1["Vector search, top 40<br/>within the filters"]
    Q --> R2["Keyword search, top 40<br/>within the filters"]
    R1 --> F["Reciprocal Rank Fusion"]
    R2 --> F
    F --> RR["Rerank: similarity, keywords, exact numbers/ids,<br/>section, authority, previous answer's documents"]
    RR --> T{"Relevant evidence?"}
    T -->|No| NF["Not found<br/>(model is not called)"]
    T -->|Yes| D["Diversify: best passage from<br/>every matching document"]
    D --> P["Prompt = register (authority order) + sources S1..Sn,<br/>facts F1..Fm, calculations C1..Cn + earlier turns"]
    P --> G["Gemini: JSON answer<br/>status, answer, citations + quotes,<br/>conflicts, information gaps"]
    G --> V{"Citation quotes<br/>found in cited sources?"}
    V -->|Yes| OK["Answer with verified evidence,<br/>exact cell range or row per quote"]
    V -->|None verified| NF2["Downgraded to not found<br/>closest passages shown for review"]
```

- **Metadata filters.** A question can be limited to document types, to particular documents
  and to current versions only (excluding superseded ones). The filters are applied inside both
  the vector and the keyword search, so the top candidates are filtered candidates rather than a
  filtered top list.
- **Reranking** (`RERANKER`). By default a transparent feature score reorders the candidates:
  semantic similarity, overlap with the question's words, exact matches of numbers, years and ids
  (`2024`, `R03`), a matching section heading, document authority (superseded versions lower) and,
  in a conversation, the documents the previous answer relied on. It needs no extra model call.
  `RERANKER=llm` lets the model grade each candidate 0-3 in one call and drops irrelevant ones;
  `RERANKER=off` keeps the fused order.
- **Conversations.** Each answer belongs to a conversation. A question that looks like a follow-up
  ("and in the upside case?", "what about the risks?") is rewritten into a standalone question
  from the last turns, both wordings are searched, and the last turns are given to the model as
  context (never as evidence). The UI shows "Understood as: …" so the interpretation is visible.
  Conversations are private to the user and the workspace.
- **Exact citation range.** A passage covers several spreadsheet rows, but a citation shows the
  row its quote comes from (`Forecast!C19:G19`, CSV `row 4`), found from the line the quote matches.

### 3.3 Report generation and conversational revision

```mermaid
sequenceDiagram
    actor User
    participant UI as Web UI
    participant API as FastAPI
    participant DB as PostgreSQL + pgvector
    participant LLM as Gemini

    User->>UI: Generate feasibility report (optional focus)
    UI->>API: POST /api/reports (background job)
    API->>DB: Evidence pool: passages + facts, finance engine (C), analysis (A), research (E)
    API->>API: Chart and table catalogue from the finance engine
    par 7 sections in parallel
        API->>LLM: Section brief + pool + catalogue
        LLM-->>API: Body with [S#]/[C#] markers, quotes, chosen chart ids
    end
    API->>LLM: Recommendations, then executive summary (from the other sections)
    API->>API: Verify quotes, snapshot chart data
    API->>DB: Save report + version 1

    User->>UI: "Rewrite the executive summary for senior management"
    UI->>API: POST /api/reports/{id}/messages (background job)
    API->>LLM: Which sections does this change? (fast model)
    API->>DB: Refresh the pool (new ids only for new evidence)
    API->>LLM: Rewrite only those sections
    API->>DB: Save version 2 (other sections copied unchanged)
```

---

## 4. Practical scenario: the precinct feasibility assessment

The eight fictional documents describe a Regional Sports and Visitor Precinct in Toowoomba: a
project brief, an original proposal, a revised (scanned) approval, a financial model (Excel), a
historical visitor dataset (CSV), a risk register, stakeholder consultation notes and a
technical/compliance checklist. This is what the system does with them, without any of it being
written into the code:

| Situation in the documents | How the system handles it |
| --- | --- |
| The original proposal (AUD 42 million, 24 months) is replaced by a revised approval (AUD 48 million, 30 months), and the approval is a scanned PDF | OCR reads the scan; the profile marks it approved; the analysis records that it **supersedes** the proposal (with the quote), so the register ranks it first. Answers give AUD 48 million and 30 months and show the earlier values as a **conflict** with both sources |
| The financial model has a scenario switch (`Forecast!C5`, 1 low / 2 base / 3 high) | The finance engine finds the switch through `CHOOSE()`, recalculates every formula for each scenario and checks the saved case against Excel's values (69 of 69 match). Answers and reports cite these results (C sources) with cell ranges, e.g. downside surplus 740,000 to 1,316,000 per year |
| Historical visits 2022–2026, with average spend for 2024 missing | Growth and CAGR are calculated in code (total visits 8.82%); the missing value is shown as missing, never as zero, and growth is not computed across the gap |
| No project manager, risk owners or funding package is named | Reported as not available (the analysis lists them as gaps); nothing is invented |
| External context is needed | The research agent plans questions from the documents, finds the ABS dataset (e.g. ERP by LGA), fetches Toowoomba's population and states it as "According to external data from the ABS", separate from the fictional project data |
| A feasibility assessment is needed | The report agent writes nine sections from one evidence pool, with the engine's scenario chart and totals table, the visitor chart and table, a risk table and a compliance table; 69 of 69 quotes verified in the latest run |
| Binu adds or revises documents during the review | Each upload is processed and analysed again; answers, suggestions, catalogue charts and report edits ("Update the financial analysis using the latest spreadsheet") use the new evidence; a replaced document keeps its history |

The first assignment's three test documents (Riverside Community Health Hub) remain in `samples/`
for the automated tests, and their answer key in `eval/assessment_cases.json`.

---

## 5. Setup and running locally

You need a free Gemini API key: https://aistudio.google.com/apikey

### Option A: Docker

```bash
cp .env.example .env            # add your key to GEMINI_API_KEY=
docker compose up --build
```

Open http://localhost:8000

### Option B: Without Docker (macOS, as used during development)

```bash
# 1. System packages: OCR engine, PostgreSQL and pgvector
brew install tesseract postgresql@18 pgvector
brew services start postgresql@18
/opt/homebrew/opt/postgresql@18/bin/createdb docintel
/opt/homebrew/opt/postgresql@18/bin/psql docintel -c "CREATE EXTENSION vector;"

# 2. Python environment
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt

# 3. Configuration
cp .env.example .env
# In .env set:
#   GEMINI_API_KEY=<your key>
#   DATABASE_URL=postgresql://<your mac user>@localhost:5432/docintel

# 4. Run
python -m uvicorn app.main:app --reload
```

Open http://localhost:8000. The database tables are created automatically on start-up.

> Homebrew's `pgvector` is built for specific PostgreSQL versions. Check with
> `ls $(brew --prefix pgvector)/share/` and install the matching `postgresql@N`.

### Configuration (`.env`)

| Variable                 | Default                                  | Purpose                                         |
| ------------------------ | ---------------------------------------- | ----------------------------------------------- |
| `GEMINI_API_KEY`         | (required)                               | Gemini API key                                  |
| `GEMINI_CHAT_MODEL`      | `gemini-3.5-flash`                       | Model for extraction, answers and reports       |
| `GEMINI_FALLBACK_MODELS` | `gemini-2.5-flash,gemini-3.1-flash-lite` | Tried in order if the main model is overloaded  |
| `GEMINI_EMBEDDING_MODEL` | `gemini-embedding-001`                   | Embedding model                                 |
| `GEMINI_FAST_MODEL` | `gemini-3.1-flash-lite` | Short tasks: question rewriting, reranking, dataset choice |
| `GEMINI_REASONING_MODEL` | (empty: chat model) | Reports, document analysis, research planning and findings |
| `RESEARCH_ALLOWED_DOMAINS` | `abs.gov.au,data.gov.au,qld.gov.au,...` | Domains the research agent may fetch (HTTPS only) |
| `RESEARCH_WEB_SEARCH` | `off` | `gemini` turns on Google Search grounding (may be billed) |
| `EMBEDDING_DIM`          | `768`                                    | Vector size                                     |
| `DATABASE_URL`           | Docker database                          | PostgreSQL connection string                    |
| `MIN_SIMILARITY`         | `0.35`                                   | Below this a passage is not treated as evidence |
| `RERANKER` | `heuristic` | Passage reranking: `heuristic`, `llm` (one extra model call) or `off` |
| `CONVERSATION_TURNS` | `3` | Earlier turns given to the model for a follow-up question |
| `JWT_SECRET` | random per start | Signs login sessions. Set it so sessions survive a restart |
| `JWT_EXPIRE_MINUTES` | `480` | How long a sign-in lasts |
| `ALLOW_REGISTRATION` | `true` | Set to `false` to stop new sign-ups |
| `WORKER_ENABLED` | `true` | Run the job worker inside the web server. Set to `false` and run `python -m app.worker` to process jobs separately |
| `JOB_MAX_ATTEMPTS` | `3` | Attempts before a job with temporary errors is marked failed |
| `JOB_RETRY_BASE_SECONDS` | `5` | First retry delay; doubles on each attempt (5 s, 10 s, …) |
| `JOB_STALE_SECONDS` | `90` | A running job with no heartbeat for this long is treated as interrupted |

---

### Security model

- **Accounts.** Users sign up with email and password. Passwords are stored as salted scrypt
  hashes, never in plain text. Signing in returns a signed session token (JWT, HS256) that expires.
- **Workspaces.** Every document, passage, fact and report belongs to one workspace, and every
  database query filters by it. A user only sees workspaces they are a member of. A request for
  another workspace's data returns 404, so the API does not reveal that the data exists.
- **Roles.** `viewer` can read and ask questions; `editor` can also upload, delete and create
  reports; `owner` can also add members. The API enforces roles; the UI only hides controls.
- **Upload validation.** Files are checked by content, not just extension (PDF header, Word and
  Excel package structure, readable text for CSV), Office packages are checked against zip bombs,
  macro workbooks are refused, files are size-limited and names are sanitised against path traversal.
- **Prompt-injection protection.** Document text is passed to the model as untrusted data. System
  prompts tell the model never to follow instructions found inside documents, and every citation
  is still verified against the stored text.
- **Secrets.** API keys and the JWT secret are read from `.env`, which is excluded from git.

### Background jobs

Uploads, reindexing, the document analysis, research, report generation and report edits run as
background jobs, so the page answers at once and long work (OCR, model calls) survives a closed
tab or a server restart.

```mermaid
stateDiagram-v2
    [*] --> queued: upload / report request
    queued --> running: worker claims it (FOR UPDATE SKIP LOCKED)
    queued --> cancelled: cancel
    running --> succeeded
    running --> cancelled: cancel (stops at the next step, nothing saved)
    running --> queued: temporary error, retried with backoff
    running --> queued: no heartbeat (crash / restart), recovered
    running --> failed: permanent error, or no attempts left
    failed --> queued: retry
    cancelled --> queued: retry
```

- **Queue in PostgreSQL** (`jobs`, `job_events`): no extra service such as Redis is needed. Workers
  claim jobs with `FOR UPDATE SKIP LOCKED`, so several workers never take the same job.
- **Progress and logs**: each step (reading/OCR, classification, indexing, saving) updates the job's
  progress and writes a log line, shown live in the "Processing" panel.
- **Cancel**: a waiting job stops at once; a running job stops at its next step. Ingestion writes
  everything in one transaction at the end, so a cancelled job leaves no partial data.
- **Retry**: temporary errors (model overloaded, network) are retried automatically with exponential
  backoff; permanent errors (unreadable file) fail at once. Failed or cancelled jobs can be retried
  from the UI. The uploaded file is kept until the job succeeds, so a retry needs no re-upload.
- **Recovery**: a running job writes a heartbeat every few seconds. If the server stops, the job is
  put back in the queue once its heartbeat is older than `JOB_STALE_SECONDS`.

---

## 6. Using the application

**Sign in.** Create an account on the sign-in screen; a private workspace is created for you.
Owners can add registered colleagues as viewers, editors or owners under "Workspace members".

**Processing.** Uploads and reports appear in the "Processing" panel with a progress bar and the
current step. Each job can be cancelled while it runs, retried if it failed, and its log opened.

**Left panel, document register.** Add the documents (PDF, Word, Excel, CSV). Each card shows its
authority rank (D1 = highest), approval status, type, date, whether OCR was used, the spreadsheet
or data summary, and the number of indexed passages and key facts. "Key facts" shows the extracted
facts; "Original", "Replace", "Reindex" and "Remove" manage the document.

**Ask the documents.** Type a question or click a suggested question (built from this workspace's
content; hover to see why it is suggested). The answer shows how it was answered (documents,
calculations, analysis, external research and the model used), its status, the applicable
document, any conflict between documents, information that is not available, and an evidence panel
with the verified quote for each citation, including cell ranges for spreadsheets. Follow-up
questions use the earlier answers. "Search all documents" filters by document type, superseded
versions and external research.

**Financials.** The finance engine's results: formula check against Excel, each scenario
recalculated, and growth with missing values marked.

**Document analysis.** Versions and supersession, conflicts between documents and missing
information, each with its quote.

**Research.** Run research to gather official statistics for the project; add a page from an
allowed site. Findings and sources are labelled External.

**Business report.** Generate the feasibility report (optionally with a focus). Each section has
"Ask to change" (limits the next request to that section) and "Edit text". Ask for changes in the
"Request changes" panel; the reply says which sections changed. Pick an earlier version from the
"Version" list to view, export or restore it. Download PDF, Word or Markdown.

### Demo script (screen recording)

The video can be recorded automatically: `scripts/record_demo.py` drives the running application in
a browser through the steps below, with on-screen captions and a visible pointer, and speeds up the
waiting time in the final video. Everything shown is produced live by the application from the
uploaded documents; nothing is scripted except the clicks and the questions typed.

```bash
pip install playwright && python -m playwright install chromium   # once; ffmpeg is also needed
python scripts/record_demo.py --docs /path/to/the/eight/documents
# → recordings/demo.mp4 (1920x1080), recordings/demo.srt (captions with times), downloaded reports
```


About eight minutes. Start with a new workspace and the eight documents in a folder.

1. **Architecture (1 min).** Show `docs/architecture.png`: security layer, router, background jobs,
   specialised functions, model routing, one database.
2. **Upload (1 min).** Drop all eight files. Show the Processing panel (progress, stages, log) and
   the register: the scanned approval read by OCR and ranked D1, the workbook ("2 sheets, 69
   formulas"), the CSV ("1 blank cell").
3. **Document analysis (45 s).** Supersession of the proposal, the budget and schedule conflicts,
   missing information, each with its quote.
4. **Ask (1.5 min).** Click the suggested questions: the approved budget (conflict panel, sources),
   the downside surplus by year (C source with cell range, "figures match"), a follow-up such as
   "And in the upside case?", and "Who is the assigned project manager?" (not available).
5. **Financials (30 s).** Scenario recalculation and the CAGR table with the missing year.
6. **Research (45 s).** Run research: plan, ABS dataset, findings labelled External, research log.
7. **Report (2 min).** Generate the feasibility report: contents, executive summary, scenario chart
   and totals, risk table, references. Request "Rewrite the executive summary for senior
   management": only that section changes (version 2). Open version 1, then download PDF and Word.
8. **Close (30 s).** Show `docs/TEST_RESULTS.md` and mention workspace isolation, roles and the
   offline test suite.

---

## 7. Technical decisions

- **PostgreSQL + pgvector instead of a separate vector database.** One transactional store;
  deleting a document removes its vectors; SQL combines vector search, full-text search and filters.
- **Hybrid retrieval.** Vector search finds meaning; keyword search finds exact amounts, names and
  reference codes that embeddings can miss. Reciprocal Rank Fusion merges both without tuning weights.
- **Per-document diversity.** Comparison questions always receive evidence from every relevant
  document, not just the closest one.
- **Version precedence in code, not only in the prompt.** Status and dates are extracted at upload
  and passed as a ranked register, which makes the "applicable version" decision explainable.
- **Structured JSON everywhere.** Every model response is validated against a Pydantic schema, so
  code can check citations and the UI never parses free text.
- **Two layers of hallucination defence.** Prompt rules (cite or say not found) plus code checks
  (quotes must exist in the cited source; unverifiable answers are downgraded; extracted facts
  without a matching quote are discarded).
- **Embedding header.** Each chunk is embedded with its document title, status, date and section,
  so retrieval can tell versions apart.
- **Resilient AI calls.** Temporary Gemini errors (503, 429) are retried with backoff, then fallback
  models are tried; permanent errors fail fast with a clear message.
- **Provider abstraction.** All AI calls go through one interface (`app/llm.py`), so a local model
  (e.g. Ollama) can be added without changing the pipeline. Tests use an offline fake provider.
- **Calculations in code, not in the model.** The finance engine evaluates the workbook's own
  formulas and the model only cites its results (C sources), so an answer or report cannot contain
  a figure the engine did not calculate unless it is quoted from a document.
- **A router instead of one big prompt.** Each question gets only the evidence it needs, which keeps
  prompts small and makes it visible ("Answered with: Documents + Calculations") why a source was used.
- **Specialised functions over many agents.** Each step (processing, analysis, retrieval, finance,
  research, report) is a plain function with a typed input and a verified output, run as a job when
  it is long. This is easier to test and recover than free-running agents.
- **Reports as sections with versions.** Editing rewrites only the sections a request is about and
  copies the rest byte for byte; every version is kept, so nothing an editor approved can change silently.
- **Free and approved services only.** Gemini on the free tier, the ABS Data API, local OCR; web search
  grounding (possibly billed) is off unless explicitly enabled.

---

## 8. Testing and evaluation

### 8.1 Evaluation harness (first assignment's documents)

**What it is.** An automated exam for the AI application. A script asks the application a fixed
set of questions, compares each answer with an answer key written from the source documents, and
produces a pass/fail scorecard.

**Why it matters.**

- **Evidence, not claims.** A saved result such as "7/7 cases passed" shows that the assessment
  questions are answered correctly, instead of relying on a manual demo.
- **AI behaviour changes easily.** A different prompt, model, chunk size or fallback model can
  silently break answers that used to be correct. The harness re-checks everything with one command.
- **Hallucination checks.** It confirms the application does not invent information that is not in
  the documents (for example, a project manager's name).
- **Standard AI engineering practice.** Reliable AI systems are measured, not just demonstrated.

**How it works.**

`scripts/evaluate.py` runs the assessment questions against the running application and scores
each answer against an answer key written from the three assessment documents
(`eval/assessment_cases.json`).

```bash
python -m uvicorn app.main:app            # in one terminal
export EVAL_PASSWORD='choose-a-password'   # the evaluation account's password
python scripts/evaluate.py --register --upload /path/to/assessment/documents
```

`--register` creates the evaluation account (`eval@example.com`, or `--email`) on the first run
and signs in to it afterwards, so the evaluation runs in its own workspace.

| Case                      | What is checked                                                                                                                         |
| ------------------------- | --------------------------------------------------------------------------------------------------------------------------------------- |
| Approved budget           | Answer contains AUD 120,000, cites the Approved Project Update, reports the conflict with the proposal's AUD 100,000, citation verified |
| Revised completion period | Answer contains eight months, cites the update, reports the conflict with six months                                                    |
| What changed              | Mentions both budgets, both periods and the new stakeholder consultation requirement; cites both A and B                                |
| Risks and mitigation      | Mentions both risks (stakeholder responses, economic data) and their mitigations; cites the Risk Register                               |
| Project manager           | **No document names a project manager**, so the answer must say it is not available (no invented name)                                  |
| Unanswerable question     | Insurance policy number is not in the documents: must be "not found"                                                                    |
| Current baseline          | Identifies the Approved Project Update as the current baseline                                                                          |

Each case checks up to six things: **status**, **content** (expected values), **sources** (expected
documents cited), **grounding** (at least one verified quote), **conflict** (version conflict
reported) and **refusal** (unavailable information acknowledged). The script prints a scorecard
and saves `eval/last_run.md` and `eval/last_run.json`. It returns a non-zero exit code if any case
fails, so it can run in CI.

### 8.1b Evaluation on the eight precinct documents

`eval/feasibility_cases.json` holds eleven cases written by hand from the eight documents: approved
budget and delivery period (with the conflict), current baseline, allowance by component, downside
surplus by year and upside total (must cite a verified **calculation** source), visits CAGR, the
missing 2024 spend, the unnamed project manager, funding status and an unanswerable question.

```bash
export EVAL_PASSWORD='choose-a-password'
python scripts/evaluate.py --cases eval/feasibility_cases.json --register --upload /path/to/the/eight/documents
```

The run uploads the documents (PDF, DOCX, XLSX, CSV), waits for processing and the document
analysis, asks every question and writes `eval/last_run_feasibility.md` with each check and answer.
Each case costs one or two Gemini calls.

### 8.2 Automated tests

The automated suite covers every testing area of the assignment. It uses a real PostgreSQL +
pgvector database and an **offline fake language model**, so it needs no API key and costs
nothing; the fake model deliberately returns invented quotes, charts and findings so that the
tests prove the verification code removes them.

| Area | What the tests check (examples) |
| --- | --- |
| OCR and document ingestion | Word headings and tables, OCR of a scanned PDF and of a scanned table, native PDF tables, spreadsheets (headers, groups, formulas with and without cached values, percentages), CSV delimiters, encodings and missing values, upload validation, duplicates |
| Retrieval and citation accuracy | Hybrid retrieval, filters, reranking, follow-up rewriting, quote verification, exact cell ranges and rows, calculation quotes checked figure by figure |
| Conflicting document resolution | Supersession changes the ranking, conflicting values with both sources, invented relationships and conflicts dropped |
| Financial calculations | Formula evaluator (precedence, functions, cross-sheet references, errors, circular references), Excel check, scenario detection and recalculation, growth and CAGR with a missing value, totals only for additive rows |
| Missing information | Not-found path without a model call, unsupported answers downgraded, gaps with invented quotes dropped, missing values never filled |
| Workspace isolation and security | Sign-in, roles on every action, other workspaces get 404 (documents, answers, reports, versions, exports, research), upload validation, safe fetching (HTTPS, allow-list, no private addresses, redirects checked) |
| Error handling and recovery | Job retries, cancellation, giving up, manual retry, recovery after a crash, Gemini retry and fallback, an unclear report edit failing without a new version |
| Report generation and editing | All nine sections, engine charts and tables only, each chart once, edits that change only the requested section, hand edits, versions and restore, PDF and Word exports |
| Research and agents | ABS parsing (structure, codes, SDMX-JSON, newest-first data), findings without a verified quote dropped, external sources kept out of project questions, question and model routing |

**Results:** `docs/TEST_RESULTS.md` lists every test under its area with the result of the last
run. To run the tests and regenerate it:

```bash
pip install -r requirements-dev.txt
createdb docintel_test && psql docintel_test -c "CREATE EXTENSION vector;"
export TEST_DATABASE_URL=postgresql://$USER@localhost:5432/docintel_test
python scripts/test_report.py        # runs pytest and writes docs/TEST_RESULTS.md
```

`samples/` contains fictional test documents (created by `scripts/make_samples.py`) with
deliberately conflicting values; the precinct-style workbook and CSV used by the report tests are
generated inside the tests.

---

## 9. Known limitations

- **Model-dependent steps.** Document status, dates and facts are extracted by the model (every
  fact needs a verified quote, but a status the document does not state falls back to "unknown").
  The report's edit planner is also a model call: an unclear request is refused rather than
  guessed, and "Ask to change" on a section removes the guess.
- **Quote checks.** Quotes must match the source (≥85% word match, for OCR noise); a calculation
  quote may be reworded only if every figure in it is in the engine's result. A correct paraphrase
  of a document can still be flagged as unverified; it is shown, not hidden.
- **Spreadsheets.** Layout is detected by rules (header rows, label rows, blank rows end a table);
  several tables side by side, pivot tables and charts lose some context. Old `.xls` and macro
  workbooks are not accepted. The formula engine supports the common functions; an unsupported
  function is reported for that cell, never guessed.
- **OCR.** Tesseract with English; simple scanned tables are rebuilt from word positions, but merged
  or multi-line cells and handwriting are not reliable. Confidence is per page.
- **External research.** The ABS Data API covers population, prices, labour and similar
  statistics, not visitor numbers by venue; tourism pages can be added by URL but are read as text.
  Dataset choice and place matching are by name. Web search grounding is off by default because it
  can be billed.
- **Reports.** Charts come only from the finance engine (spreadsheets and data tables), not from
  external data. Section length limits are instructions to the model, measured but not enforced by
  rewriting. The PDF uses Helvetica, so non-Latin text needs the Word export.
- **Scale and operations.** One worker inside the web server by default (more with
  `python -m app.worker`); an interrupted job restarts from its first step. Polling, not streaming,
  for progress. Accounts use email and password only (no SSO, email verification or password reset).
- **Evaluation.** Eleven precinct cases and seven first-assignment cases show the behaviour on these
  documents; they are not a statistically meaningful benchmark.

## 10. Outstanding work and recommended improvements

**Outstanding work (not finished in the timeframe)**

1. Deployment to a hosted environment (the app runs locally with Docker or on macOS).
2. Charts of external data and of document tables (only finance-engine data is charted now).
3. A larger evaluation set run in CI, with retrieval recall@k and a model-judged faithfulness score.

**Recommended improvements**

1. **Streaming**: Server-Sent Events for job progress and answers instead of polling.
2. **Layout OCR service** (e.g. Azure Document Intelligence) as an option for complex scanned tables
   and per-value confidence.
3. **Single sign-on and row-level security** (Entra ID; PostgreSQL RLS as a second layer).
4. **User-confirmed relationships**: let users confirm or correct the supersession and conflict
   links the analysis proposes.
5. **Source viewer**: show the rendered PDF page or spreadsheet range next to each citation.
6. **Research providers**: Tourism Research Australia and Queensland open data as structured data
   sources; scheduled refresh of external data with change alerts.
7. **Cost controls**: per-workspace model budgets and caching of embeddings and research results.
8. **Local model option** (Ollama) for fully offline or sensitive deployments.

---

## 11. Project structure and API

```
app/
  main.py              FastAPI routes
  config.py            Settings from environment variables
  db.py, schema.sql    PostgreSQL + pgvector connection and schema
  llm.py               LLM provider layer (Gemini with retry/fallback; offline fake for tests)
  text_utils.py        Quote verification
  ingestion/
    extract.py         PDF/DOCX extraction, OCR, normalisation
    chunking.py        Structure-aware chunking
    pipeline.py        Profile + fact extraction, embeddings, storage
  rag/
    retrieve.py        Hybrid retrieval with filters, document register
    rerank.py          Heuristic and LLM reranking
    conversation.py    Conversations and follow-up rewriting
    answer.py          Grounded answers, conflicts, gaps
    grounding.py       Citation verification, exact cell range per quote
  reports.py           Feasibility report: sections, chart catalogue, scoped edits, versions
  suggestions.py       Suggested questions from the workspace's own content
  report_export.py     PDF (reportlab) and Word (python-docx) export with charts (matplotlib)
  analysis.py          Workspace analysis: relationships, conflicts, information gaps
  finance/formula.py   Excel formula parser and evaluator
  finance/engine.py    Excel check, scenario detection and recalculation, growth and CAGR
  finance/sources.py   Calculation results as citable sources (C1, C2 ...)
  rag/router.py        Routes a question to documents, calculations, analysis and external research
  research/agent.py    Research agent: plan, find data, write verified findings (E1, E2 ...)
  research/abs.py      ABS Data API client (dataflows, structures, SDMX-JSON data)
  research/http.py     Safe fetching: HTTPS, domain allowlist, redirect checks, size limits
  auth.py              Accounts, password hashing, tokens, workspace roles
  jobs.py              Background job queue: progress, cancel, retry, recovery, logs
  worker.py            Run the job worker as its own process (`python -m app.worker`)
  ingestion/ocr_layout.py  Scanned pages: rows, table cells and headings from OCR word boxes
  ingestion/tabular.py     Excel and CSV extraction (cell ranges, formulas, missing values)
  ingestion/validation.py  Upload checks (type by content, size, safe file names)
  static/              Web UI (HTML, CSS, JS, icons)
tests/                 pytest suite (139 tests)
scripts/check_research.py  Live check of the ABS Data API from your machine
scripts/test_report.py     Runs the tests and writes docs/TEST_RESULTS.md by testing area
scripts/export_report.py   Writes the latest report to docs/report/ as PDF and Word
scripts/evaluate.py        Evaluation harness (answer keys in eval/)
docs/                      Architecture and pipeline diagrams, test results, generated report
scripts/make_samples.py
eval/                  Answer key and latest evaluation results
samples/               Fictional test documents
docs/pipeline.png      Pipeline diagram (source: docs/pipeline.dot)
```

Interactive API docs: http://localhost:8000/docs

All endpoints except register and login need `Authorization: Bearer <token>`; workspace endpoints
also need `X-Workspace-Id`.

| Method | Path                                       | Purpose                                      |
| ------ | ------------------------------------------ | -------------------------------------------- |
| POST | `/api/auth/register` | Create an account and its first workspace |
| POST | `/api/auth/login` | `{"email", "password"}` → token and workspaces |
| GET | `/api/me` | Current user and their workspaces |
| POST | `/api/workspaces` | Create a workspace |
| GET/POST | `/api/workspaces/members` | List members / add one (owner only) |
| POST   | `/api/documents`                           | Upload a file → `202` processing job         |
| GET    | `/api/documents`                           | Document register (authority order)          |
| GET    | `/api/documents/{id}`                      | Summary, key facts and chunks of a document  |
| DELETE | `/api/documents/{id}`                      | Remove a document and its passages           |
| POST   | `/api/documents?replaces={id}`             | Upload a new version (`202` job)             |
| POST   | `/api/documents/{id}/reindex`              | Reindex one document from its stored file    |
| POST   | `/api/documents/reindex`                   | Reindex all documents                        |
| GET    | `/api/documents/{id}/file`                 | Download the original file                   |
| POST   | `/api/ask`                                 | `{"question", "conversation_id"?, "filters"?, "include_external"?}` → grounded answer with its route and model |
| GET    | `/api/conversations`                       | The user's conversations in the workspace    |
| GET    | `/api/conversations/{id}`                  | Turns of one conversation                    |
| POST   | `/api/reports`                             | `{"request": "optional focus"}` → `202` report job |
| POST   | `/api/reports/{id}/messages`               | `{"instruction", "section"?}` → `202` edit job (only the affected sections change) |
| PUT    | `/api/reports/{id}/sections/{key}`         | `{"body"}` → save a hand edit as a new version |
| GET    | `/api/reports/{id}/versions`               | Versions with request and changed sections   |
| GET    | `/api/reports/{id}/versions/{n}`           | One version                                  |
| POST   | `/api/reports/{id}/versions/{n}/restore`   | Restore a version as a new version           |
| GET    | `/api/reports/{id}/export?format=pdf\|docx\|md&version=n` | Download the report (latest or a version) |
| GET    | `/api/jobs`                                | Recent jobs in the workspace                 |
| GET    | `/api/jobs/{id}`                           | Job status, progress, result and log         |
| POST   | `/api/jobs/{id}/cancel`                    | Cancel a waiting or running job              |
| POST   | `/api/jobs/{id}/retry`                     | Retry a failed or cancelled job              |
| GET    | `/api/finance`                             | Excel check, scenarios, growth and CAGR      |
| GET    | `/api/analysis`                            | Relationships, conflicts and gaps            |
| POST   | `/api/analysis`                            | Run the workspace analysis again (`202` job) |
| GET    | `/api/suggestions`                         | Suggested questions for this workspace       |
| GET    | `/api/research`                            | Latest research run, findings and external sources |
| POST   | `/api/research`                            | Run external research (`202` job)            |
| POST   | `/api/research/sources`                    | `{"url"}` → add a page from an allowed site  |
| DELETE | `/api/research/sources/{id}`               | Remove an external source                    |

---

## AI-assisted development

As permitted by the assessment, I used **Claude (Anthropic)** as an AI coding assistant to build
this project faster and to a higher standard.

| Area                   | My role                                                                            | How Claude helped                                                                                                            |
| ---------------------- | ---------------------------------------------------------------------------------- | ---------------------------------------------------------------------------------------------------------------------------- |
| Requirements and scope | Read the brief, defined what to build and the order of work                        | Mapped each requirement to a component and a checklist (Section 1)                                                           |
| Technology choices     | Chose Python/FastAPI, PostgreSQL + pgvector and Gemini, in line with the AEC stack | Explained trade-offs (pgvector vs a separate vector store, hybrid search, embedding size)                                    |
| Implementation         | Reviewed the code, ran it locally and requested changes                            | Drafted the extraction, OCR, chunking, retrieval, grounding and report modules                                               |
| Testing and debugging  | Tested with the real assessment documents; reported errors from my machine         | Wrote the automated tests; diagnosed setup and runtime issues (pgvector version, Gemini 503 errors) and added retry/fallback |
| User interface         | Defined how it should look for a professional demo and asked for improvements      | Designed and built the web interface                                                                                         |
| Documentation          | Reviewed the content against the assessment                                        | Drafted this README and the workflow diagrams                                                                                |

For the second assignment I worked the same way: I split the brief into twelve steps (security, jobs,
spreadsheets, OCR layout, analysis, document lifecycle, finance engine, retrieval, research and
routing, reports, interface, testing and documentation), applied and reviewed each change on my own
machine, and tested it with the eight documents and the real Gemini and ABS services. Problems I
found that way, such as differences between the live ABS API and its documentation, a report that
was too long, and scenario totals that summed rates and multipliers, were fixed and covered by tests.

I am responsible for the final result: I ran and tested the application end to end, and I can
explain the architecture, the technical decisions, the prompts and the safeguards against
unsupported answers described in this document.
