import argparse
import json
import os
import signal
import subprocess
import sys
import threading
from http.server import HTTPServer, BaseHTTPRequestHandler
from http.server import ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse, parse_qs
import html
import hmac
import re

HERE = Path(__file__).resolve().parent

# Ensure kb_query.py is discoverable
sys.path.insert(0, str(HERE))


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="KB Search Demo HTTP Server")
    parser.add_argument("--port", type=int, default=8787,
                        help="Port to bind the server to; 0 picks a free one.")
    parser.add_argument("--kb-root", help="absolute index directory (overrides KB_ROOT, "
                        "required for POST /api/index)")
    parser.add_argument("--auth-stdin", action="store_true",
                        help="read one per-launch API credential from a private stdin pipe "
                        "before listening (required; see docs/local-api.md)")
    return parser


if __name__ == "__main__":
    import kb_runtime

    _cli_args = kb_runtime.parse_cli_args(_parser())

import kb_common as K  # noqa: E402
import kb_readiness  # noqa: E402

LOCAL_HOSTS = {"127.0.0.1", "localhost"}
MAX_BODY = 64 * 1024
MAX_QUERY_CHARS = 500  # the app repeats it as APIClient.maxQueryLength


def read_session_token(stream) -> str:
    """The native parent supplies 32 random bytes as one 64-character hex line.

    No fallback, file, argument, URL or environment credential is accepted.
    Invalid input is never included in diagnostics.
    """
    if stream.isatty():
        raise ValueError("API startup requires a private stdin pipe")
    # The parent closes its writer before launching us. Requiring EOF also
    # rejects extra lines/bytes instead of silently accepting a prefix.
    line = stream.read(66)
    if not re.fullmatch(r"[0-9a-f]{64}\n", line):
        raise ValueError("API startup requires one 64-character hex credential line")
    return line[:-1]


def _first_line(e: BaseException) -> str:
    text = str(e).strip()
    return (text.splitlines()[0] if text else type(e).__name__)[:200]


# Searches run in this process: a `kb_query.py` child per request re-imported
# sentence_transformers (~11 s) and reloaded the embedder and the reranker, so
# every search took 24-45 s; here the models load once and a search takes ~3 s.
# One at a time: ThreadingHTTPServer runs handlers concurrently, and two
# queries must not drive the torch models at once.
SEARCH_LOCK = threading.Lock()


def run_kb_query(q: str, k: int, *, where: str | None = None) -> str:
    """`q` is the query as the client sent it. It is searched without the white
    space at its ends, and the places in `suggestions` are places in `q`."""
    import kb_query  # noqa: PLC0415 - heavy; the port line must print first

    with SEARCH_LOCK:
        # Opened per request: cheap, and it sees a finished index run.
        table = kb_query.open_table()
        payload = (kb_query.query_payload(table, q.strip(), k, where=where, suggest=q)
                   if where else kb_query.query_payload(table, q.strip(), k, suggest=q))
    return json.dumps(payload, ensure_ascii=False)


def term_counts(q: str, *, where: str | None = None) -> dict:
    """How many indexed passages match each content word of `q`, and in `words` each
    one with a letter without its numbers; full-text only, no models, so a client
    can try a few spellings of a query in milliseconds."""
    import kb_query  # noqa: PLC0415

    table = kb_query.open_table()
    counts = dict(kb_query.grounding(table, q, where=where)
                  if where else kb_query.grounding(table, q))
    return {"grounding": counts, "words": kb_query.word_counts(table, counts, where=where)}


def warm_up() -> None:
    """Loads the reranker and, once an index exists, runs one search, so the
    user's first query does not pay for the model loads."""
    import kb_query  # noqa: PLC0415

    try:
        with SEARCH_LOCK:
            kb_query.reranker()
            if K.LANCE_DIR.exists():
                kb_query.search(kb_query.open_table(), "warm up", k=1)
    except BaseException as e:  # noqa: BLE001 - SystemExit when there is no index yet
        if isinstance(e, KeyboardInterrupt):
            raise
        print(f"warm-up skipped: {str(e).splitlines()[0] if str(e) else type(e).__name__}",
              file=sys.stderr, flush=True)


