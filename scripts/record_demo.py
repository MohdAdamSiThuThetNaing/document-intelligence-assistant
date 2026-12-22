"""Record the demonstration video by driving the running application in a browser.

The script signs up a fresh demo account, uploads the documents, walks through every
part of the application (document register, analysis, questions, financials, research,
report generation and editing, exports) and records the browser window. On-screen
captions explain each step and a visible pointer shows what is clicked. Long waits
(document processing, research, report generation) are sped up in the final video.

Nothing in the application is scripted: the answers, analysis, research and report are
produced live by the running server from the uploaded documents, exactly as a user
would see them.

Requirements (once):
    pip install playwright && python -m playwright install chromium
    brew install ffmpeg            # macOS; needed for the MP4 and the speed-ups

Usage:
    # start the application first (uvicorn app.main:app), then:
    python scripts/record_demo.py --docs ~/Downloads/precinct_documents

    # optional: show a revised document being uploaded as a new version
    python scripts/record_demo.py --docs ~/Downloads/precinct_documents \
        --revised ~/Downloads/04_Financial_Feasibility_Model_v2.xlsx --replace-match "financial"

Output (in recordings/ by default):
    demo.mp4        the finished video, 1920x1080
    demo.srt        the captions with their times in demo.mp4 (read them as narration
                    if you add a voice-over afterwards)
    raw.webm        the unedited recording
    Feasibility_Assessment_*.pdf / .docx   the reports downloaded during the demo
"""

from __future__ import annotations

import argparse
import base64
import html
import re
import secrets
import shutil
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
ACCEPTED = {".pdf", ".docx", ".xlsx", ".csv"}
W, H = 1600, 900

# Injected into every page: caption bar, pointer and full-screen cards. Pointer events
# pass through, so nothing here changes how the application behaves.
OVERLAY_JS = """
(() => {
  if (window.__demo) return;
  const css = `
    #demo-caption{position:fixed;left:50%;bottom:28px;transform:translateX(-50%);max-width:1100px;
      background:rgba(15,23,42,.92);color:#fff;font:500 20px/1.45 'IBM Plex Sans',system-ui,sans-serif;
      padding:14px 26px;border-radius:12px;z-index:2147483646;pointer-events:none;opacity:0;
      transition:opacity .35s;box-shadow:0 12px 40px rgba(0,0,0,.35)}
    #demo-caption b{color:#7dd3fc;font-weight:600;margin-right:10px}
    #demo-cursor{position:fixed;left:0;top:0;width:22px;height:22px;margin:-11px 0 0 -11px;border-radius:50%;
      background:rgba(56,189,248,.35);border:2px solid #0284c7;z-index:2147483647;pointer-events:none;
      transition:left .6s ease,top .6s ease,transform .15s}
    #demo-cursor.down{transform:scale(.7);background:rgba(2,132,199,.6)}
    #demo-card{position:fixed;inset:0;z-index:2147483645;background:#0f172a;color:#e2e8f0;display:flex;
      flex-direction:column;align-items:center;justify-content:center;gap:22px;padding:48px;
      font-family:'IBM Plex Sans',system-ui,sans-serif;opacity:0;transition:opacity .4s;pointer-events:none}
    #demo-card h1{font-size:44px;line-height:1.15;margin:0;text-align:center;color:#fff;max-width:1200px}
    #demo-card p{font-size:22px;margin:0;color:#94a3b8;text-align:center}
    #demo-card img{max-width:100%;max-height:690px;background:#fff;border-radius:10px;padding:12px}
    #demo-card pre{background:#111827;color:#d1fae5;font:15px/1.5 ui-monospace,Menlo,monospace;padding:22px 28px;
      border-radius:10px;max-height:640px;overflow:hidden;white-space:pre-wrap;max-width:1300px;margin:0}`;
  const add = () => {
    if (document.getElementById('demo-caption')) return;
    const s = document.createElement('style'); s.textContent = css; document.head.appendChild(s);
    for (const id of ['demo-caption', 'demo-cursor', 'demo-card']) {
      const d = document.createElement('div'); d.id = id; document.body.appendChild(d);
    }
    document.getElementById('demo-cursor').style.left = '50%';
    document.getElementById('demo-cursor').style.top = '50%';
  };
  window.__demo = {
    add,
    caption(label, text) {
      add(); const c = document.getElementById('demo-caption');
      if (!text) { c.style.opacity = 0; return; }
      c.innerHTML = (label ? `<b>${label}</b>` : '') + text; c.style.opacity = 1;
    },
    move(x, y) { add(); const p = document.getElementById('demo-cursor'); p.style.left = x + 'px'; p.style.top = y + 'px'; },
    press(on) { document.getElementById('demo-cursor').classList.toggle('down', on); },
    card(inner) {
      add(); const c = document.getElementById('demo-card');
      if (!inner) { c.style.opacity = 0; return; }
      c.innerHTML = inner; c.style.opacity = 1;
    },
  };
  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', add); else add();
})();
"""


