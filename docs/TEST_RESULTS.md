# Automated test results

Run on 22 December 2026 10:39 · Python 3.14.5 · Darwin arm64 · 41 s

**139 passed, 0 failed, 0 skipped** of 139 tests — all tests pass.

The tests run against a real PostgreSQL + pgvector database with an **offline fake language model** (no API key, no cost), so the results do not depend on Gemini. The fake model returns fixed responses, including deliberately invented quotes and charts, to prove that the verification code removes them. Answer quality with the real model is measured separately by the evaluation harness (`scripts/evaluate.py`, README Section 8.1b).

## By testing area

| Area | Tests | Passed | Failed |
|---|---|---|---|
| OCR and document ingestion | 29 | 29 | 0 |
| Retrieval and citation accuracy | 19 | 19 | 0 |
| Conflicting document resolution | 14 | 14 | 0 |
| Financial calculations | 31 | 31 | 0 |
| Missing information | 8 | 8 | 0 |
| Workspace isolation and security | 16 | 16 | 0 |
| Error handling and recovery | 29 | 29 | 0 |
| Report generation and editing | 22 | 22 | 0 |
| External research and agents | 17 | 17 | 0 |
| Suggested questions and evaluation | 19 | 19 | 0 |

A test appears under every area it covers, so the area counts add up to more than the total.

### OCR and document ingestion

- ✅ `test_analysis` · analysis runs after uploads and drops unverified evidence
- ✅ `test_api` · duplicate and invalid uploads
- ✅ `test_api` · upload stores documents chunks and verified facts
- ✅ `test_jobs` · duplicate upload is refused while queued
- ✅ `test_jobs` · upload runs in background with progress and log
- ✅ `test_ocr_layout` · a single wide row is not a table
- ✅ `test_ocr_layout` · columns split by tesseract into separate blocks still form rows
- ✅ `test_ocr_layout` · scanned table keeps its columns
- ✅ `test_ocr_layout` · table cells headings and paragraphs from word boxes
- ✅ `test_processing` · chunks respect headings size and pages
- ✅ `test_processing` · docx extracts headings and tables
- ✅ `test_processing` · native pdf keeps table rows
- ✅ `test_processing` · normalise text fixes hyphenation and spacing
- ✅ `test_processing` · quote verification
- ✅ `test_processing` · scanned pdf is read with ocr
- ✅ `test_processing` · unsupported and broken files
- ✅ `test_security` · upload validation rejects bad files (empty.pdf--400)
- ✅ `test_security` · upload validation rejects bad files (fake.docx-%PDF-1.4 renamed-415)
- ✅ `test_security` · upload validation rejects bad files (fake.pdf-<html>not a pdf</html>-415)
- ✅ `test_security` · upload validation rejects bad files (script.exe-MZ\x90\x00-415)
- ✅ `test_tabular` · chunks carry merged cell ranges
- ✅ `test_tabular` · csv delimiter and encoding are detected
- ✅ `test_tabular` · csv needs data rows
- ✅ `test_tabular` · csv rows missing values and constant columns
- ✅ `test_tabular` · number helpers
- ✅ `test_tabular` · spreadsheet upload is cited by cell range
- ✅ `test_tabular` · validation of spreadsheets
- ✅ `test_tabular` · xlsx formula without cached value is reported not guessed
- ✅ `test_tabular` · xlsx rows keep headers ranges and formulas

### Retrieval and citation accuracy

- ✅ `test_analysis` · analysis runs after uploads and drops unverified evidence
- ✅ `test_api` · answer has verified citations and conflict
- ✅ `test_api` · upload stores documents chunks and verified facts
- ✅ `test_evaluate` · unverified citation fails grounding
- ✅ `test_finance` · answer citing a calculation source is verified
- ✅ `test_processing` · quote verification
- ✅ `test_rag` · conversations are private
- ✅ `test_rag` · filters by type document and superseded
- ✅ `test_rag` · follow up questions use the conversation
- ✅ `test_rag` · heuristic reranking features
- ✅ `test_rag` · llm reranker drops irrelevant passages
- ✅ `test_rag` · precise reference of a quote
- ✅ `test_rag` · standalone questions are not rewritten
- ✅ `test_research` · research run finds verifies and stays separate
- ✅ `test_security` · passwords are hashed and verified
- ✅ `test_suggestions` · reworded calculation quotes
- ✅ `test_suggestions` · suggestions follow the documents
- ✅ `test_tabular` · chunks carry merged cell ranges
- ✅ `test_tabular` · spreadsheet upload is cited by cell range

### Conflicting document resolution

