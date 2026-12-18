"""The Lares chat page script, served from the page's own origin (CSP script-src 'self').

Model replies are added to the page with textContent only (a tiny Markdown subset is rebuilt as
DOM nodes), so a reply can never inject a link, image or script. Voice: the page records with the
microphone, converts to 16 kHz mono WAV itself and sends it to the Mac; spoken replies are audio
files made by macOS on the Mac. The browser's own speech recognition is never used.
"""

SCRIPT = r"""
(function () {
  "use strict";
  var root = document.getElementById("chat");
  if (!root) return;
  var BASE = root.getAttribute("data-base") || "";
  var CSRF = root.getAttribute("data-csrf");
  var $ = function (id) { return document.getElementById(id); };
  var log = $("log"), text = $("text"), form = $("composer"), sel = $("model"), note = $("model-note");
  var chips = $("chips"), statusEl = $("status"), sendBtn = $("send"), mic = $("mic"), vm = $("voice-mode");
  var titleEl = $("conv-title"), actions = $("conv-actions"), empty = $("empty");
  function setTitle(t) { titleEl.textContent = t || "New chat"; }
  function showEmpty(on) { empty.hidden = !on; }
  function grow() {
    text.style.height = "auto"; text.style.height = Math.min(text.scrollHeight, window.innerHeight * 0.4) + "px";
  }
  text.addEventListener("input", grow);
  Array.prototype.forEach.call(document.querySelectorAll(".starter"), function (b) {
    b.addEventListener("click", function () { send(b.textContent); });
  });
  var state = { conv: null, files: [], models: {}, busy: false, voiceIn: false, speak: false, voiceMode: false,
                ctl: null };
  var player = new Audio();

  function api(path, opts) {
    opts = opts || {};
    opts.headers = opts.headers || {};
    if (opts.method && opts.method !== "GET") opts.headers["X-Lares-CSRF"] = CSRF;
    opts.credentials = "same-origin";
    return fetch(BASE + path, opts);
  }
  function json(path, body) {
    return api(path, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body || {}) });
  }
  function el(tag, cls, txt) {
    var e = document.createElement(tag);
    if (cls) e.className = cls;
    if (txt != null) e.textContent = txt;
    return e;
  }
  function setStatus(s) { statusEl.textContent = s || ""; }

  // ---- safe Markdown subset: paragraphs, bullet lists, code blocks, **bold**, `code`
  function inline(parent, s) {
    var re = /(\*\*[^*]+\*\*|`[^`]+`)/g, last = 0, m;
    while ((m = re.exec(s))) {
      if (m.index > last) parent.appendChild(document.createTextNode(s.slice(last, m.index)));
      var t = m[0];
      parent.appendChild(t[0] === "`" ? el("code", null, t.slice(1, -1)) : el("strong", null, t.slice(2, -2)));
      last = m.index + t.length;
    }
    if (last < s.length) parent.appendChild(document.createTextNode(s.slice(last)));
  }
  function render(box, md) {
    box.textContent = "";
    var parts = md.split("```");
    parts.forEach(function (part, i) {
      if (i % 2 === 1) { box.appendChild(el("pre", null, part.replace(/^[a-z]*\n/, ""))); return; }
      var list = null;
      part.split("\n").forEach(function (line) {
        var b = line.match(/^\s*(?:[-*]|\d+\.)\s+(.*)$/);
        if (b) {
          if (!list) { list = el("ul"); box.appendChild(list); }
          var li = el("li"); inline(li, b[1]); list.appendChild(li); return;
        }
        list = null;
        if (!line.trim()) return;
        var p = el("p"); inline(p, line.replace(/^#+\s*/, "")); box.appendChild(p);
      });
    });
  }
  function bubble(role, content, meta) {
    var b = el("div", "msg " + role), body = el("div");
    b.appendChild(body);
    if (role === "assistant") render(body, content); else body.textContent = content;
    if (meta) b.appendChild(el("div", "meta", meta));
    log.appendChild(b);
    b.scrollIntoView({ block: "end" });
    return { box: b, body: body };
  }
  function wikiBtn(box, mid) {
    if (root.getAttribute("data-wiki") !== "1" || !mid || !state.conv) return;
    var b = el("button", "btn small", "Save to wiki"); b.type = "button";
    b.title = "File this answer in your Obsidian wiki (Wiki/Outputs), local-only";
    b.addEventListener("click", function () {
      b.disabled = true;
      json("/api/conversations/" + encodeURIComponent(state.conv) + "/messages/" + mid + "/wiki")
        .then(function (r) { return r.json(); }).then(function (d) {
          b.textContent = d.saved ? "Saved to " + d.saved : (d.error || "Couldn't save");
        }).catch(function () { b.textContent = "Couldn't reach the Mac"; b.disabled = false; });
    });
    box.appendChild(b);
  }
  function docCards(box, items, base) {
    if (!items || !items.length) return;
    var wrap = el("div", "doccards");
    items.forEach(function (d) {
      var c = el("div", "doccard");
      c.appendChild(el("b", null, d.title));
      if (d.detail) c.appendChild(el("span", null, d.detail));
      var a = el("a", "btn", "Open"); a.href = (base || "/vault/open/") + encodeURIComponent(d.id);
      a.target = "_blank"; a.rel = "noopener";
      c.appendChild(a); wrap.appendChild(c);
    });
    box.appendChild(wrap);
  }
  function noteLine(s) { var n = el("div", "note", s); log.appendChild(n); return n; }

  // ---- models
  function loadModels() {
    return api("/api/models").then(function (r) { return r.json(); }).then(function (d) {
      sel.textContent = "";
      (d.models || []).forEach(function (m) {
        state.models[m.name] = m;
        var tags = [];
        if (m.vision) tags.push("sees images");
        if (!m.tools) tags.push("no Lares tools");
        var o = el("option", null, (m.label || m.name) + (tags.length ? " · " + tags.join(", ") : ""));
        o.value = m.name; sel.appendChild(o);
      });
      if (!d.models || !d.models.length) {
        var o = el("option", null, d.error || "No local models found"); o.value = ""; sel.appendChild(o);
      }
      var want = localStorage.getItem("lares_model") || d.default;
      if (state.models[want]) sel.value = want; else if (state.models[d.default]) sel.value = d.default;
      modelNote();
    }).catch(function () { note.textContent = "Couldn't list models."; });
  }
  function modelNote() {
    var m = state.models[sel.value];
    note.textContent = m ? (m.size_gb ? m.size_gb + " GB · " : "") + (m.tools ? "uses Lares tools" : "chat only") : "";
  }
  sel.addEventListener("change", function () { localStorage.setItem("lares_model", sel.value); modelNote(); });

  // ---- conversations
  function loadConvs() {
    return api("/api/conversations").then(function (r) { return r.json(); }).then(function (d) {
      var ul = $("convs"); ul.textContent = "";
      (d.conversations || []).forEach(function (c) {
        var li = el("li"), b = el("button", null, (c.title || "Chat") + (c.running ? " · answering…" : ""));
        b.type = "button";
        if (state.conv === c.id) b.setAttribute("aria-current", "true");
        b.addEventListener("click", function () { openConv(c.id); });
        li.appendChild(b); ul.appendChild(li);
      });
      return d.conversations || [];
    });
  }
  function detach() {  // stop showing a running answer here; it keeps going on the Mac
    if (state.ctl) { state.ctl.abort(); state.ctl = null; }
    state.busy = false; sendBtn.disabled = false; setStatus("");
  }
  function openConv(id) {
    detach();
    return api("/api/conversations/" + encodeURIComponent(id)).then(function (r) { return r.json(); }).then(function (d) {
      if (!d.conversation) return;
      state.conv = id; log.textContent = ""; showEmpty(false);
      setTitle(d.conversation.title);
      if (state.models[d.conversation.model]) sel.value = d.conversation.model;
      (d.messages || []).forEach(function (m) {
        var names = (m.files || []).map(function (f) { return (d.files[f] || {}).name; }).filter(Boolean);
        var meta = [];
        if (names.length) meta.push("Attached: " + names.join(", "));
        if (m.tools && m.tools.length) meta.push("Used: " + m.tools.join(", "));
        if (m.role === "assistant" && m.model) meta.push(m.model);
        var b = bubble(m.role, m.content, meta.join(" · "));
        if (d.cards && d.cards[m.id]) docCards(b.box, d.cards[m.id], d.vault_url);
        if (m.role === "assistant") wikiBtn(b.box, m.id);
      });
      addRemove();
      loadConvs();
      if (d.running) reattach(id);
    });
  }
  function reattach(id) {
    var out = bubble("assistant", "");
    var ctl = startStream();
    setStatus("Still working on the Mac…");
    api("/api/conversations/" + encodeURIComponent(id) + "/stream", { signal: ctl.signal }).then(function (r) {
      if (r.status !== 200) { if (state.conv === id) openConv(id); return; }  // it just finished
      return consume(r, out);
    }).catch(function () {}).then(function () { endStream(ctl); });
  }
  function addRemove() {
    actions.textContent = "";
    function ask() {
      actions.textContent = "";
      var b = el("button", "btn quiet", "Delete"); b.type = "button"; b.title = "Delete this chat";
      b.addEventListener("click", sure);
      actions.appendChild(b);
    }
    function sure() {
      actions.textContent = "";
      actions.appendChild(el("span", "muted small", "Delete this chat and its files?"));
      var yes = el("button", "btn danger", "Delete"), no = el("button", "btn quiet", "Cancel");
      yes.type = no.type = "button";
      no.addEventListener("click", ask);
      yes.addEventListener("click", function () {
        var id = state.conv;
        if (!id) return;
        yes.disabled = true;
        json("/api/conversations/" + encodeURIComponent(id) + "/remove").then(function (r) { return r.json(); })
          .then(function (d) {
            if (!d.removed) { actions.textContent = "Couldn't delete; reload and try again."; return; }
            detach(); state.conv = null; log.textContent = ""; actions.textContent = "";
            setTitle(""); showEmpty(true); setStatus("Chat deleted.");
            loadConvs();
          }).catch(function () { actions.textContent = "Couldn't reach the Mac."; });
      });
      actions.appendChild(yes); actions.appendChild(no); no.focus();
    }
    ask();
  }
  function ensureConv() {
    if (state.conv) return Promise.resolve(state.conv);
    return json("/api/conversations", { model: sel.value }).then(function (r) { return r.json(); })
      .then(function (c) { state.conv = c.id; return c.id; });
  }
  $("new-chat").addEventListener("click", function () {
    detach(); state.conv = null; state.files = []; chips.textContent = ""; log.textContent = "";
    actions.textContent = ""; setTitle(""); showEmpty(true); text.focus(); loadConvs();
  });

  // ---- files
  $("file").addEventListener("change", function (e) {
    var list = Array.prototype.slice.call(e.target.files || []);
    e.target.value = "";
    ensureConv().then(function (cid) {
      list.forEach(function (f) {
        var chip = el("span", "chip", "Reading " + f.name + "…"); chips.appendChild(chip);
        var fd = new FormData(); fd.append("file", f, f.name);
        api("/api/conversations/" + encodeURIComponent(cid) + "/files", { method: "POST", body: fd })
          .then(function (r) { return r.json(); }).then(function (d) {
            if (d.error) { chip.textContent = f.name + ": " + d.error; return; }
            state.files.push(d.id);
            chip.textContent = d.name + (d.kind === "image" ? " (image)" : " (" + d.chars + " characters)");
            var x = el("button", null, "×"); x.type = "button"; x.setAttribute("aria-label", "Remove " + d.name);
            x.addEventListener("click", function () {
              state.files = state.files.filter(function (i) { return i !== d.id; }); chip.remove();
            });
            chip.appendChild(x);
          }).catch(function () { chip.textContent = f.name + ": upload failed"; });
      });
    });
  });

  // ---- send and stream
  function startStream() {
    var ctl = new AbortController();
    state.ctl = ctl; state.busy = true; sendBtn.disabled = true;
    return ctl;
  }
  function endStream(ctl) {
    if (state.ctl !== ctl) return;  // another chat was opened meanwhile
    state.ctl = null; state.busy = false; sendBtn.disabled = false; setStatus(""); loadConvs();
  }
  function consume(r, out) {
    var acc = "", used = [];
    if (r.status === 409) { return r.json().then(function (d) { out.body.textContent = d.error; }); }
    var reader = r.body.getReader(), dec = new TextDecoder(), buf = "";
    function handle(ev) {
      if (ev.type === "delta") { acc += ev.text; render(out.body, acc); out.box.scrollIntoView({ block: "end" }); }
      else if (ev.type === "replace") { acc = ev.text; render(out.body, acc); }
      else if (ev.type === "tool") { used.push(ev.name); setStatus("Looking at " + ev.name.replace(/_/g, " ") + "…"); }
      else if (ev.type === "status") setStatus(ev.message);
      else if (ev.type === "note") log.insertBefore(el("div", "note", ev.message), out.box);
      else if (ev.type === "meta" && ev.model) out.model = ev.model;
      else if (ev.type === "docs") docCards(out.box, ev.items, ev.base);
      else if (ev.type === "approval") {
        var a = el("a", "btn primary", "Review on Today"); a.href = ev.url || "/"; out.box.appendChild(a);
      } else if (ev.type === "error") { out.body.textContent = ev.message; out.box.classList.add("error"); }
      else if (ev.type === "done") {
        if (ev.title) setTitle(ev.title);
        if (state.conv && !actions.firstChild) addRemove();
        if (used.length) out.box.appendChild(el("div", "meta", "Used: " + used.join(", ") + " · " + (out.model || sel.value)));
        wikiBtn(out.box, ev.message_id);
        if (state.voiceMode && state.speak && acc) speakReply(acc);
      }
    }
    function pump() {
      return reader.read().then(function (res) {
        if (res.done) return;
        buf += dec.decode(res.value, { stream: true });
        var lines = buf.split("\n"); buf = lines.pop();
        lines.forEach(function (l) { if (l.trim()) { try { handle(JSON.parse(l)); } catch (e) {} } });
        return pump();
      });
    }
    return pump();
  }
  function send(message) {
    if (state.busy) return;
    var t = (message != null ? message : text.value).trim();
    if (!t && !state.files.length) return;
    var ctl = startStream();
    setStatus(root.dataset.working || "Working on the Mac · you can leave this page");
    var files = state.files.slice(); state.files = []; chips.textContent = ""; text.value = ""; grow();
    showEmpty(false);
    bubble("user", t || "(attached files)", files.length ? files.length + " file(s) attached" : "");
    var out = bubble("assistant", "");
    ensureConv().then(function (cid) {
      return api("/api/conversations/" + encodeURIComponent(cid) + "/send", {
        method: "POST", headers: { "Content-Type": "application/json" }, signal: ctl.signal,
        body: JSON.stringify({ text: t, files: files, model: sel.value })
      });
    }).then(function (r) { return consume(r, out); })
      .catch(function (e) { if (!(e && e.name === "AbortError")) out.body.textContent = "Couldn't reach the Mac."; })
      .then(function () { endStream(ctl); });
  }
  form.addEventListener("submit", function (e) { e.preventDefault(); send(); });
  text.addEventListener("keydown", function (e) {
    if (e.key === "Enter" && !e.shiftKey && !e.isComposing && window.matchMedia("(pointer:fine)").matches) {
      e.preventDefault(); send();
    }
  });

  // ---- voice: record -> 16 kHz WAV -> whisper on the Mac
  var rec = null;
  function wav(samples, rate) {
    var b = new ArrayBuffer(44 + samples.length * 2), v = new DataView(b);
    function s(o, str) { for (var i = 0; i < str.length; i++) v.setUint8(o + i, str.charCodeAt(i)); }
    s(0, "RIFF"); v.setUint32(4, 36 + samples.length * 2, true); s(8, "WAVE"); s(12, "fmt ");
    v.setUint32(16, 16, true); v.setUint16(20, 1, true); v.setUint16(22, 1, true); v.setUint32(24, rate, true);
    v.setUint32(28, rate * 2, true); v.setUint16(32, 2, true); v.setUint16(34, 16, true); s(36, "data");
    v.setUint32(40, samples.length * 2, true);
    for (var i = 0; i < samples.length; i++) {
      var x = Math.max(-1, Math.min(1, samples[i])); v.setInt16(44 + i * 2, x < 0 ? x * 0x8000 : x * 0x7fff, true);
    }
    return new Blob([b], { type: "audio/wav" });
  }
  function toWav(blob) {
    return blob.arrayBuffer().then(function (ab) {
      var Ctx = window.AudioContext || window.webkitAudioContext, ctx = new Ctx();
      return new Promise(function (ok, bad) { ctx.decodeAudioData(ab, ok, bad); }).then(function (buf) {
        ctx.close();
        var len = Math.ceil(buf.duration * 16000), off = new OfflineAudioContext(1, len, 16000);
        var src = off.createBufferSource(); src.buffer = buf; src.connect(off.destination); src.start();
        return off.startRendering();
      }).then(function (r) { return wav(r.getChannelData(0), 16000); });
    });
  }
  function startRec() {
    if (rec || !navigator.mediaDevices) return;
    navigator.mediaDevices.getUserMedia({ audio: true }).then(function (stream) {
      var type = ["audio/mp4", "audio/webm"].filter(function (t) {
        return window.MediaRecorder && MediaRecorder.isTypeSupported(t);
      })[0];
      var mr = new MediaRecorder(stream, type ? { mimeType: type } : undefined), parts = [];
      var Ctx = window.AudioContext || window.webkitAudioContext, ac = new Ctx(), an = ac.createAnalyser();
      ac.createMediaStreamSource(stream).connect(an);
      var data = new Uint8Array(an.fftSize), heard = false, quietSince = Date.now(), started = Date.now();
      var timer = setInterval(function () {  // stop after ~1.6 s of quiet once you've spoken
        an.getByteTimeDomainData(data);
        var sum = 0; for (var i = 0; i < data.length; i++) { var d = (data[i] - 128) / 128; sum += d * d; }
        var loud = Math.sqrt(sum / data.length) > 0.03, now = Date.now();
        if (loud) { heard = true; quietSince = now; }
        if ((heard && now - quietSince > 1600) || now - started > 120000) stopRec();
      }, 100);
      rec = { mr: mr, stream: stream, timer: timer, ac: ac };
      mr.ondataavailable = function (e) { if (e.data.size) parts.push(e.data); };
      mr.onstop = function () {
        stream.getTracks().forEach(function (t) { t.stop(); }); ac.close();
        setStatus("Transcribing on the Mac…");
        toWav(new Blob(parts, { type: mr.mimeType })).then(function (w) {
          return api("/api/transcribe", { method: "POST", headers: { "Content-Type": "audio/wav" }, body: w });
        }).then(function (r) { return r.json(); }).then(function (d) {
          setStatus("");
          if (d.error) { setStatus(d.error); return; }
          if (!d.text) { setStatus("Didn't catch that."); return; }
          if (state.voiceMode) send(d.text); else { text.value = (text.value + " " + d.text).trim(); text.focus(); }
        }).catch(function () { setStatus("Couldn't transcribe that."); });
      };
      mr.start(); mic.setAttribute("aria-pressed", "true"); mic.textContent = "Listening… tap to stop";
    }).catch(function () { setStatus("Microphone not allowed."); });
  }
  function stopRec() {
    if (!rec) return;
    clearInterval(rec.timer); var r = rec; rec = null;
    mic.setAttribute("aria-pressed", "false"); mic.textContent = "Talk";
    if (r.mr.state !== "inactive") r.mr.stop();
  }
  mic.addEventListener("click", function () { if (rec) stopRec(); else startRec(); });

  function speakReply(reply) {
    setStatus("Speaking…");
    json("/api/speak", { text: reply }).then(function (r) { return r.ok ? r.blob() : null; }).then(function (b) {
      if (!b) { setStatus(""); if (state.voiceMode) startRec(); return; }
      var url = URL.createObjectURL(b);
      player.src = url;
      player.onended = function () { URL.revokeObjectURL(url); setStatus(""); if (state.voiceMode) startRec(); };
      return player.play();
    }).catch(function () { setStatus(""); });
  }
  vm.addEventListener("click", function () {
    state.voiceMode = !state.voiceMode;
    vm.setAttribute("aria-pressed", String(state.voiceMode));
    vm.textContent = state.voiceMode ? "Voice mode on" : "Voice mode";
    player.play().catch(function () {});  // unlock audio on iPhone during this tap
    if (state.voiceMode) startRec(); else { stopRec(); player.pause(); }
  });

  api("/api/voice").then(function (r) { return r.json(); }).then(function (d) {
    state.voiceIn = !!d.input; state.speak = !!d.speak;
    if (state.voiceIn && window.MediaRecorder) { mic.hidden = false; vm.hidden = false; }
  }).catch(function () {});

  loadModels().then(loadConvs).then(function (convs) {
    var running = (convs || []).filter(function (c) { return c.running; })[0];
    if (running) openConv(running.id);
    var q = root.getAttribute("data-q");
    var hc = location.hash.match(/^#c=([A-Za-z0-9_-]{1,40})$/);
    if (hc) { openConv(hc[1]); history.replaceState(null, "", location.pathname); }
    var h = location.hash.match(/^#q=(.*)$/);
    if (h) {  // from an "Ask" link on Today; kept after "#" so it never reached the server
      try { q = decodeURIComponent(h[1]); } catch (e) {}
      history.replaceState(null, "", location.pathname);
    }
    if (q) { text.value = q.slice(0, 400); text.focus(); }
  });
})();
"""