class Demo:
    def __init__(self, page, out: Path, fast: float):
        self.page = page
        self.out = out
        self.fast = fast
        self.t0 = time.monotonic()
        self.captions: list[tuple[float, float, str]] = []
        self.speedups: list[tuple[float, float]] = []
        self._open: tuple[float, str] | None = None

    # ------------------------------------------------------------------ timeline
    def now(self) -> float:
        return time.monotonic() - self.t0

    def pause(self, seconds: float):
        self.page.wait_for_timeout(int(seconds * 1000))

    def caption(self, label: str, text: str, hold: float = 0.0):
        """Show a caption; it stays until the next caption replaces it."""
        self._close_caption()
        self.page.evaluate("([l, t]) => window.__demo.caption(l, t)", [html.escape(label), html.escape(text)])
        self._open = (self.now(), f"{label}: {text}" if label else text)
        if hold:
            self.pause(hold)

    def _close_caption(self):
        if self._open:
            start, text = self._open
            self.captions.append((start, self.now(), text))
            self._open = None

    def card(self, inner_html: str | None, hold: float = 0.0):
        self.page.evaluate("(h) => window.__demo.card(h)", inner_html or "")
        if hold:
            self.pause(hold)

    def wait(self, js: str, what: str, timeout_s: int = 1200, arg=None):
        """Wait for a condition; the waiting time is sped up in the final video."""
        start = self.now()
        try:
            self.page.wait_for_function(js, arg=arg, timeout=timeout_s * 1000, polling=1000)
        except Exception as exc:  # noqa: BLE001 - report which step timed out, then stop
            raise SystemExit(f"Timed out waiting for: {what} ({exc.__class__.__name__}). "
                             "Check the Processing panel and the server log.") from exc
        end = self.now()
        if end - start > 6:  # keep the first and last two seconds at normal speed
            self.speedups.append((start + 2, end - 2))

    # ------------------------------------------------------------------ pointer
    def point(self, locator, click: bool = True):
        locator.scroll_into_view_if_needed()
        box = locator.bounding_box()
        if box:
            self.page.evaluate("([x, y]) => window.__demo.move(x, y)", [box["x"] + box["width"] / 2, box["y"] + box["height"] / 2])
            self.pause(0.75)
        if click:
            self.page.evaluate("() => window.__demo.press(true)")
            locator.click()
            self.page.evaluate("() => window.__demo.press(false)")
            self.pause(0.4)

    def type(self, locator, text: str):
        self.point(locator)
        locator.fill("")
        locator.press_sequentially(text, delay=45)
        self.pause(0.4)

    def scroll(self, selector: str, steps: int = 4, by: int = 380, gap: float = 1.6):
        """Scroll an element (or the window) slowly so the viewer can read it."""
        for _ in range(steps):
            self.page.evaluate("""([sel, by]) => {
                const el = sel ? document.querySelector(sel) : null;
                const box = el && el.scrollHeight > el.clientHeight + 4 ? el : (el?.closest('.workspace') || document.scrollingElement);
                box.scrollBy({ top: by, behavior: 'smooth' });
            }""", [selector, by])
            self.pause(gap)

    def top(self, selector: str = ".workspace"):
        self.page.evaluate("""(sel) => { for (const el of [document.querySelector(sel), document.scrollingElement]) if (el) el.scrollTo({top: 0}); }""", selector)
        self.pause(0.5)

    # ------------------------------------------------------------------ output
    def finish(self) -> list[tuple[float, float, str]]:
        self._close_caption()
        return self.captions