- ✅ `test_analysis` · analysis is isolated
- ✅ `test_analysis` · analysis runs after uploads and drops unverified evidence
- ✅ `test_analysis` · deleting a document queues a new analysis
- ✅ `test_analysis` · only one analysis waits at a time
- ✅ `test_analysis` · superseded document ranks last and is marked
- ✅ `test_api` · answer has verified citations and conflict
- ✅ `test_api` · register ranks approved document first
- ✅ `test_evaluate` · wrong value and missing conflict fail
- ✅ `test_lifecycle` · replace keeps old version as superseded history
- ✅ `test_rag` · filters by type document and superseded
- ✅ `test_rag` · heuristic reranking features
- ✅ `test_rag` · llm reranker drops irrelevant passages
- ✅ `test_reports` · unclear request fails without a new version
- ✅ `test_reports` · versions manual edit and restore

### Financial calculations

- ✅ `test_evaluate` · feasibility checks file names calculations and inventions
- ✅ `test_finance` · answer citing a calculation source is verified
- ✅ `test_finance` · check against excel and find scenarios
- ✅ `test_finance` · cross sheet references and blanks
- ✅ `test_finance` · errors are reported not guessed
- ✅ `test_finance` · finance api and calculation sources in answers
- ✅ `test_finance` · formulas (="a"&"b"-ab)
- ✅ `test_finance` · formulas (=$A$1+A2-3)
- ✅ `test_finance` · formulas (=(1+2)*3-9)
- ✅ `test_finance` · formulas (=-2^2-4)
- ✅ `test_finance` · formulas (=1+2*3-7)
- ✅ `test_finance` · formulas (=10/4-2.5)
- ✅ `test_finance` · formulas (=2^3^2-512)
- ✅ `test_finance` · formulas (=50%-0.5)
- ✅ `test_finance` · formulas (=AVERAGE(A1:A3)-2)
- ✅ `test_finance` · formulas (=CHOOSE(2, 10, 20, 30)-20)
- ✅ `test_finance` · formulas (=COUNT(A1:A4)-3)
- ✅ `test_finance` · formulas (=IF(A1>0, "yes", "no")-yes)
- ✅ `test_finance` · formulas (=IFERROR(1/0, -1)--1)
- ✅ `test_finance` · formulas (=MAX(A1:A3)-MIN(A1:A3)-2)
- ✅ `test_finance` · formulas (=ROUND(2.345, 2)-2.35)
- ✅ `test_finance` · formulas (=SUM(A1:A3)-6)
- ✅ `test_finance` · formulas (=SUMPRODUCT(A1:A3, A1:A3)-14)
- ✅ `test_finance` · growth and cagr with a missing value
- ✅ `test_finance` · mismatch with excel is reported
- ✅ `test_finance` · scenarios are recalculated
- ✅ `test_reports` · charts and tables come from the finance engine
- ✅ `test_reports` · visuals once and totals only for additive rows
- ✅ `test_suggestions` · reworded calculation quotes
- ✅ `test_tabular` · xlsx formula without cached value is reported not guessed
- ✅ `test_tabular` · xlsx rows keep headers ranges and formulas

### Missing information

- ✅ `test_api` · unsupported answer is downgraded
- ✅ `test_evaluate` · missing project manager must be reported as unavailable
- ✅ `test_evaluate` · wrong value and missing conflict fail
- ✅ `test_finance` · cross sheet references and blanks
- ✅ `test_finance` · growth and cagr with a missing value
- ✅ `test_processing` · unsupported and broken files
- ✅ `test_research` · analysis sources for gap questions
- ✅ `test_tabular` · csv rows missing values and constant columns

### Workspace isolation and security

- ✅ `test_jobs` · jobs are isolated and need editor role (cancel)
- ✅ `test_jobs` · jobs are isolated and need editor role (retry)
- ✅ `test_reports` · report permissions and isolation
- ✅ `test_research` · research permissions and isolation
- ✅ `test_security` · file names are sanitised
- ✅ `test_security` · login and duplicate registration
- ✅ `test_security` · passwords are hashed and verified
- ✅ `test_security` · reports are isolated
- ✅ `test_security` · requests without a valid session are rejected
- ✅ `test_security` · roles limit what members can do
- ✅ `test_security` · same file can live in two workspaces
- ✅ `test_security` · upload validation rejects bad files (empty.pdf--400)
- ✅ `test_security` · upload validation rejects bad files (fake.docx-%PDF-1.4 renamed-415)
- ✅ `test_security` · upload validation rejects bad files (fake.pdf-<html>not a pdf</html>-415)
- ✅ `test_security` · upload validation rejects bad files (script.exe-MZ\x90\x00-415)
- ✅ `test_security` · workspaces are isolated

### Error handling and recovery