def count_documents() -> int:
    """Distinct source files in the index; 0 before the first index run."""
    if not K.LANCE_DIR.exists():
        return 0
    import lancedb  # noqa: PLC0415 - heavy, and needed only once an index exists

    db = lancedb.connect(str(K.LANCE_DIR))
    if K.TABLE not in db.table_names():
        return 0
    paths: set[str] = set()
    for b in db.open_table(K.TABLE).to_lance().to_batches(columns=["path"]):
        paths.update(b.column("path").to_pylist())
    return len(paths)


def document_readiness(kb_root: Path, candidates: dict[str, kb_readiness.Candidate]) -> tuple[int, set[str]]:
    """Read paths and SHA identities together once when a folder scan ends."""
    index = kb_root / "lance"
    if not index.exists():
        return 0, set()
    import lancedb  # noqa: PLC0415

    db = lancedb.connect(str(index))
    if K.TABLE not in db.table_names():
        return 0, set()
    paths: set[str] = set()
    approved: set[str] = set()
    table = db.open_table(K.TABLE).to_lance()
    for batch in table.to_batches(columns=["path", "file_sha256"]):
        for path, sha in zip(batch.column("path").to_pylist(), batch.column("file_sha256").to_pylist()):
            paths.add(path)
            candidate = candidates.get(path)
            if candidate and not candidate.skip and candidate.sha == sha:
                approved.add(path)
    return len(paths), approved


def index_commands(folder: Path, kb_root: Path,
                   full_books: bool | None = None) -> list[list[str]]:
    """The README's full build scoped to one folder: harvest `folder` into
    kb_root's manifest, then ingest that manifest into kb_root's index. The
    manifest ingest prunes nothing, so folders indexed earlier stay."""
    root = ["--kb-root", str(kb_root)]
    harvest = [sys.executable, str(HERE / "kb_harvest.py"), *root, "--phase"]
    manifests = kb_root / "harvest"
    # A frozen app ships its own model. A separately installed local runner
    # must not change the vector space chosen by the app on the next launch.
    frozen = (HERE.parent / "runtime/python-bin").is_file() and (HERE.parent / "models").is_dir()
    backend = ["--backend", "st"] if frozen else []
    choice = [] if full_books is None else ["--full-books", "on" if full_books else "off"]
    return [
        [*harvest, "walk", "--root", str(folder), *choice],
        *([*harvest, phase] for phase in ("extract", "dedup", "classify", "order")),
        [sys.executable, str(HERE / "kb_index.py"), *root, *backend,
         "--manifest", str(manifests / "manifest.ordered.jsonl"),
         "--labels", str(manifests / "manifest.jsonl"), "--relabel",
         "--skipped", str(manifests / "skipped.jsonl")],
    ]


class NoSelectableText(ValueError):
    """The extraction completed and counted PDFs, but nothing can be indexed."""


def _report_pdf_skips(manifest: Path) -> None:
    """A partial success must not appear as a folder failure in the Mac UI."""
    empty = 0
    other = False
    issues = set()
    with manifest.open(encoding="utf-8") as rows:
        for line in rows:
            row = json.loads(line)
            if row.get("kind") != "pdf":
                other = True
                continue
            reason = row.get("skip")
            issue = row.get("ocr_issue") or reason
            if isinstance(issue, str) and issue in kb_readiness.OCR_ISSUES:
                issues.add(issue)
            if reason == "no-text-layer" or reason in kb_readiness.OCR_ISSUES:
                empty += 1
            else:
                other = True
    if issues:
        message = " ".join(kb_readiness.OCR_ISSUES[issue] for issue in sorted(issues))
        message += " If this persists, reinstall Andantino and rescan the folder."
    elif empty:
        message = (f"PDFs skipped: {empty}. No readable text on the pages checked. "
                   "Try a clearer copy or a searchable PDF.")
    else:
        return
    if not other:
        raise NoSelectableText(message)
    print(message, file=sys.stderr, flush=True)