def no_active_jobs_js() -> str:
    return """() => !document.querySelector('#jobs .job-queued, #jobs .job-running')"""


def run(args) -> Path:
    from playwright.sync_api import sync_playwright

    docs = sorted(p for p in Path(args.docs).expanduser().iterdir() if p.suffix.lower() in ACCEPTED)
    if not docs:
        raise SystemExit(f"No PDF, DOCX, XLSX or CSV files in {args.docs}")
    out = Path(args.out).expanduser()
    out.mkdir(parents=True, exist_ok=True)
    arch = ROOT / "docs" / "architecture.png"
    tests = ROOT / "docs" / "TEST_RESULTS.md"

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=not args.show)
        context = browser.new_context(viewport={"width": W, "height": H}, accept_downloads=True,
                                      record_video_dir=str(out / "_video"), record_video_size={"width": W, "height": H},
                                      device_scale_factor=1)
        context.add_init_script(OVERLAY_JS)
        page = context.new_page()
        demo = Demo(page, out, args.fast)
        page.goto(args.url, wait_until="networkidle")
        page.evaluate("() => window.__demo.add()")

        # 0. Title -------------------------------------------------------------------------
        demo.card(f"""<h1>AI Research, Document Intelligence and<br>Report Generation Platform</h1>
            <p>{html.escape(args.author)}</p><p>Regional Sports and Visitor Precinct (fictional documents)</p>""", hold=4)

        # 1. Architecture ----------------------------------------------------------------
        if arch.exists():
            img = base64.b64encode(arch.read_bytes()).decode()
            demo.card(f'<img src="data:image/png;base64,{img}" alt="Architecture">')
            demo.caption("Architecture", "Every request passes the security layer: sign-in, workspace isolation and role checks.", hold=6)
            demo.caption("Architecture", "A router picks the evidence each question needs: documents, calculations, analysis or external research.", hold=6)
            demo.caption("Architecture", "Long tasks run as background jobs in PostgreSQL, with progress, retry, cancel and recovery.", hold=6)
            demo.caption("Architecture", "Model routing uses a fast, standard or reasoning model per task. One PostgreSQL + pgvector database stores everything.", hold=7)
        demo.card(None, hold=0.6)

        # 2. Sign up and upload ----------------------------------------------------------
        demo.caption("Sign in", "A new account gets its own private workspace. Data never crosses workspaces.")
        demo.point(page.locator("#auth-tab-register"))
        demo.type(page.locator("#register-name"), "Demo Reviewer")
        email = f"demo-{int(time.time())}@example.com"
        demo.type(page.locator("#register-email"), email)
        page.locator("#register-password").fill(secrets.token_urlsafe(12))  # throwaway local demo account
        demo.point(page.locator("#register-form button[type=submit]"))
        page.wait_for_selector("#app:not([hidden])", timeout=30000)
        page.evaluate("() => window.__demo.add()")
        demo.pause(1.5)

        demo.caption("Upload", f"Uploading all {len(docs)} project documents: Word, PDF (one scanned), Excel and CSV.")
        demo.point(page.locator("#dropzone"), click=False)
        page.locator("#file-input").set_input_files([str(d) for d in docs])
        demo.pause(2.5)
        demo.caption("Processing", "Each file is a background job with progress, its current step and a log. OCR runs on the scanned approval.")
        demo.wait(f"""() => document.querySelectorAll('#documents .doc').length >= {len(docs)} &&
                      !document.querySelector('#jobs .job-queued, #jobs .job-running')""", "document processing")
        demo.pause(1.5)
        demo.caption("Register", "Documents are ranked by authority: the approved, most recent document is D1, superseded versions go last.", hold=5)
        demo.scroll(".register", steps=3, by=420, gap=2.2)
        demo.caption("Register", "Each card shows the type, approval status, OCR use, indexed passages and verified key facts.", hold=3)
        facts = page.locator("#documents [data-details]").first
        if facts.count():
            demo.point(facts)
            demo.pause(3.5)
            demo.point(facts)
        page.evaluate("() => document.querySelector('.register')?.scrollTo({top: 0, behavior: 'smooth'})")
        demo.pause(1)

        # 3. Document analysis -----------------------------------------------------------
        demo.caption("Analysis", "The analysis compares the documents: which version supersedes which, where they conflict, what is missing.")
        demo.point(page.locator("#tab-analysis"))
        demo.wait("""() => { const b = document.querySelector('#analysis-body');
                      return b && b.querySelector('.analysis-block') && !document.querySelector('#analysis-status .loading'); }""",
                  "document analysis")
        demo.pause(2)
        demo.caption("Analysis", "Every relationship, conflict and gap is backed by a quote that was checked against the document.")
        demo.scroll("#view-analysis", steps=4, by=400, gap=2.4)
        demo.top()

        # 4. Ask --------------------------------------------------------------------------
        demo.caption("Ask", "Suggested questions are built from this workspace's own content, not written in advance.")
        demo.point(page.locator("#tab-ask"))
        try:
            page.wait_for_selector("#ask-suggestions .suggestion", timeout=30000)
        except Exception:  # noqa: BLE001 - suggestions are optional; typed questions still work
            pass
        demo.pause(2.5)

        def ask_turn(question: str | None, pattern: str | None, caption: str, read: float = 7):
            before = page.locator("#answer .turn").count()
            demo.caption("Ask", caption)
            chosen = None
            if pattern:
                cands = page.locator("#ask-suggestions .suggestion").filter(has_text=re.compile(pattern, re.I))
                if cands.count():
                    chosen = cands.first
            if chosen is not None:
                demo.point(chosen)
            else:
                demo.type(page.locator("#question"), question or "")
                demo.point(page.locator("#ask-form button[type=submit]"))
            demo.wait(f"() => document.querySelectorAll('#answer .turn').length > {before} && !document.querySelector('#answer .loading')",
                      "an answer")
            demo.top()
            demo.pause(read)

        ask_turn("What is the approved project budget?", r"budget",
                 "Budget question: the answer names the governing document and flags the conflicting figure.")
        demo.caption("Evidence", "Every citation shows the document, page or section and a quote verified in code.")
        demo.scroll("#answer", steps=2, by=360, gap=2.5)
        demo.top()
        ask_turn("What is the operating surplus in each year under the downside scenario?", r"downside|surplus",
                 "Numbers come from the finance engine, cited with the exact cell range.")
        ask_turn("And in the upside case?", None,
                 "A follow-up keeps the conversation: the system knows what 'the upside case' refers to.")
        ask_turn("Who is the assigned project manager?", None,
                 "When the documents don't say, the answer is 'not available' instead of a guess.", read=6)

        # 5. Financials -------------------------------------------------------------------
        demo.caption("Financials", "The finance engine recalculates the workbook's own formulas in code and checks them against Excel.")
        demo.point(page.locator("#tab-finance"))
        demo.wait("() => document.querySelector('#finance-body .finance-card, #finance-body .empty')", "financial results", 120)
        demo.pause(3)
        demo.caption("Financials", "Each scenario is recalculated, and growth rates mark missing years instead of treating them as zero.")
        demo.scroll("#view-finance", steps=4, by=380, gap=2.4)
        demo.top()

        # 6. Research ---------------------------------------------------------------------
        demo.caption("Research", "The research agent plans questions, finds official ABS datasets and checks every quote in its findings.")
        demo.point(page.locator("#tab-research"))
        demo.pause(1.5)
        if not args.skip_research:
            demo.point(page.locator("#research-run"))
            demo.pause(2)
            demo.wait("""() => { if (document.querySelector('#research-status .loading')) return false;
                          const body = document.querySelector('#research-body'), st = document.querySelector('#research-status');
                          return !!(body?.querySelector('.analysis-block .prose') || /failed/i.test(st?.textContent || '')
                                    || /No verified findings/.test(body?.textContent || '')); }""", "research", 900)
        demo.pause(2)
        demo.caption("Research", "Findings are labelled External and kept separate from the fictional project documents.")
        demo.scroll("#view-research", steps=4, by=400, gap=2.4)
        demo.top()

        # 7. Optional: a revised document --------------------------------------------------
        if args.revised:
            demo.caption("New version", "A revised document is uploaded as a new version; the old one is kept as superseded history.")
            match = args.replace_match.lower()
            cards = page.locator("#documents .doc")
            target = None
            for i in range(cards.count()):
                if match in cards.nth(i).inner_text().lower():
                    target = cards.nth(i)
                    break
            if target is None:
                raise SystemExit(f"No document in the register matches --replace-match {args.replace_match!r}")
            with page.expect_file_chooser() as chooser:
                demo.point(target.locator("[data-replace]"))
            chooser.value.set_files(str(Path(args.revised).expanduser()))
            demo.pause(2)
            demo.wait(no_active_jobs_js(), "processing the revised document")
            demo.pause(3)

        # 8. Report -----------------------------------------------------------------------
        demo.caption("Report", "The feasibility report is written from the evidence: nine sections, charts and tables from the finance engine.")
        demo.point(page.locator("#tab-report"))
        demo.point(page.locator("#report-form button[type=submit]"))
        demo.wait("""() => !document.querySelector('#report').hidden && document.querySelector('#report-body')?.textContent.length > 500 &&
                      !document.querySelector('#report-status .loading')""", "report generation", 1800)
        demo.pause(2)
        demo.caption("Report", "Contents, executive summary, research, visitor history, financials, scenarios, risks, compliance, recommendations.")
        demo.scroll("#report-body", steps=5, by=520, gap=2.2)
        demo.caption("Report", "Every claim cites its source; charts and totals are calculated, not generated by the model.")
        demo.scroll("#report-body", steps=6, by=560, gap=2.0)
        demo.top("#report-body")

        demo.caption("Edit", "Changes are asked in plain language. Only the requested section is rewritten; the rest is kept.")
        versions_before = page.locator("#report-versions option").count()
        exec_summary = page.locator(".revise-suggestion", has_text="executive summary")
        if exec_summary.count():
            demo.point(exec_summary.first)
        else:
            demo.type(page.locator("#revise-input"), "Rewrite the executive summary for senior management")
        if page.locator("#revise-input").input_value().strip():
            demo.point(page.locator("#revise-form button[type=submit]"))
        demo.wait(f"""() => document.querySelectorAll('#report-versions option').length > {versions_before} &&
                      !document.querySelector('#report-chat .msg.assistant.loading')""", "the report edit", 900)
        demo.pause(2)
        demo.caption("Versions", "The reply says which section changed, and a new version is saved.", hold=5)
        if args.revised:
            before = page.locator("#report-versions option").count()
            demo.caption("Edit", "After the revised document, the financial analysis is updated from the latest spreadsheet.")
            upd = page.locator(".revise-suggestion", has_text="financial analysis")
            if upd.count():
                demo.point(upd.first)
            else:
                demo.type(page.locator("#revise-input"), "Update the financial analysis using the latest spreadsheet")
            if page.locator("#revise-input").input_value().strip():
                demo.point(page.locator("#revise-form button[type=submit]"))
            demo.wait(f"""() => document.querySelectorAll('#report-versions option').length > {before} &&
                          !document.querySelector('#report-chat .msg.assistant.loading')""", "the financial update", 900)
            demo.pause(4)
        sel = page.locator("#report-versions")
        demo.point(sel, click=False)
        values = [int(v) for v in sel.locator("option").evaluate_all("os => os.map(o => o.value)")]
        first, latest = (str(min(values)), str(max(values))) if values else (None, None)
        if first and latest and first != latest:
            demo.caption("Versions", "Any earlier version can be opened, exported or restored.")
            sel.select_option(first)
            demo.pause(4)
            sel.select_option(latest)
            demo.pause(2)

        demo.caption("Export", "Download the report as PDF or Word.")
        for fmt in ("pdf", "docx"):
            with page.expect_download(timeout=120000) as dl:
                demo.point(page.locator(f"#export-{fmt}"))
            d = dl.value
            d.save_as(out / d.suggested_filename)
            demo.pause(1.2)

        # 9. Tests and close --------------------------------------------------------------
        demo.caption("", "")
        if tests.exists():
            lines = tests.read_text(encoding="utf-8").splitlines()[:38]
            demo.card(f"<pre>{html.escape(chr(10).join(lines))}</pre>")
            demo.caption("Tests", "Automated tests run offline with no paid API calls: ingestion and OCR, citations, conflicts, finance, gaps, isolation, errors, reports.", hold=8)
        demo.card("""<h1>Thank you</h1><p>Source code, README, architecture, database schema, test results and the generated report are in the repository.</p>""")
        demo.caption("", "", hold=4)
        captions = demo.finish()

        video = page.video
        context.close()
        browser.close()
        raw = out / "raw.webm"
        shutil.move(video.path(), raw)
        shutil.rmtree(out / "_video", ignore_errors=True)

    return finish_video(raw, out, demo.speedups, captions, args.fast)