- ✅ `test_evaluate` · unverified citation fails grounding
- ✅ `test_evaluate` · wrong value and missing conflict fail
- ✅ `test_finance` · errors are reported not guessed
- ✅ `test_finance` · formulas (=IFERROR(1/0, -1)--1)
- ✅ `test_jobs` · cancel queued job
- ✅ `test_jobs` · cancel running job saves nothing
- ✅ `test_jobs` · duplicate upload is refused while queued
- ✅ `test_jobs` · fresh running job is not recovered
- ✅ `test_jobs` · gives up after max attempts
- ✅ `test_jobs` · interrupted job is recovered
- ✅ `test_jobs` · jobs are isolated and need editor role (cancel)
- ✅ `test_jobs` · jobs are isolated and need editor role (retry)
- ✅ `test_jobs` · permanent error fails at once and manual retry works
- ✅ `test_jobs` · report runs as job
- ✅ `test_jobs` · temporary error is retried automatically
- ✅ `test_jobs` · upload runs in background with progress and log
- ✅ `test_lifecycle` · cancelled reindex keeps the previous index
- ✅ `test_lifecycle` · delete removes everything
- ✅ `test_lifecycle` · lifecycle actions need editor and same workspace
- ✅ `test_lifecycle` · original file is kept and downloadable
- ✅ `test_lifecycle` · reindex all skips documents without original
- ✅ `test_lifecycle` · reindex rebuilds in place and keeps the id
- ✅ `test_lifecycle` · replace keeps old version as superseded history
- ✅ `test_llm` · permanent error is not retried
- ✅ `test_llm` · retries then falls back on overload
- ✅ `test_llm` · unknown model skips to fallback
- ✅ `test_reports` · unclear request fails without a new version
- ✅ `test_requirements` · imports are in requirements
- ✅ `test_research` · abs no results is empty not an error

### Report generation and editing

- ✅ `test_api` · report needs documents
- ✅ `test_evaluate` · missing project manager must be reported as unavailable
- ✅ `test_finance` · errors are reported not guessed
- ✅ `test_finance` · mismatch with excel is reported
- ✅ `test_jobs` · jobs are isolated and need editor role (cancel)
- ✅ `test_jobs` · jobs are isolated and need editor role (retry)
- ✅ `test_jobs` · report runs as job
- ✅ `test_lifecycle` · lifecycle actions need editor and same workspace
- ✅ `test_lifecycle` · replace keeps old version as superseded history
- ✅ `test_reports` · charts and tables come from the finance engine
- ✅ `test_reports` · edit changes only the requested section
- ✅ `test_reports` · edit never changes visuals of other sections
- ✅ `test_reports` · edit targets a named section and keeps its charts
- ✅ `test_reports` · exports
- ✅ `test_reports` · pool merge keeps ids
- ✅ `test_reports` · report has every required section
- ✅ `test_reports` · report permissions and isolation
- ✅ `test_reports` · unclear request fails without a new version
- ✅ `test_reports` · versions manual edit and restore
- ✅ `test_reports` · visuals once and totals only for additive rows
- ✅ `test_security` · reports are isolated
- ✅ `test_tabular` · xlsx formula without cached value is reported not guessed

### External research and agents

- ✅ `test_research` · abs no results is empty not an error
- ✅ `test_research` · abs parsing and key building
- ✅ `test_research` · analysis sources for gap questions
- ✅ `test_research` · external question without research says so
- ✅ `test_research` · manual web source
- ✅ `test_research` · model routing
- ✅ `test_research` · only allowed https domains are fetched (http://www.abs.gov.au/x-https)
- ✅ `test_research` · only allowed https domains are fetched (https://10.0.0.5/-IP addresses)
- ✅ `test_research` · only allowed https domains are fetched (https://127.0.0.1/admin-Local addresses|IP addresses)
- ✅ `test_research` · only allowed https domains are fetched (https://abs.gov.au.evil.com/-not on the list)
- ✅ `test_research` · only allowed https domains are fetched (https://evil.example.com/-not on the list)
- ✅ `test_research` · only allowed https domains are fetched (https://localhost:8000/api-Local)
- ✅ `test_research` · question routing
- ✅ `test_research` · redirects are checked and html is cleaned
- ✅ `test_research` · research permissions and isolation
- ✅ `test_research` · research run finds verifies and stays separate
- ✅ `test_research` · web search is off by default

### Suggested questions and evaluation

- ✅ `test_api` · answer has verified citations and conflict
- ✅ `test_api` · ask with no documents
- ✅ `test_api` · delete document cascades
- ✅ `test_api` · duplicate and invalid uploads
- ✅ `test_api` · question without evidence skips the llm
- ✅ `test_api` · register ranks approved document first
- ✅ `test_api` · report needs documents
- ✅ `test_api` · unsupported answer is downgraded
- ✅ `test_api` · upload stores documents chunks and verified facts
- ✅ `test_evaluate` · feasibility cases file is valid
- ✅ `test_evaluate` · feasibility checks file names calculations and inventions
- ✅ `test_evaluate` · good budget answer passes
- ✅ `test_evaluate` · missing project manager must be reported as unavailable
- ✅ `test_evaluate` · unverified citation fails grounding
- ✅ `test_evaluate` · wrong value and missing conflict fail
- ✅ `test_suggestions` · no documents no suggestions
- ✅ `test_suggestions` · reworded calculation quotes
- ✅ `test_suggestions` · suggestions follow the documents
- ✅ `test_suggestions` · text tables have a cell per column

