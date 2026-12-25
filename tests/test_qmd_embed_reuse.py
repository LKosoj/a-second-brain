"""Exercise vector reuse in the QMD embed helper against a fake embeddings API."""

import json
import os
import shutil
import sqlite3
import subprocess
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

SCRIPT = Path(__file__).parents[1] / "src/d_brain/scripts/qmd_embed_full.mjs"
SEED = """
  const {createStore} = await import(process.argv[1]);
  const store = createStore(process.argv[2]);
  store.db.prepare('INSERT OR IGNORE INTO content(hash,doc,created_at) VALUES (?,?,?)')
    .run(process.argv[3], process.argv[4], '2026-12-25');
  const updated = store.db.prepare('UPDATE documents SET hash = ?')
    .run(process.argv[3]);
  if (!updated.changes) store.db.prepare(`INSERT INTO documents
    (collection,path,title,hash,created_at,modified_at)
    VALUES ('n','a.md','a',?,'','')`).run(process.argv[3]);
  store.db.exec('DELETE FROM content WHERE hash NOT IN (SELECT hash FROM documents)');
  store.close();
"""


def _note(memory: str, *, status: str = "active", text: str = "Текст") -> str:
    body = "\n\n".join(f"{text} {index} " + "слово " * 100 for index in range(20))
    return f"---\ntype: note\nstatus: {status}\n{memory}\n---\n# Заметка\n\n{body}\n"


def test_memory_field_changes_reuse_vectors(tmp_path):
    roots = [
        Path.home() / ".local/lib/node_modules/@tobilu/qmd",
        Path("/usr/local/lib/node_modules/@tobilu/qmd"),
    ]
    root = next((path for path in roots if (path / "dist/store.js").exists()), None)
    if root is None or shutil.which("node") is None:
        pytest.skip("optional QMD Node package is not installed")

    sent: list[str] = []

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            size = int(self.headers["Content-Length"])
            texts = json.loads(self.rfile.read(size))["input"]
            data = []
            for text in texts:
                sent.append(text)
                data.append({"embedding": [float(len(sent)), 1.0]})
            payload = json.dumps({"data": data}).encode()
            self.send_response(200)
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    db_path = tmp_path / "index.sqlite"
    env = {
        **os.environ,
        "QMD_DB_PATH": str(db_path),
        "EMB_MODEL": "test-embedding",
        "OPENAI_API_KEY": "test",
        "OPENAI_BASE_URL": f"http://127.0.0.1:{server.server_port}/v1",
        "NO_PROXY": "127.0.0.1",
    }

    def embed(note_hash: str, doc: str, *args: str) -> int:
        """Replace the note as `qmd update` does; return the texts sent out."""
        before = len(sent)
        store_url = (root / "dist/store.js").as_uri()
        for command in (
            ["node", "--input-type=module", "-e", SEED, store_url, str(db_path),
             note_hash, doc],
            ["node", str(SCRIPT), *args],
        ):
            subprocess.run(
                command, env=env, capture_output=True, text=True, timeout=60, check=True
            )
        return len(sent) - before

    def rows(note_hash: str) -> int:
        with sqlite3.connect(db_path) as conn:
            return conn.execute(
                "SELECT COUNT(*) FROM content_vectors WHERE hash = ?", (note_hash,)
            ).fetchone()[0]

    try:
        chunks = embed("h1", _note("relevance: 0.71\ntier: active"))
        assert chunks > 1
        # Decay, then a touch that adds a field: nothing is sent out.
        assert embed("h2", _note("relevance: 0.67\ntier: warm")) == 0
        touched = "relevance: 1.0\ntier: active\n\naccess_count: 1"
        assert embed("h3", _note(touched)) == 0
        assert rows("h3") == chunks
        # Real changes and an explicit full rebuild still go to the model.
        assert embed("h4", _note(touched, status="done")) == chunks
        assert embed("h5", _note(touched, status="done", text="Новое")) > 0
        assert embed("h5", _note(touched, status="done", text="Новое"), "--force") > 0
    finally:
        server.shutdown()
        server.server_close()
