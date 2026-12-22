# AI Document Intelligence & Research Assistant

A web application that lets users **upload project documents**, **extract their information**
(including OCR for scanned pages), **ask questions answered only from those documents** with
source references, and **generate evidence-based business reports** that can be revised through
a conversational interface.

Built by **Si Thu Thet Naing (Adam)** for the AEC Group / Nutrition Depot technical assessment.

## **Demo video:** https://youtu.be/349MQXlqb5E

## Contents

1. [Assessment requirements and where they are met](#1-assessment-requirements-and-where-they-are-met)
2. [System architecture](#2-system-architecture)
3. [Processing pipeline](#3-processing-pipeline)
4. [How the five test questions are answered](#4-how-the-five-test-questions-are-answered)
5. [Setup and running locally](#5-setup-and-running-locally)
6. [Using the application](#6-using-the-application)
7. [Technical decisions](#7-technical-decisions)
8. [Testing and evaluation](#8-testing-and-evaluation)
9. [Known limitations](#9-known-limitations)
10. [Proposed future improvements](#10-proposed-future-improvements)
11. [Project structure and API](#11-project-structure-and-api)

---

## 1. Assessment requirements and where they are met

### 1.1 Document processing

| Requirement                             | Implementation                                                                                                                                                                                                             | Code                                                 |
| --------------------------------------- | -------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- | ---------------------------------------------------- |
| PDF, Word, Excel and CSV uploads        | Upload by click or drag and drop; `.pdf`, `.docx`, `.xlsx` and `.csv` accepted, duplicates rejected by SHA-256 hash                                                                                                                         | `app/main.py`, `app/ingestion/pipeline.py`           |
| Native text extraction                  | PyMuPDF reads the PDF text layer as layout blocks and detects tables; python-docx reads Word paragraphs, heading styles and tables in order                                                                                | `app/ingestion/extract.py`                           |
| OCR for scanned documents               | Each PDF page is checked; pages without a text layer are rendered at 300 dpi and read with Tesseract OCR; table columns and headings are rebuilt from the word positions, and each page's OCR confidence is recorded. Mixed PDFs are handled page by page                                                                              | `extract.py` → `_ocr_page`, `ocr_layout.py`         |
| Text normalisation                      | Unicode NFKC, ligatures, smart quotes, words hyphenated across lines, whitespace; numbered headings detected in OCR text                                                                                                   | `extract.py` → `normalise_text`, `_split_paragraphs` |
| Structured information extraction       | Gemini returns a JSON profile (title, type, approval status, version, date, summary) and key facts (budget, completion period, project manager, …). **A fact is kept only if its verbatim quote is found in the document** | `pipeline.py` → `profile_document`                   |
| Document metadata and source references | Stored per document; every chunk keeps its page range and section heading; every fact keeps its quote, page and section                                                                                                    | `app/schema.sql`                                     |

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

### 1.4 Submission requirements

| Item                                      | Where                                                                                                |
| ----------------------------------------- | ---------------------------------------------------------------------------------------------------- |
| Source code                               | This repository                                                                                      |
| Working application / run instructions    | [Section 5](#5-setup-and-running-locally)                                                            |
| README with setup and architecture        | This file                                                                                            |
| Processing pipeline diagram               | [Section 3](#3-processing-pipeline) and `docs/pipeline.png`                                          |
| Screen recording                          | Submitted separately (demo script in [Section 6](#6-using-the-application))                          |
| Known limitations and future improvements | [Sections 9 and 10](#9-known-limitations)                                                            |
| Evidence that the test questions pass     | Evaluation harness, [Section 8.1](#81-evaluation-harness-answer-quality-on-the-assessment-documents) |

---

| Screen recording | [Demo video](https://youtu.be/349MQXlqb5E) (demo script in [Section 6](#6-using-the-application)) |

## 2. System architecture

```mermaid
flowchart LR
    U["User (browser)"] --> UI["Web UI<br/>HTML / CSS / JS"]
    UI -->|REST / JSON| API["FastAPI application"]

    subgraph App["Python application"]
        API --> ING["Ingestion<br/>extract · normalise · chunk · profile"]
        API --> RAG["RAG<br/>retrieve · answer · verify"]
        API --> REP["Reports<br/>generate · revise · export"]
        ING --> LLM["LLM provider layer"]
        RAG --> LLM
        REP --> LLM
        ING --> OCR["Tesseract OCR"]
    end

    LLM -->|embeddings + JSON generation| GEM["Google Gemini API"]
    ING --> DB[("PostgreSQL + pgvector")]
    RAG --> DB
    REP --> DB
```

| Layer              | Technology                             | Why                                                                                                                                           |
| ------------------ | -------------------------------------- | --------------------------------------------------------------------------------------------------------------------------------------------- |
| Web server and API | Python, FastAPI                        | Typed request/response models, automatic API docs at `/docs`                                                                                  |
| Database           | PostgreSQL + pgvector                  | Documents, vectors, facts and reports in one transactional store; SQL filters and vector search together (same approach as Supabase/pgvector) |
| PDF extraction     | PyMuPDF                                | Text layer, layout blocks and table detection per page                                                                                        |
| OCR                | Tesseract                              | Open source, runs locally, no paid service                                                                                                    |
| Word extraction    | python-docx                            | Paragraphs, heading styles and tables in document order                                                                                       |
| Embeddings         | `gemini-embedding-001`, 768 dimensions | Good retrieval quality, free tier                                                                                                             |
| Language model     | Gemini Flash with fallback models      | Structured JSON output validated with Pydantic                                                                                                |
| UI                 | Plain HTML/CSS/JavaScript              | No build step, easy to run and review                                                                                                         |

**Database tables**

| Table             | Contents                                                                                      |
| ----------------- | --------------------------------------------------------------------------------------------- |
| `documents`       | File name, type, title, role, approval status, version, date, summary, page count, OCR pages  |
| `chunks`          | Passage text, page range, section, 768-d embedding (HNSW index), full-text vector (GIN index) |
| `facts`           | Field, value, verbatim quote, page, section                                                   |
| `reports`         | Latest version of each report: sections JSON, evidence pool and version number                |
| `report_versions` | Every version: content, evidence pool, the request and the sections it changed                |
| `report_messages` | Conversation history for each report                                                          |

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

## 4. How the five test questions are answered

The test documents are **Document A** (original proposal, Word), **Document B** (approved project
update, scanned PDF) and **Document C** (risk register, PDF).

| Question                                                            | Expected answer (from the documents)                                                                                                                | How the system gets there                                                                                                                                                                                     |
| ------------------------------------------------------------------- | --------------------------------------------------------------------------------------------------------------------------------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| What is the currently approved project budget?                      | **AUD 120,000** (Document B); the proposal's AUD 100,000 is superseded                                                                              | Retrieves the budget from A and B. The register ranks B (approved, 10 Dec 2026, "formally supersedes" A) above A (draft proposal), so the answer gives AUD 120,000 and shows AUD 100,000 in a conflict panel. |
| What is the revised project completion period?                      | **Eight months** (Document B); was six months                                                                                                       | Same version logic. The cited passage comes from the scanned Document B, read by OCR.                                                                                                                         |
| What changed between the original proposal and the approved update? | Budget AUD 100,000 → 120,000; period six → eight months; stakeholder consultation is now mandatory                                                  | Per-document diversity guarantees passages from both A and B; each change is listed with both values and sources.                                                                                             |
| What are the key project risks and mitigation strategies?           | R-01 delayed stakeholder responses → start consultation early and follow up; R-02 incomplete economic data → verify data and flag gaps (Document C) | Risk sections of the register are kept intact as chunks (headings such as "R-01" start a chunk), so each risk is retrieved with its impact and mitigation.                                                    |
| Who is the assigned project manager?                                | **Not stated in any of the three documents**                                                                                                        | No passage supports a name, so the answer is "not available in the documents" instead of a guess. The evaluation harness checks this.                                                                         |

**Conflicts, versions and missing information** are handled in three ways:

- **Recognising conflicting information**: the model returns a `conflicts` list (value + source for
  each document) and the UI shows a "Documents disagree" panel.
- **Identifying the applicable version**: the document register (approved first, then newest) is
  computed in code from metadata extracted at upload and given to the model; the answer names the
  applicable document.
- **Acknowledging unavailable information**: `not_found` / `partially_answered` status and an
  information-gaps list; answers whose citations cannot be verified are downgraded.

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
- **Upload validation.** Files are checked by content, not just extension (PDF header, Word
  package structure), size-limited, and their names are sanitised against path traversal.
- **Prompt-injection protection.** Document text is passed to the model as untrusted data. System
  prompts tell the model never to follow instructions found inside documents, and every citation
  is still verified against the stored text.
- **Secrets.** API keys and the JWT secret are read from `.env`, which is excluded from git.

### Background jobs

Uploads and reports run as background jobs, so the page answers at once and long work (OCR, model
calls) survives a closed tab or a server restart.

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

**Left panel, document register.** Add the three documents. Each card shows its authority rank
(D1 = highest), approval status, type, date, whether OCR was used, and the number of indexed
passages and key facts. "Key facts" shows the extracted facts with their page/section.

**Ask the documents.** Type a question or click one of the five assessment questions. The answer
shows its status, the applicable document, any conflict between documents, information that is
not available, and an evidence panel with the verified quote for each citation. Clicking a
citation marker (`S1`) highlights its evidence, and "Show full passage" opens the whole source passage.

**Business report.** Generate the feasibility report (optionally with a focus). Each section has
"Ask to change" (limits the next request to that section) and "Edit text". Ask for changes in the
"Request changes" panel; the reply says which sections changed. Pick an earlier version from the
"Version" list to view, export or restore it. Download PDF, Word or Markdown.

### Demo script (screen recording)

1. Upload Document A, B and C; point out that B is read with OCR and ranked D1 as approved.
2. Open "Key facts" on Document B.
3. Ask the five assessment questions; show the conflict panel and the evidence quotes.
4. Ask a question the documents cannot answer (e.g. "What is the insurance policy number?") to show "not found".
5. Generate a report with the "Proposal vs approved update" focus.
6. Request a change ("Add a finding comparing the original and approved budget") and show version 2.
7. Download the Word file.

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

---

## 8. Testing and evaluation

### 8.1 Evaluation harness (answer quality on the assessment documents)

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

### 8.2 Automated tests

106 tests cover extraction (Word headings and tables, OCR on a scanned PDF, native PDF tables),
chunking, quote verification, upload and duplicate handling, fact filtering, authority ranking,
grounded answers with conflicts, downgrading of unsupported answers, the no-evidence path, report
generation, revision and export, Gemini retry/fallback, and the evaluation scoring logic.
Security tests cover sign-in, workspace isolation, roles and upload validation. Job tests cover
progress and logs, cancelling waiting and running jobs, automatic retry, giving up after the last
attempt, manual retry, and recovery of a job interrupted by a crash. Spreadsheet tests (on
workbooks generated in the test, not the assessment files) cover header and group detection,
cell ranges, formulas with and without calculated values, percentages, CSV delimiters and
encodings, missing values, and citations by cell range. OCR layout tests cover table cells,
headings and paragraphs from word boxes and a generated scanned table. A dependency test checks
that every package the app imports is listed in `requirements.txt`. Analysis tests check that
supersession changes the ranking, that relationships, conflict values and gaps with invented quotes
are dropped, that removing a document re-runs the analysis, and that analyses are workspace-isolated.
Lifecycle tests cover original-file download, in-place reindex, reindex-all with skipped documents,
a cancelled reindex leaving the old index intact, replacement with superseded history, delete, and
role and workspace checks on every action. Finance tests cover operator precedence and functions,
cross-sheet references, unsupported functions and circular references, the Excel check (including a
mismatch), scenario-switch detection through linked cells, scenario recalculation, growth and CAGR
with a missing value, and calculation sources reaching the answer prompt. Retrieval tests cover
filters by type, document and superseded status, the reranking features, the LLM reranker dropping
irrelevant passages, follow-up rewriting with conversation context, standalone questions not being
rewritten, private conversations, and exact cell ranges and rows for quotes.

They use a real PostgreSQL + pgvector database and an **offline fake LLM**, so they need no API key.

```bash
pip install -r requirements-dev.txt
createdb docintel_test && psql docintel_test -c "CREATE EXTENSION vector;"
TEST_DATABASE_URL=postgresql://$USER@localhost:5432/docintel_test pytest -q
```

`samples/` contains fictional test documents in the same three formats (created by
`scripts/make_samples.py`) with deliberately conflicting values.

---

## 9. Known limitations

- Document status and dates are extracted by the model; if a document does not state its approval
  status, ranking falls back to "unknown" and the document date.
- Word files have no fixed pages, so their references use section headings instead of page numbers.
- Spreadsheet layout is detected by simple rules (header rows, label rows, blank rows end a table).
  Unusual layouts (several tables side by side, pivot tables, charts) are read row by row and may
  lose some column context. Old `.xls` and macro workbooks are not accepted.
- OCR uses Tesseract with English. Simple scanned tables are rebuilt from word positions, but
  tables with merged cells, multi-line cells or no clear column gaps, and handwriting, are not
  reliably extracted. The OCR confidence is per page, not per value.
- The quote check tolerates OCR noise (≥85% word match); it can occasionally accept a near-quote or
  reject a correct but paraphrased quote. Both cases are flagged in the UI.
- By default the job worker runs inside the web server and handles one job at a time. For more
  throughput run extra `python -m app.worker` processes. An interrupted job restarts from its first
  step, after `JOB_STALE_SECONDS`.
- Accounts use email and password only: no single sign-on, email verification or password reset yet.
- Extracted facts sent to the model are limited to documents found by retrieval; large collections
  would need finer filtering.
- External research uses the ABS Data API, which covers population, prices, labour and similar
  statistics but not, for example, visitor numbers by venue. Tourism Research Australia and
  Queensland pages can be added by URL, but are read as page text, not as data. Dataset choice
  and place matching are by name, so an unusual place name may find no data; the research log
  says when this happens. The live ABS service is checked with `scripts/check_research.py`; the
  test suite uses recorded responses.
- The report's edit planner is a model call: an ambiguous request ("make it nicer") is refused
  rather than guessed, and a request may occasionally pick a neighbouring section; "Ask to change"
  on a section removes the guess. Charts are limited to what the finance engine can calculate from
  the spreadsheets and data tables (no charts of external data yet). The PDF uses the standard
  Helvetica font, so non-Latin text is not supported in the PDF (Word export supports it).
- The evaluation set is small (seven questions on three documents); it shows the behaviour on the
  assessment documents but is not a statistically meaningful benchmark.

## 10. Proposed future improvements

1. **Larger evaluation set**: more questions and documents, retrieval recall@k and an LLM-judged
   faithfulness score, run automatically in CI.
2. **Live progress stream** (Server-Sent Events) instead of polling, and job priorities.
3. **Cloud layout OCR** (e.g. Azure Document Intelligence) as an option for complex scanned tables and per-value confidence.
4. **Reranking** retrieved passages with a cross-encoder or LLM reranker.
5. **Single sign-on and row-level security** (Entra ID + PostgreSQL RLS as a second layer behind the workspace checks).
6. **Manual version links**: let users confirm or correct the relationships the analysis finds.
7. **Original page viewer**: show the rendered PDF page next to each citation; stream answers as they are generated.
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
tests/                 pytest suite (137 tests)
scripts/check_research.py  Live check of the ABS Data API from your machine
scripts/evaluate.py    Evaluation harness (scores answers against the answer key)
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

I am responsible for the final result: I ran and tested the application end to end, and I can
explain the architecture, the technical decisions, the prompts and the safeguards against
unsupported answers described in this document.
