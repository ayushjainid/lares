"""Lares chat web app (`lares chat serve`, 127.0.0.1:8711), shown at /chat through `tailscale serve`.

Same protections as the approvals page: binds to 127.0.0.1, only your Tailscale login (when
`[approval] owner_login` is set), allowed hosts only, same-origin requests, a per-process token on
every request that changes something, and a strict Content-Security-Policy: Lares's own script
only, no inline code, no outside connections, no framing. Model replies are inserted as text, never
as HTML. Works whether or not the /chat prefix reaches it.
"""

from __future__ import annotations

import asyncio
import html
import json
import secrets
from datetime import datetime
from urllib.parse import urlparse

from starlette.applications import Starlette
from starlette.middleware import Middleware
from starlette.middleware.trustedhost import TrustedHostMiddleware
from starlette.requests import Request
from starlette.responses import HTMLResponse, JSONResponse, RedirectResponse, Response, StreamingResponse
from starlette.routing import Route

from ..audit import AuditLog
from ..config import Settings
from .files import FileRefused, extract
from .models import ChatModelError, Ollama
from .store import ChatStore
from .voice import MacSpeaker, VoiceError, Whisper

SECURITY_HEADERS = {
    "Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'; script-src 'self'; "
                               "connect-src 'self'; img-src 'self' blob:; media-src 'self' blob:; "
                               "form-action 'self'; frame-ancestors 'none'; base-uri 'none'",
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "same-origin",
    "Cache-Control": "no-store",
    "Permissions-Policy": "microphone=(self), camera=(), geolocation=()",
}
E = html.escape