# Steps that run without a time limit, so stopping the server can stop them.
UNTIMED_CHILDREN: set[subprocess.Popen] = set()


def _run_untimed(cmd: list[str]) -> None:
    with subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                          text=True) as child:
        UNTIMED_CHILDREN.add(child)
        try:
            out, err = child.communicate()
        finally:
            UNTIMED_CHILDREN.discard(child)
            if child.poll() is None:
                child.kill()
    if child.returncode:
        raise subprocess.CalledProcessError(child.returncode, cmd, out, err)


def stop_server(signum, _frame) -> None:
    """End the running untimed step, then stop as the signal asks."""
    for child in list(UNTIMED_CHILDREN):
        child.terminate()
    signal.signal(signum, signal.SIG_DFL)
    os.kill(os.getpid(), signum)


def _reads_full_books(folder: Path, kb_root: Path) -> bool:
    """True when this folder, one above it or one inside it has the option on."""
    return any(folder.is_relative_to(on) or Path(on).is_relative_to(folder)
               for on in K.full_book_folders(kb_root))


def run_index_pipeline(folder: Path, kb_root: Path,
                       full_books: bool | None = None) -> None:
    long = False
    for cmd in index_commands(folder, kb_root, full_books):
        # A whole book can take longer than the hour the other steps get.
        if long and (cmd[-2:] == ["--phase", "extract"] or cmd[1].endswith("kb_index.py")):
            _run_untimed(cmd)
        else:
            subprocess.run(cmd, capture_output=True, text=True, check=True, timeout=3600)
        if "walk" in cmd:
            # Read after the walk, which stores the choice and rejects a broken file.
            long = _reads_full_books(folder, kb_root)
        if cmd[-2:] == ["--phase", "extract"]:
            _report_pdf_skips(kb_root / "harvest" / "manifest.jsonl")


class IndexJob:
    """One background index run at a time, and the state /api/status reports.

    kb_root is None when the server was started without --kb-root: indexing
    over HTTP is refused then, so no request can write into the default index.
    """

    def __init__(self, kb_root: Path | None):
        self.kb_root = kb_root
        self._lock = threading.Lock()
        self._indexing = False
        self._error: str | None = None
        self._folder: str | None = None
        self._doc_count: int | None = None
        self._snapshot = kb_readiness.load(kb_root) if kb_root is not None else None
        self._readiness_error: str | None = None

    def start(self, folder: Path, full_books: bool | None = None) -> bool:
        with self._lock:
            if self._indexing:
                return False
            self._indexing, self._error, self._folder = True, None, str(folder)
            self._readiness_error = None
        threading.Thread(target=self._run, args=(folder, full_books), daemon=True).start()
        return True

    def _run(self, folder: Path, full_books: bool | None = None) -> None:
        error = None
        ocr_only = False
        try:
            run_index_pipeline(folder, self.kb_root, full_books)
        except NoSelectableText as e:
            error, ocr_only = str(e), True
        except subprocess.CalledProcessError as e:
            lines = (e.stderr or "").strip().splitlines()
            error = lines[-1] if lines else str(e)
        except Exception as e:  # noqa: BLE001 - reported through /api/status
            error = str(e) or type(e).__name__
        snapshot = None
        count = None
        readiness_error = "scan-failed" if error else "scan-incomplete"
        if self.kb_root is not None and (not error or ocr_only):
            try:
                files = kb_readiness.observed_files(self.kb_root, folder)
                count, approved = document_readiness(self.kb_root, files)
                candidate = kb_readiness.complete(folder, files, approved, self._snapshot)
                kb_readiness.save(self.kb_root, candidate)
                snapshot = candidate
            except Exception:  # noqa: BLE001 - readiness must not change legacy index status
                pass
        if count is None:
            try:
                count = count_documents()
            except Exception as e:  # noqa: BLE001
                error = error or f"count failed: {e}"
        with self._lock:
            if snapshot is not None:
                self._snapshot = snapshot
            self._readiness_error = readiness_error if snapshot is None else None
            self._error = error[:300] if error else None
            self._doc_count = count
            self._indexing = False

    def readiness(self, requested: str | None = None) -> dict:
        with self._lock:
            snapshot = self._snapshot
            completed = snapshot.payload["folder"] if snapshot else None
            folder = requested or self._folder or completed
            if folder == self._folder and self._readiness_error:
                checked_at = snapshot.payload["checked_at"] if snapshot and completed == folder else None
                return kb_readiness.unknown(folder, self._readiness_error, checked_at)
            if snapshot is not None and folder == completed:
                if snapshot.where is None and "scope-too-large" not in snapshot.payload["scope_notes"]:
                    return kb_readiness.unknown(folder, "scan-incomplete", snapshot.payload["checked_at"])
                return snapshot.payload
            return kb_readiness.unknown(folder, "scan-in-progress" if self._indexing else "never-scanned")

    def search_filter(self, folder: str) -> str | None:
        with self._lock:
            if self._indexing or (self._readiness_error and self._folder == folder):
                return None
            if self._snapshot is None or self._snapshot.payload["folder"] != folder:
                return None
            return self._snapshot.where

    def status(self) -> dict:
        if self._doc_count is None:
            count = count_documents()
            with self._lock:
                if self._doc_count is None:
                    self._doc_count = count
        with self._lock:
            return {"indexing": self._indexing, "doc_count": self._doc_count,
                    "error": self._error, "folder": self._folder}


