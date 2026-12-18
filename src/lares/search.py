"""Search everything from one box: transactions, documents, journal, notes, highlights and past chats.

Runs on this Mac only, for the owner's own pages. The query arrives in a request body (never a URL) and
the audit log records its length and the number of hits, not the words. Every source is searched by code;
past chats use the local meaning-based index when it is set up, and words otherwise.
"""

from __future__ import annotations

import re
from dataclasses import asdict, dataclass
from datetime import date, timedelta

from .config import Settings
from .textsafe import clean_untrusted, strip_invisible

MAX_QUERY = 200
PER_SOURCE = 6


@dataclass
class Result:
    source: str  # Money | Documents | Journal | Notes | Reading | Chats
    title: str
    detail: str = ""
    when: str = ""
    link: str = ""


def _terms(q: str) -> list[str]:
    return [t for t in re.findall(r"[\w$.'-]+", q.lower()) if len(t) > 1][:8]


def _snippet(text: str, terms: list[str], width: int = 140) -> str:
    low = text.lower()
    at = min((low.find(t) for t in terms if low.find(t) >= 0), default=0)
    start = max(0, at - width // 3)
    out = clean_untrusted(text[start:start + width].replace("\n", " "), width + 2)
    return ("…" if start else "") + out.strip() + ("…" if start + width < len(text) else "")


def _money(s: Settings, q: str, today: date, ledger) -> list[Result]:
    from .finance.analytics import find_transactions

    if ledger is None:
        return []
    r = find_transactions(ledger, today, start=(today - timedelta(days=730)).isoformat(), end=today.isoformat(),
                          payee_contains=q, limit=PER_SOURCE)
    return [Result("Money", t["payee"] or t["narration"], f"${t['amount'].lstrip('-')}"
                   + (" in" if t["kind"] == "income" else ""), t["date"], f"/finance/t/{t['id']}")
            for t in r["transactions"]]


def _documents(s: Settings, q: str, vault) -> list[Result]:
    if vault is None:
        if not (s.data_dir / "documents" / "recipients.txt").exists():
            return []
        from .documents.vault import Vault

        vault = Vault(s)
    return [Result("Documents", clean_untrusted(d["title"], 120), d.get("kind", ""), "", "")
            for d in vault.search(q, PER_SOURCE)]


def _journal(s: Settings, q: str, terms: list[str]) -> list[Result]:
    if not s.journal_dir.is_dir():
        return []
    out = []
    for f in sorted(s.journal_dir.glob("*.md"), reverse=True)[:800]:
        try:
            text = f.read_text(encoding="utf-8")
        except OSError:
            continue
        if all(t in text.lower() for t in terms):
            out.append(Result("Journal", f"Journal, {f.stem}", _snippet(text, terms), f.stem[:10], "/journal"))
            if len(out) >= PER_SOURCE:
                break
    return out


def _notes(s: Settings, q: str) -> list[Result]:
    if not s.obsidian.vault:
        return []
    from .notes.obsidian import search

    return [Result("Notes", clean_untrusted(n.title, 120), _snippet(n.text, _terms(q)) if n.text else "",
                   n.modified, "") for _score, n, _snip in search(s, q, PER_SOURCE, include_private=True)]


def _reading(s: Settings, q: str) -> list[Result]:
    if not s.readwise.enabled:
        return []
    from .notes.readwise import ReadwiseStore, store_path

    if not store_path(s).exists():
        return []
    return [Result("Reading", clean_untrusted(h.book, 120), clean_untrusted(h.text, 200), "", "")
            for _score, h in ReadwiseStore(store_path(s)).search(q, PER_SOURCE)]


def _chats(s: Settings, q: str) -> list[Result]:
    from .chat.recall import search

    base = (s.chat.url or "/chat/").rstrip("/") + "/"
    return [Result("Chats", clean_untrusted(h.title, 120), clean_untrusted(h.text, 200), h.date,
                   f"{base}#c={h.conversation_id}") for h in search(s, q, PER_SOURCE)]


def run(s: Settings, query: str, today: date, ledger=None, vault=None) -> dict:
    q = strip_invisible(query or "", MAX_QUERY).strip()
    terms = _terms(q)
    if not terms:
        return {"results": [], "failed": []}
    out: list[Result] = []
    failed = []
    for name, fn in (("Money", lambda: _money(s, q, today, ledger)), ("Documents", lambda: _documents(s, q, vault)),
                     ("Journal", lambda: _journal(s, q, terms)), ("Notes", lambda: _notes(s, q)),
                     ("Reading", lambda: _reading(s, q)), ("Chats", lambda: _chats(s, q))):
        try:
            out += fn()
        except Exception:  # noqa: BLE001 - one source failing shouldn't hide the rest
            failed.append(name)
    return {"results": [asdict(r) for r in out], "failed": failed}


SEARCH_JS = r"""(function(){
var box=document.getElementById('search-q'),list=document.getElementById('search-results'),
note=document.getElementById('search-note'),form=document.getElementById('search-form');
if(!box)return;
function show(d){list.textContent='';var groups={};
(d.results||[]).forEach(function(r){(groups[r.source]=groups[r.source]||[]).push(r);});
var keys=Object.keys(groups);note.textContent=keys.length?'':'Nothing found. Try fewer or other words.';
if(d.failed&&d.failed.length)note.textContent+=(note.textContent?' ':'')+'Not searched: '+d.failed.join(', ')+'.';
keys.forEach(function(k){var sec=document.createElement('section');sec.className='sec';var h=document.createElement('h2');
h.textContent=k;sec.appendChild(h);var ul=document.createElement('ul');ul.className='slist';
groups[k].forEach(function(r){var li=document.createElement('li');var t=document.createElement(r.link?'a':'strong');
if(r.link)t.href=r.link;t.textContent=r.title;li.appendChild(t);
if(r.when){var w=document.createElement('span');w.className='muted';w.textContent=' · '+r.when;li.appendChild(w);}
if(r.detail){var p=document.createElement('p');p.className='muted';p.textContent=r.detail;li.appendChild(p);}
ul.appendChild(li);});sec.appendChild(ul);list.appendChild(sec);});}
function go(q){q=(q||'').trim();if(!q){list.textContent='';note.textContent='';return;}note.textContent='Searching…';
fetch(form.getAttribute('data-api'),{method:'POST',credentials:'same-origin',headers:{'content-type':'application/json'},
body:JSON.stringify({q:q.slice(0,200),csrf:form.getAttribute('data-csrf')})})
.then(function(r){return r.json();}).then(show).catch(function(){note.textContent='Search failed. Try again.';});}
form.addEventListener('submit',function(e){e.preventDefault();go(box.value);});
var h=location.hash.match(/^#s=(.*)$/);if(h){try{box.value=decodeURIComponent(h[1]);}catch(e){}
history.replaceState(null,'',location.pathname);go(box.value);}box.focus();})();"""


def page_html(csrf: str) -> str:
    import html

    return ("<main class=prose><h1>Search</h1><p class=lede>Transactions, documents, journal, notes, highlights "
            "and past chats. Searched on this Mac; nothing leaves it.</p>"
            f"<form id=search-form class=searchbar role=search data-api=/search data-csrf='{html.escape(csrf)}'>"
            "<label class=sr for=search-q>Search Lares</label>"
            "<input id=search-q type=search maxlength=200 autocomplete=off placeholder='Search everything'>"
            "<button class='btn primary'>Search</button></form><p id=search-note class=muted role=status></p>"
            "<div id=search-results></div><script src=/static/search.js defer></script></main>")