def create_chat_app(settings: Settings, ollama: Ollama | None = None, tool_targets: list | None = None,
                    whisper: Whisper | None = None, speaker: MacSpeaker | None = None, ocr=None,
                    clock=None) -> Starlette:
    from .. import ui

    cfg = settings.chat
    store = ChatStore(settings.data_dir)
    audit = AuditLog(settings.audit_log_path)
    # Answers run as jobs on the Mac, apart from the browser's connection: leaving the page (or the phone
    # locking) doesn't stop one, and coming back reattaches to it. Kept in memory only, never on disk.
    jobs: dict[str, dict] = {}
    tasks: set[asyncio.Task] = set()
    ollama = ollama or Ollama(cfg.ollama_url)
    if tool_targets is None:
        tool_targets = list(cfg.tool_servers) + (["http://127.0.0.1:8706/mcp"] if settings.gateway.enabled else [])
    if whisper is None and cfg.whisper_url:
        whisper = Whisper(cfg.whisper_url)
    if speaker is None and cfg.speak and MacSpeaker.available():
        speaker = MacSpeaker(cfg.voice)
    if ocr is None:
        from ..documents.ocr import default_engine

        ocr = default_engine()
    csrf = secrets.token_urlsafe(32)
    allowed_hosts = settings.approval.allowed_hosts
    max_upload = cfg.max_upload_mb * 1_000_000

    def now() -> datetime:
        return clock() if clock is not None else datetime.now().astimezone()

    def base(request: Request) -> str:
        return "/chat" if request.url.path.startswith("/chat") else ""

    def owner_ok(request: Request) -> bool:
        expected = settings.approval.owner_login
        if expected is None:
            return True
        login = request.headers.get("tailscale-user-login")
        return bool(login) and login.lower() == expected.lower()

    def same_origin(request: Request) -> bool:
        site = request.headers.get("sec-fetch-site")
        if site is not None:
            return site in ("same-origin", "none")
        origin = request.headers.get("origin")
        if origin is None:
            return True
        return origin != "null" and urlparse(origin).hostname in allowed_hosts

    def guard(request: Request, write: bool = False) -> Response | None:
        if not owner_ok(request):
            return JSONResponse({"error": "not allowed"}, status_code=403, headers=SECURITY_HEADERS)
        if write and (not same_origin(request)
                      or not secrets.compare_digest(request.headers.get("x-lares-csrf", ""), csrf)):
            return JSONResponse({"error": "refused (cross-site request)"}, status_code=403, headers=SECURITY_HEADERS)
        return None

    def j(data, status: int = 200) -> JSONResponse:
        return JSONResponse(data, status_code=status, headers=SECURITY_HEADERS)

    def conv_or_404(cid: str):
        conv = store.get(cid)
        return conv

    # ------------------------------------------------------------ page and script
    async def page(request: Request) -> Response:
        if not owner_ok(request):
            return HTMLResponse("Not allowed", status_code=403, headers=SECURITY_HEADERS)
        if request.url.path == "/chat":
            return RedirectResponse("/chat/", status_code=307)
        chosen = request.cookies.get("lares_mode")
        mode = chosen if chosen in (ui.DAY, ui.EVENING) else ui.mode_at(now(), settings.today)
        b = base(request)
        q = (request.query_params.get("q") or "")[:400]
        body = (ui.header(mode, "chat", now(), settings.today, home=cfg.today_url, chat_url=f"{b}/")
                + f'<main class=chat id=chat data-base="{E(b)}" data-csrf="{csrf}" data-wiki="{1 if wiki_on() else 0}" '
                  f'data-model="{E(cfg.default_model)}" data-q="{E(q)}" data-today="{E(cfg.today_url or "")}/" '
                  f'data-working="{E(ui.say(settings.today, "chat_working", "Working on the Mac · you can leave this page"))}">'
                + CHAT_BODY.replace("<!--MEM-->", mem_link(b))
                .replace("@EMPTY@", E(ui.say(settings.today, "chat_empty", "What would you like to look at?")))
                + f'<script src="{E(b)}/static/chat.js"></script></main>')
        return HTMLResponse(ui.shell("Chat · Lares", body, mode) .replace("</style>", CHAT_CSS + "</style>", 1),
                            headers=SECURITY_HEADERS)

    # ------------------------------------------------------------ memories (no script: plain forms)
    def form_ok(request: Request, form) -> bool:
        return same_origin(request) and secrets.compare_digest(str(form.get("csrf", "")), csrf)

    async def memories(request: Request) -> Response:
        if not owner_ok(request):
            return HTMLResponse("Not allowed", status_code=403, headers=SECURITY_HEADERS)
        from ..memory import all_memories

        chosen = request.cookies.get("lares_mode")
        mode = chosen if chosen in (ui.DAY, ui.EVENING) else ui.mode_at(now(), settings.today)
        b = base(request)
        pending = store.suggestions("pending")
        learned = [m for m in all_memories(settings) if "chat" in m.tags]
        learned.sort(key=lambda m: m.created, reverse=True)
        cards = []
        for sug in pending:
            about = f" · about {E(sug.about)}" if sug.about else ""
            cards.append(
                f'<article class="card mem"><p class=label>{E(sug.category)}{about}</p>'
                f'<form method=post action="{E(b)}/memories/{E(sug.id)}/save">'
                f'<input type=hidden name=csrf value="{csrf}">'
                f'<label class=sr for="t{E(sug.id)}">Memory text</label>'
                f'<textarea id="t{E(sug.id)}" name=text rows=2 maxlength=600>{E(sug.text)}</textarea>'
                f'<button class="btn primary">Save</button></form>'
                f'<form method=post action="{E(b)}/memories/{E(sug.id)}/dismiss">'
                f'<input type=hidden name=csrf value="{csrf}"><button class=btn>Dismiss</button></form>'
                f'</article>')
        rows = "".join(
            f'<li><div class=grow><p>{E(m.text)}</p><p class=muted>{E(m.created[:10])}'
            f'{" · " + E(m.category) if m.category else ""}</p></div>'
            f'<form method=post action="{E(b)}/memories/forget/{E(m.id)}"><input type=hidden name=csrf value="{csrf}">'
            f'<button class=btn>Forget</button></form></li>' for m in learned)
        msg = {"saved": "Saved.", "dismissed": "Dismissed.", "forgotten": "Forgotten.",
               "error": "That didn't work; it may already have been handled."}.get(request.query_params.get("done", ""), "")
        body = (ui.header(mode, "chat", now(), settings.today, home=cfg.today_url, chat_url=f"{b}/")
                + '<main class=prose><h1>Memories</h1>'
                + (f'<p class=note role=status>{E(msg)}</p>' if msg else "")
                + "<p class=muted>Facts the local model noticed in what you typed in chat. Nothing is saved "
                  "until you press Save; edit the wording first if you like. Saved memories stay on this Mac "
                  "and count as private, like the journal.</p>"
                + f"<h2>To review ({len(pending)})</h2>"
                + ("".join(cards) or "<p class=muted>Nothing waiting.</p>")
                + f"<h2>Learned from chat ({len(learned)})</h2>"
                + (f"<ul class=list>{rows}</ul>" if rows else "<p class=muted>None yet.</p>")
                + f'<p><a href="{E(b)}/">Back to chat</a></p></main>')
        return HTMLResponse(ui.shell("Memories · Lares", body, mode).replace("</style>", CHAT_CSS + "</style>", 1),
                            headers=SECURITY_HEADERS)

    def _choosing(r: dict) -> str:
        from .router import latest_redteam, ram_gb
        from .router import report as model_report

        try:
            ms = ollama.models()
        except ChatModelError:
            ms = []
        from ..dev.golden import latest as latest_golden

        m = model_report(r, ms, ram_gb(), latest_redteam(settings.data_dir), cfg.default_model, cfg.fast_model,
                         latest_golden(settings.data_dir))
        verdict = {"this_mac_is_enough": "This Mac is enough for how you use Lares.",
                   "more_memory_would_help": "More memory would help.",
                   "not_enough_data": "Not enough chats yet to judge."}[m["verdict"]]
        rows = "".join(f"<tr><th scope=row>{E(x['name'])}</th><td>{x['size_gb'] if x['size_gb'] is not None else '–'} GB"
                       f"</td><td>{E(x['fits'])}</td><td>{x['tokens_per_s'] if x['tokens_per_s'] is not None else '–'}</td>"
                       f"<td>{E(x['golden'] or 'not run')}</td>"
                       f"<td>{E(x['redteam'] or 'not run')}</td></tr>" for x in m["models"])
        return (f"<h2>Choosing a model</h2><p><b>{E(verdict)}</b></p><ul>"
                + "".join(f"<li>{E(w)}</li>" for w in m["why"]) + "</ul>"
                + (f"<table class=stats><thead><tr><th></th><th>Size</th><th>Fits this {m['ram_gb']:g} GB Mac</th>"
                   f"<th>Writing (tokens/s)</th><th>Golden eval</th><th>Injection eval</th></tr></thead>"
                   f"<tbody>{rows}</tbody></table>" if rows else "")
                + (f"<p class=muted>A model about twice the size of {E(cfg.default_model)} would need roughly "
                   f"{m['bigger_model_needs_gb']} GB.</p>" if m["bigger_model_needs_gb"] else ""))

    async def health(request: Request) -> Response:
        if not owner_ok(request):
            return HTMLResponse("Not allowed", status_code=403, headers=SECURITY_HEADERS)
        from .health import report

        chosen = request.cookies.get("lares_mode")
        mode = chosen if chosen in (ui.DAY, ui.EVENING) else ui.mode_at(now(), settings.today)
        b = base(request)
        r = report(store, now())

        def cell(v, unit=""):
            return "–" if v is None else f"{v}{unit}"

        def row(label, s):
            return (f"<tr><th scope=row>{E(label)}</th><td>{s['turns']}</td><td>{cell(s['first_word_s'], ' s')}</td>"
                    f"<td>{cell(s['median_s'], ' s')}</td><td>{cell(s['p90_s'], ' s')}</td>"
                    f"<td>{cell(s['tokens_per_s'])}</td><td>{cell(s['reading_tokens_per_s'])}</td>"
                    f"<td>{cell(s['tool_error_pct'], '%')}</td><td>{cell(s['search_found_pct'], '%')}</td>"
                    f"<td>{s['errors']}</td></tr>")
        head = ("<tr><th></th><th>Turns</th><th>First word</th><th>Typical answer</th><th>Slowest 10%</th>"
                "<th>Writing (tokens/s)</th><th>Reading (tokens/s)</th><th>Tool errors</th>"
                "<th>Searches that found something</th><th>Errors</th></tr>")
        models = "".join(row(m, s) for m, s in r["by_model"].items())
        hints = "".join(f"<li>{E(h)}</li>" for h in r["hints"])
        body = (ui.header(mode, "chat", now(), settings.today, home=cfg.today_url, chat_url=f"{b}/")
                + "<main class=prose><h1>Chat health</h1><p class=muted>Numbers about each chat turn on this Mac: "
                  "timings, speed, tool calls and whether searches found anything. No message text is kept here. "
                  "Writing is how fast the model produces its answer; reading is how fast it takes in your "
                  "question, memories and tool results (Ollama's own timing).</p>"
                + f"<table class=stats><thead>{head}</thead><tbody>{row('Last 7 days', r['week'])}"
                  f"{row('Last 30 days', r['month'])}</tbody></table>"
                + (f"<h2>By model (30 days)</h2><table class=stats><thead>{head}</thead><tbody>{models}</tbody></table>"
                   if models else "")
                + (f"<h2>Worth a look</h2><ul>{hints}</ul>" if hints else "")
                + _choosing(r)
                + f'<p><a href="{E(b)}/">Back to chat</a></p></main>')
        return HTMLResponse(ui.shell("Chat health · Lares", body, mode).replace("</style>", CHAT_CSS + "</style>", 1),
                            headers=SECURITY_HEADERS)

    async def memory_action(request: Request) -> Response:
        if not owner_ok(request):
            return HTMLResponse("Not allowed", status_code=403, headers=SECURITY_HEADERS)
        form = await request.form(max_files=0, max_fields=4)
        if not form_ok(request, form):
            return HTMLResponse("Refused (cross-site request)", status_code=403, headers=SECURITY_HEADERS)
        from . import learn as L

        sid, action = request.path_params["sid"], request.path_params["action"]
        done = "error"
        try:
            if action == "save":
                L.save(settings, store, sid, now(), str(form.get("text") or "")[:600])
                done = "saved"
            elif action == "dismiss":
                L.dismiss(settings, store, sid)
                done = "dismissed"
        except ValueError:
            done = "error"
        return RedirectResponse(f"{base(request)}/memories?done={done}", status_code=303)

    async def memory_forget(request: Request) -> Response:
        if not owner_ok(request):
            return HTMLResponse("Not allowed", status_code=403, headers=SECURITY_HEADERS)
        form = await request.form(max_files=0, max_fields=2)
        if not form_ok(request, form):
            return HTMLResponse("Refused (cross-site request)", status_code=403, headers=SECURITY_HEADERS)
        from ..memory import MemoryError_, forget

        mid = request.path_params["mid"]
        try:
            ok = forget(settings, mid)
        except MemoryError_:
            ok = False
        audit.append("chat", "memory_forgotten", memory=mid[:20], found=ok)
        return RedirectResponse(f"{base(request)}/memories?done={'forgotten' if ok else 'error'}", status_code=303)

    def mem_link(b: str) -> str:
        n = len(store.suggestions("pending")) if store.path.exists() else 0
        return (f'<a class="btn quiet" href="{E(b)}/memories">Memories{f" · {n} to review" if n else ""}</a>'
                f'<a class="btn quiet" href="{E(b)}/health">Health</a>')

    async def script(request: Request) -> Response:
        from .chat_js import SCRIPT

        return Response(SCRIPT, media_type="text/javascript", headers=SECURITY_HEADERS)

    async def shell_script(request: Request) -> Response:
        return Response(ui.SHELL_JS, media_type="text/javascript", headers=SECURITY_HEADERS)

    async def charts_script(request: Request) -> Response:
        from ..charts_js import SCRIPT

        return Response(SCRIPT, media_type="text/javascript", headers=SECURITY_HEADERS)

    # ------------------------------------------------------------ JSON API
    async def models(request: Request) -> Response:
        if (err := guard(request)) is not None:
            return err
        try:
            ms = ollama.models(refresh=request.query_params.get("refresh") == "1")
        except ChatModelError as exc:
            return j({"models": [], "error": str(exc), "default": cfg.default_model})
        from .router import AUTO, effective_fast

        out = [m.public() for m in ms]
        names = {m.name for m in ms}
        fast = effective_fast(cfg.fast_model, ms, cfg.default_model)
        if fast and cfg.default_model in names:
            out.insert(0, {"name": AUTO, "label": f"auto · {fast} for quick questions, else {cfg.default_model}",
                           "tools": True, "vision": False, "size_gb": 0, "family": ""})
        return j({"models": out, "default": AUTO if fast and cfg.default_model in names else cfg.default_model})

    async def voice(request: Request) -> Response:
        if (err := guard(request)) is not None:
            return err
        return j({"input": whisper is not None, "speak": speaker is not None})

    async def conversations(request: Request) -> Response:
        if request.method == "POST":
            if (err := guard(request, write=True)) is not None:
                return err
            body = await request.json()
            model = str(body.get("model") or cfg.default_model)[:120]
            return j(store.create(model).public())  # the page sends "auto" when a fast model is ready
        if (err := guard(request)) is not None:
            return err
        return j({"conversations": [{**c.public(), "running": c.id in jobs} for c in store.list()]})

    async def conversation(request: Request) -> Response:
        if (err := guard(request)) is not None:
            return err
        conv = conv_or_404(request.path_params["cid"])
        if conv is None:
            return j({"error": "not found"}, 404)
        files = {}
        msgs = store.messages(conv.id)
        for m in msgs:
            for fid in m.files:
                if (f := store.file(fid, conv.id)) is not None:
                    files[fid] = f.public()
        return j({"conversation": conv.public(), "messages": [m.public() for m in msgs], "files": files,
                  "cards": store.cards(conv.id), "vault_url": (settings.chat.today_url or "") + "/vault/open/",
                  "running": conv.id in jobs, "wiki": wiki_on()})

    async def remove(request: Request) -> Response:
        if (err := guard(request, write=True)) is not None:
            return err
        if (job := jobs.pop(request.path_params["cid"], None)) is not None:
            job["task"].cancel()  # deleting a chat stops its answer, so nothing is saved to it afterwards
        ok = store.delete(request.path_params["cid"])
        audit.append("chat", "chat_removed", conversation=request.path_params["cid"][:20], found=ok)
        return j({"removed": ok})

    def wiki_on() -> bool:
        return bool(settings.obsidian.vault and settings.obsidian.wiki_folder)

    async def save_wiki(request: Request) -> Response:
        """The owner pressed "Save to wiki": file this answer (and the question before it) in Wiki/Outputs."""
        if (err := guard(request, write=True)) is not None:
            return err
        from ..notes import wiki as W

        conv = conv_or_404(request.path_params["cid"])
        if conv is None:
            return j({"error": "not found"}, 404)
        msgs = store.messages(conv.id)
        mid = request.path_params["mid"]
        idx = next((i for i, m in enumerate(msgs) if m.id == mid and m.role == "assistant"), None)
        if idx is None:
            return j({"error": "not found"}, 404)
        question = next((m.content for m in reversed(msgs[:idx]) if m.role == "user"), "")
        try:
            path = W.save_answer(settings, question, msgs[idx].content, now().date())
        except (W.WikiError, OSError) as exc:
            return j({"error": str(exc)[:200]}, 400)
        audit.append("chat", "answer_saved_to_wiki", conversation=conv.id[:20], chars=len(msgs[idx].content))
        return j({"saved": path})

    async def upload(request: Request) -> Response:
        if (err := guard(request, write=True)) is not None:
            return err
        conv = conv_or_404(request.path_params["cid"])
        if conv is None:
            return j({"error": "not found"}, 404)
        if int(request.headers.get("content-length") or 0) > max_upload + 100_000:
            return j({"error": f"files can be up to {cfg.max_upload_mb} MB"}, 413)
        async with request.form(max_files=1, max_fields=2, max_part_size=max_upload) as form:
            up = form.get("file")
            if up is None or not hasattr(up, "read"):
                return j({"error": "no file"}, 400)
            name = str(up.filename or "file")
            data = await up.read(max_upload + 1)
        if len(data) > max_upload:
            return j({"error": f"files can be up to {cfg.max_upload_mb} MB"}, 413)
        try:
            ex = extract(name, data, ocr=ocr)
        except FileRefused as exc:
            return j({"error": str(exc)}, 415)
        f = store.add_file(conv.id, ex.name, ex.kind, data, ex.text, ex.pages, ex.keep_bytes, ex.suffix)
        audit.append("chat", "chat_file", conversation=conv.id, kind=ex.kind, size=len(data), chars=len(ex.text))
        return j(f.public())

    def push(job: dict, line: str | None) -> None:
        if line is None:
            job["done"] = True
        else:
            job["events"].append(line)
        wake, job["wake"] = job["wake"], asyncio.Event()
        wake.set()

    async def follow(job: dict):
        """Every event of a job from the start, then live ones until it ends."""
        i = 0
        while True:
            wake = job["wake"]
            while i < len(job["events"]):
                yield job["events"][i]
                i += 1
            if job["done"]:
                return
            await wake.wait()

    def stream_of(job: dict) -> StreamingResponse:
        return StreamingResponse(follow(job), media_type="application/x-ndjson",
                                 headers={**SECURITY_HEADERS, "X-Accel-Buffering": "no"})

    async def attach(request: Request) -> Response:
        if (err := guard(request)) is not None:
            return err
        job = jobs.get(request.path_params["cid"])
        if job is None:
            return j({"running": False}, 404)
        return stream_of(job)

    async def send(request: Request) -> Response:
        if (err := guard(request, write=True)) is not None:
            return err
        conv = conv_or_404(request.path_params["cid"])
        if conv is None:
            return j({"error": "not found"}, 404)
        body = await request.json()
        text = str(body.get("text") or "")[:8000]
        file_ids = [str(x) for x in (body.get("files") or [])][:5]
        model = str(body.get("model") or conv.model or cfg.default_model)[:120]
        from .engine import run_turn

        if conv.id in jobs:
            return j({"error": "Still answering your last message in this chat."}, 409)
        job = {"events": [], "done": False, "wake": asyncio.Event()}
        jobs[conv.id] = job

        async def produce():
            try:
                async for ev in run_turn(settings, store, conv, text, file_ids, model, ollama, tool_targets, now()):
                    push(job, json.dumps(ev) + "\n")
            except Exception as exc:  # noqa: BLE001 - always end the stream with a readable error
                audit.append("chat", "chat_error", conversation=conv.id, error=type(exc).__name__)
                push(job, json.dumps({"type": "error", "message": "Something went wrong on the Mac; try again."}) + "\n")
            finally:
                jobs.pop(conv.id, None)
                push(job, None)

        task = asyncio.create_task(produce())
        job["task"] = task
        tasks.add(task)
        task.add_done_callback(tasks.discard)
        return stream_of(job)

    async def transcribe(request: Request) -> Response:
        if (err := guard(request, write=True)) is not None:
            return err
        if whisper is None:
            return j({"error": "voice input isn't set up (see [chat] whisper_url)"}, 404)
        data = await request.body()
        try:
            text = whisper.transcribe(data)
        except VoiceError as exc:
            return j({"error": str(exc)}, 400)
        audit.append("chat", "chat_voice_in", bytes=len(data), chars=len(text))
        return j({"text": text})

    async def speak(request: Request) -> Response:
        if (err := guard(request, write=True)) is not None:
            return err
        if speaker is None:
            return j({"error": "spoken replies need macOS"}, 404)
        body = await request.json()
        try:
            audio = speaker.speak(str(body.get("text") or ""))
        except VoiceError as exc:
            return j({"error": str(exc)}, 400)
        audit.append("chat", "chat_voice_out", chars=len(str(body.get("text") or "")), bytes=len(audio))
        return Response(audio, media_type="audio/mp4", headers=SECURITY_HEADERS)

    async def healthz(request: Request) -> Response:
        return Response("ok", media_type="text/plain")

    from ..broker import sessions as SS

    sess = SS.Sessions(settings)
    signin_url = f"{cfg.today_url}/signin"

    async def session_script(request: Request) -> Response:
        js = SS.idle_script(sess.idle_minutes(), signin_url, "/chat") if sess.enabled else ""
        return Response(js, media_type="text/javascript", headers=SECURITY_HEADERS)

    async def session_ping(request: Request) -> Response:
        if request.headers.get("x-lares-ping") != "1" or not same_origin(request):
            return j({"error": "forbidden"}, 403)
        return j({"ok": True})

    async def signin_redirect(request: Request) -> Response:  # chat on its own address: sign in on Today's
        q = request.url.query
        return RedirectResponse(signin_url + (f"?{q}" if q else ""), status_code=303, headers=SECURITY_HEADERS)

    routes = []
    if cfg.today_url:
        routes.append(Route("/signin", signin_redirect))
    for prefix in ("", "/chat"):
        routes += [
            Route(prefix + "/", page) if prefix == "" else Route("/chat/", page),
            Route(prefix + "/static/chat.js", script),
            Route(prefix + "/static/shell.js", shell_script),
            Route("/static/charts.js", charts_script),
            Route(prefix + "/static/session.js", session_script),
            Route(prefix + "/session/ping", session_ping, methods=["POST"]),
            Route(prefix + "/api/models", models),
            Route(prefix + "/api/voice", voice),
            Route(prefix + "/api/conversations", conversations, methods=["GET", "POST"]),
            Route(prefix + "/api/conversations/{cid:str}", conversation),
            Route(prefix + "/api/conversations/{cid:str}/remove", remove, methods=["POST"]),
            Route(prefix + "/api/conversations/{cid:str}/files", upload, methods=["POST"]),
            Route(prefix + "/api/conversations/{cid:str}/send", send, methods=["POST"]),
            Route(prefix + "/api/conversations/{cid:str}/stream", attach),
            Route(prefix + "/api/conversations/{cid:str}/messages/{mid:int}/wiki", save_wiki, methods=["POST"]),
            Route(prefix + "/api/transcribe", transcribe, methods=["POST"]),
            Route(prefix + "/api/speak", speak, methods=["POST"]),
            Route(prefix + "/memories", memories),
            Route(prefix + "/health", health),
            Route(prefix + "/memories/forget/{mid:str}", memory_forget, methods=["POST"]),
            Route(prefix + "/memories/{sid:str}/{action:str}", memory_action, methods=["POST"]),
        ]
    routes += [Route("/chat", page), Route("/healthz", healthz)]
    return Starlette(routes=routes, middleware=[
        Middleware(TrustedHostMiddleware, allowed_hosts=allowed_hosts),
        Middleware(SS.SignInGate, sessions=sess, open_paths=("/healthz", "/signin", "/static/session.js",
                                                              "/chat/static/session.js"),
                   signin_url=signin_url, next_prefix="/chat")])