# Replaced in main() when the server is started with --kb-root.
INDEX = IndexJob(None)


def _requested_folder(params: dict) -> str | None:
    """An omitted folder preserves the historical full-index API."""
    if "folder" not in params:
        return None
    values = params["folder"]
    if len(values) != 1 or not os.path.isabs(values[0]) or "\0" in values[0]:
        raise ValueError("folder must be supplied once as an absolute path")
    return os.path.normpath(values[0])


class KBHTTPServer(ThreadingHTTPServer):
    def __init__(self, server_address, RequestHandlerClass, bind_address, session_token):
        if not isinstance(session_token, str) or not re.fullmatch(r"[0-9a-f]{64}", session_token):
            raise ValueError("A valid API session credential is required")
        self.session_token = session_token
        # ThreadingHTTPServer's __init__ takes `server_address` as a tuple (host, port)
        # It then sets self.server_address internally.
        # We need to pass the *actual* address we want to bind to, not just a placeholder.
        super().__init__((bind_address, server_address[1]), RequestHandlerClass)
        self.server_address = (bind_address, self.server_port) # Store the bound address and port

    def serve_forever(self, poll_interval=0.5):
        # ThreadingHTTPServer automatically handles binding in its constructor.
        # This override is not strictly necessary for binding but can be used for custom logic
        # if needed. For now, just call the super method.
        self.allow_reuse_address = True
        super().serve_forever(poll_interval)

class KBQueryHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        if not self._local_request_ok():
            return
        parsed_path = urlparse(self.path)
        if parsed_path.path == "/":
            # This static shell contains no index data or embedded credential.
            self._serve_html_page()
            return
        if not self._authenticated():
            return
        if parsed_path.path == "/api/search":
            self._handle_api_search(parsed_path.query)
        elif parsed_path.path == "/api/grounding":
            self._handle_api_grounding(parsed_path.query)
        elif parsed_path.path == "/api/library-readiness":
            try:
                folder = _requested_folder(parse_qs(parsed_path.query, keep_blank_values=True))
            except ValueError as e:
                self._send_error(400, "Bad Request", {"error": str(e)})
                return
            self._send_json(200, INDEX.readiness(folder))
        elif parsed_path.path == "/api/status":
            try:
                self._send_json(200, INDEX.status())
            except Exception as e:  # noqa: BLE001
                self._send_error(500, "Internal Server Error", {"error": str(e)})
        else:
            self._send_error(404, "Not Found")

    def do_POST(self):
        if not self._local_request_ok() or not self._authenticated():
            return
        if urlparse(self.path).path != "/api/index":
            self._send_error(404, "Not Found")
            return
        # JSON only: a cross-origin page cannot send it without a CORS
        # preflight, and this server never answers one.
        ctype = self.headers.get("Content-Type", "").split(";")[0].strip().lower()
        if ctype != "application/json":
            self._send_error(415, "Unsupported Media Type",
                             {"error": "Content-Type must be application/json"})
            return
        job = INDEX
        if job.kb_root is None:
            self._send_error(403, "Forbidden",
                             {"error": "start kb_serve with --kb-root to index over HTTP"})
            return
        try:
            length = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            length = -1
        if not 0 < length <= MAX_BODY:
            self._send_error(400, "Bad Request", {"error": "body must be 1 byte to 64 KB of JSON"})
            return
        try:
            body = json.loads(self.rfile.read(length))
        except ValueError:
            self._send_error(400, "Bad Request", {"error": "body is not JSON"})
            return
        folder = body.get("folder") if isinstance(body, dict) else None
        if not (isinstance(folder, str) and os.path.isabs(folder) and os.path.isdir(folder)):
            self._send_error(400, "Bad Request",
                             {"error": "folder must be an absolute path to an existing directory"})
            return
        full_books = body.get("full_books")
        if "full_books" in body and not isinstance(full_books, bool):
            self._send_error(400, "Bad Request", {"error": "full_books must be true or false"})
            return
        folder_path = Path(folder).resolve()
        if not job.start(folder_path, full_books):
            self._send_error(409, "Conflict", {"error": "an index job is already running"})
            return
        self._send_json(202, {"indexing": True, "folder": str(folder_path)})

    def _host_ok(self) -> bool:
        """Only requests addressed to this machine: a page that rebinds its own
        DNS name to 127.0.0.1 still sends its own name in Host."""
        hosts = self.headers.get_all("Host", [])
        allowed = {f"{host}:{self.server.server_port}" for host in LOCAL_HOSTS}
        if self.server.server_port == 80:
            allowed.update(LOCAL_HOSTS)
        return len(hosts) == 1 and hosts[0] in allowed

    def _local_request_ok(self) -> bool:
        origins = self.headers.get_all("Origin", [])
        allowed = {f"http://{host}:{self.server.server_port}" for host in LOCAL_HOSTS}
        if self.server.server_port == 80:
            allowed.update(f"http://{host}" for host in LOCAL_HOSTS)
        if not self._host_ok() or (origins and (len(origins) != 1 or origins[0] not in allowed)):
            self.close_connection = True
            self._send_error(403, "Forbidden", {"error": "forbidden origin or host"})
            return False
        return True

    def _authenticated(self) -> bool:
        headers = self.headers.get_all("Authorization", [])
        token = getattr(self.server, "session_token", "")
        valid = False
        if isinstance(token, str) and token and len(headers) == 1:
            try:
                valid = hmac.compare_digest(headers[0].encode("utf-8"), ("Bearer " + token).encode("ascii"))
            except UnicodeError:
                pass
        if not valid:
            self.close_connection = True
            self._send_error(401, "Unauthorized", {"error": "API session authentication required"})
        return valid

    def _send_json(self, status_code, body):
        content = json.dumps(body, ensure_ascii=False).encode("utf-8")
        self._send_response(status_code, "application/json; charset=utf-8", content)

    def _serve_html_page(self):
        html_content = r"""<!DOCTYPE html>
<html lang="en">
<head>
    <meta charset="utf-8">
    <meta name="viewport" content="width=device-width, initial-scale=1.0">
    <title>KB Search</title>
    <style>
        body { font-family: sans-serif; margin: 20px; color: #333; background-color: #fff; }
        .container { max-width: 800px; margin: auto; }
        input[type="text"] { width: 100%; padding: 8px; margin-bottom: 10px; box-sizing: border-box; }
        button { padding: 10px 15px; }
        .result-item { border: 1px solid #ddd; padding: 10px; margin-bottom: 10px; }
        .result-title { font-weight: bold; }
        .result-path { font-size: 0.9em; color: #555; }
        .result-snippet { margin-top: 5px; }
        .result-snippet pre { white-space: pre-wrap; word-break: break-word; font-family: monospace; margin: 0; }
        .result-score { font-style: italic; color: #888; }
        .error { color: red; }
        #verdict { 
            border: 2px solid #ffbf00; 
            padding: 10px; 
            margin-bottom: 10px; 
            font-weight: bold; 
            color: #b38600; 
            background-color: #fffacd; 
            border-radius: 5px;
        }

        @media (prefers-color-scheme: dark) {
            body {
                background-color: #111;
                color: #eee;
            }
            .result-item {
                border: 1px solid #555;
            }
            .result-path {
                color: #bbb;
            }
            .result-score {
                color: #ccc;
            }
            mark {
                background-color: #665500;
                color: inherit;
            }
            #verdict {
                border: 2px solid #e6b800;
                color: #e6b800;
                background-color: #332b00;
            }
        }
    </style>
</head>
<body>
    <div class="container">
        <h1>KB Search</h1>
        <label for="sessionKey">Session key from your trusted local launcher</label>
        <input type="password" id="sessionKey" autocomplete="off" spellcheck="false">
        <input type="text" id="searchInput" placeholder="Enter your query" dir="auto">
        <button id="searchButton">Search</button>
        <div id="errorMessage" class="error"></div>
        <div id="verdict" style="display: none;"></div>
        <div id="results"></div>
    </div>

    <script>
        function escapeHtml(text) {
            var div = document.createElement('div');
            div.appendChild(document.createTextNode(text));
            return div.innerHTML;
        }

        document.getElementById('searchButton').addEventListener('click', async () => {
            const query = document.getElementById('searchInput').value.trim();
            const sessionKey = document.getElementById('sessionKey').value;
            const errorMessageDiv = document.getElementById('errorMessage');
            const resultsDiv = document.getElementById('results');
            const verdictDiv = document.getElementById('verdict');

            errorMessageDiv.textContent = '';
            resultsDiv.innerHTML = '';
            verdictDiv.style.display = 'none';
            verdictDiv.textContent = '';

            if (!query) {
                errorMessageDiv.textContent = 'Query cannot be empty.';
                return;
            }
            if (!/^[0-9a-f]{64}$/.test(sessionKey)) {
                errorMessageDiv.textContent = 'Enter the session key supplied by your trusted local launcher.';
                return;
            }

            try {
                const response = await fetch(`/api/search?q=${encodeURIComponent(query)}`, {
                    headers: {Authorization: `Bearer ${sessionKey}`},
                    cache: 'no-store', redirect: 'error'
                });
                const data = await response.json();

                if (!response.ok) {
                    errorMessageDiv.textContent = data.error || 'An error occurred during search.';
                    return;
                }

                if (data.verdict && data.verdict.trim() !== '') {
                    verdictDiv.textContent = data.verdict;
                    verdictDiv.style.display = 'block';
                }

                if (data.hits && data.hits.length > 0) {
                    data.hits.forEach(hit => {
                        const itemDiv = document.createElement('div');
                        itemDiv.className = 'result-item';

                        const title = document.createElement('div');
                        title.className = 'result-title';
                        title.dir = 'auto';
                        
                        // Show heading_path and the file basename of hit.path, not the full path.
                        const fileBasename = hit.path.split('/').pop();
                        if (hit.heading_path) {
                            title.textContent = `${hit.heading_path} - ${fileBasename}`;
                        } else {
                            title.textContent = fileBasename;
                        }
                        itemDiv.appendChild(title);

                        const path = document.createElement('div');
                        path.className = 'result-path';
                        path.dir = 'auto';
                        // The previous logic was redundant, removing.
                        // The title now contains both heading_path and file basename.
                        // This div will now just show the file basename.
                        path.textContent = fileBasename; 
                        itemDiv.appendChild(path);

                        const snippet = document.createElement('div');
                        snippet.className = 'result-snippet';
                        snippet.dir = 'auto';
                        
                        let snippetHtml = '';
                        const textLines = hit.text.split('\n');
                        const groundingWords = Object.entries(data.grounding || {}).filter(([w, n]) => n > 0 && w.length >= 3).map(([w]) => w.toLowerCase());

                        let matchedLineIndex = -1;
                        let bestScore = 0;
                        for (let i = 1; i < textLines.length; i++) { // line 0 is the synthetic heading_path
                            const low = textLines[i].toLowerCase();
                            if (!low.trim()) continue;
                            const score = groundingWords.filter(w => low.includes(w)).length; // distinct words matched
                            if (score > bestScore) { bestScore = score; matchedLineIndex = i; }
                        }

                        if (matchedLineIndex === -1) {
                            // Pick the first non-empty line
                            for (let i = 0; i < textLines.length; i++) {
                                if (textLines[i].trim() !== '') {
                                    matchedLineIndex = i;
                                    break;
                                }
                            }
                        }

                        if (matchedLineIndex !== -1) {
                            const linesToProcess = [];
                            if (matchedLineIndex > 2) linesToProcess.push({ index: matchedLineIndex - 1, text: textLines[matchedLineIndex - 1] }); // lines 0-1 are synthetic (heading_path + blank)
                            linesToProcess.push({ index: matchedLineIndex, text: textLines[matchedLineIndex] });
                            if (matchedLineIndex < textLines.length - 1) linesToProcess.push({ index: matchedLineIndex + 1, text: textLines[matchedLineIndex + 1] });
                            
                            linesToProcess.forEach(line => {
                                let lineContent = escapeHtml(line.text);
                                groundingWords.forEach(word => {
                                    const regex = new RegExp('(' + escapeHtml(word).replace(/[.*+?^${}()|[\]\\]/g, '\\$&') + ')', 'gi'); // no \b: Hebrew/Cyrillic have no ASCII word boundary
                                    lineContent = lineContent.replace(regex, '<mark>$1</mark>');
                                });
                                snippetHtml += `<div>${hit.start_line + Math.max(0, line.index - 2)}: ${lineContent}</div>`; // text = heading_path(0) + blank(1) + file lines from index 2
                            });
                        } else if (textLines.length > 0 && textLines[0].trim() !== '') {
                             // Fallback to showing first non-empty line if no grounding word found
                            let lineContent = escapeHtml(textLines[0]);
                            snippetHtml += `<div>${hit.start_line}: ${lineContent}</div>`;
                        } else {
                            snippetHtml = '<div>No snippet available.</div>';
                        }
                        
                        snippet.innerHTML = `<pre>${snippetHtml}</pre>`;
                        itemDiv.appendChild(snippet);

                        const score = document.createElement('div');
                        score.className = 'result-score';
                        score.textContent = `Score: ${hit.score.toFixed(3)}`;
                        itemDiv.appendChild(score);

                        resultsDiv.appendChild(itemDiv);
                    });
                } else {
                    resultsDiv.textContent = 'No results found.';
                }

            } catch (error) {
                errorMessageDiv.textContent = 'Failed to connect to the search API. ' + error.message;
                console.error('Search API error:', error);
            }
        });
    </script>
</body>
</html>"""
        self._send_response(200, "text/html; charset=utf-8", html_content.encode('utf-8'))

    def _get_filter(self, params: dict) -> tuple[bool, str | None]:
        try:
            folder = _requested_folder(params)
        except ValueError as e:
            self._send_error(400, "Bad Request", {"error": str(e)})
            return False, None
        if folder is None:
            return True, None
        where = INDEX.search_filter(folder)
        if where is None:
            self._send_error(409, "Conflict", {"error": "selected folder search is unavailable"})
            return False, None
        return True, where

    def _handle_api_search(self, query_string):
        query_params = parse_qs(query_string, keep_blank_values=True)
        asked = query_params.get("q", [""])[0]
        q = asked.strip()
        k_str = query_params.get("k", ["5"])[0]

        if not q:
            self._send_error(400, "Bad Request", {"error": "Query parameter 'q' is required."})
            return
        if len(q) > MAX_QUERY_CHARS:
            self._send_error(400, "Bad Request",
                             {"error": f"Query length exceeds {MAX_QUERY_CHARS} characters."})
            return

        try:
            k = int(k_str)
            k = max(1, min(k, 20))  # Clamp k to 1..20
        except ValueError:
            k = 5  # Default if k is invalid

        allowed, where = self._get_filter(query_params)
        if not allowed:
            return
        if where == "":
            self._send_json(200, {"hits": [], "confidence": None, "verdict": None,
                                  "grounding": {}, "translation": None})
            return
        try:
            search_result = run_kb_query(asked, k, where=where) if where else run_kb_query(asked, k)
            self._send_response(200, "application/json; charset=utf-8", search_result.encode('utf-8'))
        except SystemExit as e:  # kb_query.open_table() exits when there is no index yet
            self._send_error(502, "Bad Gateway",
                             {"error": "search failed", "details": _first_line(e)})
        except subprocess.CalledProcessError as e:
            error_message = {"error": "search failed"}
            if e.stderr:
                error_message["details"] = e.stderr.splitlines()[0][:200]
            self._send_error(502, "Bad Gateway", error_message)
        except subprocess.TimeoutExpired:
            self._send_error(502, "Bad Gateway", {"error": "search timed out"})
        except OSError as e:
            self._send_error(502, "Bad Gateway", {"error": f"search failed to execute: {e}"})
        except Exception as e:
            self._send_error(500, "Internal Server Error", {"error": str(e)})

    def _handle_api_grounding(self, query_string):
        params = parse_qs(query_string, keep_blank_values=True)
        q = params.get("q", [""])[0].strip()
        if not q or len(q) > MAX_QUERY_CHARS:
            self._send_error(400, "Bad Request", {"error": f"q must be 1-{MAX_QUERY_CHARS} characters"})
            return
        allowed, where = self._get_filter(params)
        if not allowed:
            return
        if where == "":
            self._send_json(200, {"grounding": {}, "words": {}})
            return
        try:
            self._send_json(200, term_counts(q, where=where) if where else term_counts(q))
        except (Exception, SystemExit) as e:  # noqa: BLE001
            self._send_error(502, "Bad Gateway",
                             {"error": "grounding failed", "details": _first_line(e)})

    def _send_response(self, status_code, content_type, content):
        self.send_response(status_code)
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-type", content_type)
        self.send_header("Content-Length", str(len(content)))
        self.end_headers()
        self.wfile.write(content)

    def _send_error(self, status_code, message, json_body=None):
        self.send_response(status_code, message)
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-type", "application/json; charset=utf-8")
        if json_body:
            response_content = json.dumps(json_body, ensure_ascii=False).encode('utf-8')
            self.send_header("Content-Length", str(len(response_content)))
            self.end_headers()
            self.wfile.write(response_content)
        else:
            # If no json_body, still send Content-Length 0 for consistency
            self.send_header("Content-Length", "0")
            self.end_headers()

    def log_message(self, format, *args):
        # Suppress noisy log messages unless debugging
        pass

