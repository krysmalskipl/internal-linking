"""Quality check, step 2: label the sample in the browser instead of a spreadsheet.

Shows the suggestions from sample_to_label.csv one by one as "add a link from page X to page Y?"
with Yes / No / Skip buttons. Every answer is written to the CSV immediately. The server listens
on 127.0.0.1 only.
"""
import html
import json
import re
import secrets
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from ..common import data_dir, read_csv, read_jsonl, write_csv

FIELDS = ["ok", "score", "source_title", "target_title", "anchor", "anchor_type", "in_menu",
          "source_url", "target_url"]

PAGE = """<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Label links</title>
<style>
:root { --bg:#f6f5f2; --card:#fff; --ink:#1d1d1f; --muted:#6b6b70; --line:#e3e1dc; --accent:#2f6fde;
        --yes:#1f8a4c; --no:#c2412d; --mark:#fff2a8; }
@media (prefers-color-scheme: dark) { :root { --bg:#161618; --card:#1f1f22; --ink:#ececee; --muted:#9a9aa0;
        --line:#333338; --accent:#6d9cff; --yes:#3fb970; --no:#ef6a55; --mark:#5c5220; } }
* { box-sizing:border-box } body { margin:0; background:var(--bg); color:var(--ink);
  font:16px/1.55 -apple-system,BlinkMacSystemFont,"Segoe UI",sans-serif; }
main { max-width:720px; margin:0 auto; padding:24px 16px 48px; }
.top { display:flex; justify-content:space-between; align-items:center; color:var(--muted); font-size:14px; }
.bar { height:6px; background:var(--line); border-radius:3px; margin:8px 0 24px; overflow:hidden }
.bar i { display:block; height:100%; background:var(--accent); transition:width .2s }
.card { background:var(--card); border:1px solid var(--line); border-radius:14px; padding:22px; }
.q { font-size:20px; font-weight:600; margin:0 0 18px; line-height:1.35 }
.lbl { font-size:12px; text-transform:uppercase; letter-spacing:.06em; color:var(--muted); margin-top:14px }
a { color:var(--accent) } .snip { background:var(--bg); border-radius:8px; padding:12px 14px; margin-top:6px; font-size:15px }
mark { background:var(--mark); color:inherit; padding:0 2px; border-radius:3px }
.note { font-size:14px; color:var(--muted); margin-top:14px }
.btns { display:flex; gap:10px; margin-top:22px; flex-wrap:wrap }
button { font:inherit; font-weight:600; border:0; border-radius:10px; padding:12px 20px; cursor:pointer; flex:1; min-width:120px }
.yes { background:var(--yes); color:#fff } .no { background:var(--no); color:#fff }
.skip { background:transparent; color:var(--muted); border:1px solid var(--line) }
.nav { display:flex; justify-content:space-between; margin-top:14px; font-size:14px }
.nav button { flex:0; white-space:nowrap; padding:6px 10px; background:none; color:var(--muted); min-width:0; font-weight:400 }
.path { color:var(--muted); font-size:13px; font-family:ui-monospace,Menlo,monospace }
.help { color:var(--muted); font-size:14px; margin:0 0 18px }
.done { text-align:center; padding:40px 22px }
</style></head><body data-token="__TOKEN__"><main>
<p class="help">Would the suggested link help the reader? <b>Yes</b> = you would add it yourself.
<b>No</b> = unrelated topic or the link adds nothing. Shortcuts: Y / N / space (skip).</p>
<div class="top"><span id="count"></span><span id="stat"></span></div>
<div class="bar"><i id="prog"></i></div>
<div id="app"></div>
</main><script>
const TOKEN = document.body.dataset.token;
const items = __ITEMS__;
const MATCH_LABELS = { exact: "exact match", partial: "partial match", fanout: "fan-out", semantic: "semantic" };
let i = items.findIndex(x => x.ok === "");
if (i < 0) i = items.length;
const path = u => { try { return esc(new URL(u).pathname); } catch (e) { return esc(u); } };
const safeHref = u => /^https?:\\/\\//i.test(String(u ?? "").trim()) ? esc(String(u).trim()) : "#";
const esc = s => String(s ?? "").replace(/[&<>"]/g, c => ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;"}[c]));
function render() {
  const done = items.filter(x => x.ok !== "").length;
  document.getElementById("count").textContent = `Labelled ${done} of ${items.length}`;
  document.getElementById("stat").textContent = `Yes: ${items.filter(x=>x.ok==="1").length} · No: ${items.filter(x=>x.ok==="0").length}`;
  document.getElementById("prog").style.width = (items.length ? 100 * done / items.length : 100) + "%";
  const app = document.getElementById("app");
  if (i >= items.length) {
    app.innerHTML = `<div class="card done"><p class="q">Done - thanks!</p>
      <p>Your answers are saved. Next: internal-linking evaluate.</p>
      <div class="nav" style="justify-content:center"><button onclick="i=0;render()">← back to the start</button></div></div>`;
    return;
  }
  const it = items[i];
  const prev = it.ok === "1" ? "Your answer: Yes" : it.ok === "0" ? "Your answer: No" : "";
  const mtype = MATCH_LABELS[it.anchor_type] || it.anchor_type || "match";
  const psim = it.passage_similarity ? ` · passage ${Math.round(parseFloat(it.passage_similarity) * 100)}%` : "";
  app.innerHTML = `<div class="card">
    <p class="q">Add a link from “${esc(it.source_title)}” to “${esc(it.target_title)}”?</p>
    <div class="lbl">Page that would get the link</div>
    <div><a href="${safeHref(it.source_url)}" target="_blank" rel="noopener">${esc(it.source_title)}</a> <span class="path">${path(it.source_url)}</span></div>
    <div class="lbl">Page the link would point to</div>
    <div><a href="${safeHref(it.target_url)}" target="_blank" rel="noopener">${esc(it.target_title)}</a> <span class="path">${path(it.target_url)}</span></div>
    <div class="lbl">Phrase in the text that would carry the link (${esc(mtype)}${esc(psim)})</div>
    ${it.subquery ? `<div class="note" style="margin-top:6px">Sub-query: <b>${esc(it.subquery)}</b></div>` : ""}
    <div class="snip">${it.snippet || esc(it.anchor)}</div>
    ${it.in_menu === "1" ? `<div class="note">This page is already in the site menu - the question is about an extra link in the content.</div>` : ""}
    <div class="btns"><button class="yes" onclick="answer('1')">Yes (Y)</button>
      <button class="no" onclick="answer('0')">No (N)</button>
      <button class="skip" onclick="answer('')">Not sure / skip</button></div>
    <div class="nav"><button onclick="go(-1)">← previous</button><span style="color:var(--muted)">${prev}</span>
      <button onclick="go(1)">next →</button></div></div>`;
}
function go(d) { i = Math.max(0, Math.min(items.length, i + d)); render(); }
async function answer(v) {
  items[i].ok = v;
  await fetch("/label", {method:"POST", headers:{"Content-Type":"application/json", "X-Token": TOKEN}, body:JSON.stringify({idx:i, ok:v})});
  i++; render();
}
document.addEventListener("keydown", e => {
  if (e.key === "y" || e.key === "Y") answer("1");
  else if (e.key === "n" || e.key === "N") answer("0");
  else if (e.key === " ") { e.preventDefault(); answer(""); }
});
render();
</script></body></html>"""