def _svg(d: str, size: int = 17, stroke: str = "1.9") -> str:
    return (f'<svg width={size} height={size} viewBox="0 0 24 24" fill=none stroke=currentColor '
            f'stroke-width={stroke} stroke-linecap=round stroke-linejoin=round aria-hidden=true><path d="{d}"/></svg>')


_PLUS = _svg("M12 5v14M5 12h14", 16, "2")
_CLIP = _svg("M21 11.5l-8.6 8.6a5.5 5.5 0 0 1-7.8-7.8l8.6-8.6a3.7 3.7 0 0 1 5.2 5.2l-8.6 8.6"
             "a1.8 1.8 0 0 1-2.6-2.6l7.9-7.9")
_MIC = _svg("M12 3a3 3 0 0 0-3 3v6a3 3 0 0 0 6 0V6a3 3 0 0 0-3-3zM19 11a7 7 0 0 1-14 0M12 18v3")
_UP = _svg("M12 19V5M5 12l7-7 7 7", 17, "2.2")

CHAT_BODY = """
<div class=chat-grid>
 <aside class=chat-side aria-label="Conversations">
  <button type=button class="btn new" id=new-chat>@PLUS@New chat</button>
  <p class=side-label>Recent</p>
  <ul id=convs class=convs></ul>
 </aside>
 <section class=chat-main>
  <div class=chat-top>
   <h1 id=conv-title class=conv-title>New chat</h1>
   <div id=conv-actions class=conv-actions></div>
   <div class=tools>
    <label class=sr for=model>Model</label><select id=model title="Local model"></select>
    <span id=model-note class="muted small" hidden></span>
    <button type=button class="btn quiet" id=voice-mode aria-pressed=false hidden>Voice mode</button>
    <!--MEM-->
   </div>
  </div>
  <div id=log class=log aria-live=polite></div>
  <div id=empty class=empty>
   <p class=empty-h>@EMPTY@</p>
   <p class="muted">Answers come from your local model and the Lares tools on this Mac.</p>
   <div class=starters>
    <button type=button class=starter>What did I spend on dining out last month?</button>
    <button type=button class=starter>What subscriptions renew this week?</button>
    <button type=button class=starter>When is my next checkup due?</button>
    <button type=button class=starter>What should I pack for a 5-day trip?</button>
   </div>
  </div>
  <form id=composer class=composer>
   <div id=chips class=chips></div>
   <label class=sr for=text>Message</label>
   <textarea id=text rows=1 placeholder="Ask about your money, health, notes, plans…"></textarea>
   <div class=row>
    <label class="btn quiet icon" title="Attach files">@CLIP@<span class=sr>Attach</span><input id=file type=file
      multiple hidden accept=".pdf,.txt,.md,.csv,.json,image/png,image/jpeg,image/webp,image/gif"></label>
    <button type=button class="btn quiet icon" id=mic hidden title="Talk">@MIC@<span class=sr>Talk</span></button>
    <span id=status class="muted small" role=status></span>
    <button type=submit class="btn primary send" id=send title="Send">@UP@<span class=sr>Send</span></button>
   </div>
  </form>
  <p class=fine>Answered on this Mac. Nothing here leaves it without your approval on Today.</p>
 </section>
</div>
""".replace("@PLUS@", _PLUS).replace("@CLIP@", _CLIP).replace("@MIC@", _MIC).replace("@UP@", _UP)