def main(args: argparse.Namespace | None = None):
    if args is None:
        args = _parser().parse_args()

    if not args.auth_stdin:
        raise SystemExit("The local API requires --auth-stdin and a trusted launcher. See docs/local-api.md.")
    try:
        session_token = read_session_token(sys.stdin)
    except (ValueError, OSError):
        raise SystemExit("API startup requires one credential from a private stdin pipe") from None
    finally:
        sys.stdin.close()

    global INDEX
    if args.kb_root:
        INDEX = IndexJob(K.KB_ROOT)

    server_address = ("127.0.0.1", args.port)
    # KBHTTPServer expects the full server_address as the first argument,
    # and bind_address as the third.
    httpd = KBHTTPServer(server_address, KBQueryHandler, "127.0.0.1", session_token)
    # Flushed: the Mac app starts the server with --port 0 and reads this line from a pipe.
    print(f"Serving KB search on http://{httpd.server_address[0]}:{httpd.server_address[1]}",
          flush=True)
    threading.Thread(target=warm_up, daemon=True).start()
    # The app stops the server with SIGTERM; an untimed step must not outlive it.
    signal.signal(signal.SIGTERM, stop_server)
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        print("\nShutting down server.")
    finally:
        httpd.session_token = ""
        httpd.server_close()

if __name__ == "__main__":
    main(_cli_args)
