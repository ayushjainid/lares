"""Hover, tap and arrow keys for the net-worth line on Money (served as /static/nwchart.js).

Reads the points the server drew from the figure's data attribute; sends nothing anywhere. "Explain this
change" opens local chat with the question after "#", so the dates never reach a server log.
"""

SCRIPT = r"""(function(){
'use strict';
var fig = document.querySelector('figure.nwline');
if (!fig) return;
var plot = fig.querySelector('.nwplot'), tip = fig.querySelector('.tip');
var dot = fig.querySelector('.dot'), guide = fig.querySelector('.guide'), svg = fig.querySelector('svg');
var pts = (fig.dataset.points || '').split(';').map(function(s){
  var p = s.split(','); return {d: p[0], v: parseFloat(p[1])};
}).filter(function(p){ return p.d && !isNaN(p.v); });
if (pts.length < 2) return;
var chat = fig.dataset.chat || '';
var vb = svg.viewBox.baseVal, path = svg.querySelector('path.ln');
var money = new Intl.NumberFormat('en-US', {style: 'currency', currency: 'USD'});
var months = ['Jan','Feb','Mar','Apr','May','Jun','Jul','Aug','Sep','Oct','Nov','Dec'];
function nice(iso, year){
  var p = iso.split('-'); return months[+p[1]-1] + ' ' + (+p[2]) + (year ? ', ' + p[0] : '');
}
function yAt(i){
  // the same scale the server used: read it back from the drawn path
  var seg = path.getAttribute('d').split(/[ML]/).filter(Boolean)[i].split(',');
  return parseFloat(seg[1]) / vb.height * 100;
}
var cur = -1;
function show(i){
  i = Math.max(0, Math.min(pts.length - 1, i));
  cur = i;
  var x = i / (pts.length - 1) * 100, y = yAt(i), p = pts[i], first = pts[0];
  var ch = p.v - first.v, pct = first.v ? ch / Math.abs(first.v) * 100 : null;
  dot.style.left = guide.style.left = x + '%';
  dot.style.top = y + '%';
  guide.style.top = y + '%';
  dot.hidden = guide.hidden = false;
  tip.replaceChildren();
  var h = document.createElement('p'); h.className = 'range';
  h.textContent = nice(first.d, true) + ' – ' + nice(p.d, true);
  var row = document.createElement('p'); row.className = 'vals';
  var v = document.createElement('b'); v.textContent = money.format(p.v);
  var c = document.createElement('span');
  c.className = ch > 0 ? 'up' : ch < 0 ? 'down' : 'flat';
  c.textContent = (ch > 0 ? '+' : ch < 0 ? '−' : '') + money.format(Math.abs(ch))
    + (pct === null ? '' : ' (' + (ch > 0 ? '+' : ch < 0 ? '−' : '') + Math.abs(pct).toFixed(2) + '%)');
  row.appendChild(v); row.appendChild(c);
  tip.appendChild(h); tip.appendChild(row);
  if (chat && i > 0) {
    var a = document.createElement('a'); a.className = 'explain';
    a.href = chat + '#q=' + encodeURIComponent('Explain why my net worth changed from ' + nice(first.d, true)
      + ' to ' + nice(p.d, true) + '.');
    a.textContent = 'Explain this change';
    tip.appendChild(a);
  }
  tip.hidden = false;
  // keep the tooltip inside the chart: right of the point if it fits, else left, else against an edge
  var w = plot.clientWidth, tw = tip.offsetWidth, px = x / 100 * w, gap = 14;
  var left = px + gap + tw <= w ? px + gap : px - gap - tw;
  tip.style.left = Math.max(0, Math.min(w - tw, left)) + 'px';
}
function hide(){ tip.hidden = dot.hidden = guide.hidden = true; cur = -1; }
function indexAt(clientX){
  var r = svg.getBoundingClientRect();
  var f = (clientX - r.left) / r.width;
  return Math.round(Math.max(0, Math.min(1, f)) * (pts.length - 1));
}
plot.addEventListener('pointermove', function(e){
  if (e.target.closest && e.target.closest('.tip')) return;
  show(indexAt(e.clientX));
});
plot.addEventListener('pointerdown', function(e){
  if (e.target.closest && e.target.closest('.tip')) return;
  show(indexAt(e.clientX));
});
plot.addEventListener('pointerleave', function(e){ if (e.pointerType === 'mouse') hide(); });
plot.addEventListener('keydown', function(e){
  var step = e.shiftKey ? 7 : 1;
  if (e.key === 'ArrowRight') { show(cur < 0 ? pts.length - 1 : cur + step); e.preventDefault(); }
  else if (e.key === 'ArrowLeft') { show(cur < 0 ? pts.length - 1 : cur - step); e.preventDefault(); }
  else if (e.key === 'Home') { show(0); e.preventDefault(); }
  else if (e.key === 'End') { show(pts.length - 1); e.preventDefault(); }
  else if (e.key === 'Escape') { hide(); }
});
plot.addEventListener('blur', function(e){
  if (!plot.contains(e.relatedTarget)) hide();
});
})();
"""