CHAT_CSS = """
[hidden]{display:none!important}
.chat-grid{display:grid;grid-template-columns:260px minmax(0,1fr);gap:40px;min-height:calc(100vh - 120px)}
.chat-side{display:flex;flex-direction:column;gap:6px;padding-top:4px;position:sticky;top:16px;align-self:start;
max-height:calc(100vh - 32px);overflow:auto}
.chat-side .new{justify-content:flex-start;width:100%}
.side-label{font-size:12px;color:var(--muted);margin:14px 10px 2px;font-weight:500}
.convs{list-style:none;margin:0;padding:0;display:flex;flex-direction:column;gap:1px}
.convs button{width:100%;justify-content:flex-start;text-align:left;background:none;border:0;border-radius:10px;
padding:0 10px;min-height:34px;color:var(--muted);font:inherit;font-size:14px;cursor:pointer;display:block;
white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.convs button:hover{background:var(--soft);color:var(--ink)}
.convs button[aria-current]{background:var(--soft);color:var(--ink);font-weight:500}
.chat-main{display:flex;flex-direction:column;gap:16px;min-width:0;max-width:1100px;width:100%;justify-self:center}
.chat-top{display:flex;align-items:center;gap:8px 12px;flex-wrap:wrap;padding:4px 0 12px;border-bottom:1px solid var(--line)}
.conv-title{font:650 19px/1.2 var(--display);letter-spacing:-.01em;
flex:1 1 200px;min-width:0;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.conv-actions{display:flex;align-items:center;gap:6px;font-size:13px}
.tools{display:flex;align-items:center;gap:4px;flex-wrap:wrap}
.chat-top select{min-height:34px;font-size:13.5px;padding:0 32px 0 12px;color:var(--ink);border-radius:999px;
background-color:var(--card)}
#model:empty{display:none}
.log{display:flex;flex-direction:column;gap:22px;flex:1}
.log:empty{display:none}
.msg{line-height:1.65;overflow-wrap:anywhere}
.msg.user{align-self:flex-end;max-width:80%;background:var(--health-soft);padding:10px 15px;border-radius:18px 18px 6px 18px}
.msg.assistant{align-self:stretch;max-width:84ch}
.msg.assistant:empty:before,.msg.assistant>div:first-child:empty:before{content:"";display:inline-block;width:8px;
height:8px;border-radius:50%;background:var(--muted);animation:pulse 1.2s ease-in-out infinite}
@keyframes pulse{50%{opacity:.25}}
@media (prefers-reduced-motion:reduce){.msg.assistant>div:first-child:empty:before{animation:none}}
.msg.error{color:var(--danger)}
.msg p{margin:0 0 10px}.msg p:last-child{margin:0}.msg ul{margin:4px 0 10px;padding-left:20px}
.msg li{margin:2px 0}.msg strong{font-weight:600}
.msg code{font:13px ui-monospace,Menlo,monospace;background:var(--soft);padding:1px 5px;border-radius:4px}
.msg pre{background:var(--soft);padding:10px 12px;border-radius:8px;overflow:auto;white-space:pre-wrap}
.msg .meta{font-size:12px;color:var(--muted);margin-top:8px}
.doccards{display:grid;grid-template-columns:repeat(auto-fill,minmax(220px,1fr));gap:10px;margin-top:12px}
.doccard{display:flex;flex-direction:column;gap:4px;padding:12px 14px;border:1px solid var(--line);border-radius:12px;
background:var(--card)}.doccard b{font-size:15px}.doccard span{font-size:13px;color:var(--muted)}
.doccard a{align-self:flex-start;margin-top:6px}
.msg .btn{margin-top:10px}
.note{font-size:13px;color:var(--muted)}
.empty{display:flex;flex-direction:column;gap:8px;padding:12vh 0 24px}
.empty-h{font:700 30px/1.15 var(--display);letter-spacing:-.02em;color:var(--ink);max-width:22ch}
.starters{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:8px;margin-top:14px}
.starter{justify-content:flex-start;text-align:left;height:auto;padding:12px 16px;color:var(--ink);font-weight:450;
border-radius:14px;
white-space:normal;line-height:1.4}
.starter:hover{border-color:var(--health-fill);background:var(--health-soft)}
.composer{display:flex;flex-direction:column;gap:6px;background:var(--card);border:1px solid var(--line);
border-radius:20px;padding:10px 10px 8px 16px;position:sticky;bottom:12px;box-shadow:0 8px 28px -14px rgba(16,24,40,.28)}
.composer:focus-within{border-color:var(--link);box-shadow:0 0 0 3px var(--accent-soft)}
.composer textarea{width:100%;border:0;background:transparent;color:var(--ink);font:inherit;font-size:15px;resize:none;
min-height:26px;max-height:40vh;padding:4px 0;box-shadow:none}
.composer textarea:focus{box-shadow:none}
.composer .row{display:flex;align-items:center;gap:4px}
.composer .row .small{flex:1;min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;padding-left:6px}
.btn.icon{width:34px;min-height:34px;padding:0}
.btn.send{width:34px;min-height:34px;padding:0;border-radius:50%;margin-left:auto}
.fine{font-size:12px;color:var(--muted);text-align:center;margin-top:-6px}
.chips:empty{display:none}.chips{display:flex;gap:6px;flex-wrap:wrap}
.chip{font-size:13px;background:var(--soft);border:0;border-radius:999px;padding:4px 4px 4px 12px}
.chip button{border:0;background:none;color:var(--muted);cursor:pointer;min-height:24px;padding:0 6px}
#mic[aria-pressed=true],#voice-mode[aria-pressed=true]{background:var(--accent);color:var(--on-accent)}
.stats{border-collapse:collapse;width:100%;font-size:13px}.stats th,.stats td{padding:8px 10px;text-align:left;
border-bottom:1px solid var(--line);white-space:nowrap}.stats thead th{color:var(--muted);font-weight:500}
.stats tbody th{font-weight:500}
main.prose{max-width:1100px;padding-top:8px}main.prose h2{margin-top:12px}
main.prose:has(.stats){overflow-x:auto}
.mem form{display:inline-block;margin:8px 8px 0 0}.mem form:first-of-type{display:block}
.mem textarea{width:100%;min-height:80px}
.sr{position:absolute;width:1px;height:1px;overflow:hidden;clip:rect(0 0 0 0);white-space:nowrap}.small{font-size:13px}
@media (pointer:coarse){.btn.icon,.btn.send{width:44px;min-height:44px}.convs button{min-height:44px}}
@media (max-width:760px){.chat-grid{grid-template-columns:1fr;gap:12px;align-content:start;min-height:0}
.chat-main{min-height:calc(100vh - 170px)}.tools{flex-wrap:nowrap}.chat-top select{max-width:150px}
.conv-title{flex-basis:100%;order:-1}
.chat-side{position:static;flex-direction:row;align-items:center;overflow-x:auto;max-height:none}
.chat-side .new{width:auto;flex:none}.side-label{display:none}
.convs{flex-direction:row;gap:4px}.convs button{max-width:200px;background:var(--soft)}
.starters{grid-template-columns:1fr}.empty{padding-top:4vh}.empty-h{font-size:26px}
.composer{bottom:calc(76px + env(safe-area-inset-bottom))}}
"""