def finish_video(raw: Path, out: Path, speedups, captions, fast: float) -> Path:
    """Speed up the waiting segments, write demo.mp4 and demo.srt with matching times."""
    duration = probe_duration(raw)
    segments: list[tuple[float, float, float]] = []  # (start, end, factor)
    cur = 0.0
    for s, e in sorted(speedups):
        s, e = max(s, cur), min(e, duration)
        if e - s < 1:
            continue
        segments.append((cur, s, 1.0))
        segments.append((s, e, fast))
        cur = e
    segments.append((cur, duration, 1.0))
    segments = [g for g in segments if g[1] - g[0] > 0.05]

    def mapped(t: float) -> float:
        acc = 0.0
        for s, e, f in segments:
            if t <= s:
                break
            acc += (min(t, e) - s) / f
        return acc

    write_srt(out / "demo.srt", [(mapped(s), mapped(e), text) for s, e, text in captions if e - s > 0.3])

    if not shutil.which("ffmpeg"):
        print("ffmpeg not found: kept raw.webm without speed-ups. Install it (brew install ffmpeg) and run again.")
        return raw
    # Encode each segment on its own, then join them: this keeps memory use low on long recordings.
    tmp = out / "_parts"
    shutil.rmtree(tmp, ignore_errors=True)
    tmp.mkdir()
    names = []
    for i, (s, e, f) in enumerate(segments):
        part = tmp / f"{i:03}.mp4"
        subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-ss", f"{s:.3f}", "-to", f"{e:.3f}", "-i", str(raw),
                        "-vf", f"setpts=PTS/{f},scale=1920:1080,fps=30", "-an", "-c:v", "libx264", "-preset", "veryfast",
                        "-crf", "20", "-pix_fmt", "yuv420p", str(part)], check=True)
        names.append(f"file '{part.name}'")
    (tmp / "list.txt").write_text("\n".join(names) + "\n", encoding="utf-8")
    mp4 = out / "demo.mp4"
    subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-f", "concat", "-safe", "0", "-i", str(tmp / "list.txt"),
                    "-c", "copy", "-movflags", "+faststart", str(mp4)], check=True)
    shutil.rmtree(tmp, ignore_errors=True)
    return mp4


