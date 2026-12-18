"""Hover, tap and arrow keys for every chart (served as /static/charts.js).

Three kinds of chart, all drawn by the server as SVG:
- line charts carry their numbers in data-trace (JSON); a guide follows the cursor and the tooltip lists each line;
- bars, donut slices and money-flow bands carry a <title>; the tooltip shows it and the rest dim;
- sparklines carry data-vals.
The net-worth line has its own script (/static/nwchart.js). Nothing is sent anywhere.
"""

SCRIPT = r"""(function(){
'use strict';
var tip = document.createElement('div');
tip.className = 'ctip'; tip.hidden = true;
tip.setAttribute('role', 'status'); tip.setAttribute('aria-live', 'polite');
document.body.appendChild(tip);
var usd = new Intl.NumberFormat('en-US', {style: 'currency', currency: 'USD', maximumFractionDigits: 0});
function fmt(v, f){
  if (v === null || v === undefined || isNaN(v)) return '—';
  if (f === 'pct') return (v > 0 ? '+' : '') + v.toFixed(1) + '%';
  return (v < 0 ? '−' : '') + usd.format(Math.abs(v));
}
function rows(title, list){
  tip.replaceChildren();
  if (title) { var h = document.createElement('p'); h.className = 'h'; h.textContent = title; tip.appendChild(h); }
  list.forEach(function(r){
    var p = document.createElement('p');
    if (r.color) { var i = document.createElement('i'); i.style.background = r.color; p.appendChild(i); }
    var s = document.createElement('span'); s.textContent = r.n; p.appendChild(s);
    var b = document.createElement('b'); b.textContent = r.v; p.appendChild(b);
    tip.appendChild(p);
  });
}
function place(x, y){
  tip.hidden = false;
  var w = tip.offsetWidth, h = tip.offsetHeight, vw = document.documentElement.clientWidth;
  var l = x + 14; if (l + w > vw - 8) l = x - 14 - w; if (l < 8) l = 8;
  var t = y - h - 12; if (t < 8) t = y + 18;
  tip.style.left = l + 'px'; tip.style.top = t + 'px';
}
function hide(){ tip.hidden = true; }
function arrows(e, cur, n, show){
  var k = e.key;
  if (k === 'ArrowRight' || k === 'ArrowDown') { show(cur < 0 ? 0 : Math.min(n - 1, cur + 1)); e.preventDefault(); }
  else if (k === 'ArrowLeft' || k === 'ArrowUp') { show(cur < 0 ? n - 1 : Math.max(0, cur - 1)); e.preventDefault(); }
  else if (k === 'Home') { show(0); e.preventDefault(); }
  else if (k === 'End') { show(n - 1); e.preventDefault(); }
  else if (k === 'Escape') { return false; }
  return true;
}

// 1. line charts: data-trace = {"x": [...], "s": [{"n": name, "c": class, "v": [...]}], "f": "usd"|"pct", "mid": bool}
document.querySelectorAll('figure[data-trace]').forEach(function(fig){
  var d; try { d = JSON.parse(fig.dataset.trace); } catch (e) { return; }
  var plot = fig.querySelector('.plot') || fig, svg = plot.querySelector('svg');
  var n = (d.x || []).length; if (!svg || n < 1) return;
  d.s.forEach(function(s){
    var el = svg.querySelector('.ln.' + s.c) || svg.querySelector('rect.' + s.c);
    if (el) { var st = getComputedStyle(el); s.color = el.tagName === 'rect' ? st.fill : st.stroke; }
  });
  var guide = document.createElement('i'); guide.className = 'cguide'; guide.hidden = true; plot.appendChild(guide);
  fig.tabIndex = 0;
  var cur = -1;
  function frac(i){ return d.mid ? (i + 0.5) / n : (n > 1 ? i / (n - 1) : 0.5); }
  function show(i, cx, cy){
    i = Math.max(0, Math.min(n - 1, i)); cur = i;
    guide.style.left = (svg.offsetLeft + frac(i) * svg.clientWidth) + 'px'; guide.hidden = false;
    rows(d.x[i], d.s.filter(function(s){ return s.v[i] !== null && s.v[i] !== undefined; })
      .map(function(s){ return {n: s.n, v: fmt(s.v[i], d.f), color: s.color}; }));
    var r = svg.getBoundingClientRect();
    place(cx === undefined ? r.left + frac(i) * r.width : cx, cy === undefined ? r.top + r.height / 3 : cy);
  }
  function off(){ hide(); guide.hidden = true; cur = -1; }
  function at(x){
    var r = svg.getBoundingClientRect(), f = Math.max(0, Math.min(1, (x - r.left) / r.width));
    return d.mid ? Math.min(n - 1, Math.floor(f * n)) : Math.round(f * (n - 1));
  }
  plot.addEventListener('pointermove', function(e){ show(at(e.clientX), e.clientX, e.clientY); });
  plot.addEventListener('pointerdown', function(e){ show(at(e.clientX), e.clientX, e.clientY); });
  plot.addEventListener('pointerleave', function(e){ if (e.pointerType === 'mouse') off(); });
  fig.addEventListener('keydown', function(e){ if (!arrows(e, cur, n, show)) off(); });
  fig.addEventListener('blur', off);
});

// 2. bars, slices and bands with a <title>
document.querySelectorAll('figure').forEach(function(fig){
  if (fig.dataset.trace || fig.classList.contains('nwline') || fig.dataset.traced) return;
  var svg = fig.querySelector('svg') || fig, items = [];
  fig.querySelectorAll('svg title').forEach(function(t){
    var el = t.parentNode; el.dataset.tip = t.textContent; t.remove(); items.push(el);
  });
  fig.querySelectorAll('[title]').forEach(function(el){  // treemap cells, stacked month bars
    el.dataset.tip = el.getAttribute('title'); el.removeAttribute('title'); items.push(el);
  });
  if (!items.length) return;
  fig.dataset.traced = '1';
  fig.tabIndex = 0;
  var bars = !!fig.querySelector('rect[data-tip], a[data-tip], .trend i[data-tip]'), cur = -1;
  function show(k, x, y){
    cur = k;
    items.forEach(function(el, j){ el.classList.toggle('hot', j === k); });
    fig.classList.add('tracing');
    var text = items[k].dataset.tip, c = text.indexOf(': ');
    var head = c > 0 ? text.slice(0, c) : '', body = c > 0 ? text.slice(c + 2) : text;
    if (c < 0 && / [\d$−-][^ ]*$/.test(text)) {
      var sp = text.lastIndexOf(' '); head = text.slice(0, sp); body = text.slice(sp + 1);
    }
    rows(head, body.split(', ').map(function(p){
      var s = p.lastIndexOf(' ');
      return s > 0 && /[\d$%−-]/.test(p.slice(s + 1)) ? {n: p.slice(0, s), v: p.slice(s + 1)} : {n: '', v: p};
    }));
    if (x === undefined) { var r = items[k].getBoundingClientRect(); x = r.left + r.width / 2; y = r.top; }
    place(x, y);
  }
  function off(){ items.forEach(function(el){ el.classList.remove('hot'); }); fig.classList.remove('tracing'); hide(); cur = -1; }
  function find(e){
    var t = document.elementFromPoint(e.clientX, e.clientY);
    var k = items.indexOf(t && t.closest ? t.closest('[data-tip]') : null);
    if (k >= 0 || !bars) return k;
    var best = -1, bd = 1e9;
    items.forEach(function(el, j){
      var r = el.getBoundingClientRect(), dd = Math.abs(r.left + r.width / 2 - e.clientX);
      if (dd < bd) { bd = dd; best = j; }
    });
    return bd < 40 ? best : -1;
  }
  svg.addEventListener('pointermove', function(e){ var k = find(e); if (k >= 0) show(k, e.clientX, e.clientY); else off(); });
  svg.addEventListener('pointerdown', function(e){ var k = find(e); if (k >= 0) show(k, e.clientX, e.clientY); });
  svg.addEventListener('pointerleave', function(e){ if (e.pointerType === 'mouse') off(); });
  fig.addEventListener('keydown', function(e){ if (!arrows(e, cur, items.length, function(k){ show(k); })) off(); });
  fig.addEventListener('blur', off);
});

// 3. sparklines
document.querySelectorAll('svg.spark[data-vals]').forEach(function(svg){
  var v = svg.dataset.vals.split(',').map(parseFloat), n = v.length, label = svg.dataset.label || '';
  if (n < 2) return;
  svg.addEventListener('pointermove', function(e){
    var r = svg.getBoundingClientRect(), i = Math.round(Math.max(0, Math.min(1, (e.clientX - r.left) / r.width)) * (n - 1));
    rows(label, [{n: i === n - 1 ? 'Now' : (n - 1 - i) + ' ago', v: fmt(v[i], 'usd')}]);
    place(e.clientX, e.clientY);
  });
  svg.addEventListener('pointerleave', hide);
});
})();
"""
