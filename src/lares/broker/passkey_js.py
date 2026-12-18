"""The only script on the approvals page: adds "Approve with Face ID" buttons and passkey setup.

Served from the page's own origin (CSP script-src 'self'). Without it, or in a browser without
passkeys, every form still works with the 6-digit code.
"""

SCRIPT = r"""
(function () {
  "use strict";
  var el = document.getElementById("pk");
  if (!el || !window.PublicKeyCredential || !navigator.credentials) return;
  var csrf = el.getAttribute("data-csrf");
  function dec(s) {
    s = s.replace(/-/g, "+").replace(/_/g, "/");
    while (s.length % 4) s += "=";
    return Uint8Array.from(atob(s), function (c) { return c.charCodeAt(0); });
  }
  function enc(buf) {
    var b = new Uint8Array(buf), s = "";
    for (var i = 0; i < b.length; i++) s += String.fromCharCode(b[i]);
    return btoa(s).replace(/\+/g, "-").replace(/\//g, "_").replace(/=+$/, "");
  }
  function ser(c) {
    var r = c.response, o = {id: c.id, rawId: enc(c.rawId), type: c.type,
      response: {clientDataJSON: enc(r.clientDataJSON)},
      clientExtensionResults: c.getClientExtensionResults ? c.getClientExtensionResults() : {}};
    if (r.attestationObject) {
      o.response.attestationObject = enc(r.attestationObject);
      if (r.getTransports) o.response.transports = r.getTransports();
    } else {
      o.response.authenticatorData = enc(r.authenticatorData);
      o.response.signature = enc(r.signature);
      if (r.userHandle) o.response.userHandle = enc(r.userHandle);
    }
    return o;
  }
  function post(url, body) {
    body.csrf = csrf;
    return fetch(url, {method: "POST", credentials: "same-origin",
      headers: {"Content-Type": "application/json"}, body: JSON.stringify(body)})
      .then(function (r) { return r.json().then(function (j) {
        if (!r.ok) throw new Error(j.error || "request failed"); return j; }); });
  }
  function fail(e) { window.alert("Face ID didn't complete: " + (e && e.message ? e.message : e)); }

  if (el.getAttribute("data-has") === "1") {
    document.querySelectorAll("form[data-action]").forEach(function (f) {
      var btn = document.createElement("button");
      btn.type = "button"; btn.className = "ok"; btn.textContent = "Approve with Face ID";
      btn.addEventListener("click", function () {
        post("/passkeys/challenge", {action: f.getAttribute("data-action")}).then(function (o) {
          o.challenge = dec(o.challenge);
          (o.allowCredentials || []).forEach(function (c) { c.id = dec(c.id); });
          return navigator.credentials.get({publicKey: o});
        }).then(function (c) {
          f.querySelector("input[name=passkey]").value = JSON.stringify(ser(c));
          var code = f.querySelector("input[name=code]");
          if (code) code.required = false;
          f.submit();
        }).catch(fail);
      });
      f.appendChild(btn);
    });
  }

  var reg = document.getElementById("register");
  if (reg) {
    reg.addEventListener("submit", function (ev) {
      ev.preventDefault();
      var label = reg.querySelector("input[name=label]").value;
      var ci = reg.querySelector("input[name=code]");
      post("/passkeys/register-options", {code: ci ? ci.value.replace(/\s+/g, "") : ""}).then(function (o) {
        o.challenge = dec(o.challenge);
        o.user.id = dec(o.user.id);
        (o.excludeCredentials || []).forEach(function (c) { c.id = dec(c.id); });
        return navigator.credentials.create({publicKey: o});
      }).then(function (c) {
        return post("/passkeys/register", {credential: ser(c), label: label});
      }).then(function () { window.location = "/passkeys?msg=" + encodeURIComponent("Passkey added"); })
        .catch(function (e) { window.alert("Couldn't add the passkey: " + (e && e.message ? e.message : e)); });
    });
  }
})();
"""


# The sign-in page's script: "Unlock with Face ID" (a passkey bound to the action "signin").
SIGNIN_SCRIPT = r"""
(function () {
  "use strict";
  var el = document.getElementById("signin");
  var btn = document.getElementById("faceid");
  if (!el || !btn) return;
  if (!window.PublicKeyCredential || !navigator.credentials) { btn.hidden = true; return; }
  var nonce = el.getAttribute("data-nonce"), next = el.getAttribute("data-next");
  var msg = document.getElementById("pkmsg");
  function dec(s) {
    s = s.replace(/-/g, "+").replace(/_/g, "/");
    while (s.length % 4) s += "=";
    return Uint8Array.from(atob(s), function (c) { return c.charCodeAt(0); });
  }
  function enc(buf) {
    var b = new Uint8Array(buf), s = "";
    for (var i = 0; i < b.length; i++) s += String.fromCharCode(b[i]);
    return btoa(s).replace(/\+/g, "-").replace(/\//g, "_").replace(/=+$/, "");
  }
  function post(url, body) {
    body.nonce = nonce;
    return fetch(url, {method: "POST", credentials: "same-origin",
      headers: {"Content-Type": "application/json"}, body: JSON.stringify(body)})
      .then(function (r) { return r.json().then(function (j) {
        if (!r.ok) throw new Error(j.error || "sign-in failed"); return j; }); });
  }
  function go() {
    btn.disabled = true; msg.textContent = "";
    post("/signin/options", {}).then(function (o) {
      o.challenge = dec(o.challenge);
      (o.allowCredentials || []).forEach(function (c) { c.id = dec(c.id); });
      return navigator.credentials.get({publicKey: o});
    }).then(function (c) {
      var r = c.response;
      return post("/signin/passkey", {next: next, credential: {id: c.id, rawId: enc(c.rawId), type: c.type,
        response: {clientDataJSON: enc(r.clientDataJSON), authenticatorData: enc(r.authenticatorData),
                   signature: enc(r.signature), userHandle: r.userHandle ? enc(r.userHandle) : null},
        clientExtensionResults: {}}});
    }).then(function (j) { location.replace(j.next); })
      .catch(function (e) { btn.disabled = false; msg.textContent = (e && e.message) || "Face ID didn't complete."; });
  }
  btn.addEventListener("click", go);
  if (el.getAttribute("data-auto") === "1") go();
})();
"""