def probe_duration(path: Path) -> float:
    if shutil.which("ffprobe"):
        r = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", str(path)],
                           capture_output=True, text=True)
        try:
            return float(r.stdout.strip())
        except ValueError:
            pass
    return 10 ** 6


def write_srt(path: Path, items):
    def ts(t):
        ms = int(round(t * 1000))
        return f"{ms // 3600000:02}:{ms // 60000 % 60:02}:{ms // 1000 % 60:02},{ms % 1000:03}"
    path.write_text("\n".join(f"{i}\n{ts(s)} --> {ts(e)}\n{text}\n" for i, (s, e, text) in enumerate(items, 1)), encoding="utf-8")


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--docs", required=True, help="folder with the project documents to upload")
    ap.add_argument("--url", default="http://localhost:8000", help="address of the running application")
    ap.add_argument("--out", default=str(ROOT / "recordings"), help="output folder")
    ap.add_argument("--author", default="Si Thu Thet Naing (Adam)")
    ap.add_argument("--revised", help="optional revised document to upload as a new version during the demo")
    ap.add_argument("--replace-match", default="financial", help="text that identifies the document --revised replaces")
    ap.add_argument("--skip-research", action="store_true", help="show the Research tab without starting a run")
    ap.add_argument("--fast", type=float, default=12.0, help="speed-up factor for waiting time (default 12x)")
    ap.add_argument("--show", action="store_true", help="show the browser window while recording")
    args = ap.parse_args()
    result = run(args)
    print(f"Video: {result}\nCaptions: {Path(args.out).expanduser() / 'demo.srt'}")


if __name__ == "__main__":
    sys.exit(main())
