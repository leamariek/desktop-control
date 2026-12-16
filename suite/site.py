"""Local fixture web server. Pages persist their own state here; checkers read the files.

Page state lives in `<site>/state.json` (merged object) and `<site>/events.jsonl`
(consequential events such as a sent mail). Only the page writes them, through
the same two endpoints a test uses to make a direct page change.
"""

from __future__ import annotations

import json
import threading
import time
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

APP_JS = r"""
// Writes go out one at a time, in order, so the last edit is the stored one.
const site = {
  queue: Promise.resolve(),
  async load() { return (await fetch('/api/state')).json(); },
  post(path, body) {
    this.queue = this.queue.then(() => fetch(path, {
      method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify(body),
    })).catch(() => {});
    return this.queue;
  },
  save(patch) { return this.post('/api/state', patch); },
  emit(name, data) { return this.post('/api/event', {name, data: data || {}}); },
};
"""

TYPES = {".html": "text/html; charset=utf-8", ".js": "text/javascript", ".css": "text/css"}


def read_state(site: Path) -> dict:
    path = site / "state.json"
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}


def read_events(site: Path) -> list[dict]:
    path = site / "events.jsonl"
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line]


def write_site(site: Path, pages: dict[str, str], state: dict) -> None:
    site.mkdir(parents=True, exist_ok=True)
    (site / "app.js").write_text(APP_JS, encoding="utf-8")
    for name, html in pages.items():
        (site / name).write_text(html, encoding="utf-8")
    (site / "state.json").write_text(json.dumps(state), encoding="utf-8")


class Site:
    def __init__(self, root: Path):
        self.root = Path(root).resolve()
        self.lock = threading.Lock()
        site = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):  # no page contents in logs
                pass

            def _send(self, code: int, body: bytes, kind: str = "application/json"):
                self.send_response(code)
                self.send_header("Content-Type", kind)
                self.send_header("Cache-Control", "no-store")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_GET(self):
                path = self.path.split("?", 1)[0]
                if path == "/api/state":
                    with site.lock:
                        return self._send(200, json.dumps(read_state(site.root)).encode())
                target = (site.root / (path.lstrip("/") or "index.html")).resolve()
                if site.root not in target.parents or not target.is_file():
                    return self._send(404, b"{}")
                kind = TYPES.get(target.suffix, "application/octet-stream")
                return self._send(200, target.read_bytes(), kind)

            def do_POST(self):
                length = int(self.headers.get("Content-Length") or 0)
                try:
                    data = json.loads(self.rfile.read(length) or b"{}")
                except ValueError:
                    return self._send(400, b"{}")
                if not isinstance(data, dict):
                    return self._send(400, b"{}")
                with site.lock:
                    if self.path == "/api/state":
                        state = read_state(site.root)
                        state.update(data)
                        tmp = site.root / "state.json.tmp"
                        tmp.write_text(json.dumps(state), encoding="utf-8")
                        tmp.replace(site.root / "state.json")
                    elif self.path == "/api/event":
                        record = {"name": str(data.get("name", "")), "data": data.get("data", {}),
                                  "t": time.time()}
                        with open(site.root / "events.jsonl", "a", encoding="utf-8") as f:
                            f.write(json.dumps(record) + "\n")
                    else:
                        return self._send(404, b"{}")
                return self._send(200, b"{}")

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.thread = threading.Thread(target=self.server.serve_forever, args=(0.05,),
                                       daemon=True)

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.server.server_address[1]}/"

    def start(self) -> "Site":
        self.thread.start()
        return self

    def stop(self) -> None:
        self.server.shutdown()
        self.server.server_close()

    def __enter__(self) -> "Site":
        return self.start()

    def __exit__(self, *exc) -> None:
        self.stop()


class Client:
    """Makes the same requests the page makes."""

    def __init__(self, url: str):
        self.url = url.rstrip("/")

    def _post(self, path: str, data: dict) -> None:
        request = urllib.request.Request(
            self.url + path, json.dumps(data).encode(), {"Content-Type": "application/json"}
        )
        with urllib.request.urlopen(request, timeout=5) as response:
            response.read()

    def save(self, **patch) -> None:
        self._post("/api/state", patch)

    def emit(self, name: str, **data) -> None:
        self._post("/api/event", {"name": name, "data": data})

    def page(self, name: str) -> str:
        with urllib.request.urlopen(f"{self.url}/{name}", timeout=5) as response:
            return response.read().decode()
