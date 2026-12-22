"""A local stand-in for arxiv.org/submit, with the form fields and buttons of the real pages
(as recorded on 2026-12-21), to test `push-to-arxiv save-draft` without touching arXiv."""

from __future__ import annotations

import html
import json
import re
import threading
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

PAGE = "<html><body><main><article>{}</article></main></body></html>"
SUBJECTS = {"cs": ["cs.AI", "cs.SE"]}


class State:
    def __init__(self) -> None:
        self.logged_in = True
        self.start: dict[str, list[str]] = {}
        self.files: list[str] = []
        self.deleted: list[str] = []
        self.metadata: dict[str, str] = {}
        self.metadata_saves = 0
        self.cross_lists: list[str] = []
        self.compile_ok = True
        self.submitted = False
        self.corrupt = ""  # a field the fake stores wrongly
        self.owned = ["2607.24888", "2607.24889"]  # announced papers of the user
        self.replaced = ""


def _select(name: str, options: list[str]) -> str:
    opts = "".join(f"<option value='{o}'>{o}</option>" for o in ["", *options])
    return f"<select name='{name}'>{opts}</select>"


SUBJECT_JS = """<script>
const S = SUBJECTS_JSON;
document.querySelectorAll('select[name=archive]').forEach(a => a.addEventListener('change', () => {
  const s = a.form.querySelector('select[name=subject_class]');
  s.innerHTML = '<option value="">--</option>' +
    (S[a.value] || []).map(v => `<option value="${v}">${v}</option>`).join('');
}));
</script>""".replace("SUBJECTS_JSON", json.dumps(SUBJECTS))