def snippet(text: str, anchor: str, width: int = 160) -> str:
    """Source text excerpt with the anchor phrase highlighted (HTML)."""
    if not anchor:
        return ""
    m = re.search(re.escape(anchor), text, re.IGNORECASE)
    if not m:
        return ""
    start, end = max(0, m.start() - width), min(len(text), m.end() + width)
    before, after = text[start:m.start()], text[m.end():end]
    return (("…" if start else "") + html.escape(before) + f"<mark>{html.escape(m.group(0))}</mark>"
            + html.escape(after) + ("…" if end < len(text) else ""))


def make_handler(path, rows: list[dict], fields: list[str], items: list[dict], port: int, token: str):
    hosts = {f"127.0.0.1:{port}", f"localhost:{port}"}
    lock = threading.Lock()
    max_body = 1024 * 1024

    class Handler(BaseHTTPRequestHandler):
        def _check_host(self) -> bool:
            if self.headers.get("Host") not in hosts:
                self.send_response(403)
                self.end_headers()
                return False
            return True

        def do_GET(self):
            if not self._check_host():
                return
            with lock:
                snapshot = json.dumps(items, ensure_ascii=False).replace("</", "<\\/")
            body = PAGE.replace("__TOKEN__", token).replace("__ITEMS__", snapshot).encode()
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.end_headers()
            self.wfile.write(body)

        def do_POST(self):
            if not self._check_host():
                return
            try:
                n = int(self.headers.get("Content-Length") or 0)
            except ValueError:
                self.send_response(400)
                self.end_headers()
                return
            if n < 0 or n > max_body:
                self.close_connection = True
                self.send_response(413 if n > max_body else 400)
                self.end_headers()
                return
            raw = self.rfile.read(n) if n > 0 else b""
            if not secrets.compare_digest(self.headers.get("X-Token", ""), token):
                self.send_response(403)
                self.end_headers()
                return
            try:
                data = json.loads(raw or b"{}")
                idx, ok = int(data["idx"]), str(data["ok"])
                if not 0 <= idx < len(rows) or ok not in ("", "0", "1"):
                    raise ValueError("bad index or label")
            except (KeyError, TypeError, ValueError):
                self.send_response(400)
                self.end_headers()
                return
            with lock:
                rows[idx]["ok"] = items[idx]["ok"] = ok
                write_csv(path, rows, fields)
            self.send_response(204)
            self.end_headers()

        def log_message(self, *a):
            pass

    return Handler


class LocalHTTPServer(ThreadingHTTPServer):
    request_queue_size = 64


def serve(domain: str, port: int = 8765) -> None:
    ddir = data_dir(domain)
    path = ddir / "sample_to_label.csv"
    rows = read_csv(path)
    fields = list(rows[0].keys()) if rows else FIELDS
    texts = {p["url"]: re.sub(r"\s*¶\s*", " ", p.get("text_free", p["text"])) for p in read_jsonl(ddir / "pages.jsonl")}
    # the passage saved by `run` (context column); older samples fall back to the page text
    items = [{**r, "snippet": snippet(r.get("context") or texts.get(r["source_url"], ""), r.get("anchor", ""))}
             for r in rows]
    token = secrets.token_urlsafe(24)
    try:
        server = LocalHTTPServer(("127.0.0.1", port), make_handler(path, rows, fields, items, port, token))
    except OSError as e:
        sys.exit(f"! cannot listen on 127.0.0.1:{port} ({e.strerror}) - pick another port: "
                 f"internal-linking label --domain {domain} --port {port + 1}")
    print(f"labelling {len(rows)} pairs: http://localhost:{port}  (Ctrl+C to stop)")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


def add_parser(sub) -> None:
    p = sub.add_parser("label", help="label the sample in the browser (localhost)")
    p.add_argument("--domain", required=True)
    p.add_argument("--port", type=int, default=8765)
    p.set_defaults(func=lambda args: serve(args.domain, args.port))