def make_handler(state: State) -> type[BaseHTTPRequestHandler]:
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args: Any) -> None:
            pass

        def _send(self, body: str, status: int = 200) -> None:
            data = body.encode()
            self.send_response(status)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def _redirect(self, path: str) -> None:
            self.send_response(303)
            self.send_header("Location", path)
            self.end_headers()

        def do_GET(self) -> None:
            path = urllib.parse.urlparse(self.path).path
            if path == "/user/":
                if state.logged_in:
                    # The Replace icon is documented (info.arxiv.org/help/replace); the markup
                    # and the link's URL are guesses, never compared with the real page.
                    rows = "".join(
                        f"<tr><td><a href='/abs/{p}'>{p}</a></td><td><a href='/replace/{p}'>"
                        "<img alt='replace icon'></a></td></tr>" for p in state.owned)
                    return self._send(PAGE.format(f"<table>{rows}</table>"))
                return self._redirect("/login?next_page=/user/")
            if path == "/login":
                return self._send(PAGE.format("Log-in to arXiv.org"))
            if path == "/user/create":
                return self._redirect("/submit/42/start")
            if path.startswith("/replace/"):
                state.replaced = path.removeprefix("/replace/")
                return self._redirect("/submit/42/start")
            step = path.rsplit("/", 1)[-1]
            return self._send(PAGE.format(getattr(self, f"page_{step}")()))

        def page_start(self) -> str:
            lic = "".join(f"<input type='radio' name='license' value='{v}'>" for v in [
                "http://creativecommons.org/licenses/by/4.0/",
                "http://arxiv.org/licenses/nonexclusive-distrib/1.0/"])
            return ("<form method='post' action='/submit/42/start'>"
                    "<input type='checkbox' name='userinfo' value='1'>"
                    "<input type='checkbox' name='agree_terms_conditions' value='1'>"
                    "<input type='radio' name='is_author' value='0' checked>"
                    "<input type='radio' name='is_author' value='1'>"
                    "<input type='radio' name='is_author' value='2'>" + lic
                    + _select("archive", list(SUBJECTS)) + _select("subject_class", [])
                    + "<input type='submit' value='Continue'></form>" + SUBJECT_JS)

        def page_addfiles(self) -> str:
            listing = "".join(f"<tr><td>{html.escape(f)}</td></tr>" for f in state.files)
            done = "<div>File(s) uploaded. Review your files below.</div>" if state.files else ""
            return (done + "<form method='post' enctype='multipart/form-data' "
                    "action='/submit/42/addfiles'><input type='file' name='file'>"
                    "<input type='submit' value='Upload'></form>"
                    "<form method='post' action='/submit/42/deleteall' "
                    "onsubmit=\"return confirm('Delete all files?')\">"
                    "<button>Delete All</button></form>"
                    f"<table>{listing}</table><form method='post' action='/submit/42/checkfiles'>"
                    "<button>Check Files</button></form>")

        def page_reviewfiles(self) -> str:
            return ("<div class='warning'><b>The scan detected 1 files as missing from the "
                    "source.</b> spbasic</div><form method='post' action='/submit/42/reviewfiles'>"
                    "<input type='checkbox' name='delete_files' value='svglov3.clo' checked>"
                    "<button>Accept and Continue</button></form>")

        def page_process(self) -> str:
            status = "SUCCEEDED" if state.compile_ok else "FAILED"
            return f"<h2>Compilation Summary</h2><p>Status: [{status}]</p>"

        def page_metadata(self) -> str:
            notice = ("<div class='alert'>arXiv stores accented characters using TeX encoding."
                      "</div>" if state.metadata_saves == 1 else "")
            areas = "".join(f"<textarea name='{n}'>{html.escape(state.metadata.get(n, ''))}"
                            "</textarea>" for n in ["title", "authors", "abstract", "comments",
                                                    "report_num", "journal_ref", "doi"])
            return (notice + "<form method='post' action='/submit/42/metadata'>"
                    + areas + "<input type='submit' value='Save and Continue'></form>")

        def page_preview(self) -> str:
            return ("<a href='/submit/42/view'>View PDF</a>"
                    "<form method='post' action='/submit/42/preview'>"
                    + _select("archive", list(SUBJECTS)) + _select("subject_class", [])
                    + "<input type='submit' name='submit' value='Add'></form>"
                    "<form method='post' action='/submit/42/submit'>"
                    "<input type='submit' value='Submit'></form>" + SUBJECT_JS)

        def do_POST(self) -> None:
            path = urllib.parse.urlparse(self.path).path
            step = path.rsplit("/", 1)[-1]
            length = int(self.headers.get("Content-Length", 0))
            if step == "addfiles":
                body = self.rfile.read(length)
                state.files += re.findall(rb'filename="([^"]+)"', body)[0].decode().split()
                return self._redirect("/submit/42/addfiles")
            data = urllib.parse.parse_qs(self.rfile.read(length).decode(), keep_blank_values=True)
            if step == "start":
                state.start = data
                return self._redirect("/submit/42/addfiles")
            if step == "deleteall":
                state.files = []
                return self._redirect("/submit/42/addfiles")
            if step == "checkfiles":
                return self._redirect("/submit/42/reviewfiles")
            if step == "reviewfiles":
                state.deleted = data.get("delete_files", [])
                return self._redirect("/submit/42/process")
            if step == "metadata":
                state.metadata = {k: v[0] for k, v in data.items()}
                if state.corrupt:
                    state.metadata[state.corrupt] = state.metadata[state.corrupt][:-5]
                state.metadata_saves += 1
                accented = any(ord(c) > 127 for c in state.metadata.get("authors", ""))
                if accented and state.metadata_saves == 1:
                    state.metadata["authors"] = state.metadata["authors"].replace("ö", '\\"o')
                    return self._redirect("/submit/42/metadata")
                return self._redirect("/submit/42/preview")
            if step == "preview":
                state.cross_lists.append(data["subject_class"][0])
                return self._redirect("/submit/42/preview")
            if step == "submit":
                state.submitted = True
                return self._send(PAGE.format("Submitted"))
            self._send("not found", 404)

    return Handler


def serve(state: State) -> tuple[ThreadingHTTPServer, str]:
    server = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(state))
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server, f"http://127.0.0.1:{server.server_address[1]}"
