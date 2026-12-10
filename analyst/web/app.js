/* Trading Command Center – frontend. Ingen build, inga externa anrop. Allt som ritas bär asset_id och
   kasseras om det inte matchar aktiv tillgång (analyser/ritningar blandas aldrig mellan tillgångar). */
'use strict';
const $ = (s, r = document) => r.querySelector(s);
const esc = s => String(s ?? '').replace(/[&<>"']/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
const fmt = (x, d = 2) => x == null || isNaN(x) ? '–' : Number(x).toLocaleString('sv-SE', { minimumFractionDigits: d, maximumFractionDigits: d });
const pct = x => x == null ? '–' : (x >= 0 ? '+' : '') + fmt(x, 2) + '%';
const dt = ts => ts ? new Date(ts * 1000).toLocaleString('sv-SE', { dateStyle: 'short', timeStyle: 'short' }) : '–';
const ago = s => s == null ? '–' : s < 90 ? s + ' s' : s < 5400 ? Math.round(s / 60) + ' min' : s < 172800 ? Math.round(s / 3600) + ' h' : Math.round(s / 86400) + ' d';
const TFS = { '1m': '1m', '5m': '5m', '15m': '15m', '1h': '1h', '1d': '1D', '1wk': '1V' };
const CLS = s => s === 'MÖJLIG ENTRY' ? 'ENTRY' : s === 'BEVAKA' ? 'WATCH' : s === 'KÖP INTE' ? 'NOBUY' : 'WAIT';

const S = {
  assetId: localStorage.getItem('cc.asset') || null, tf: localStorage.getItem('cc.tf') || '1d',
  overview: null, analysis: null, bars: null, layers: { levels: false, plan: true, trend: false, scen: false },
  rightTab: 'pos', detailTab: 'analysis', reqSeq: 0, sel: null,
};
S.view = localStorage.getItem('cc.view') || 'heat'; S.q = ''; S.scan = null;
S.cls = localStorage.getItem('cc.cls') || 'all'; S.inactive = localStorage.getItem('cc.inactive') === '1'; S.closed = localStorage.getItem('cc.closed') === '1'; S.goal = Number(localStorage.getItem('cc.goal')) || 0; S.lev = {};
const CACHE = {};   // senaste analys + staplar per tillgång: byte mellan tillgångar visas direkt, uppdateras i bakgrunden
const G = { chart: null, candle: null, vol: null, lines: new Map(), series: [], zones: [], lastBarTime: null, futureTimes: [], cone: null, hi: null };

async function api(path, opt = {}) {
  const r = await fetch(path, { method: opt.method || 'GET', headers: { 'X-Requested-With': 'cc', 'Content-Type': 'application/json' },
    body: opt.body ? JSON.stringify(opt.body) : undefined, credentials: 'same-origin' });
  if (!r.ok) { let m = r.statusText; try { m = (await r.json()).detail || m; } catch (e) { } throw new Error(typeof m === 'string' ? m : JSON.stringify(m)); }
  return r.json();
}

/* ------------------------------------------------------------------ chart */
function initChart() {
  const el = $('#chart');
  G.chart = LightweightCharts.createChart(el, {
    layout: { background: { color: '#080c13' }, textColor: '#8ea0ba', fontFamily: 'Inter, system-ui, sans-serif' },
    grid: { vertLines: { color: '#0f1724' }, horzLines: { color: '#0f1724' } },
    crosshair: { mode: 0 }, rightPriceScale: { borderColor: '#1c2738', scaleMargins: { top: 0.08, bottom: 0.2 } },
    timeScale: { borderColor: '#1c2738', timeVisible: true, secondsVisible: false, rightOffset: 14 },
    localization: { locale: 'sv-SE' }, autoSize: true,
  });
  G.candle = G.chart.addCandlestickSeries({ upColor: '#26a69a', downColor: '#ef5350', borderVisible: false, wickUpColor: '#26a69a', wickDownColor: '#ef5350' });
  G.vol = G.chart.addHistogramSeries({ priceFormat: { type: 'volume' }, priceScaleId: 'vol', lastValueVisible: false, priceLineVisible: false });
  G.chart.priceScale('vol').applyOptions({ scaleMargins: { top: 0.84, bottom: 0 } });
  requestAnimationFrame(overlayLoop);
}

function clearDrawings() {
  for (const l of G.lines.values()) { try { G.candle.removePriceLine(l.line); } catch (e) { } }
  G.lines.clear();
  for (const s of G.series) { try { G.chart.removeSeries(s); } catch (e) { } }
  G.series = []; G.zones = []; G.cone = null; G.futureTimes = []; G.events = [];
  $('#legend').innerHTML = '';
}

const LS = { solid: 0, dotted: 1, dashed: 2, large: 3 };
function renderDrawings() {
  clearDrawings();
  const a = S.analysis;
  if (!a || !a.ok || a.asset_id !== S.assetId) return;          // aldrig rita en annan tillgångs analys
  const L = S.layers, leg = [];
  const simple = document.body.classList.contains('simple');   // enkelt läge: bara det viktigaste i diagrammet
  const okAsset = d => d.asset_id === S.assetId;
  for (const d of (a.drawings || [])) {
    if (!okAsset(d)) continue;
    const planKind = ['entry', 'stop', 'target', 'breakout', 'confirm'].includes(d.kind);
    if (d.type === 'hline') {
      if (simple && d.kind === 'prevday') continue;
      if (planKind ? !L.plan : !L.levels) continue;
      const line = G.candle.createPriceLine({ price: d.price, color: d.color, lineWidth: d.width || 1, lineStyle: LS[d.style] ?? 0, axisLabelVisible: true, title: d.label });
      G.lines.set(d.id, { line, d });
    } else if (d.type === 'zone') {
      if (!L.plan) continue; G.zones.push(d);
    } else if (d.type === 'trend') {
      if (!L.trend || simple) continue;
      const s = G.chart.addLineSeries({ color: d.color, lineWidth: d.width || 1, lineStyle: LS[d.style] ?? 0, priceLineVisible: false, lastValueVisible: false, crosshairMarkerVisible: false, title: '' });
      s.setData(d.points.map(p => ({ time: p.t, value: p.p })).sort((x, y) => x.time - y.time));
      G.series.push(s); G.lines.set(d.id, { series: s, d });
    }
  }
  // positioner (användarens egna planer) – ritas som egen, tydlig linje
  for (const p of (a.positions || [])) {
    if (p.asset_id !== S.assetId || !p.plan || p.state !== 'open') continue;
    const pl = p.plan.plan, tag = (p.mode === 'paper' ? 'Paper' : 'Verklig') + ' #' + p.id;
    for (const [k, price, col] of [['stop', pl.stop, '#ff5c6c'], ['t1', pl.t1, '#2ecc8f']]) {
      const line = G.candle.createPriceLine({ price, color: col, lineWidth: 2, lineStyle: 3, axisLabelVisible: true, title: `${tag} ${k === 'stop' ? 'stop' : 'mål 1'}` });
      G.lines.set(`pos${p.id}_${k}`, { line, d: { label: tag, price } });
    }
    if (p.underlying_entry) { const line = G.candle.createPriceLine({ price: p.underlying_entry, color: '#4f9dff', lineWidth: 2, lineStyle: 3, axisLabelVisible: true, title: `${tag} entry` }); G.lines.set(`pos${p.id}_e`, { line, d: { label: tag, price: p.underlying_entry } }); }
  }
  // kommande stora händelser: vertikala linjer (tidspunkter läggs som whitespace så tidsaxeln känner dem)
  G.events = (a.upcoming_events || []).filter(e => e.hours_to < 24 * 10 && e.hours_to > -6);
  if (G.events.length && S.tf === '1d') {
    const ws = G.chart.addLineSeries({ color: 'rgba(0,0,0,0)', lineWidth: 1, priceLineVisible: false, lastValueVisible: false, crosshairMarkerVisible: false });
    ws.setData(G.events.map(e => ({ time: Math.floor(e.ts) })).sort((x, y) => x.time - y.time)); G.series.push(ws);
  }
  // prognos: endast i dagsvy (analysen bygger på dagsbarer)
  const f = a.forecast;
  if (L.scen && !simple && f && f.available && f.asset_id === S.assetId && S.tf === '1d') {
    G.futureTimes = f.times;
    const mk = (pts, color, style, w, title) => { const s = G.chart.addLineSeries({ color, lineWidth: w, lineStyle: style, priceLineVisible: false, lastValueVisible: false, crosshairMarkerVisible: false, title }); s.setData(pts); G.series.push(s); return s; };
    const base = { time: f.base_ts, value: f.base_price };
    // whitespace-punkter så tidsaxeln sträcks ut även utan egna datapunkter
    mk([base, ...f.times.map((t, i) => ({ time: t, value: f.cone.p50[i] }))], 'rgba(140,160,190,.55)', 1, 1, '');
    mk([base, ...f.times.map((t, i) => ({ time: t, value: f.cone.p10[i] }))], 'rgba(140,160,190,.25)', 1, 1, '');
    mk([base, ...f.times.map((t, i) => ({ time: t, value: f.cone.p90[i] }))], 'rgba(140,160,190,.25)', 1, 1, '');
    G.cone = { base, f };
    for (const sc of f.scenarios) {
      mk(sc.points.map(p => ({ time: p.t, value: p.p })), sc.color, 2, 2, '');
      leg.push(`<div><i style="border-color:${sc.color};border-top-style:dashed"></i>${esc(sc.label)} <b>${sc.probability != null ? '(modell ' + Math.round(sc.probability * 100) + '%)' : ''}</b></div>`);
    }
    leg.push(`<div><i style="border-color:#8ca0be;border-top-style:dotted"></i>Osäkerhetsintervall 10–90 % (bootstrap)</div>`);
    leg.push(`<div style="color:#f0a24a">Sannolikhetsbaserade scenarier – inte säkra prisprognoser</div>`);
  }
  if (a.status === 'MÖJLIG ENTRY' || a.status === 'BEVAKA') {
    leg.unshift(`<div><i style="border-color:#4f9dff"></i>Entry-zon <i style="border-color:#ff5c6c;margin-left:8px"></i>Stop <i style="border-color:#2ecc8f;margin-left:8px"></i>Mål</div>`);
  }
  if (simple && (a.supports || []).length + (a.resistances || []).length) leg.push(`<div><i style="border-color:#27b5a6"></i>Stöd (golv) <i style="border-color:#f0a24a;margin-left:8px"></i>Motstånd (tak)</div>`);
  $('#legend').innerHTML = leg.join('');
  G.chart.timeScale().applyOptions({ rightOffset: G.cone ? 40 : 14 });
}

/* Canvas-lager för zoner och konfidenskon: räknas om från chartens koordinater varje gång vyn ändras. */
let lastSig = '';
function overlayLoop() {
  const cv = $('#overlay'), wrap = $('#chartWrap');
  const w = wrap.clientWidth, h = wrap.clientHeight, dpr = window.devicePixelRatio || 1;
  if (cv.width !== w * dpr || cv.height !== h * dpr) { cv.width = w * dpr; cv.height = h * dpr; lastSig = ''; }
  let sig = [w, h, JSON.stringify(G.chart.timeScale().getVisibleLogicalRange())];
  const a = S.analysis;
  const refs = [];
  if (a && a.ok && a.plan) for (const k of [a.plan.stop, a.plan.t1, a.plan.entries?.[0]?.price]) refs.push(G.candle.priceToCoordinate(k));
  sig.push(refs.join(','), G.zones.length, G.cone ? 1 : 0, (G.events || []).length);
  sig = sig.join('|');
  if (sig !== lastSig) { lastSig = sig; drawOverlay(cv.getContext('2d'), w, h, dpr); }
  requestAnimationFrame(overlayLoop);
}
function drawOverlay(ctx, w, h, dpr) {
  ctx.setTransform(dpr, 0, 0, dpr, 0, 0); ctx.clearRect(0, 0, w, h);
  const a = S.analysis; if (!a || !a.ok || a.asset_id !== S.assetId) return;
  const ts = G.chart.timeScale(), y = p => G.candle.priceToCoordinate(p);
  const xLast = G.lastBarTime != null ? ts.timeToCoordinate(G.lastBarTime) : null;
  const x0 = xLast == null ? 0 : Math.max(0, xLast), x1 = w - 60;
  if (G.events && G.events.length && S.tf === '1d') {
    ctx.save(); ctx.setLineDash([4, 4]); ctx.strokeStyle = 'rgba(255,209,102,.8)'; ctx.fillStyle = '#ffd166'; ctx.font = '10.5px Inter,sans-serif';
    for (const e of G.events) { const x = ts.timeToCoordinate(Math.floor(e.ts)); if (x == null) continue; ctx.beginPath(); ctx.moveTo(x, 0); ctx.lineTo(x, h); ctx.stroke(); ctx.save(); ctx.translate(x - 4, 70); ctx.rotate(-Math.PI / 2); ctx.fillText('⚠ ' + e.name + (e.verified ? '' : ' (uppsk.)'), 0, 0); ctx.restore(); }
    ctx.restore();
  }
  const z = G.zones.find(d => d.id === 'entry_zone');
  if (z && S.layers.plan) {
    const stop = a.plan.stop, t1 = a.plan.t1, mid = (z.p1 + z.p2) / 2;
    const yS = y(stop), yT = y(t1), yM = y(mid);
    if (yS != null && yM != null) { ctx.fillStyle = 'rgba(255,92,108,.07)'; ctx.fillRect(x0, Math.min(yS, yM), x1 - x0, Math.abs(yS - yM)); }
    if (yT != null && yM != null) { ctx.fillStyle = 'rgba(46,204,143,.07)'; ctx.fillRect(x0, Math.min(yT, yM), x1 - x0, Math.abs(yT - yM)); }
    const y1 = y(z.p1), y2 = y(z.p2);
    if (y1 != null && y2 != null) {
      ctx.fillStyle = 'rgba(79,157,255,.22)'; ctx.fillRect(x0, Math.min(y1, y2), x1 - x0, Math.abs(y1 - y2));
      ctx.strokeStyle = 'rgba(79,157,255,.8)'; ctx.lineWidth = 1; ctx.strokeRect(x0 + .5, Math.min(y1, y2) + .5, x1 - x0, Math.abs(y1 - y2));
      ctx.fillStyle = '#8fc0ff'; ctx.font = '11px Inter,sans-serif'; ctx.fillText('ENTRY-ZON', x0 + 6, Math.min(y1, y2) - 4);
    }
  }
  if (G.cone) {
    const { base, f } = G.cone, pts = [];
    const xb = ts.timeToCoordinate(base.time), yb = y(base.value);
    const up = [], dn = [];
    f.times.forEach((t, i) => { const x = ts.timeToCoordinate(t); const a1 = y(f.cone.p90[i]), b1 = y(f.cone.p10[i]); if (x != null && a1 != null && b1 != null) { up.push([x, a1]); dn.push([x, b1]); } });
    if (xb != null && yb != null && up.length) {
      ctx.beginPath(); ctx.moveTo(xb, yb); up.forEach(p => ctx.lineTo(p[0], p[1])); dn.reverse().forEach(p => ctx.lineTo(p[0], p[1])); ctx.closePath();
      ctx.fillStyle = 'rgba(140,160,190,.10)'; ctx.fill();
    }
  }
}
function highlight(ids) {
  clearTimeout(G.hi);
  const saved = [];
  for (const id of ids) {
    const e = G.lines.get(id);
    if (e && e.line) { saved.push([e.line, e.d]); e.line.applyOptions({ lineWidth: 4 }); }
    if (e && e.series) { saved.push([e.series, e.d]); e.series.applyOptions({ lineWidth: 4 }); }
  }
  G.hi = setTimeout(() => { saved.forEach(([l, d]) => l.applyOptions({ lineWidth: d.width || 1 })); }, 4500);
  const first = ids.map(i => G.lines.get(i)).find(e => e && e.d && e.d.price);
  if (first) toast('Markerat i charten: ' + ids.join(', '));
}
function toast(t) { const d = document.createElement('div'); d.textContent = t; d.style.cssText = 'position:fixed;right:420px;top:56px;background:#13284a;border:1px solid #4f9dff;padding:8px 14px;border-radius:8px;font-size:13px;z-index:70;box-shadow:0 6px 24px rgba(0,0,0,.5)'; document.body.appendChild(d); setTimeout(() => d.remove(), 3500); }

/* ---------------------------------------------------------------- data */
async function loadBars(force = false, incremental = false) {
  const my = ++S.reqSeq, id = S.assetId, tf = S.tf;
  let r;
  incremental = incremental && G._key === id + tf && G._len;
  try { r = await api(`/api/asset/${id}/bars?tf=${tf}${force ? '&force=true' : ''}${incremental ? '&limit=3' : ''}`); }
  catch (e) { showMsg('Kunde inte läsa data: ' + e.message); return; }
  if (my !== S.reqSeq || r.asset_id !== S.assetId || r.tf !== S.tf) return;   // gammalt svar – kasta
  if (incremental && r.bars.length) {        // liten uppdatering: bara de senaste staplarna
    for (const b of r.bars) { try { G.candle.update({ time: b.ts, open: b.o, high: b.h, low: b.l, close: b.c }); G.vol.update({ time: b.ts, value: b.v, color: b.c >= b.o ? 'rgba(38,166,154,.35)' : 'rgba(239,83,80,.35)' }); } catch (e) { } }
    G.lastBarTime = r.bars[r.bars.length - 1].ts; S.bars = { ...S.bars, freshness: r.freshness, partial_last: r.partial_last }; renderHead(); return;
  }
  S.bars = r;
  if (!r.bars.length) { showMsg(`Ingen verifierad data för ${esc(id)} (${esc(r.freshness.label)}). ${(r.freshness.errors || []).map(esc).join('; ')}<br>Systemet visar aldrig påhittad data.`); G.candle.setData([]); G.vol.setData([]); renderHead(); return; }
  showMsg(null);
  const seen = new Set(), cs = [], vs = [];
  for (const b of r.bars) { if (seen.has(b.ts)) continue; seen.add(b.ts); cs.push({ time: b.ts, open: b.o, high: b.h, low: b.l, close: b.c }); vs.push({ time: b.ts, value: b.v, color: b.c >= b.o ? 'rgba(38,166,154,.35)' : 'rgba(239,83,80,.35)' }); }
  const prevLen = G._len || 0, same = G._key === id + tf;
  if (same && cs.length === prevLen && prevLen) { G.candle.update(cs[cs.length - 1]); G.vol.update(vs[vs.length - 1]); }
  else { G.candle.setData(cs); G.vol.setData(vs); if (!same) G.chart.timeScale().setVisibleLogicalRange({ from: Math.max(0, cs.length - 150), to: cs.length + 32 }); }
  G._len = cs.length; G._key = id + tf; G.lastBarTime = cs[cs.length - 1].time;
  (CACHE[id] ||= {}).bars = { tf, data: r };
  renderHead();
}
function showMsg(html) { const m = $('#chartMsg'); if (html) { m.innerHTML = html; m.style.display = 'flex'; } else m.style.display = 'none'; }

async function loadAnalysis(refresh = false) {
  const my = S.reqSeq, id = S.assetId;
  try {
    const a = await api(`/api/asset/${id}/analysis${refresh ? '?refresh=true' : ''}`);
    if (id !== S.assetId) return;                                          // användaren har bytt tillgång
    if (a.pending) { S.analysis = a; renderDetail(); clearTimeout(S.pend); S.pend = setTimeout(() => { if (id === S.assetId) loadAnalysis(); }, 4000); return; }
    (CACHE[id] ||= {}).analysis = a;
    const changed = !S.analysis || S.analysis.plan_hash !== a.plan_hash || S.analysis.asset_id !== a.asset_id || (a.positions || []).length !== (S.analysis.positions || []).length;
    S.analysis = a; renderDetail();
    if (changed || refresh) renderDrawings();
    renderHead();
  } catch (e) { S.analysis = { ok: false, asset_id: id, error: e.message }; renderDetail(); }
}

function selectAsset(id) {
  localStorage.setItem('cc.viewed', '1'); showHome(false);
  if (id === S.assetId && S.analysis) return;
  S.assetId = id; localStorage.setItem('cc.asset', id);
  clearTimeout(S.pend);
  S.analysis = null; S.bars = null; G._key = null; clearDrawings(); G.candle.setData([]); G.vol.setData([]);   // rensa allt tidigare asset
  const cached = CACHE[id];
  if (cached && cached.analysis && cached.analysis.asset_id === id) { S.analysis = cached.analysis; renderDetail(); }   // visa direkt, uppdatera sedan
  else $('#detailBody').innerHTML = '<div class="mut">Laddar analys…</div>';
  renderAssets(); renderHead(); renderChatChips();
  loadBars().then(() => loadAnalysis()); renderRight();
}
function setTf(tf) { S.tf = tf; localStorage.setItem('cc.tf', tf); G._key = null; renderTfs(); loadBars().then(renderDrawings); }


/* ------------------------------------------------------- nybörjarhjälp */
S.gl = null;
async function loadGlossary() { try { S.gl = await api('/api/glossary'); } catch (e) { S.gl = { terms: {}, status: {} }; } }
function term(label, key) { const t = S.gl && S.gl.terms && S.gl.terms[key]; return t ? `<span class="term" data-tip="${esc(t.text)}">${label}</span>` : label; }
function plainStatus(s) { const x = S.gl && S.gl.status && S.gl.status[s]; return x ? `${x.head}. ${x.text}` : s; }
const HIST = {};
async function fillHistory(id) {
  if (!$('#histCard')) return;
  if (!HIST[id]) { try { HIST[id] = await api(`/api/asset/${id}/history`); } catch (e) { HIST[id] = { ok: false, error: e.message }; } }
  const box = $('#histCard'); if (!box || id !== S.assetId) return;
  const h = HIST[id];
  box.innerHTML = h.ok ? `<details open><summary>📚 Vad historien visar <span class="mut small">(${h.years} år, ${h.from.slice(0, 4)}–${h.to.slice(0, 4)})</span></summary><ul class="hl">${h.facts.map(f => `<li><span>${f.icon}</span><span>${esc(f.text)}</span></li>`).join('')}</ul><div class="mut small">Historik är ingen garanti för framtiden.</div></details>` : `<div class="mut small">📚 Historik: ${esc(h.error || 'saknas')}</div>`;
}
function riskLevel(a) {
  const p = a.plan, e = p.entries[0].price, stop = Math.abs((p.stop / e - 1) * 100), atr = a.atr / a.close * 100;
  const lvl = stop <= 2.5 && atr <= 1.8 ? 'Låg' : stop <= 5 && atr <= 3.5 ? 'Medel' : 'Hög';
  return { lvl, cls: { Låg: 'ok', Medel: 'mid', Hög: 'hi' }[lvl], stop, atr, why: `Stoppen ligger ${fmt(stop, 1)} % under köpkursen och tillgången rör sig normalt ca ${fmt(atr, 1)} % per dag.` };
}
function bindSummary(a) {
  document.querySelectorAll('.stakebtn').forEach(b => b.onclick = () => { S.stake = Number(b.dataset.s); localStorage.setItem('cc.stake', S.stake); renderDetail(); });
  const act = n => document.querySelector(`.actbar [data-act=${n}]`);
  if (act('watch')) act('watch').onclick = async () => { try { await api(`/api/proposals/${a.proposal.id}/action`, { method: 'POST', body: { action: 'watch' } }); toast('Bevakning på – systemet varnar när något händer.'); loadAnalysis(true); renderRight(); } catch (e) { alert(e.message); } };
  if (act('paper')) act('paper').onclick = () => paperModal(a.proposal);
  if (act('ask')) act('ask').onclick = () => { localStorage.setItem('cc.chatopen', '1'); applyChat(); $('#chatInput').value = 'Förklara det jag ser'; $('#chatForm').requestSubmit(); };
  if (act('next')) act('next').onclick = () => { const t = (S.scan?.items || []).find(i => i.tier === 'hot' && i.id !== S.assetId); if (t) selectAsset(t.id); else toast('Inget annat sticker ut just nu.'); };
}
S.stake = Number(localStorage.getItem('cc.stake')) || 10000;
function levTable(a) {
  const L = a.leverage_plan; if (!L) return '';
  const rows = L.rows.filter(r => [2, 3, 5, 10, 15].includes(r.lev));
  return `<table class="levmini"><tr><th>${term('Hävstång', 'hävstång')}</th><th class="r">Förlust vid stop</th><th class="r">Vinst vid mål</th><th class="r">Dagssvängning</th><th>Dina regler</th></tr>${rows.map(r => `<tr class="${r.lev === L.recommended ? 'rec' : ''} ${r.ok ? '' : 'bad'}"><td><b>x${r.lev}</b>${r.lev === L.recommended ? ' ⭐' : ''}</td><td class="r dn">−${fmt(r.loss_at_stop_pct, 0)} %</td><td class="r up">+${fmt(r.gain_t1_pct, 0)} %</td><td class="r">±${fmt(r.daily_swing_pct, 0)} %</td><td>${r.ok ? '✓' : '✗ <span class="mut small">' + esc((r.reasons[0] || '').slice(0, 46)) + '</span>'}</td></tr>`).join('')}</table>
    <div class="small mut">${L.recommended > 1 ? `⭐ x${L.recommended} är högsta nivån som passar dina regler.` : 'Ingen hävstång passar dina regler för den här planen – välj x1 (ingen hävstång) eller vänta.'} Historiskt har medianaffären med hävstång gått back – börja lågt.</div>`;
}

/* ------------------------------------------------------------ "Så gör du" – konkret plan med hävstång, stop och mål */
async function loadTradeCard(a) {
  const el = document.getElementById('tradeCard'); if (!el) return;
  const L = a.leverage_plan, id = a.asset_id;
  const lev = S.lev[id] || (L && L.recommended > 1 ? L.recommended : 2), stake = Number(S.stake2 || localStorage.getItem('cc.stake2') || 5000), goal = S.goal || 0;
  let p; try { p = await api(`/api/asset/${id}/playbook?lev=${lev}&stake=${stake}${goal ? '&goal=' + goal : ''}`); } catch (e) { el.innerHTML = `<div class="mut small">${esc(e.message)}</div>`; return; }
  if (!document.getElementById('tradeCard') || S.assetId !== id) return;
  const nm = (S.overview?.assets.find(x => x.id === id) || {}).name || id, sc = (S.scan?.items || []).find(i => i.id === id), sg = sc && sc.signal;
  const when = a.status === 'MÖJLIG ENTRY' ? `<b>Nu</b> – priset ligger i köpzonen (runt ${fmt(p.entry)}).` : `<b>Vänta</b> tills priset når köpzonen runt ${fmt(p.entry)} och systemet säger KÖPLÄGE.`;
  const h = p.history && p.history.oos, hz = p.hold_days;
  const hist = h && h.n ? `<div class="histline ${h.mean > 0 ? 'good' : 'bad'}">📊 Liknande affärer historiskt (${esc(p.history.from)}–${esc(p.history.to)}, testade på data de inte tränats på): snitt <b>${h.mean >= 0 ? '+' : ''}${fmt(h.mean * 100, 1)} %</b> per affär, vinst i ${fmt(h.win * 100, 0)} % av fallen (${h.n} affärer). ${h.mean > 0 ? 'Positivt – men i huvudsak marknadens vanliga uppgång gånger hävstången, <b>inte bevisad träffsäkerhet</b>. Under hälften av affärerna vinner.' : 'I snitt <b>back</b> efter kostnader – var extra försiktig.'}</div>` : (p.playbook_available ? '' : '<div class="mut small">Historisk spelbok är inte laddad ännu.</div>');
  const goalBox = p.goal ? `<div class="goalout">För att tjäna <b>${fmt(goal, 0)} kr</b> på ${fmt(stake, 0)} kr krävs <b>+${fmt(p.goal.need_product_pct, 0)} %</b> i produkten = priset måste röra sig <b>+${fmt(p.goal.need_underlying_pct, 2)} %</b> (x${p.lev}). Det motsvarar ${fmt(p.goal.vs_plan_t1 * 100, 0)} % av vägen till planens mål${p.goal.vs_plan_t1 > 1.05 ? ' – <b>planens mål räcker inte</b> för det beloppet: du behöver mer rörelse eller högre hävstång (= mer risk)' : p.goal.vs_plan_t1 > 0.9 ? ' – du behöver hela planen' : ' – du kan ta hem vinsten tidigare'}.${p.goal.history && p.goal.history.oos ? ` Liknande: vinst i ${fmt(p.goal.history.oos.win * 100, 0)} % av fallen historiskt.` : ''}</div>` : '';
  el.innerHTML = `<div class="tc-head"><b>🎯 Så gör du</b>${sg ? sigBadge(sc) : ''}</div>
    <div class="tc-row"><span class="lbl">Hävstång</span>${(L ? L.rows.filter(r => [2, 3, 5, 7, 10, 15].includes(r.lev)) : []).map(r => `<button class="levbtn ${r.lev === p.lev ? 'on' : ''} ${r.ok ? '' : 'off'}" data-l="${r.lev}" title="${r.ok ? '' : esc((r.reasons || [])[0] || 'passar inte dina regler')}">x${r.lev}${r.lev === p.recommended ? ' ⭐' : ''}</button>`).join('')}</div>
    <div class="tc-row"><span class="lbl">Insats</span>${[1000, 2500, 5000, 10000].map(v => `<button class="levbtn stk ${v === stake ? 'on' : ''}" data-st="${v}">${fmt(v, 0)} kr</button>`).join('')}</div>
    ${p.regime ? `<div class="regline">Marknadsläge: <b>${esc(p.regime.text)}</b></div>` : ''}${p.strategy_blocked ? `<div class="warnbox">⛔ ${esc(p.strategy_blocked.reason)}</div>` : ''}${p.strategy_health && p.strategy_health.status !== 'OK' ? `<div class="warnbox">⚠ Strategin har senaste året varit sämre än slump – ${p.strategy_health.status === 'AV' ? 'avstängd' : 'var försiktig / lägre insats'}.</div>` : ''}
    <ol class="steps">
      <li><b>Köp</b> ett BULL-certifikat på <b>${esc(nm)}</b> med hävstång <b>x${p.lev}</b> (Avanza → sök "BULL ${esc(nm.split(' ')[0].toUpperCase())} X${p.lev}"). Köp aldrig för mer än du kan förlora.</li>
      <li><b>När:</b> ${when}</li>
      <li><b>Stop-loss:</b> sälj om ${esc(nm)} faller till <b class="dn">${fmt(p.stop)}</b> (produkten ≈ <span class="dn">−${fmt(p.stop_product_pct, 0)} %</span> = <b class="dn">−${fmt(p.loss_kr, 0)} kr</b>). Lägg stop direkt, flytta aldrig nedåt.</li>
      <li><b>Mål:</b> ta hem vinst vid <b class="up">${fmt(p.t1)}</b> (produkten ≈ <span class="up">+${fmt(p.t1_product_pct, 0)} %</span> = <b class="up">+${fmt(p.gain_kr, 0)} kr</b>).</li>
      <li><b>Håll max</b> ${hz} handelsdagar – händer inget, sälj ändå (hävstångsprodukter tappar värde över tid).</li>
      <li><b>Strategi:</b> ${p.strategy_fires ? '🟢 ' : ''}<b>${esc(p.strategy)}</b> – ${esc(p.strategy_text)}${p.strategy_evidence ? `<div class="small mut" style="margin-top:3px">${esc(p.strategy_evidence)}</div>` : ''}</li>
    </ol>
    ${!p.ok_rules ? `<div class="warnbox">x${p.lev} bryter mot dina egna risk­regler: ${esc((p.reasons || []).join('; '))}</div>` : ''}
    <div class="tc-row goalrow"><span class="lbl">Jag vill tjäna</span>${[1000, 2000, 3000].map(v => `<button class="levbtn gl ${v === goal ? 'on' : ''}" data-g="${v}">${fmt(v, 0)} kr</button>`).join('')}<input id="goalIn" type="number" placeholder="annat belopp" value="${goal && ![1000, 2000, 3000].includes(goal) ? goal : ''}"><button class="levbtn gl ${!goal ? 'on' : ''}" data-g="0">av</button></div>
    ${p.expectation ? `<div class="histline ${p.expectation.mean > 0 ? 'good' : 'bad'}">🎲 <b>Realistisk förväntan x${p.expectation.lev}</b> (${p.expectation.n} historiska affärer med just den här strategin): snitt <b>${p.expectation.mean >= 0 ? '+' : ''}${fmt(p.expectation.mean * 100, 1)} %</b> per affär, mittersta affären ${p.expectation.median >= 0 ? '+' : ''}${fmt(p.expectation.median * 100, 1)} %, vinst i ${fmt(p.expectation.win * 100, 0)} %. Bara ${fmt(p.expectation.big_win * 100, 1)} % av affärerna gav +40 % eller mer – men ${fmt(p.expectation.big_loss * 100, 1)} % förlorade 25 % eller mer. Små insatser, många affärer, stop-loss alltid.</div>` : ''}
    ${goalBox}${hist}
    <div class="tc-foot">Små frekventa vinster slår sällan en enda stor – men <b>stop-loss är det som håller dig kvar i spelet</b>. Ej bevisad edge, ej rådgivning; du lägger alla order själv.</div>`;
  el.querySelectorAll('[data-l]').forEach(b => b.onclick = () => { S.lev[id] = Number(b.dataset.l); loadTradeCard(a); });
  el.querySelectorAll('[data-st]').forEach(b => b.onclick = () => { S.stake2 = Number(b.dataset.st); localStorage.setItem('cc.stake2', S.stake2); loadTradeCard(a); });
  el.querySelectorAll('[data-g]').forEach(b => b.onclick = () => { S.goal = Number(b.dataset.g); localStorage.setItem('cc.goal', S.goal); loadTradeCard(a); });
  const gi = el.querySelector('#goalIn'); if (gi) gi.onchange = () => { S.goal = Math.max(0, Number(gi.value) || 0); localStorage.setItem('cc.goal', S.goal); loadTradeCard(a); };
}
function plainSummary(a) {
  const st = (S.gl && S.gl.status && S.gl.status[a.status]) || { icon: '', head: a.status, text: '' };
  const nm = (S.overview && S.overview.assets.find(x => x.id === a.asset_id) || {}).name || '';
  const active = ['MÖJLIG ENTRY', 'BEVAKA'].includes(a.status), blocked = (a.new_blocked || []).length > 0;
  const rk = active ? riskLevel(a) : null, p = a.plan, e = active ? p.entries[0].price : 0;
  const risk = active ? Math.abs((p.stop / e - 1) * 100) : 0, gain = active ? Math.abs((p.t1 / e - 1) * 100) : 0, stake = Number(S.stake || 10000);
  const C = [`<div class="sline"><b>${st.icon} ${esc(nm)}</b> <span class="verdict">${esc(st.head)}</span></div>`];
  const chips = [a.uptrend ? '📈 Trend upp' : a.downtrend ? '📉 Trend ned' : '↔ Trend blandad'];
  if (a.rsi > 70) chips.push('🔥 Stigit mycket'); else if (a.rsi < 35) chips.push('🧊 Fallit mycket');
  if (rk && !blocked) chips.push(`<span class="rl ${rk.cls}">Risknivå: ${rk.lvl}</span>`);
  C.push(`<div class="chips2">${chips.map(c => c.startsWith('<') ? c : `<span class="chip2">${c}</span>`).join('')}</div>`);
  if (blocked) C.push(`<div class="blk">⛔ <b>Inga nya förslag just nu.</b> ${esc(String(a.new_blocked[0]).split('. ')[0])}.</div>`);
  else if (active) {
    C.push(`<div class="planline">${term('Köp', 'entry')} runt <b>${fmt(e)}</b> · ${term('Stop', 'stop')} <b>${fmt(p.stop)}</b> <span class="dn">(−${fmt(risk, 1)} %)</span> · ${term('Mål', 'mal')} <b>${fmt(p.t1)}</b> <span class="up">(+${fmt(gain, 1)} %)</span></div>
      <div class="example">Köper du för ${[1000, 5000, 10000, 25000].map(v => `<button class="stakebtn ${v === stake ? 'on' : ''}" data-s="${v}">${fmt(v, 0)}</button>`).join('')} kr (utan hävstång): förlust vid stop ca <span class="loss">${fmt(stake * risk / 100, 0)} kr</span> · vinst vid mål ca <span class="gain">${fmt(stake * gain / 100, 0)} kr</span></div>`);
    C.push(levTable(a));
    C.push('<div id="tradeCard" class="tradecard"><div class="mut small">Räknar fram din plan…</div></div>');
  }
  const hasProp = active && !blocked && a.proposal && a.proposal.snap;
  C.push(`<div class="actbar">${hasProp ? '<button class="btn" data-act="watch">👀 Bevaka</button><button class="btn sec" data-act="paper">🧪 Öva med hävstång</button>' : '<button class="btn sec" data-act="next">🔥 Visa nästa hetaste</button>'}<button class="btn sec" data-act="ask">🤖 Förklara</button></div>`);
  // allt det långa göms bakom "Förklara mer"
  const M = [`<p>${esc(st.text)}</p>`];
  M.push(`<p>${a.uptrend ? 'Långsiktigt pekar priset <b>uppåt</b> (över sitt 200-dagarssnitt).' : a.downtrend ? 'Långsiktigt pekar priset <b>nedåt</b> – att köpa mot trenden är svårare.' : 'Trenden är <b>blandad</b>.'} ${a.rsi > 70 ? `Priset har stigit mycket på kort tid (${term('RSI', 'rsi')} ${fmt(a.rsi, 0)}) och kan vara dyrt.` : a.rsi < 35 ? `Priset har fallit mycket (${term('RSI', 'rsi')} ${fmt(a.rsi, 0)}) – kan vara billigt, men kan falla vidare.` : ''}</p>`);
  if (active && !blocked) M.push(`<p><b>Planen i klartext:</b> köp runt ${fmt(e)}. Går priset ner till ${fmt(p.stop)} säljer du direkt – då förlorar du ca ${fmt(risk, 1)} %. Går det upp till ${fmt(p.t1)} säljer du (hela eller en del) med ca ${fmt(gain, 1)} % vinst. ${esc(rk.why)} Låg risk betyder inte ofarligt.</p>`);
  if (a.ctx && a.ctx.next_is_weekend) M.push(`<p>⚠ Nästa handelsdag kommer efter en helg: ett ${term('stop', 'stop')} fungerar inte när marknaden är stängd – priset kan öppna på en helt annan nivå (${term('gap', 'gap')}).</p>`);
  const ev = S.overview && S.overview.evidence;
  if (!ev || ev.verdict !== 'PRELIMINÄRT_OK') M.push(`<p>ℹ Systemets regler är <b>ännu inte bevisade</b> att slå slumpen. Öva först med ${term('paper trading', 'paper')} och riskera aldrig mer än du har råd att förlora.</p>`);
  C.push(`<details class="more"><summary>Förklara mer</summary>${M.join('')}</details>`);
  const cls = { 'MÖJLIG ENTRY': 'ENTRY', 'BEVAKA': 'WATCH', 'KÖP INTE': 'NOBUY' }[a.status] || 'WAIT';
  return `<div class="summary s-${cls}">${C.join('')}</div>`;
}
function openGuide() {
  const root = $('#modalRoot');
  root.innerHTML = `<div class="back"><div class="modal guide"><h2>👋 Så använder du sidan</h2>
   <h3>Vad är det här?</h3><p>Ett verktyg som <b>analyserar marknaden åt dig</b> och föreslår lägen att köpa. Det köper och säljer <b>aldrig</b> något själv – du bestämmer och handlar själv hos din mäklare.</p>
   <h3>3 steg</h3><ul><li><b>1. Välj en tillgång</b> i listan till vänster (guld, Nasdaq …). Mitten visar kursen som ett diagram.</li>
   <li><b>2. Läs rutan "Analys"</b> under diagrammet. Överst står det i klartext vad som gäller just nu och vad du kan göra.</li>
   <li><b>3. Fråga AI:n</b> längst ner till höger om du undrar något. Tryck på en färdig fråga eller skriv som du pratar.</li></ul>
   <h3>Vad betyder färgerna på tillgångarna?</h3><div class="st"><span>🟢</span><span><b>Möjligt köpläge</b> – signalerna stämmer. Följ alltid planen.</span><span>🟡</span><span><b>Intressant – vänta</b> – inte köpläge än. Bevaka.</span>
   <span>⚪</span><span><b>Gör inget</b> – inget bra läge just nu. Det är helt okej.</span><span>🔴</span><span><b>Undvik</b> – för hög risk.</span></div>
   <h3>Linjerna i diagrammet</h3><p><span class="sw" style="border-color:#4f9dff"></span>Blått band = <b>entry-zon</b> (där köp är intressant) &nbsp; <span class="sw" style="border-color:#ff5c6c"></span>Röd = <b>stop-loss</b> (nödbroms) &nbsp; <span class="sw" style="border-color:#2ecc8f"></span>Grön = <b>mål</b> (sälj med vinst) &nbsp; <span class="sw" style="border-color:#27b5a6"></span>Turkos = <b>stöd</b> (golv) &nbsp; <span class="sw" style="border-color:#f0a24a"></span>Orange = <b>motstånd</b> (tak)</p>
   <p class="mut">Håll musen över understrukna ord för förklaring.</p>
   <h3>Viktigast att komma ihåg</h3><ul><li>Börja med <b>Paper trading</b> (låtsashandel) – inga riktiga pengar.</li><li>Systemets regler är <b>ännu inte bevisade</b> att slå slumpen.</li><li><b>Hävstång</b> (BULL x10 m.fl.) kan göra att du förlorar nästan allt på en vanlig dagsrörelse.</li><li>Riskera aldrig mer än du har råd att förlora. Det här är inte finansiell rådgivning.</li></ul>
   <h3>Frågor du kan ställa AI:n</h3><ul><li>"Förklara det jag ser"</li><li>"Vad ska jag göra nu?"</li><li>"Vad betyder stop-loss?" / "Vad är hävstång?"</li><li>"Varför är den här intressant?" / "Vad väntar du på?"</li></ul>
   <p class="mut">Vill du se mer? Tryck <b>Läge: Enkelt</b> uppe till höger för att visa avancerade flikar (risk, bevis, journal m.m.).</p>
   <div class="mfoot"><button class="btn" id="gClose">Okej, jag förstår</button></div></div></div>`;
  $('#gClose').onclick = () => { root.innerHTML = ''; localStorage.setItem('cc.welcomed', '1'); $('#welcome').style.display = 'none'; };
}
function applyMode() {
  const simple = (localStorage.getItem('cc.mode') || 'simple') === 'simple';
  document.body.classList.toggle('simple', simple);
  $('#modeBtn').textContent = 'Läge: ' + (simple ? 'Enkelt' : 'Avancerat');
  if (simple && !['1d', '1wk'].includes(S.tf)) { S.tf = '1d'; localStorage.setItem('cc.tf', '1d'); G._key = null; if (S.assetId) loadBars(); }
  renderTfs(); if (S.analysis) renderDrawings();
  if (simple) { if (!DGROUPS[S.detailTab]) { S.detailTab = 'analysis'; syncDetailTabs(); } if (!['pos'].includes(S.rightTab)) { S.rightTab = 'pos'; renderRight(); } }
}
const isSimple = () => (localStorage.getItem('cc.mode') || 'simple') === 'simple';
function showWelcome() {
  if (localStorage.getItem('cc.welcomed')) return;
  const w = $('#welcome'); w.style.display = '';
  w.innerHTML = `<span><b>Ny här?</b> Välj en tillgång till vänster, läs rutan "Analys" under diagrammet och fråga AI:n om något är oklart. Inget köps automatiskt.</span><button class="btn small" id="wGuide">Visa guiden</button><button class="btn sec small" id="wClose">Stäng</button>`;
  $('#wGuide').onclick = openGuide; $('#wClose').onclick = () => { localStorage.setItem('cc.welcomed', '1'); w.style.display = 'none'; };
}


/* ------------------------------------------------------ Hem (Idag) & Lär dig */
S.page = 'home';
function showHome(on) { document.querySelectorAll('#pages button').forEach(b => b.classList.toggle('on', on ? b.dataset.p === S.page : b.dataset.p === 'chart'));
  S.home = on; $('#center').classList.toggle('homeon', on); $('#home').style.display = on ? '' : 'none'; if (!on) window.dispatchEvent(new Event('resize')); }

async function renderBuyBlock() {
  const box = document.getElementById('buyBlock'); if (!box) return;
  const allBuys = (S.scan?.items || []).filter(i => i.signal && i.signal.kind === 'buy').slice(0, 4);
  const owned = new Set((await api('/api/positions?mode=real&state=open').catch(() => [])).map(x => x.asset_id));
  const buys = allBuys.filter(i => !owned.has(i.id));
  if (!buys.length) { box.innerHTML = ''; return; }
  const cards = await Promise.all(buys.map(async i => { try { const L = S.lev[i.id], p = await api(`/api/asset/${i.id}/playbook${L ? '?lev=' + L : ''}`);
    const z = p.sizing, stake = z.stake, gain = stake * p.t1_product_pct / 100, loss = stake * p.stop_product_pct / 100;
    const v = z.vol ? `<div class="small mut">Volatilitet just nu: ${fmt(z.vol.forecast_daily_pct, 2)} %/dag (normalt ${fmt(z.vol.longrun_daily_pct, 2)} %) – ${z.vol.ratio > 1.25 ? 'orolig, därför lägre hävstång' : z.vol.ratio < 0.75 ? 'lugn' : 'normal'}.</div>` : '';
    return `<div class="buycard"><div class="bc-top"><span class="bc-tag">KÖP NU</span><b>${esc(i.name)}</b><span class="mut small">${esc(p.strategy)}</span></div>
      <div class="bc-prod">Köp <b>BULL ${esc(i.name.split(' ')[0].toUpperCase())} X${p.lev}</b> för <b>${fmt(stake, 0)} kr</b></div>
      <div class="small mut">Insatsen är vald så att stop-loss kostar ca ${fmt(z.risk_pct, 1)} % av ditt kapital (${fmt(z.risk_kr, 0)} kr av ${fmt(z.capital, 0)} kr).</div>
      <div class="bc-nums"><div><span>Mål (sälj här)</span><b class="up">+${fmt(gain, 0)} kr</b><em>${fmt(p.t1)}</em></div><div><span>Stop-loss</span><b class="dn">−${fmt(loss, 0)} kr</b><em>${fmt(p.stop)}</em></div><div><span>Håll högst</span><b>${p.hold_days} dagar</b></div></div>
      ${v}${z.why.map(w => `<div class="small mut">• ${esc(w)}</div>`).join('')}
      <div class="row"><button class="btn" data-bought="${esc(i.id)}">✅ Jag köpte</button><button class="btn sec small" data-open="${esc(i.id)}">Visa hela planen →</button></div></div>`; } catch (e) { return ''; } }));
  box.innerHTML = `<div class="buyblock">${cards.join('')}</div>`;
  box.querySelectorAll('[data-open]').forEach(b => b.onclick = () => selectAsset(b.dataset.open));
  box.querySelectorAll('[data-bought]').forEach(b => b.onclick = async () => { const i = buys.find(x => x.id === b.dataset.bought), L = S.lev[i.id]; const p = await api(`/api/asset/${i.id}/playbook${L ? '?lev=' + L : ''}`); boughtModal(i, p); });
}
function boughtModal(i, p) {
  const z = p.sizing, name = `BULL ${i.name.split(' ')[0].toUpperCase()} X${p.lev}`;
  modal('✅ Registrera köpet du gjorde hos Avanza', [
    { name: 'iname', label: 'Produkt (som på Avanza)', value: name }, { name: 'qty', label: 'Antal köpta', type: 'number', step: 'any', hint: `Förslag: insats ca ${fmt(z.stake, 0)} kr` },
    { name: 'price', label: 'Pris per styck (SEK)', type: 'number', step: 'any' }, { name: 'fees', label: 'Courtage (SEK)', type: 'number', step: 'any', value: 0 }],
  async v => {
    if (!num(v.qty) || !num(v.price)) { alert('Fyll i antal och pris.'); return; }
    const body = { side: 'buy', asset_id: i.id, qty: num(v.qty), price: num(v.price), fees: num(v.fees) || 0, broker: 'Avanza', instrument_name: v.iname, instrument_type: 'daily_leveraged', direction: 1, leverage: p.lev,
      strategy: p.strategy, plan: { entry: p.entry, stop: p.stop, t1: p.t1, t2: p.t2, hold_days: p.hold_days }, note: 'Registrerad från KÖP NU' };
    const rr = await api('/api/real/trades', { method: 'POST', body }); if ((rr.rule_warnings || []).length) alert('OBS – affären bryter mot dina regler:\n' + rr.rule_warnings.join('\n'));
    S.rightTab = 'pos'; renderRight(); renderBuyBlock();
  }, 'Lägg i Mina affärer');
}
async function renderHome() {
  const el = $('#home');
  let t; try { t = await api('/api/today'); } catch (e) { el.innerHTML = `<div class="errbox">${esc(e.message)}</div>`; return; }
  const gl = (S.gl && S.gl.status) || {};
  const cl = [{ label: 'Läs guiden (knappen ? Börja här)', done: !!localStorage.getItem('cc.welcomed') }, { label: 'Titta på en tillgång i listan till vänster', done: !!localStorage.getItem('cc.viewed') }, ...t.checklist];
  const done = cl.filter(x => x.done).length;
  const ev = t.next_event ? `<div class="evline">⚠ <b>Nästa stora händelse:</b> ${esc(t.next_event.name)}${t.next_event.verified ? '' : ' (uppskattad tid)'} ${t.next_event.hours_to < 48 ? 'om ca ' + Math.round(t.next_event.hours_to) + ' timmar' : 'om ca ' + Math.round(t.next_event.hours_to / 24) + ' dagar'}. Undvik att köpa strax innan.</div>` : '';
  el.innerHTML = `<h2>👋 Idag</h2>
    <div id="buyBlock"></div>
    <div class="headline">${esc(t.headline)}</div>
    <div class="moodline"><span class="mood ${esc(t.mood.label)}">Marknaden: ${esc(t.mood.label)}</span><span>${esc(t.mood.text)}</span></div>
    <h3>🔥 Mest intressant just nu</h3>
    ${t.hot.length ? `<div class="hotgrid">${t.hot.map(h => { const g = gl[h.status] || { icon: '', head: h.status || '' }; return `<div class="hotcard"><b>${esc(h.name)}</b><div><span class="chip ${CLS(h.status)}">${esc(g.icon)} ${esc(g.head)}</span> <span class="small ${(h.change_pct ?? 0) >= 0 ? "up" : "dn"}">${pct(h.change_pct)}</span></div><div class="why">${esc(h.reason)}</div><button class="btn small" data-open="${esc(h.id)}">Titta på den →</button></div>`; }).join('')}</div>` : '<div class="mut">Inget sticker ut just nu. Det är också en information – att vänta är ett bra beslut.</div>'}
    ${ev}
    <h3>✅ Kom igång – ${done} av ${cl.length} klara</h3><div class="prog"><i style="width:${Math.round(done / cl.length * 100)}%"></i></div>
    ${cl.map(x => `<div class="ck ${x.done ? 'done' : ''}"><div class="bx">${x.done ? '✓' : ''}</div><span>${esc(x.label)}</span></div>`).join('')}
    <div class="row" style="margin-top:12px"><button class="btn" id="hGuide">📖 Öppna guiden</button><button class="btn sec" id="hLearn">🎓 Lär dig grunderna</button><button class="btn sec" id="hAsk">🤖 Fråga AI-analytikern</button></div>
    <div class="safety">🛡 ${esc(t.safety)} Det här är inte finansiell rådgivning. ${t.counts.pending ? `<br><span class="mut">${t.counts.pending} av ${t.counts.total} tillgångar analyseras fortfarande i bakgrunden.</span>` : ''}</div>`;
  renderBuyBlock(); el.querySelectorAll('[data-open]').forEach(b => b.onclick = () => selectAsset(b.dataset.open));
  $('#hGuide').onclick = openGuide;
  $('#hLearn').onclick = () => { $('#modalRoot').innerHTML = ''; gotoPage('learn'); };
  $('#hAsk').onclick = () => { localStorage.setItem('cc.chatopen', '1'); applyChat(); };
}

/* ------------------------------------------------------------ Historik: vinster/förluster i kronor */
S.h = { days: Number(localStorage.getItem('cc.h.days')) || 365, lev: Number(localStorage.getItem('cc.h.lev')) || 5, stake: Number(localStorage.getItem('cc.h.stake')) || 5000, max_open: Number(localStorage.getItem('cc.h.mo')) || 5 };
const kr = x => x == null ? '–' : (x >= 0 ? '+' : '−') + fmt(Math.abs(x), 0) + ' kr';
function equitySvg(curve) {
  if (!curve.length) return '<div class="mut small" style="padding:20px">Inga avslutade affärer i perioden.</div>';
  const W = 760, H = 190, P = 8, xs = curve.map(c => c.ts), ys = [0, ...curve.map(c => c.cum)], x0 = xs[0], x1 = xs[xs.length - 1] || x0 + 1;
  const lo = Math.min(...ys), hi = Math.max(...ys), rg = (hi - lo) || 1, X = t => P + (t - x0) / ((x1 - x0) || 1) * (W - 2 * P), Y = v => H - P - (v - lo) / rg * (H - 2 * P);
  const pts = curve.map(c => `${X(c.ts).toFixed(1)},${Y(c.cum).toFixed(1)}`), last = curve[curve.length - 1].cum, up = last >= 0, col = up ? '#2ecc8f' : '#ff5c6c';
  return `<svg class="eq" viewBox="0 0 ${W} ${H}" preserveAspectRatio="none"><defs><linearGradient id="eqg" x1="0" y1="0" x2="0" y2="1"><stop offset="0" stop-color="${col}" stop-opacity=".35"/><stop offset="1" stop-color="${col}" stop-opacity="0"/></linearGradient></defs>
    <line x1="0" x2="${W}" y1="${Y(0).toFixed(1)}" y2="${Y(0).toFixed(1)}" stroke="#2b3b5a" stroke-dasharray="4 4"/>
    <polygon points="${X(x0).toFixed(1)},${Y(0).toFixed(1)} ${pts.join(' ')} ${X(x1).toFixed(1)},${Y(0).toFixed(1)}" fill="url(#eqg)"/>
    <polyline points="${pts.join(' ')}" fill="none" stroke="${col}" stroke-width="2.2" stroke-linejoin="round"/></svg>
    <div class="eqlab"><span>${new Date(x0 * 1000).toLocaleDateString('sv-SE')}</span><span class="${up ? 'up' : 'dn'}"><b>${kr(last)}</b></span><span>${new Date(x1 * 1000).toLocaleDateString('sv-SE')}</span></div>`;
}
async function renderHistory() {
  const el = $('#home'), H = S.h;
  el.innerHTML = '<h2>📊 Historik</h2><div class="skel"></div><div class="skel"></div>';
  let r; try { r = await api(`/api/history?days=${H.days}&lev=${H.lev}&stake=${H.stake}&max_open=${H.max_open}`); } catch (e) { el.innerHTML = `<div class="errbox">${esc(e.message)}</div>`; return; }
  if (S.page !== 'hist') return;
  const k = r.kpi, seg = (key, opts, fmtf) => `<div class="seg small">${opts.map(o => `<button data-hk="${key}" data-v="${o}" class="${H[key] === o ? 'on' : ''}">${fmtf(o)}</button>`).join('')}</div>`;
  const clsN = { index: 'Index', aktier: 'Aktier', 'råvaror': 'Råvaror' };
  const kpi = (lab, val, cls = '', sub = '') => `<div class="kpi ${cls}"><div class="kl">${lab}</div><div class="kv2">${val}</div>${sub ? `<div class="ks">${sub}</div>` : ''}</div>`;
  const tab = (obj, nm) => Object.entries(obj).sort((a, b) => b[1].pnl - a[1].pnl).map(([n, v]) => `<tr><td>${esc(nm[n] || n)}</td><td class="r">${v.n}</td><td class="r">${fmt(v.wins / v.n * 100, 0)} %</td><td class="r ${v.pnl >= 0 ? 'up' : 'dn'}"><b>${kr(v.pnl)}</b></td></tr>`).join('');
  const maxm = Math.max(1, ...r.months.map(m => Math.abs(m.pnl)));
  el.innerHTML = `<div class="hist-head"><div><h2>📊 Historik</h2><div class="sub">Vad systemets köplägen hade gett – vinster och förluster i kronor.</div></div>
    <div class="hist-ctl"><label>Period</label>${seg('days', [90, 365, 1095], v => v === 90 ? '3 mån' : v === 365 ? '1 år' : '3 år')}<label>Hävstång</label>${seg('lev', [1, 2, 3, 5, 10, 20], v => 'x' + v)}<label>Insats/affär</label>${seg('stake', [1000, 5000, 10000], v => fmt(v, 0))}<label>Max samtidiga</label>${seg('max_open', [1, 3, 5, 10], v => v)}</div></div>
    <div class="warnbox">⚠ ${esc(r.note)}</div>
    <div class="kpis">${kpi('Resultat', kr(k.pnl), k.pnl >= 0 ? 'good' : 'bad', `${k.trades} avslutade affärer${k.open ? ' · ' + k.open + ' öppen' : ''}`)}${kpi('Vinstandel', k.win_rate == null ? '–' : fmt(k.win_rate * 100, 0) + ' %', '', `${k.stops} stop · ${k.targets} mål · ${k.timeouts} tid`)}${kpi('Snitt vinst / förlust', `<span class="up">${kr(k.avg_win)}</span><br><span class="dn">${kr(k.avg_loss)}</span>`, 'two')}${kpi('Vinstfaktor', k.profit_factor == null ? '–' : fmt(k.profit_factor, 2), '', 'vinster ÷ förluster')}${kpi('Största nedgång', kr(k.max_drawdown), 'bad', `sämsta affär ${kr(k.worst)}`)}</div>
    <div class="panel"><div class="ptitle">Ackumulerat resultat</div>${equitySvg(r.curve)}</div>
    <div class="panel"><div class="ptitle">Per månad</div><div class="months">${r.months.map(m => `<div class="mcol" title="${esc(m.month)}: ${kr(m.pnl)} (${m.n} affärer)"><div class="mbar ${m.pnl >= 0 ? 'up' : 'dn'}" style="height:${Math.max(3, Math.abs(m.pnl) / maxm * 70)}px"></div><div class="ml">${esc(m.month.slice(2))}</div></div>`).join('') || '<div class="mut small">–</div>'}</div></div>
    <div class="two-col"><div class="panel"><div class="ptitle">Inriktning</div><table><tr><th></th><th class="r">Affärer</th><th class="r">Vinst</th><th class="r">Resultat</th></tr>${tab(r.by_class, clsN)}</table></div>
    <div class="panel"><div class="ptitle">Strategi</div><table><tr><th></th><th class="r">Affärer</th><th class="r">Vinst</th><th class="r">Resultat</th></tr>${tab(r.by_strategy, {})}</table></div></div>
    <div class="panel"><div class="ptitle">Affärer – in och ut</div><table><tr><th>Marknad</th><th>In</th><th>Ut</th><th>Hur</th><th class="r">Resultat</th></tr>${r.trades.slice(0, 40).map(x => { const d = t => new Date(t * 1000).toLocaleDateString('sv-SE', { day: 'numeric', month: 'short' }); return `<tr><td>${esc(x.name)}<div class="mut small">${esc(x.strategy_name)}</div></td><td>${d(x.signal_ts)}<div class="mut small">${fmt(x.entry)}</div></td><td>${x.exit_ts ? d(x.exit_ts) : 'pågår'}<div class="mut small">${fmt(x.exit_px)}</div></td><td>${esc(x.reason)}${x.bars ? '<div class="mut small">' + x.bars + ' dagar</div>' : ''}</td><td class="r ${x.pnl >= 0 ? 'up' : 'dn'}"><b>${kr(x.pnl)}</b><div class="mut small">${pct(x.ret * 100)}</div></td></tr>`; }).join('')}</table></div>
    <div class="safety">Förra utfallet är ingen prognos. Strategierna är valda på denna historik och har ingen bevisad fördel mot slump totalt sett. Följ utvecklingen i fliken Framåttest.</div>`;
  el.querySelectorAll('[data-hk]').forEach(b => b.onclick = () => { const key = b.dataset.hk; H[key] = Number(b.dataset.v); localStorage.setItem('cc.h.' + (key === 'max_open' ? 'mo' : key), H[key]); renderHistory(); });
}
const LESSONS = [
  ['📈 Så läser du ett diagram', `<p>Varje <b>stapel</b> är en dag. Grön = priset steg, röd = priset föll. Streckerna upp och ner visar dagens högsta och lägsta pris.</p><p><b>Stöd</b> är en nivå där priset ofta vänt uppåt förut (ett golv). <b>Motstånd</b> är där det ofta vänt nedåt (ett tak). Ju fler gånger en nivå hållit, desto starkare.</p><p>Staplarna längst ned är <b>volym</b> – hur mycket som handlades. Hög volym vid en stor rörelse betyder att många brydde sig.</p>`, 'Förklara det jag ser'],
  ['🛑 Stop-loss – din nödbroms', `<p>Innan du köper bestämmer du <b>vilket pris du ger upp vid</b>. Går priset dit säljer du direkt och accepterar en liten förlust i stället för att hoppas.</p><p><b>Exempel:</b> du köper för 10 000 kr och sätter stop 3 % under. Utlöses den förlorar du ca 300 kr. Utan stop kan förlusten växa till 2 000 kr, 5 000 kr eller mer.</p><p>Viktigt: över natten och helger kan priset <b>hoppa förbi</b> din stop (gap). Den skyddar inte helt.</p>`, 'Vad betyder stop-loss?'],
  ['💰 Hur mycket ska jag satsa?', `<p>En vanlig tumregel: riskera <b>högst 1 %</b> av dina pengar per affär. Har du 100 000 kr är det 1 000 kr som du kan förlora om stoppen utlöses.</p><p>Satsningen räknas baklänges: <i>insats = det du accepterar att förlora ÷ stop-avståndet</i>. Med stop 4 under och 1 000 kr risk blir insatsen 25 000 kr.</p><p>Börja <b>mycket mindre</b> än så när du lär dig.</p>`, 'Hur mycket bör jag satsa?'],
  ['⚖ Risk/reward på en minut', `<p>Jämför hur mycket du kan <b>förlora</b> med hur mycket du kan <b>vinna</b>. Förlorar du 2 % om det går fel och vinner 6 % om det går rätt är det 1 : 3.</p><p>Även med 1 : 3 behöver du inte ha rätt varje gång – men om målet är nära och stoppen är långt bort är affären sällan värd det. Systemet kräver minst ungefär 1 : 2.</p>`, 'Vad är risk/reward?'],
  ['⚠ Varför hävstång är farligt', `<p><b>Hävstång</b> förstorar rörelsen. Med x10 blir 1 % i tillgången ca 10 % i din produkt – åt båda hållen.</p><p>Guldet kan lätt röra sig 3 % på en dag. Med x10 är det <b>±30 %</b> på en dag, och faller det 10 % är produkten i princip värdelös. Dagliga BULL/BEAR-produkter tappar dessutom värde i hackig marknad även om priset står still.</p><p>Våra tester visar att systemets regler <b>inte</b> är bevisat bättre än slump – därför är hävstång extra riskabelt.</p>`, 'Vad är hävstång?'],
  ['🧪 Paper trading – så övar du', `<p>Paper trading är <b>låtsashandel med riktiga kurser</b>. Du ser exakt vad som hade hänt – utan att riskera pengar.</p><ol><li>Välj ett läge (🔥 Hetast eller 👀 Värda en titt).</li><li>Klicka <b>Öva med låtsaspengar</b>.</li><li>Följ affären under <b>Mina affärer</b>.</li><li>Stäng den och skriv i journalen varför.</li></ol><p>Gör minst <b>30 övningsaffärer</b> innan du ens överväger riktiga pengar.</p>`, 'Vad är paper trading?'],
  ['🧠 Känslor: tre regler', `<p><b>FOMO</b> (rädsla att missa något) får dig att köpa när priset redan rusat. <b>Hämnd</b> får dig att öka satsningen efter en förlust. Båda är de vanligaste sätten att förlora pengar.</p><p>Tre regler: 1) Följ planen du skrev <i>innan</i> du köpte. 2) Efter två förluster i rad: pausa. 3) Öka aldrig risken för att ta igen en förlust.</p>`, 'Hur undviker jag att handla på känslor?'],
  ['🔍 Vad systemet kan – och inte kan', `<p><b>Kan:</b> visa var det händer, förklara lägen i klartext, räkna ut stop och mål, varna när något förändras.</p><p><b>Kan inte:</b> förutsäga marknaden. Alla våra tester på 10–50 års data visar att reglerna ännu <b>inte</b> slår slumpen. Använd det som övning och som en prioriteringslista för vad du bör titta på – aldrig som en garanti.</p><p>Systemet köper och säljer aldrig något åt dig, och det är inte finansiell rådgivning.</p>`, 'Kan jag lita på analysen?'],
];
function renderLearn(el) {
  el.innerHTML = `<div class="mut small" style="margin-bottom:8px">Åtta korta lektioner. Klicka för att öppna – och fråga AI:n om något är oklart.</div>` +
    LESSONS.map((l, i) => `<details class="lesson" ${i === 0 ? 'open' : ''}><summary>${l[0]}</summary><div class="lb">${l[1]}<p><button class="btn sec small" data-q="${esc(l[2])}">🤖 Fråga AI om detta</button></p></div></details>`).join('');
  el.querySelectorAll('[data-q]').forEach(b => b.onclick = () => { $('#chatInput').value = b.dataset.q; $('#chatForm').requestSubmit(); });
}

/* ---------------------------------------------------------------- UI */
function renderTfs() {
  $('#tfs').innerHTML = Object.entries(TFS).map(([k, v]) => `<button data-tf="${k}" class="${S.tf === k ? 'on' : ''}${['1d', '1wk'].includes(k) ? '' : ' adv'}">${v}</button>`).join('');
  $('#tfs').querySelectorAll('button').forEach(b => b.onclick = () => setTf(b.dataset.tf));
}
function freshBadge(fr) { if (!fr) return ''; return `<span class="fresh ${fr.state}" title="${esc(fr.note || '')}">● ${esc(fr.label)} · ${ago(fr.age_s)} sedan · ${esc(fr.source || '')}</span>`; }
function renderHead() {
  const a = S.overview?.assets.find(x => x.id === S.assetId);
  $('#chName').textContent = a ? a.name : '–';
  const last = S.bars?.bars?.length ? S.bars.bars[S.bars.bars.length - 1] : null;
  const price = a?.price ?? last?.c;
  $('#chPrice').textContent = price != null ? fmt(price) + (a?.currency ? ' ' + a.currency : '') : '–';
  const c = $('#chChg'); c.textContent = a?.change_pct != null ? pct(a.change_pct) : ''; c.className = 'chg ' + ((a?.change_pct ?? 0) >= 0 ? 'up' : 'dn');
  const fr = S.bars?.freshness || a?.freshness;
  $('#chFresh').outerHTML = `<span id="chFresh">${freshBadge(fr)}${S.bars?.partial_last ? ' <span class="fresh">pågående bar</span>' : ''}</span>`;
}
function renderTicker() {
  const o = S.overview; if (!o) return;
  $('#ticker').innerHTML = o.assets.filter(a => ['Index', 'Råvaror'].includes(a.group)).map(a =>
    `<span class="tk" data-id="${a.id}"><span class="dot ${a.freshness.state}" title="${esc(a.freshness.label)}"></span><span class="n">${esc(a.name)}</span><b>${fmt(a.price)}</b><span class="${(a.change_pct ?? 0) >= 0 ? 'up' : 'dn'}">${pct(a.change_pct)}</span></span>`).join('');
  $('#ticker').querySelectorAll('.tk').forEach(e => e.onclick = () => selectAsset(e.dataset.id));
  const pv = o.providers; const parts = Object.entries(pv).map(([k, v]) => `${k}: ${v.err_at && (!v.ok_at || v.err_at > v.ok_at) ? '✗' : '✓'}`);
  const bad = Object.values(pv).some(v => v.err_at && (!v.ok_at || v.err_at > v.ok_at));
  $('#providers').textContent = 'Källor ' + (parts.join(' · ') || '–'); $('#providers').className = 'pill ' + (bad ? 'bad' : 'ok');
  $('#providers').title = Object.entries(pv).map(([k, v]) => `${k}: ${v.err || 'ok'}`).join('\n');
  $('#aimode').textContent = 'AI: ' + o.ai_mode; $('#chatMode').textContent = o.ai_mode;
  $('#bellCount').textContent = o.alerts_unack;
  const st = $('#stor'); if (o.storage_warning) { st.style.display = ''; st.textContent = '⚠ Data sparas inte permanent'; st.title = o.storage_warning; } else st.style.display = 'none';
  const ev = o.evidence, pe = $('#evid');
  if (!ev) { pe.textContent = 'Strategi: ej testad ⓘ'; pe.className = 'pill evidwarn'; pe.title = 'Systemets regler har inte testats mot slump än. Behandla förslagen som övningsmaterial. (Kör testet i avancerat läge → fliken Bevis.)'; }
  else { pe.textContent = 'Strategi: ' + ({ PRELIMINÄRT_OK: 'preliminärt OK', EJ_BEVISAD: 'ej bevisad', OTILLRÄCKLIGT: 'för lite data' }[ev.verdict] || ev.verdict) + ' ⓘ';
    pe.className = 'pill ' + (ev.verdict === 'PRELIMINÄRT_OK' ? 'evidok' : ev.verdict === 'EJ_BEVISAD' ? 'evidbad' : 'evidwarn'); pe.title = ev.text + ' Förenklat: en "ej bevisad" strategi har i tester inte varit bättre än slump. Öva med paper trading.'; }
}
function renderAssets() {
  const o = S.overview; if (!o) return;
  if (S.q) return renderSearch();
  if (S.view === 'heat' && S.scan) return renderHeat();
  return renderGroups();
}
function bindAssetClicks() { $('#assetList').querySelectorAll('.asset').forEach(e => e.onclick = () => selectAsset(e.dataset.id)); }

function partsTitle(i) { const p = i.parts || {}; return `Så räknas hettan (0–100): läge ${fmt(p['läge'], 0)} + styrka ${fmt(p['styrka'], 0)} + aktivitet ${fmt(p['aktivitet'], 0)} + nivåer ${fmt(p['nivåer'], 0)} + trend ${fmt(p['trend'], 0)}${p['avdrag'] ? ' − avdrag ' + fmt(-p['avdrag'], 0) : ''}`; }
function priceCols(a) { return `<div class="pr"><div class="${(a.change_pct ?? 0) >= 0 ? 'up' : 'dn'} small">${pct(a.change_pct)}</div></div>`; }
function renderSearch() {
  const q = S.q.toLowerCase(), o = S.overview;
  const hits = o.assets.filter(a => a.name.toLowerCase().includes(q) || a.id.includes(q));
  $('#assetList').innerHTML = `<div class="hsec"><span>Sökträffar (${hits.length})</span></div>` + (hits.slice(0, 60).map(a => `<div class="asset compact ${a.id === S.assetId ? 'sel' : ''}" data-id="${a.id}"><div><div class="nm"><span class="dot ${a.freshness.state}"></span> ${esc(a.name)}</div><div class="sub">${a.status ? `<span class="chip ${CLS(a.status)}">${esc(a.status)}</span>` : ''}<span class="mut">${esc(a.group)}</span></div></div>${priceCols(a)}</div>`).join('') || '<div class="mut small" style="padding:10px 12px">Inga träffar.</div>');
  bindAssetClicks();
}
const SIG = { buy: ['buy', 'KÖPLÄGE NU'], watch: ['watch', 'BEVAKA'], blocked: ['blk', 'VÄNTA – nyhet'], none: ['none', ''] };
const isActive = i => i.tier === 'hot' || i.tier === 'watch' || (i.signal && i.signal.kind !== 'none');
function spark(v, up) {
  if (!v || v.length < 3) return '';
  const lo = Math.min(...v), hi = Math.max(...v), w = 64, h = 20, rng = hi - lo || 1;
  const pts = v.map((x, k) => `${(k / (v.length - 1) * w).toFixed(1)},${(h - 1 - (x - lo) / rng * (h - 2)).toFixed(1)}`).join(' ');
  return `<svg class="spark ${up ? 'up' : 'dn'}" viewBox="0 0 ${w} ${h}" width="${w}" height="${h}"><polyline points="${pts}" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linejoin="round" stroke-linecap="round"/></svg>`;
}
const mkt = i => i.market_open === false ? '<span class="mk off" title="Marknaden är stängd – kursen rör sig inte just nu">● stängd</span>' : i.market_open ? '<span class="mk on" title="Marknaden är öppen – kursen rör sig live">● online</span>' : '';
function sigBadge(i) { const g = SIG[(i.signal || {}).kind || 'none']; return g[1] ? `<span class="sig ${g[0]}" title="${esc(i.signal.text)}">${esc(i.signal.text)}</span>` : ''; }
function assetRow(i, big) {
  const up = (i.spark && i.spark.length > 1) ? i.spark[i.spark.length - 1] >= i.spark[0] : (i.change_pct ?? 0) >= 0;
  return `<div class="asset heat ${big ? '' : 'compact'} ${isActive(i) ? '' : 'dim'} ${i.signal && i.signal.kind === 'buy' ? 'buyrow' : ''} ${i.id === S.assetId ? 'sel' : ''}" data-id="${i.id}">
    <div><div class="nm">${esc(i.name)}${i.proposal ? ' <span class="badge">förslag</span>' : ''}</div>
    <div class="sub">${sigBadge(i)}${mkt(i)}</div></div>
    <div class="pr">${spark(i.spark, up)}<div class="${(i.change_pct ?? 0) >= 0 ? 'up' : 'dn'} small">${pct(i.change_pct)}</div></div>
    </div>`;
}
function renderHeat() {
  const live = Object.fromEntries((S.overview?.assets || []).map(a => [a.id, a]));
  const all = S.scan.items.map(i => ({ ...i, ...(live[i.id] ? { price: live[i.id].price, change_pct: live[i.id].change_pct } : {}) }));
  const online = i => i.market_open === true;
  const items = all.filter(i => (S.cls === 'all' || i.cls === S.cls) && (S.closed || online(i)));
  const buy = items.filter(i => i.signal && i.signal.kind === 'buy'), watch = items.filter(i => i.signal && ['watch', 'blocked'].includes(i.signal.kind));
  const used = new Set([...buy, ...watch].map(i => i.id));
  const hot = items.filter(i => i.tier === 'hot' && !used.has(i.id)); hot.forEach(i => used.add(i.id));
  const rest = items.filter(i => !used.has(i.id)), pend = items.filter(i => i.tier === 'pending').length;
  const nClosed = all.filter(i => (S.cls === 'all' || i.cls === S.cls) && !online(i)).length;
  const cnt = c => all.filter(i => (c === 'all' || i.cls === c) && online(i) && isActive(i)).length;
  document.querySelectorAll('#clsSeg button').forEach(b => { b.classList.toggle('on', b.dataset.c === S.cls); const c = b.dataset.c, base = c === 'all' ? 'Alla' : c[0].toUpperCase() + c.slice(1); b.textContent = `${base} ${cnt(c)}`; });
  const empty = '<div class="mut small" style="padding:6px 12px 10px">Inget köpläge just nu – att vänta är också ett beslut.</div>';
  $('#assetList').innerHTML =
    `<div class="hsec buyh"><span>🟢 Köpläge nu (${buy.length})</span><span class="why term" data-tip="${esc(S.scan.explain)}">ⓘ</span></div>` + (buy.map(i => assetRow(i, true)).join('') || empty) +
    (watch.length ? `<div class="hsec"><span>👀 Bevaka (${watch.length})</span></div>` + watch.map(i => assetRow(i, true)).join('') : '') +
    (hot.length ? `<div class="hsec"><span>🔥 Rör sig (${hot.length})</span></div>` + hot.map(i => assetRow(i, true)).join('') : '') +
    (S.inactive ? `<div class="hsec"><span>Inaktiva (${rest.length})${pend ? ` · ${pend} analyseras…` : ''}</span></div>` + rest.map(i => assetRow(i, false)).join('') : `<div class="inact-note">${rest.length} inaktiva dolda${pend ? ` · ${pend} analyseras…` : ''}</div>`) +
    (!S.closed && nClosed ? `<div class="inact-note">${nClosed} stängda marknader dolda – de dyker upp igen när de öppnar.</div>` : '');
  bindAssetClicks();
}
function renderGroups() {
  const o = S.overview; if (!o) return;
  const cmap = Object.fromEntries((S.scan?.items || []).map(i => [i.id, i.cls])); const groups = {}; o.assets.filter(a => S.cls === 'all' || cmap[a.id] === S.cls).forEach(a => (groups[a.group] ||= []).push(a));
  $('#assetList').innerHTML = Object.entries(groups).map(([g, as]) => `<div class="grp">${esc(g)}</div>` + as.map(a =>
    `<div class="asset ${a.id === S.assetId ? 'sel' : ''}" data-id="${a.id}"><div><div class="nm"><span class="dot ${a.freshness.state}" title="${esc(a.freshness.label)}"></span> ${esc(a.name)}</div>
     <div class="sub">${a.status ? `<span class="chip ${CLS(a.status)}" title="${esc(plainStatus(a.status))}">${esc(a.status)}</span>` : '<span class="chip">ingen analys</span>'}${a.proposal ? '<span class="badge">förslag</span>' : ''}</div></div>
     <div class="pr"><div class="${(a.change_pct ?? 0) >= 0 ? 'up' : 'dn'} small">${pct(a.change_pct)}</div></div></div>`).join('')).join('');
  bindAssetClicks();
}
async function pollScanner() {
  try {
    S.scan = await api('/api/scanner');
    const buy = S.scan.items.filter(i => i.signal && i.signal.kind === 'buy'), el = $('#buyNow');
    el.style.display = buy.length ? '' : 'none'; el.textContent = `🟢 ${buy.length} köpläge${buy.length > 1 ? 'n' : ''} nu`; el.title = buy.map(i => i.name).join(', ');
    el.onclick = () => { S.view = 'heat'; S.cls = 'all'; document.querySelectorAll('#viewSeg button').forEach(x => x.classList.toggle('on', x.dataset.v === 'heat')); renderAssets(); };
    renderAssets(); if (S.home && CLASSP.includes(S.page)) renderClassPage(S.page);
    if (S.scan.items.some(i => i.tier === 'pending')) { clearTimeout(S.scanT); S.scanT = setTimeout(pollScanner, 5000); }   // analyseras fortfarande – titta igen snart
  } catch (e) { }
}
async function pollOverview() {
  try { S.overview = await api('/api/overview'); if (!S.assetId) S.assetId = S.overview.assets[0]?.id; renderTicker(); renderAssets(); renderHead(); } catch (e) { }
}

/* detail tabs under chart */
const DGROUPS = { analysis: [['analysis']], lev: [['lev']], risk: [['scen', 'Scenarier och sannolikheter'], ['gap', 'Gap och föregående dag']], history: [['versions', 'Versioner av planen'], ['history', 'Tidigare förslag på tillgången']] };
function renderDetail() {
  const a = S.analysis, el = $('#detailBody');
  if (!a) return;
  if (!a.ok) { el.innerHTML = a.pending ? `<div class="warnbox">⏳ ${esc(a.error)}</div>` : `<div class="errbox">${esc(a.error || 'Ingen analys')}</div><div class="mut">Utan färsk, verifierad data görs ingen analys.</div>`; return; }
  const grp = DGROUPS[S.detailTab] || DGROUPS.analysis;
  if (grp.length === 1) renderDetailTab(grp[0][0], el, a);
  else { el.innerHTML = grp.map((g, i) => `<details class="dsec" ${i === 0 ? 'open' : ''}><summary>${g[1]}</summary><div id="dsec_${g[0]}"></div></details>`).join(''); grp.forEach(g => renderDetailTab(g[0], $('#dsec_' + g[0]), a)); }
  el.querySelectorAll('.ref').forEach(r => r.onclick = () => highlight([r.dataset.ref]));
  bindSummary(a); fillHistory(a.asset_id); if (document.getElementById('tradeCard')) loadTradeCard(a);
}
function renderDetailTab(T, el, a) {
  if (T === 'analysis') {
    const p = a.plan, active = ['MÖJLIG ENTRY', 'BEVAKA'].includes(a.status);
    const SIMPLE = true;
    const idea = (a.reasons[0] || a.against[0]) ? `<div class="idea"><div><span>Tanken</span>${esc(a.reasons[0] ? a.reasons[0][2] : 'Inga starka skäl just nu.')}</div><div><span>Risken</span>${esc(a.against[0] || '–')}</div></div>` : '';
    el.innerHTML = plainSummary(a) + idea + '<div id="histCard" class="histcard"><div class="mut small">📚 Hämtar historik…</div></div>' + (SIMPLE ? '' : (a.new_blocked || []).map(t => `<div class="errbox">⛔ ${esc(t)}</div>`).join('') + (a.status_note ? `<div class="warnbox">${esc(a.status_note)}</div>` : '')) + (SIMPLE ? '<details class="moreall"><summary>📋 Visa all analys</summary>' : '') + `<div class="cols"><div>
      <div class="row"><span class="chip ${CLS(a.status)}">${esc(a.status)}</span><span class="mut">Styrka ${fmt(a.score, 0)}/100 (heuristik) · RSI ${fmt(a.rsi, 0)} · ATR ${fmt(a.atr)} · ${a.uptrend ? 'upptrend' : a.downtrend ? 'nedtrend' : 'blandad trend'}</span></div>
      <div class="mut small" style="margin-top:4px">${esc(a.analysis_basis)} · beräknad ${dt(a.computed_at)}</div>
      <div class="sec-t">Varför</div><ul class="ul">${a.reasons.map(r => `<li><b>${esc(r[0])}</b>: ${esc(r[2])}</li>`).join('') || '<li class="mut">Inga starka skäl</li>'}</ul>
      <div class="sec-t">Motargument & osäkerheter</div><ul class="ul">${a.against.map(t => `<li>${esc(t)}</li>`).join('')}</ul></div>
      <div>${active ? `<div class="sec-t">Handelsplan (underliggande)</div><div class="kv"><div class="e">${term('Entry','entry')}<b>${p.entries.map(e => fmt(e.price)).join(' / ')}</b></div><div class="s">${term('Stop','stop')}<b>${fmt(p.stop)}</b></div><div class="t">${term('Mål 1','mal')}<b>${fmt(p.t1)}</b></div><div class="t">${term('Mål 2','mal')}<b>${fmt(p.t2)}</b></div></div>
      <div class="mut small">${term('Risk/reward','rr')} ${fmt(p.rr1, 1)} brutto · ${fmt(p.rr_net, 1)} netto efter ${p.cost_pct}% kostnad · horisont: ${esc(p.horizon)} · mål 1 från ${esc(p.t1_src)}</div>` : `<div class="warnbox">Ingen aktiv handelsplan – ${esc(a.status)}.</div>`}
      <div class="sec-t">Nivåer</div><table>${a.drawings.filter(d => d.type === 'hline' && ['support', 'resistance'].includes(d.kind)).map(d => `<tr><td><span class="ref" data-ref="${d.id}">${esc(d.label)}</span></td><td class="r">${fmt(d.price)}</td></tr>`).join('')}</table>
      <div class="sec-t">Historisk träffbild (samma regler, in-sample)</div>${a.backtest.n ? `<div>n=${a.backtest.n}${a.backtest.n < 20 ? ' <span class="badge chg">för få för slutsatser</span>' : ''} · mål 1 ${fmt(a.backtest.hit_t1 * 100, 0)}% · stop ${fmt(a.backtest.stopped * 100, 0)}% · snitt ${fmt(a.backtest.avg_R)}R</div>` : '<div class="mut">Inga tidigare signaler.</div>'}</div></div>` + (SIMPLE ? '</details>' : '');
  } else if (T === 'gap') {
    const c = a.ctx;
    if (!c) { el.innerHTML = '<div class="mut">Ingen gap-data i denna analys (uppdatera analysen).</div>'; return; }
    const ng = c.next_gap, g = a.plan.gap || {}, pc = x => x == null ? '–' : fmt(x, 2) + '%';
    el.innerHTML = `<div class="sec-t">Senaste dagarna (föregående dagars stängning påverkar nästa öppning)</div>
      <table><tr><th>Datum</th><th class="r">Öppn.</th><th class="r">Högst</th><th class="r">Lägst</th><th class="r">Stängn.</th><th class="r">Gap vid öppn.</th><th class="r">Dag</th><th class="r">Stängde</th></tr>
      ${c.last_days.map(d => `<tr><td>${esc(d.date)}</td><td class="r">${fmt(d.o)}</td><td class="r">${fmt(d.h)}</td><td class="r">${fmt(d.l)}</td><td class="r">${fmt(d.c)}</td><td class="r ${d.gap_pct >= 0 ? 'up' : 'dn'}">${pct(d.gap_pct)}</td><td class="r ${d.ret_pct >= 0 ? 'up' : 'dn'}">${pct(d.ret_pct)}</td><td class="r">${d.clv > 0.4 ? 'nära högsta' : d.clv < -0.4 ? 'nära lägsta' : 'mitt i'}</td></tr>`).join('')}</table>
      <div class="kv"><div>Senaste stängning<b>${esc(c.close_type)} (CLV ${fmt(c.today_clv)})</b></div><div>Nästa session<b>${c.next_is_weekend ? 'EFTER HELG' : 'nästa handelsdag'}</b></div>
      <div>Snittgap efter ${esc(c.close_type)} stängning<b>${pc(ng.bucket_mean_pct)} <span class="mut small">(n=${ng.bucket_n})</span></b></div><div>Snittgap efter helg<b>${pc(ng.weekend_mean_pct)} <span class="mut small">(n=${ng.weekend_n})</span></b></div></div>
      <div class="sec-t">Gaprisk mot din plan (empirisk för tillgången)</div>
      <div class="kv"><div>5 % värsta helgöppningar<b class="dn">${pc(ng.weekend_p5_pct)}</b></div><div>5 % värsta öppningar (alla)<b class="dn">${pc(ng.all_p5_pct)}</b></div>
      <div>Stop-avstånd<b>${pc(g.stop_dist_pct)}</b></div><div>Gappat förbi stop-avstånd<b>${g.p_gap_through_stop_all == null ? '–' : fmt(g.p_gap_through_stop_all * 100, 1) + '%'} / helg ${g.p_gap_through_stop_weekend == null ? '–' : fmt(g.p_gap_through_stop_weekend * 100, 1) + '%'}</b></div></div>
      ${c.next_is_weekend ? '<div class="warnbox">Fredag: en stop-order gäller inte över stängd marknad. Vid gap fylls den på öppningskursen – sämre än stop-nivån.</div>' : ''}
      <div class="mut small">Statistiken är historisk för just denna tillgång och räknas bara på data fram till senaste stängda dag. Prognosens första steg är betingat på veckodag (${a.forecast && a.forecast.first_step_weekday_conditional ? 'ja' : 'nej, för få observationer'}). Backtesten fyller stopp som gappats förbi på öppningskursen.</div>`;
  } else if (T === 'lev') {
    const L = a.leverage_plan;
    if (!L) { el.innerHTML = '<div class="warnbox">Ingen aktiv plan (BEVAKA/MÖJLIG ENTRY) – ingen hävstångstabell. Planer räknas i produktens termer först när det finns ett förslag.</div>'; return; }
    el.innerHTML = `<div class="mut small">Utfall i en dagligen ombalanserad produkt för olika hävstång. Förlust vid stop = hävstång × stop-avstånd + kostnad (en rörelse; gap kan ge mer). Kolumnerna "median/10:e" kommer från bootstrap över horisonten och visar volatilitetsnötning.</div>
      <table><tr><th>Hävstång</th><th class="r">Förlust vid stop</th><th class="r">Vinst mål 1</th><th class="r">Vinst mål 2</th><th class="r">Totalförlust vid</th><th class="r">Normal dagsrörelse</th><th class="r">Median / 10:e (horisont)</th><th class="r">Helggap p5</th><th>Dina regler</th></tr>
      ${L.rows.map(r => `<tr class="${r.lev === L.recommended ? 'rec' : ''} ${r.ok ? '' : 'bad'}"><td>x${r.lev}${r.lev === L.recommended ? ' ★' : ''}</td><td class="r dn">−${fmt(r.loss_at_stop_pct, 0)}%</td><td class="r up">+${fmt(r.gain_t1_pct, 0)}%</td><td class="r up">+${fmt(r.gain_t2_pct, 0)}%</td><td class="r">−${fmt(r.wipeout_move_pct, 1)}%</td><td class="r">±${fmt(r.daily_swing_pct, 0)}%</td><td class="r">${r.med_return_pct == null ? '–' : fmt(r.med_return_pct, 0) + '% / ' + fmt(r.p10_return_pct, 0) + '%'}</td><td class="r">${r.weekend_gap_loss_pct == null ? '–' : '−' + fmt(r.weekend_gap_loss_pct, 0) + '%'}</td><td class="small">${r.ok ? '<span class="ok">OK</span>' : esc(r.reasons.join('; '))}</td></tr>`).join('')}</table>
      <div class="${L.recommended > 1 ? 'ok' : 'no'}" style="margin:6px 0"><b>Rekommenderad hävstång enligt dina regler: x${L.recommended}</b>${L.note ? ' – ' + esc(L.note) : ''}</div>
      <div class="sec-t">Positionsstorlek från maxförlust</div>
      <div class="row"><input id="sizeLoss" type="number" placeholder="Max förlust vid stop (kr)" style="width:200px;background:var(--p2);border:1px solid var(--bd);color:var(--tx);border-radius:6px;padding:5px 8px"><select id="sizeLev" style="background:var(--p2);color:var(--tx);border:1px solid var(--bd);border-radius:6px;padding:5px">${L.rows.map(r => `<option value="${r.lev}" ${r.lev === L.recommended ? 'selected' : ''}>x${r.lev}</option>`).join('')}</select><button class="btn small" id="sizeBtn">Räkna insats</button></div><div id="sizeOut" class="small" style="margin-top:6px"></div>
      <div class="mut small" style="margin-top:6px">${esc(L.assumptions)} Kostnad in+ut ≈ ${fmt(L.round_trip_cost_pct, 2)}%.</div>`;
    $('#sizeBtn').onclick = async () => { try { const r = await api(`/api/asset/${a.asset_id}/leverage?max_loss=${$('#sizeLoss').value}&lev=${$('#sizeLev').value}`);
      $('#sizeOut').innerHTML = `Insats <b>${fmt(r.sizing.stake, 0)} kr</b> (x${r.sizing.lev}) → maxförlust vid stop ≈ <b>${fmt(r.sizing.max_loss_at_stop, 0)} kr</b>${r.sizing.notes.length ? ' · ' + esc(r.sizing.notes.join('; ')) : ''}`; } catch (e) { $('#sizeOut').innerHTML = `<span class="no">${esc(e.message)}</span>`; } };
  } else if (T === 'scen') {
    const f = a.forecast;
    if (!f || !f.available) { el.innerHTML = `<div class="warnbox">Prognos ej tillgänglig: ${esc(f?.reason || 'okänd orsak')}</div>`; return; }
    const pr = f.probabilities;
    el.innerHTML = `<div class="warnbox">${esc(f.disclaimer)} Banorna är <b>schematiska</b> mellan verifierade nivåer; sannolikheterna kommer från en historisk bootstrap-modell, inte från språkmodellen.</div>
      ${f.note ? `<div class="mut">${esc(f.note)}</div>` : ''}
      ${pr ? `<div class="kv"><div class="t">Mål 1 före stop<b>${fmt(pr.t1_first * 100, 0)}%</b></div><div class="s">Stop före mål 1<b>${fmt(pr.stop_first * 100, 0)}%</b></div><div>Ingetdera inom ${f.horizon_bars} dagar<b>${fmt(pr.neither * 100, 0)}%</b></div><div>Basis<b class="small">modell</b></div></div><div class="mut small">${esc(pr.basis)}</div>` : ''}
      <div class="cols"><div><div class="sec-t">Bekräftas av</div>${(f.confirm || []).map(c => `<div><span class="ref" data-ref="${c.id}">${esc(c.label)}</span> ${fmt(c.price)}</div>`).join('') || '<div class="mut">–</div>'}</div>
      <div><div class="sec-t">Ogiltig vid</div>${(f.invalidate || []).map(c => `<div><span class="ref" data-ref="${c.id}">${esc(c.label)}</span> ${fmt(c.price)}</div>`).join('') || '<div class="mut">–</div>'}</div></div>
      <div class="sec-t">Metod</div><div class="mut small">${esc(f.method)}</div>
      <div class="sec-t">Osäkerhetsintervall (10–90 %) om ${f.horizon_bars} handelsdagar</div><div>${fmt(f.cone.p10.at(-1))} – ${fmt(f.cone.p90.at(-1))} <span class="mut">(median ${fmt(f.cone.p50.at(-1))})</span></div>`;
  } else if (T === 'versions') {
    const pr = a.proposal;
    el.innerHTML = !pr ? '<div class="mut">Inget aktivt förslag för denna tillgång.</div>' : `<div class="mut small">Förslag ${esc(pr.id)} – varje ändring sparas med orsak. Planer du följer ändras aldrig tyst.</div>` +
      pr.versions.slice().reverse().map(v => `<div class="card"><h3>Version ${v.version}<span class="mut small">${dt(v.ts)} · ${esc(v.status)}</span></h3><div class="small">${esc(v.reason)}</div></div>`).join('');
  } else {
    el.innerHTML = (a.history || []).length ? (a.history).map(p => `<div class="card"><h3>${esc(p.id)}<span class="row"><span class="badge">${esc(p.user_state)}</span><span class="badge">${esc(p.engine_state)}</span></span></h3>
      <div class="small mut">Skapad ${dt(p.created_at)} · ${p.versions.length} version(er) · ${esc(p.strategy || '')}${p.closed_reason ? ' · ' + esc(p.closed_reason) : ''}</div>
      ${p.snap ? `<div class="small">Plan: entry ${fmt(p.snap.plan.entries[0].price)} · stop ${fmt(p.snap.plan.stop)} · mål ${fmt(p.snap.plan.t1)}/${fmt(p.snap.plan.t2)}</div>` : ''}</div>`).join('') : '<div class="mut">Ingen historik för denna tillgång ännu.</div>';
  }
}

/* right column */
async function renderRight() {
  const T = S.rightTab, el = $('#rightBody');
  document.querySelectorAll('#rightTabs button').forEach(b => b.classList.toggle('on', b.dataset.t === T));
  try {
    if (T === 'pos') await renderPositions(el); else if (T === 'stats') await renderStats(el); else if (T === 'risk') await renderRisk(el); else if (T === 'journal') await renderJournal(el); else await renderPositions(el);
  } catch (e) { el.innerHTML = `<div class="errbox">${esc(e.message)}</div>`; }
}
async function renderProposals(el) {
  const ps = await api('/api/proposals?active=true');
  const names = Object.fromEntries((S.overview?.assets || []).map(a => [a.id, a.name]));
  if (!ps.length) { el.innerHTML = '<div class="mut">Inga aktiva handelsförslag just nu. Hellre tre bra än tjugo dåliga – AI:n väntar på tydliga lägen.</div>'; return; }
  el.innerHTML = ps.map(p => { const s = p.snap, pl = s.plan, changed = p.versions.length > 1;
    return `<div class="card ${p.asset_id === S.assetId ? 'sel' : ''}" data-id="${esc(p.id)}" data-asset="${esc(p.asset_id)}">
    <h3><span>${esc(names[p.asset_id] || p.asset_id)} <span class="chip ${CLS(s.status)}">${esc(s.status)}</span></span><span class="row">${changed ? '<span class="badge chg" title="Planen har ändrats – se Versioner">ändrad v' + p.current_version + '</span>' : ''}<span class="badge">${esc(p.user_state)}</span></span></h3>
    <div class="mut small">Kurs ${fmt(s.price)} · ${esc(s.strategy || '')} · styrka ${fmt(s.score, 0)}/100 · ${esc(pl.horizon)}</div>
    <div class="kv"><div class="e">${term('Entry','entry')}<b>${pl.entries.map(e => fmt(e.price)).join('/')}</b></div><div class="s">${term('Stop','stop')}<b>${fmt(pl.stop)}</b></div><div class="t">${term('Mål 1','mal')}<b>${fmt(pl.t1)}</b></div><div class="t">${term('Mål 2','mal')}<b>${fmt(pl.t2)}</b></div></div>
    <div class="small">${term('R/R netto','rr')} <b>${fmt(pl.rr_net, 1)}</b> · ${s.model_prob ? 'modell: mål först ' + fmt(s.model_prob.t1_first * 100, 0) + '%' : ''}</div>
    <div class="small mut" style="margin-top:3px">${esc(s.against[0] || '')}</div>
    <div class="row"><button class="btn small" data-a="open">Granska i chart</button><button class="btn sec small" data-a="watch">Bevaka</button>
      <button class="btn sec small" data-a="paper">Paper-affär</button><button class="btn sec small" data-a="real">Registrera verklig</button><button class="btn dng small" data-a="reject">Avvisa</button></div></div>`; }).join('');
  el.querySelectorAll('.card').forEach(c => {
    const p = ps.find(x => x.id === c.dataset.id);
    c.querySelector('[data-a=open]').onclick = () => { selectAsset(p.asset_id); S.detailTab = 'analysis'; syncDetailTabs(); };
    c.querySelector('[data-a=watch]').onclick = async () => { await api(`/api/proposals/${p.id}/action`, { method: 'POST', body: { action: 'watch' } }); renderRight(); };
    c.querySelector('[data-a=reject]').onclick = async () => { if (confirm('Avvisa förslaget?')) { await api(`/api/proposals/${p.id}/action`, { method: 'POST', body: { action: 'reject' } }); renderRight(); } };
    c.querySelector('[data-a=paper]').onclick = () => paperModal(p);
    c.querySelector('[data-a=real]').onclick = () => realModal({ proposal: p });
  });
}
const ST = { OK: 'OK', MANUELL: 'manuell kurs', GAMMAL: 'gammal kurs', SAKNAS: 'kurs saknas', MODELL: 'modell' };
function planBlock(p) {
  const L = p.levels, u = p.underlying?.price, e = p.underlying?.entry || L.entry, lev = p.instrument.type !== 'plain' ? p.instrument.leverage : 1;
  const frac = u != null ? Math.max(0, Math.min(1, (u - L.stop) / (L.t1 - L.stop))) : null;
  const hold = p.plan?.plan?.horizon_bars, days = Math.floor((Date.now() / 1000 - p.opened_at) / 86400);
  const est = u != null && e ? (u / e - 1) * 100 * lev : null;
  return `<div class="planbox"><div class="plan-row"><span class="dn">Stop ${fmt(L.stop)}</span><span class="mut">Entry ${fmt(e)}</span><span class="up">Mål ${fmt(L.t1)}</span></div>
    ${frac != null ? `<div class="plan-bar"><i style="width:${(frac * 100).toFixed(0)}%"></i></div>` : ''}
    <div class="small mut">Kursen är ${pct(L.dist_stop_pct)} över stop och ${pct(L.dist_t1_pct)} från målet${hold ? ` · dag ${days} av max ${hold}` : ''}.</div>
    ${est != null && lev > 1 ? `<div class="small mut">Ungefärlig utveckling i produkten: <b class="${est >= 0 ? 'up' : 'dn'}">${est >= 0 ? '+' : ''}${fmt(est, 1)} %</b> (uppskattning från underliggande × ${lev}; din faktiska kurs kan avvika – ange produktkursen för exakt värde).</div>` : ''}</div>`;
}
function posCard(p) {
  const real = p.mode === 'real';
  const pr = p.price || {};
  const pnl = p.unrealized, closed = p.state === 'closed';
  return `<div class="card" data-id="${p.id}"><h3><span>${esc(p.instrument.name)}</span><span class="badge ${p.mode}">${real ? 'VERKLIG' : 'PAPER'}</span></h3>
  <div class="mut small">${esc(p.asset)} · ${esc(({ plain: 'vanlig tillgång', daily_leveraged: 'hävstång (daglig)', mini: 'mini-future' })[p.instrument.type] || p.instrument.type)}${p.instrument.leverage > 1 ? ' x' + p.instrument.leverage : ''} · ${esc(({ open: 'öppen', closed: 'stängd', PENDING: 'väntar på pris', cancelled: 'avbruten' })[p.state] || p.state)}${p.broker ? ' · ' + esc(p.broker) : ''}${p.strategy ? ' · ' + esc(p.strategy) : ''}</div>
  ${p.state === 'PENDING' ? `<div class="warnbox">${esc(p.status_text)}</div>` : `
  <div class="kv"><div>Antal<b>${fmt(p.qty, 4)}</b></div><div>Snittkurs<b>${fmt(p.avg_cost, 4)}</b></div><div>Investerat<b>${fmt(p.invested)}</b></div>
   <div>${closed ? 'Realiserat' : 'Orealiserat'}<b class="${((closed ? p.realized : pnl) ?? 0) >= 0 ? 'up' : 'dn'}">${closed ? fmt(p.realized) : pnl == null ? 'ej visad' : fmt(pnl) + ' (' + pct(p.unrealized_pct) + ')'}</b></div></div>
  <div class="small mut">Produktkurs: <b>${pr.price != null ? fmt(pr.price, 4) : '–'}</b> <span class="badge">${ST[pr.status] || pr.status}</span>${pr.ts ? ' · ' + dt(pr.ts) : ''} · underliggande ${fmt(p.underlying?.price)} (${pct(p.underlying?.move_pct)} sedan entry)</div>
  <div class="small mut">Realiserat hittills ${fmt(p.realized)} · avgifter ${fmt(p.fees_total)}</div>`}
  ${(p.warnings || []).map(w => `<div class="warnbox">${esc(w)}</div>`).join('')}
  ${p.levels ? planBlock(p) : ''}
  ${p.analysis_holds ? `<div class="small ${p.analysis_holds.holds ? 'up' : 'dn'}">${esc(p.analysis_holds.text)}</div>` : ''}
  ${(p.hints || []).map(h => `<div class="hint ${h.sev}">${esc(h.text)}</div>`).join('')}
  ${p.pending_version ? `<div class="warnbox">AI föreslår ändrad plan (v${p.pending_version}). Din plan är oförändrad tills du godkänner.<div class="row"><button class="btn small" data-a="accept">Godkänn ändring</button><button class="btn sec small" data-a="dismiss">Behåll min plan</button><button class="btn sec small" data-a="why">Visa orsak</button></div></div>` : ''}
  ${p.state === 'open' || p.state === 'PENDING' ? `<div class="row">${real ? '<button class="btn small" data-a="sell">Registrera försäljning</button><button class="btn sec small" data-a="buy">Registrera köp</button><button class="btn sec small" data-a="quote">Ange produktkurs</button>' : '<button class="btn small" data-a="close">Stäng virtuellt</button>'}<button class="btn sec small" data-a="chart">Visa i chart</button></div>` : ''}</div>`;
}
async function renderPositions(el) {
  const [paper, real] = await Promise.all([api('/api/positions?mode=paper'), api('/api/positions?mode=real')]);
  const sect = (t, cls, arr, hint) => `<div class="sec-t"><span class="badge ${cls}">${t}</span> ${hint}</div>` + (arr.length ? arr.map(posCard).join('') : '<div class="mut small">Inga.</div>');
  const simple = isSimple();
  const realEmpty = '<div class="mut small">Inga affärer än. När ett köpläge dyker upp på Översikt trycker du <b>✅ Jag köpte</b> efter att du handlat hos Avanza – då hamnar det här.</div>';
  el.innerHTML = `<div class="row" style="margin:0 0 8px"><button class="btn small" id="newReal">+ Registrera affär manuellt</button>${simple ? '' : '<button class="btn sec small" id="acct">Virtuellt kapital</button>'}</div>` +
    `<div class="sec-t"><span class="badge real">MINA AFFÄRER</span> Inga order skickas från systemet – du handlar själv.</div>` + (real.length ? real.map(posCard).join('') : realEmpty) +
    ((!simple || paper.length) ? sect(simple ? 'ÖVNINGSAFFÄRER (låtsas)' : 'PAPER – simulerade', 'paper', paper, simple ? 'Inga riktiga pengar.' : 'Modell med antagna kostnader.') : '');
  if ($('#newReal')) $('#newReal').onclick = () => realModal({}); if ($('#acct')) $('#acct').onclick = acctModal;
  const all = [...paper, ...real];
  el.querySelectorAll('.card').forEach(c => {
    const p = all.find(x => String(x.id) === c.dataset.id); if (!p) return;
    const on = (a, f) => { const b = c.querySelector(`[data-a=${a}]`); if (b) b.onclick = f; };
    on('chart', () => selectAsset(p.asset_id));
    on('close', async () => { if (confirm('Stäng den simulerade positionen mot aktuell kurs?')) { try { await api(`/api/paper/positions/${p.id}/close`, { method: 'POST', body: {} }); } catch (e) { alert(e.message); } renderRight(); } });
    on('sell', () => realModal({ pos: p, side: 'sell' })); on('buy', () => realModal({ pos: p, side: 'buy' }));
    on('quote', () => quoteModal(p)); on('accept', async () => { await api(`/api/positions/${p.id}/accept-plan`, { method: 'POST' }); renderRight(); loadAnalysis(true); });
    on('dismiss', async () => { await api(`/api/positions/${p.id}/dismiss-plan`, { method: 'POST' }); renderRight(); });
    on('why', async () => { const pr = await api(`/api/proposals/${p.proposal_id}`); const v = pr.versions.find(x => x.version === p.pending_version); alert(v ? v.reason : 'ingen orsak sparad'); });
  });
}
function statBlock(s) {
  const k = (l, v, c = '') => `<div>${l}<b class="${c}">${v}</b></div>`;
  return `<div class="card"><h3><span>${esc(s.label)}</span><span class="badge ${s.mode}">${s.mode.toUpperCase()}</span></h3>
  <div class="kv">${k('Investerat (öppet)', fmt(s.invested_open))}${k('Positionsvärde', fmt(s.position_value))}${k('Realiserat', fmt(s.realized), s.realized >= 0 ? 'up' : 'dn')}${k('Orealiserat', s.unrealized == null ? 'ej visat' : fmt(s.unrealized), (s.unrealized ?? 0) >= 0 ? 'up' : 'dn')}
  ${k('Avkastning', s.return_pct_on_deployed == null ? '–' : pct(s.return_pct_on_deployed))}${k('Avslutade', s.n_closed)}${k('Vinstprocent', s.win_rate == null ? '–' : fmt(s.win_rate * 100, 0) + '%')}${k('Max drawdown', fmt(s.max_drawdown) + (s.max_drawdown_pct_of_capital != null ? ' (' + fmt(s.max_drawdown_pct_of_capital, 1) + '%)' : ''))}
  ${k('Snitt vinst', fmt(s.avg_win))}${k('Snitt förlust', fmt(s.avg_loss))}${k('Profit factor', fmt(s.profit_factor))}${k('Totalt insatt', fmt(s.total_deployed))}</div>
  ${s.mode === 'paper' ? `<div class="small mut">Virtuellt kapital ${fmt(s.capital)} · ledigt ${fmt(s.cash)}</div>` : ''}
  ${s.note ? `<div class="warnbox">${esc(s.note)} (position ${s.positions_without_price.join(', ')})</div>` : ''}
  ${['asset', 'strategy'].map(g => Object.keys(s['by_' + g]).length ? `<div class="sec-t">Per ${g === 'asset' ? 'tillgång' : 'strategi'}</div><table>${Object.entries(s['by_' + g]).map(([n, v]) => `<tr><td>${esc(n)}</td><td class="r">${v.n} st</td><td class="r ${v.pnl >= 0 ? 'up' : 'dn'}">${fmt(v.pnl)}</td></tr>`).join('')}</table>` : '').join('')}
  ${s.plan_vs_outcome.length ? `<div class="sec-t">AI-förslag vs utfall</div><table><tr><th>Tillgång</th><th class="r">Planerad R/R</th><th class="r">Utfall (R, underl.)</th><th class="r">P/L</th></tr>${s.plan_vs_outcome.map(x => `<tr><td>${esc(x.asset)}</td><td class="r">${fmt(x.planned_rr, 1)}</td><td class="r">${x.underlying_result_R == null ? '–' : fmt(x.underlying_result_R, 1)}</td><td class="r">${fmt(x.realized_pnl)}</td></tr>`).join('')}</table>` : ''}</div>`;
}
async function renderStats(el) {
  const [r, p] = await Promise.all([api('/api/stats?mode=real'), api('/api/stats?mode=paper')]);
  el.innerHTML = '<div class="warnbox">Verkliga och simulerade resultat redovisas alltid separat och summeras aldrig ihop.</div>' + statBlock(r) + statBlock(p);
}
async function renderForward(el) {
  const r = await api('/api/forward'), w = r.window, pc = x => x == null ? '–' : (x >= 0 ? '+' : '') + fmt(x * 100, 1) + ' %';
  const clsN = { 'index': 'Index', 'aktier': 'Aktier', 'råvaror': 'Råvaror' };
  const head = `<div class="card"><h3><span>🧪 Framåttest ${esc(w.start)} → 21 dagar</span><span class="badge">${w.finished ? 'KLART' : w.started ? 'dag ' + w.day + ' av ' + w.days : 'startar ' + esc(w.start)}</span></h3>
    <div class="prog"><i style="width:${Math.round(w.day / w.days * 100)}%"></i></div>
    <div class="small mut">Systemet spelar upp alla köplägen sedan start och räknar vad de hade gett (stop/mål/tid, kostnader). Ingen order läggs. Efter ${w.days} dagar får du en utvärdering av vad som funkade och missade.</div></div>`;
  const notes = r.notes.map(n => `<div class="warnbox">${esc(n)}</div>`).join('');
  const t = r.total, lv = L => t[L];
  const sum = r.trades.length ? `<div class="card"><h3>Totalt</h3><table><tr><th></th><th class="r">Signaler</th><th class="r">Dagar</th><th class="r">Avslutade</th><th class="r">Vinst</th><th class="r">Snitt</th><th class="r">Mittersta</th><th class="r">Sämsta</th></tr>
    ${['1', '2', '3', '4', '5', '10', '15', '20'].map(L => `<tr><td>x${L}</td><td class="r">${lv(L).signals}</td><td class="r">${lv(L).days}</td><td class="r">${lv(L).closed}</td><td class="r">${lv(L).win == null ? '–' : fmt(lv(L).win * 100, 0) + ' %'}</td><td class="r ${lv(L).mean >= 0 ? 'up' : 'dn'}">${pc(lv(L).mean)}</td><td class="r">${pc(lv(L).median)}</td><td class="r dn">${pc(lv(L).worst)}</td></tr>`).join('')}</table></div>` : '';
  const cls = Object.entries(r.by_class).map(([c, v]) => `<tr><td><b>${esc(clsN[c] || c)}</b></td><td class="r">${v['5'].signals}</td><td class="r">${v['5'].closed}</td><td class="r">${v['5'].win == null ? '–' : fmt(v['5'].win * 100, 0) + ' %'}</td><td class="r ${v['5'].mean >= 0 ? 'up' : 'dn'}">${pc(v['5'].mean)}</td><td class="r">${v['5'].stops}/${v['5'].targets}/${v['5'].timeouts}</td></tr>`).join('');
  const byc = cls ? `<div class="card"><h3>Inriktning (x5)</h3><table><tr><th>Klass</th><th class="r">Signaler</th><th class="r">Klara</th><th class="r">Vinst</th><th class="r">Snitt</th><th class="r" title="stop / mål / tid">S/M/T</th></tr>${cls}</table></div>` : '';
  const vs = r.vs_backtest.length ? `<div class="card"><h3>Live mot backtest (x5)</h3><table><tr><th>Strategi</th><th class="r">Live</th><th class="r">Backtest</th></tr>${r.vs_backtest.map(x => `<tr><td>${esc(clsN[x.cls] || x.cls)} · ${esc(x.name)}${x.enough ? '' : ' <span class="mut small">(för få)</span>'}</td><td class="r">${pc(x.live_mean)} <span class="mut small">n=${x.live_n}, ${x.signal_days} dagar</span></td><td class="r">${pc(x.backtest_mean)}</td></tr>`).join('')}</table></div>` : '';
  const tr = r.trades.length ? `<div class="sec-t">Senaste signaler</div><table><tr><th>Datum</th><th>Marknad</th><th>Utfall</th><th class="r">x5</th></tr>${r.trades.slice().reverse().map(x => `<tr><td>${new Date(x.signal_ts * 1000).toLocaleDateString('sv-SE')}</td><td>${esc(x.name)}<div class="mut small">${esc(x.strategy_name)}</div></td><td>${esc(x.reason)}${x.bars ? ' · ' + x.bars + ' d' : ''}</td><td class="r ${x.ret['5'] >= 0 ? 'up' : 'dn'}">${pc(x.ret['5'])}</td></tr>`).join('')}</table>` : '';
  const ki = `<details class="more"><summary>Kända svagheter (${r.known_issues.length})</summary><ul class="ul">${r.known_issues.map(k => `<li class="small">${esc(k)}</li>`).join('')}</ul></details>`;
  el.innerHTML = head + notes + sum + byc + vs + tr + ki;
}
async function renderEvents(el) {
  const [ev, nt] = await Promise.all([api('/api/events?limit=80'), api('/api/notify')]);
  const on = nt.channels && nt.channels.length;
  const setup = on ? `<div class="notibox ok">📲 Mobilnotiser <b>på</b> (${esc(nt.channels.join(', '))}). Du får en notis när ett köpläge dyker upp eller när något du följer förändras. Inga belopp skickas.
      <div class="row"><button class="btn sec small" id="ntTest">Skicka testnotis</button><button class="btn sec small" id="ntGen">Byt kanalnamn</button></div>
      <div class="small mut" style="margin-top:6px">Kanal: <code>${esc(nt.topic || '(via Telegram)')}</code></div></div>`
    : `<div class="notibox">📲 <b>Få notis i mobilen när det är dags att köpa</b>
      <ol class="steps"><li>Installera appen <b>ntfy</b> (gratis, iPhone/Android).</li><li>Tryck <b>Skapa min kanal</b> nedan.</li><li>I ntfy: tryck + och skriv in kanalnamnet som visas.</li></ol>
      <div class="row"><button class="btn" id="ntGen">Skapa min kanal</button></div></div>`;
  const sub = nt.topic ? `<div class="small" style="margin-top:6px">I ntfy-appen: prenumerera på <code>${esc(nt.topic)}</code> (server ${esc(nt.server.replace('https://', ''))}). Håll namnet hemligt – den som känner till det kan läsa dina notiser.</div>` : '';
  const host = nt.public ? `<div class="warnbox">⚠ <b>Så här får du notiser på riktigt (Render):</b><br>1) Gratis Render sover efter 15 min utan besök – då skickas inga notiser. Lägg en gratis pingtjänst (t.ex. UptimeRobot) som öppnar <code>${esc(location.origin)}/healthz</code> var 5:e minut.<br>2) Appen glömmer inställningar vid ny version. ${nt.env_topic ? 'Kanalnamnet ligger redan som NTFY_TOPIC i Render ✓' : (nt.topic ? `Lägg kanalnamnet <code>${esc(nt.topic)}</code> i Render → Environment som <b>NTFY_TOPIC</b>.` : 'Skapa kanalen och lägg den sedan i Render → Environment som <b>NTFY_TOPIC</b>.')}</div>` : '';
  el.innerHTML = setup + sub + host + `<div class="row" style="margin:10px 0 8px"><button class="btn sec small" id="ack">Markera som lästa</button></div>` + (ev.length ? ev.map(e => `<div class="hint ${e.severity}"><span class="mut small">${dt(e.ts)} · ${esc(e.kind)}</span><br>${esc(e.message)}</div>`).join('') : '<div class="mut">Inga händelser ännu.</div>');
  $('#ack').onclick = async () => { await api('/api/events/ack', { method: 'POST' }); pollOverview(); renderPage(); };
  const g = $('#ntGen'); if (g) g.onclick = async () => { if (on && !confirm('Byta kanalnamn? Du måste prenumerera på det nya i ntfy-appen.')) return; await api('/api/notify/generate', { method: 'POST' }); renderPage(); };
  const t = $('#ntTest'); if (t) t.onclick = async () => { try { await api('/api/notify/test', { method: 'POST' }); toast('Testnotis skickad – kolla mobilen.'); } catch (e) { toast(e.message); } };
}


const RLAB = { capital: 'Riskkapital (kr)', max_loss_per_trade: 'Max förlust per affär (kr)', max_loss_pct_of_stake: 'Max förlust vid stop (% av insats)', max_open_risk: 'Max total öppen risk (kr)', max_leveraged_exposure: 'Max hävstångsexponering (kr)',
  max_positions: 'Max samtidiga positioner', daily_loss_limit: 'Daglig förlustgräns (kr)', weekly_loss_limit: 'Veckovis förlustgräns (kr)', cooldown_losses: 'Paus efter så många förluster i rad', cooldown_hours: 'Pausens längd (timmar)',
  max_leverage: 'Max hävstång', corr_threshold: 'Korrelationsgräns', max_correlated_open: 'Max korrelerade öppna', event_blackout_before_h: 'Ingen entry X h före stor händelse', event_blackout_after_h: 'Ingen entry X h efter', max_daily_atr_swing_pct: 'Max normal dagsrörelse i produkten (%)' };
function limBox(s, t) { return `<div class="card"><h3><span>${t}</span><span class="badge ${s.mode}">${s.mode.toUpperCase()}</span></h3>
  ${s.halts.map(h => `<div class="errbox">⛔ ${esc(h)}</div>`).join('') || '<div class="ok small">Inga spärrar aktiva</div>'}
  <div class="kv"><div>Idag<b class="${s.day_pnl >= 0 ? 'up' : 'dn'}">${fmt(s.day_pnl, 0)}</b></div><div>Veckan<b class="${s.week_pnl >= 0 ? 'up' : 'dn'}">${fmt(s.week_pnl, 0)}</b></div><div>Förluster i rad<b>${s.loss_streak}</b></div><div>Öppna pos.<b>${s.n_open}</b></div>
  <div>Öppen risk<b>${fmt(s.open_risk, 0)}</b></div><div>Exponering<b>${fmt(s.exposure, 0)}</b></div></div></div>`; }
async function renderRisk(el) {
  const [r, cal, nf] = await Promise.all([api('/api/risk'), api('/api/calendar?days=30'), api('/api/notify')]);
  el.innerHTML = limBox(r.real, 'Gränser – verkliga') + limBox(r.paper, 'Gränser – paper') +
    `<div class="sec-t">Dina regler (gäller nya förslag och paper; verkliga affärer varnas efteråt)</div><form id="riskForm" class="gridf">${Object.keys(r.defaults).map(k => `<div class="fld"><label>${esc(RLAB[k] || k)}</label><input name="${k}" type="number" step="any" value="${r.profile[k]}"></div>`).join('')}</form><div class="row"><button class="btn small" id="riskSave">Spara regler</button><span id="riskMsg" class="small"></span></div>
    <div class="sec-t">Händelsekalender (inga nya entries nära stora händelser)</div>
    ${cal.length ? `<table>${cal.map(c => `<tr><td>${dt(c.ts)}</td><td>${esc(c.name)}</td><td>${c.verified ? '<span class="ok small">verifierad</span>' : `<span class="small" style="color:var(--warn)">uppskattad</span> <button class="btn sec small" data-v="${c.id}">Bekräfta</button>`}</td><td><button class="btn dng small" data-d="${c.id}">×</button></td></tr>`).join('')}</table>` : '<div class="mut small">Inga händelser inlästa.</div>'}
    <div class="row"><button class="btn sec small" id="calRef">Uppdatera från Fed</button><button class="btn sec small" id="calAdd">+ Egen händelse</button></div><div class="mut small">FOMC hämtas från federalreserve.gov. Jobbdata och KPI är UPPSKATTADE (BLS blockerar automatisk hämtning) – bekräfta eller rätta datum själv.</div>
    <div class="sec-t">Mobilnotiser</div><div class="small">${nf.channels.length ? 'Aktiva kanaler: <b>' + nf.channels.join(', ') + '</b>' : '<span class="no">Ingen kanal konfigurerad.</span> ' + esc(nf.help)}</div>
    <div class="row"><button class="btn sec small" id="ntTest" ${nf.channels.length ? '' : 'disabled'}>Skicka testnotis</button></div><div class="mut small">Notiser innehåller tillgång och nivåer men aldrig belopp. Använd en slumpad, hemlig ntfy-topic. Tysta timmar 22–07 (bara kritiska).</div>`;
  $('#riskSave').onclick = async () => { const f = Object.fromEntries(new FormData($('#riskForm'))); Object.keys(f).forEach(k => f[k] = Number(f[k])); try { await api('/api/risk', { method: 'POST', body: f }); $('#riskMsg').textContent = ' Sparat'; renderRight(); } catch (e) { $('#riskMsg').innerHTML = `<span class="no"> ${esc(e.message)}</span>`; } };
  el.querySelectorAll('[data-v]').forEach(b => b.onclick = async () => { await api(`/api/calendar/${b.dataset.v}/verify`, { method: 'POST' }); renderRight(); });
  el.querySelectorAll('[data-d]').forEach(b => b.onclick = async () => { await api(`/api/calendar/${b.dataset.d}`, { method: 'DELETE' }); renderRight(); });
  $('#calRef').onclick = async () => { const r2 = await api('/api/calendar/refresh', { method: 'POST' }); if (r2.error) alert(r2.error); renderRight(); };
  $('#calAdd').onclick = () => modal('Egen händelse', [{ name: 'name', label: 'Namn' }, { name: 'ts', label: 'Tid', type: 'datetime-local' }], async v => { await api('/api/calendar', { method: 'POST', body: { name: v.name, ts: Math.floor(new Date(v.ts).getTime() / 1000) } }); renderRight(); });
  $('#ntTest').onclick = async () => { try { await api('/api/notify/test', { method: 'POST' }); alert('Skickad'); } catch (e) { alert(e.message); } };
}
async function renderCalib(el) {
  let t; try { t = await api('/api/calib'); } catch (e) { return; }
  const E = t.events, sk = k => E[k].garch.skill * 100, nm = { upp10: 'Uppåt efter 10 dagar', upp20: 'Uppåt efter 20 dagar', mal_2_3_10: 'Mål före stop (2/3 ATR, 10 d)', mal_3_6_20: 'Mål före stop (3/6 ATR, 20 d)' };
  const v = t.vol;
  el.insertAdjacentHTML('afterbegin', `<div class="panel"><div class="ptitle">🎲 Sannolikhetsmaskinen – stämmer simuleringarna?</div>
    <div class="small mut">${esc(t.note)} ${t.n_assets} tillgångar, ${fmt(E.upp10.n, 0)} prognoser.</div>
    <table><tr><th>Vad modellen prognostiserar</th><th class="r">Skill mot grundfrekvens</th></tr>${Object.keys(nm).map(k => `<tr><td>${nm[k]}</td><td class="r ${sk(k) >= 0 ? 'up' : 'dn'}">${sk(k) >= 0 ? '+' : ''}${fmt(sk(k), 2)} %</td></tr>`).join('')}
    <tr><td><b>Svängningar (volatilitet), korrelation mot utfall</b></td><td class="r up"><b>${fmt(v.garch.korr, 2)}</b> <span class="mut small">(konstant: ${fmt(v.konstant.korr, 2)})</span></td></tr></table>
    <div class="small" style="margin-top:8px"><b>Så läser du det:</b> noll eller negativ skill = simuleringen vet inte mer än den enkla grundfrekvensen. Riktningen går inte att förutsäga bättre än så. <b>Svängningarna går däremot</b> – och det är där maskinen faktiskt tillför något (riskstorlek, stop-avstånd, hävstång).</div></div>`);
}
async function renderIntraday(el) {
  let r; try { r = await api('/api/intraday'); } catch (e) { return; }
  const t = r.stored || r.pilot, c = r.collect;
  const col = `<table><tr><th>Insamling</th><th class="r">Dagar sparade</th><th class="r">Nästa mål</th></tr>${c.items.map(i => `<tr><td>${esc(i.name)}</td><td class="r">${i.days}${i.from ? ` <span class="mut small">(${esc(i.from)} → ${esc(i.to)})</span>` : ''}</td><td class="r">${i.next_goal ? esc(i.next_goal.label) + ' – ' + i.next_goal.left + ' dagar kvar' : '✔'}</td></tr>`).join('')}</table>
    ${c.persistent ? '' : `<div class="warnbox">⚠ Tjänsten saknar persistent disk – sparad data kan försvinna vid omstart, och mer än ca 60 dagar kan då inte byggas upp. ${esc(c.warning || '')}</div>`}`;
  let res = '';
  if (t) {
    const rows = Object.entries(t.results).filter(([k]) => k.endsWith('|båda')).map(([k, v]) => { const [n, tg] = k.split('|'); return `<tr><td>${esc(n)} (mål ${tg} R)</td><td class="r">${v.n}</td><td class="r ${v.mean_r >= 0 ? 'up' : 'dn'}">${v.mean_r >= 0 ? '+' : '−'}${fmt(Math.abs(v.mean_r), 2)} R</td><td class="r ${v.excess_r >= 0 ? 'up' : 'dn'}">${v.excess_r >= 0 ? '+' : '−'}${fmt(Math.abs(v.excess_r), 2)} R</td><td class="r">${v.t_excess == null ? '–' : fmt(v.t_excess, 1)}</td></tr>`; }).join('');
    res = `<div class="warnbox">⚠ ${esc(t.note)}</div><table><tr><th>Strategi – ${esc(t.symbol)}, ${t.days} dagar (${esc(t.from)} → ${esc(t.to)})</th><th class="r">Affärer</th><th class="r">Snitt per affär</th><th class="r">Mot slump</th><th class="r">t</th></tr>${rows}</table>
      <div class="small mut" style="margin-top:6px">R = risken per affär (avståndet till stop). Mot slump = jämfört med slumpad entry med samma stop/mål. |t| &lt; 2 = ingen påvisbar skillnad.</div>`;
  }
  let hr = '';
  if (r.pilot && r.pilot.hourly) {
    const rows = Object.values(r.pilot.hourly).flatMap(h => Object.entries(h.results).filter(([k]) => k.endsWith('|båda')).map(([k, v]) => { const [n, tg] = k.split('|'); return `<tr><td>${esc(h.symbol)} · ${esc(n)} (mål ${tg} R)</td><td class="r">${v.n}</td><td class="r ${v.mean_r >= 0 ? 'up' : 'dn'}">${v.mean_r >= 0 ? '+' : '−'}${fmt(Math.abs(v.mean_r), 2)} R</td><td class="r ${v.excess_r >= 0 ? 'up' : 'dn'}">${v.excess_r >= 0 ? '+' : '−'}${fmt(Math.abs(v.excess_r), 2)} R</td><td class="r">${v.t_excess == null ? '–' : fmt(v.t_excess, 1)}</td></tr>`; }));
    const h0 = Object.values(r.pilot.hourly)[0];
    hr = `<div class="sec-t">Timstaplar – ${h0.days} handelsdagar (≈ 2 år)</div><div class="small mut">${esc(h0.note)}</div><table><tr><th>Marknad · strategi</th><th class="r">Affärer</th><th class="r">Snitt</th><th class="r">Mot slump</th><th class="r">t</th></tr>${rows}</table>`;
  }
  el.insertAdjacentHTML('beforeend', `<div class="panel"><div class="ptitle">⏱ Intradag – Nasdaq</div>${hr}${res}${col}</div>`);
}
async function renderResearch(el) {
  const [r, lb] = await Promise.all([api('/api/research'), api('/api/lab')]);
  const LB = lb.latest;
  const labHtml = `<div class="row"><button class="btn sec small" id="labRun" ${lb.state.running ? 'disabled' : ''}>${lb.state.running ? 'Kör…' : 'Kör strategilabb'}</button><button class="btn sec small" id="labDeep" ${lb.state.running ? 'disabled' : ''} title="Guld, silver, Nasdaq 100, S&P 500 med all tillgänglig dagshistorik (Yahoo)">Kör djup historik (index/råvaror)</button></div>${lb.state.error ? `<div class="errbox">${esc(lb.state.error)}</div>` : ''}` + (LB ? `<div class="mut small">${esc(LB.rules)} (${LB.assets.length} tillgångar${LB.deep ? ', djup historik' : ''}, ${dt(LB.ts)})</div>
    <table><tr><th>Strategi</th><th class="r">n</th><th class="r">R (OOS)</th><th class="r">Slump</th><th class="r">p (korr.)</th><th>Utlåtande</th></tr>${LB.strategies.map(x => x.avg_R_oos == null ? `<tr><td>${esc(x.name)}</td><td colspan="5">otillräckligt</td></tr>` : `<tr title="${esc(x.desc)}"><td>${esc(x.name)}</td><td class="r">${x.n_oos}</td><td class="r ${x.avg_R_oos >= 0 ? 'up' : 'dn'}">${fmt(x.avg_R_oos)}</td><td class="r">${fmt(x.baseline_R)}</td><td class="r">${fmt(x.p_bonf)}</td><td class="small ${x.verdict.startsWith('FÖRDEL') ? 'ok' : 'no'}">${esc(x.verdict)}</td></tr>`).join('')}</table>
    <div class="mut small">Alla "R" är positiva även för slumpade entries: urvalet är dagens vinnare i en lång uppgång (urvalsbias). Det är skillnaden mot slump som räknas. Alla long-strategier förlorade under 2022. Hävstång: median-affären är ofta negativ trots positivt snitt – se produktutfall per strategi i API:t.</div>` : '<div class="mut small">Inte körd ännu.</div>');
 const L = r.latest, st = r.state, rd = r.readiness;
  const cls = !L ? '' : L.verdict === 'PRELIMINÄRT_OK' ? 'ok' : L.verdict === 'EJ_BEVISAD' ? 'no' : '';
  el.innerHTML = `<div class="row" style="margin:0 0 8px"><button class="btn small" id="rsRun" ${st.running ? 'disabled' : ''}>${st.running ? 'Kör… ' + esc(st.progress) : 'Kör bevistest (walk-forward)'}</button></div>
    ${st.error ? `<div class="errbox">${esc(st.error)}</div>` : ''}
    ${L ? `<div class="card"><h3><span class="${cls}">${esc(L.verdict.replace('_', ' '))}</span><span class="mut small">${dt(L.ts)}</span></h3><div class="small">${esc(L.verdict_text)}</div>
      <div class="kv"><div>Out-of-sample-affärer<b>${L.n_oos}</b></div><div>Snitt-R<b class="${L.avg_R >= 0 ? 'up' : 'dn'}">${fmt(L.avg_R)}</b></div><div>95 % konfidens<b>${fmt(L.ci95[0])} … ${fmt(L.ci95[1])}</b></div><div>p-värde mot slump<b>${fmt(L.p_value)}</b></div>
      <div>Slumpad entry (snitt-R)<b>${fmt(L.baseline_avg_R)}</b></div><div>Mål 1 nåddes<b>${fmt(L.hit_t1 * 100, 0)}%</b></div><div>Stoppade<b>${fmt(L.stopped * 100, 0)}%</b></div><div>Gap förbi stop<b>${fmt(L.gap_through_stop * 100, 1)}%</b></div></div>
      <div class="mut small">${L.assets.length} tillgångar, ${new Date(L.history_from * 1000).getFullYear()}–${new Date(L.history_to * 1000).getFullYear()}. Parametrar väljs på äldre data och testas på nästa period (expanderande walk-forward). Kriterium (förhandsbestämt): n ≥ ${L.criteria.min_n}, snitt-R > 0, p ≤ ${L.criteria.max_p}.</div>
      <div class="sec-t">Utfall i produkten (inkl. daglig ombalansering, finansiering, spread)</div><table><tr><th>Hävstång</th><th class="r">Snitt</th><th class="r">Median</th><th class="r">Vinstandel</th><th class="r">Förlust ≥50 %</th><th class="r">Sämsta</th></tr>
      ${Object.entries(L.product).map(([k, v]) => `<tr><td>x${k}</td><td class="r ${v.mean_pct >= 0 ? 'up' : 'dn'}">${fmt(v.mean_pct, 1)}%</td><td class="r ${v.median_pct >= 0 ? 'up' : 'dn'}">${fmt(v.median_pct, 1)}%</td><td class="r">${fmt(v.win_rate * 100, 0)}%</td><td class="r">${fmt(v.p_loss_50 * 100, 0)}%</td><td class="r dn">${fmt(v.worst_pct, 0)}%</td></tr>`).join('')}</table>
      <div class="sec-t">Perioder</div><table>${L.folds.map(f => `<tr><td>Test ${new Date(f.from * 1000).toLocaleDateString('sv-SE', { year: 'numeric', month: 'short' })}–${new Date(f.to * 1000).toLocaleDateString('sv-SE', { year: 'numeric', month: 'short' })}</td><td class="r">n=${f.test_n}</td><td class="r ${f.test_avg_R >= 0 ? 'up' : 'dn'}">${f.test_avg_R == null ? '–' : fmt(f.test_avg_R) + 'R'}</td></tr>`).join('')}</table>
      ${Object.keys(L.skipped).length ? `<div class="mut small">Hoppade över: ${esc(JSON.stringify(L.skipped))}</div>` : ''}</div>` : '<div class="warnbox">Inget test körts. Utan bevis finns ingen dokumenterad fördel – kör testet.</div>'}
    <div class="sec-t">Strategilabb – jämför flera idéer strikt</div>${labHtml}
    <div class="sec-t">Beredskap innan riktiga pengar</div><div class="card">${rd.checks.map(c => `<div class="chk"><b class="${c.ok ? 'ok' : 'no'}">${c.ok ? '✓' : '✗'}</b><div>${esc(c.label)}<div class="mut small">${esc(c.detail)}</div></div></div>`).join('')}
      <div class="${rd.ready ? 'ok' : 'no'}"><b>${rd.ready ? 'Kriterierna uppfyllda' : 'EJ REDO för riktiga pengar'}</b></div><div class="mut small">${esc(rd.note)}</div></div>`;
  $('#labRun').onclick = async () => { try { await api('/api/lab/run', { method: 'POST' }); } catch (e) { alert(e.message); } setTimeout(renderRight, 3000); };
  $('#labDeep').onclick = async () => { try { await api('/api/lab/run?deep=true', { method: 'POST' }); } catch (e) { alert(e.message); } setTimeout(renderRight, 6000); };
  $('#rsRun').onclick = async () => { try { await api('/api/research/run', { method: 'POST' }); } catch (e) { alert(e.message); } renderPage(); const t = setInterval(async () => { const s = (await api('/api/research')).state; if (!s.running) { clearInterval(t); pollOverview(); } if (S.page === 'research' && S.home) renderPage(); }, 4000); };
}
async function renderJournal(el) {
  const j = await api('/api/journal'); const sm = j.summary;
  const posOpts = '<option value="">(ingen position)</option>' + (S.analysis?.positions || []).map(p => `<option value="${p.id}">#${p.id} ${esc(p.instrument.name)}</option>`).join('');
  el.innerHTML = `<form id="jrForm" class="card"><div class="gridf"><div class="fld"><label>Typ</label><select name="kind"><option value="entry">Entry – varför tog jag affären?</option><option value="exit">Exit – varför sålde jag?</option><option value="note">Notering</option></select></div>
    <div class="fld"><label>Position</label><select name="position_id">${posOpts}</select></div>
    <div class="fld"><label>Känsla</label><select name="emotion"><option value="">–</option>${j.emotions.map(e => `<option>${esc(e)}</option>`).join('')}</select></div>
    <div class="fld"><label>Följde jag planen?</label><select name="plan_followed"><option value="">–</option><option value="1">Ja</option><option value="0">Nej</option></select></div></div>
    <div class="fld"><label>Anledning</label><input name="reason"></div><div class="fld"><label>Vad hände / lärdom</label><input name="lesson"></div><div class="row"><button class="btn small">Spara i journalen</button><span id="jrMsg" class="small"></span></div></form>
    ${sm.n_entries ? `<div class="sec-t">Mönster</div><div class="small">${Object.entries(sm.by_plan_followed).map(([k, v]) => `${esc(k)}: n=${v.n}, snitt ${fmt(v.avg_pnl, 0)} kr`).join(' · ') || 'För lite data'}<br>${Object.entries(sm.by_emotion).map(([k, v]) => `${esc(k)}: n=${v.n}, snitt ${fmt(v.avg_pnl, 0)} kr`).join(' · ')}</div><div class="mut small">${esc(sm.note)}</div>` : ''}
    <div class="sec-t">Senaste</div>${j.entries.map(e => `<div class="hint"><span class="mut small">${dt(e.ts)} · ${esc(e.kind)}${e.emotion ? ' · ' + esc(e.emotion) : ''}${e.plan_followed == null ? '' : e.plan_followed ? ' · följde planen' : ' · följde INTE planen'}</span><br>${esc(e.reason || '')} ${e.lesson ? '<br><i>' + esc(e.lesson) + '</i>' : ''}</div>`).join('') || '<div class="mut small">Tom. Skriv varför du tar en affär – det är så du förbättrar dina egna beslut.</div>'}`;
  $('#jrForm').onsubmit = async e => { e.preventDefault(); const f = Object.fromEntries(new FormData(e.target)); const b = { kind: f.kind, reason: f.reason, lesson: f.lesson, emotion: f.emotion || null, plan_followed: f.plan_followed === '' ? null : f.plan_followed === '1', position_id: f.position_id ? Number(f.position_id) : null, asset_id: S.assetId };
    try { await api('/api/journal', { method: 'POST', body: b }); renderRight(); } catch (er) { $('#jrMsg').innerHTML = `<span class="no">${esc(er.message)}</span>`; } };
}

/* ------------------------------------------------------------- modals */
function modal(title, fields, onOk, okText = 'Spara') {
  const root = $('#modalRoot');
  const html = fields.map(f => `<div class="fld" data-f="${f.name}" ${f.showIf ? 'data-showif="' + esc(JSON.stringify(f.showIf)) + '"' : ''}><label>${esc(f.label)}</label>${f.type === 'select' ? `<select name="${f.name}">${f.options.map(o => `<option value="${esc(o[0])}" ${String(o[0]) === String(f.value) ? 'selected' : ''}>${esc(o[1])}</option>`).join('')}</select>` : `<input name="${f.name}" type="${f.type || 'text'}" value="${esc(f.value ?? '')}" ${f.step ? 'step="' + f.step + '"' : ''}>`}${f.hint ? `<div class="hint2">${esc(f.hint)}</div>` : ''}</div>`).join('');
  root.innerHTML = `<div class="back"><form class="modal"><h2>${esc(title)}</h2><div class="grid2">${html}</div><div id="mErr"></div><div class="mfoot"><button type="button" class="btn sec" id="mCancel">Avbryt</button><button class="btn">${okText}</button></div></form></div>`;
  const form = $('.modal', root);
  const vals = () => Object.fromEntries([...new FormData(form).entries()]);
  const upd = () => { const v = vals(); form.querySelectorAll('[data-showif]').forEach(d => { const c = JSON.parse(d.dataset.showif); d.style.display = Object.entries(c).every(([k, a]) => a.includes(v[k])) ? '' : 'none'; }); };
  form.addEventListener('input', upd); upd();
  $('#mCancel').onclick = () => root.innerHTML = '';
  form.onsubmit = async e => { e.preventDefault(); try { await onOk(vals()); root.innerHTML = ''; } catch (er) { $('#mErr').innerHTML = `<div class="errbox">${esc(er.message)}</div>`; } };
}
const num = v => v === '' || v == null ? null : Number(String(v).replace(',', '.'));
function infoModal(title, html, okText = 'Okej', extra = '') {
  const root = $('#modalRoot');
  root.innerHTML = `<div class="back"><div class="modal guide"><h2>${title}</h2>${html}<div class="mfoot">${extra}<button class="btn" id="imOk">${esc(okText)}</button></div></div></div>`;
  $('#imOk').onclick = () => root.innerHTML = '';
}
function paperModal(p) {
  const pl = p.snap.plan, an = (S.overview?.assets || []).find(a => a.id === p.asset_id);
  if (isSimple()) {
    const name = an?.name || p.asset_id, e = pl.entries[0].price;
    const lp = S.analysis && S.analysis.asset_id === p.asset_id ? S.analysis.leverage_plan : null;
    const levOpts = [['1', 'Ingen hävstång (x1)'], ...(lp ? lp.rows.filter(r => [2, 3, 5, 7, 10, 15].includes(r.lev)).map(r => [String(r.lev), `x${r.lev}${r.lev === lp.recommended ? ' ⭐ rekommenderad' : ''}${r.ok ? '' : ' ⚠ över dina regler'}`]) : [])];
    modal(`🧪 Öva: ${name}`, [
      { name: 'stake', label: 'Hur mycket låtsaspengar?', type: 'select', value: String(S.stake || 10000), options: [1000, 5000, 10000, 25000].map(v => [String(v), fmt(v, 0) + ' kr (låtsas)']) },
      { name: 'lev', label: 'Hävstång', type: 'select', value: String(lp && lp.recommended > 1 ? lp.recommended : 1), options: levOpts, hint: 'Hävstång förstorar både vinst och förlust. Din gräns (ändras i Avancerat → Risk) stoppar för hög nivå.' }],
      async v => {
        const lev = Number(v.lev), inst = lev > 1 ? { type: 'daily_leveraged', leverage: lev, direction: 1, name: `BULL ${name} x${lev}` } : null;
        await api('/api/paper/positions', { method: 'POST', body: { asset_id: p.asset_id, stake: num(v.stake), proposal_id: p.id, instrument: inst, order_type: 'limit', limit_price: e } });
        S.stake = num(v.stake); localStorage.setItem('cc.stake', S.stake); S.rightTab = 'pos'; renderRight(); loadAnalysis(true);
        setTimeout(() => infoModal('✅ Övningsaffär skapad', `<p>Låtsas – inga riktiga pengar.</p><ol><li>Köps i övningen när priset når <b>${fmt(e)}</b>.</li><li>Följ den under <b>Mina affärer</b>.</li><li>Stop <b>${fmt(pl.stop)}</b> = nödbroms. Mål <b>${fmt(pl.t1)}</b> = ta vinst.</li><li>Stäng själv med <b>Stäng virtuellt</b>.</li>${lev > 1 ? `<li>⚠ Med x${lev} blir 1 % i priset ca ${lev} % för dig – åt båda håll.</li>` : ''}</ol>`, 'Okej'), 50);
      }, 'Starta övningsaffär');
    return;
  }
  modal(`Paper-affär: ${an?.name || p.asset_id}`, [
    { name: 'stake', label: 'Insats (virtuellt, SEK)', type: 'number', value: 10000, hint: 'Allt är simulerat. Modellen drar spread, slippage och courtage (antaganden, se config.json).' },
    { name: 'itype', label: 'Instrument', type: 'select', value: 'plain', options: [['plain', 'Underliggande/ETF/aktie (ingen hävstång)'], ['daily_leveraged', 'Daglig hävstångsprodukt (BULL/BEAR xN)'], ['mini', 'Mini-future (finansieringsnivå + knock-out)']] },
    { name: 'lev', label: 'Hävstång', type: 'number', value: 5, showIf: { itype: ['daily_leveraged', 'mini'] }, hint: 'Daglig produkt: ombalanseras dagligen (kedjad avkastning), inte underliggande × hävstång.' },
    { name: 'dir', label: 'Riktning', type: 'select', value: '1', options: [['1', 'BULL/Long'], ['-1', 'BEAR/Short']], showIf: { itype: ['daily_leveraged', 'mini'] } },
    { name: 'fl', label: 'Finansieringsnivå (underliggande)', type: 'number', step: 'any', showIf: { itype: ['mini'] } },
    { name: 'ko', label: 'Knock-out-nivå (underliggande)', type: 'number', step: 'any', showIf: { itype: ['mini'] } },
    { name: 'ratio', label: 'Ratio (enheter per certifikat)', type: 'number', value: 1, step: 'any', showIf: { itype: ['mini'] } },
    { name: 'order', label: 'Ordertyp', type: 'select', value: 'limit', options: [['limit', 'Limit vid planens entry'], ['market', 'Marknad (aktuell kurs)']] },
    { name: 'limit', label: 'Limitpris (underliggande)', type: 'number', step: 'any', value: pl.entries[0].price.toFixed(2), showIf: { order: ['limit'] } },
  ], async v => {
    const inst = v.itype === 'plain' ? null : { type: v.itype, leverage: num(v.lev), direction: Number(v.dir), financing_level: num(v.fl), knockout_level: num(v.ko), ratio: num(v.ratio) || 1,
      name: `${v.dir === '-1' ? 'BEAR' : 'BULL'} ${an?.name || ''} x${v.lev}` };
    try { await api('/api/paper/positions', { method: 'POST', body: { asset_id: p.asset_id, stake: num(v.stake), proposal_id: p.id, instrument: inst, order_type: v.order, limit_price: v.order === 'limit' ? num(v.limit) : null } }); }
    catch (er) { if (/Regelbrott/.test(er.message) && confirm(er.message + '\n\nGenomför ändå? (loggas som regelbrott)')) { await api('/api/paper/positions', { method: 'POST', body: { asset_id: p.asset_id, stake: num(v.stake), proposal_id: p.id, instrument: inst, order_type: v.order, limit_price: v.order === 'limit' ? num(v.limit) : null, override: true } }); } else throw er; }
    S.rightTab = 'pos'; renderRight(); loadAnalysis(true);
  }, 'Öppna paper-affär');
}
function realModal({ proposal, pos, side }) {
  const asset = proposal?.asset_id || pos?.asset_id || S.assetId;
  const now = new Date(Date.now() - new Date().getTimezoneOffset() * 60000).toISOString().slice(0, 16);
  const ins = pos?.instrument;
  const f = [
    { name: 'side', label: 'Typ', type: 'select', value: side || 'buy', options: [['buy', 'Köp'], ['sell', 'Försäljning']] },
    { name: 'broker', label: 'Mäklare', value: pos?.broker || 'Avanza' },
    { name: 'iname', label: 'Instrumentets namn', value: ins?.name || '', hint: 't.ex. BULL GULD X15 AVA 12' },
    { name: 'ticker', label: 'Ticker', value: ins?.ticker || '' }, { name: 'isin', label: 'ISIN', value: ins?.isin || '' },
    { name: 'asset', label: 'Underliggande tillgång', type: 'select', value: asset, options: (S.overview?.assets || []).map(a => [a.id, a.name]) },
    { name: 'itype', label: 'Produkttyp', type: 'select', value: ins?.type || 'plain', options: [['plain', 'Vanlig (aktie/ETF/fond)'], ['daily_leveraged', 'Daglig hävstångsprodukt'], ['mini', 'Mini-future']] },
    { name: 'lev', label: 'Hävstång', type: 'number', value: ins?.leverage || 1, step: 'any' }, { name: 'dir', label: 'Riktning', type: 'select', value: String(ins?.direction || 1), options: [['1', 'BULL/Long'], ['-1', 'BEAR/Short']] },
    { name: 'fl', label: 'Finansieringsnivå (mini)', type: 'number', step: 'any', value: ins?.financing_level || '', showIf: { itype: ['mini'] } },
    { name: 'ko', label: 'Knock-out-nivå (mini)', type: 'number', step: 'any', value: ins?.knockout_level || '', showIf: { itype: ['mini'] } },
    { name: 'qty', label: 'Antal', type: 'number', step: 'any' }, { name: 'price', label: 'Faktiskt pris (SEK/st)', type: 'number', step: 'any' },
    { name: 'fees', label: 'Courtage & avgifter (SEK)', type: 'number', step: 'any', value: 0 }, { name: 'ts', label: 'Datum & tid', type: 'datetime-local', value: now },
    { name: 'psym', label: 'Yahoo-symbol för produktens kurs (valfri)', value: ins?.price_symbol || '', hint: 'Utan symbol följs produkten via manuellt angiven kurs. Saknas kurs visas ingen avkastning.' },
    { name: 'note', label: 'Notering' },
  ];
  modal(side === 'sell' ? 'Registrera försäljning (gjord manuellt)' : 'Registrera verklig affär (gjord manuellt hos mäklare)', f, async v => {
    const body = { side: v.side, asset_id: v.asset, qty: num(v.qty), price: num(v.price), fees: num(v.fees) || 0, broker: v.broker, instrument_id: pos?.instrument.id || null,
      instrument_name: v.iname || null, ticker: v.ticker || null, isin: v.isin || null, instrument_type: v.itype, direction: Number(v.dir), leverage: num(v.lev) || 1,
      financing_level: num(v.fl), knockout_level: num(v.ko), price_symbol: v.psym || null, proposal_id: proposal?.id || pos?.proposal_id || null, ts: Math.floor(new Date(v.ts).getTime() / 1000), note: v.note || '' };
    const rr = await api('/api/real/trades', { method: 'POST', body }); if ((rr.rule_warnings || []).length) alert('OBS – affären bryter mot dina regler:\n' + rr.rule_warnings.join('\n')); S.rightTab = 'pos'; renderRight(); loadAnalysis(true);
  }, 'Registrera');
}
function quoteModal(p) {
  modal('Ange produktkurs manuellt', [{ name: 'price', label: `Aktuell kurs för ${p.instrument.name}`, type: 'number', step: 'any' }],
    async v => { await api(`/api/instruments/${p.instrument.id}/quote`, { method: 'POST', body: { price: num(v.price) } }); renderRight(); }, 'Spara kurs');
}
async function acctModal() {
  const a = await api('/api/paper/account');
  modal('Virtuellt investeringskapital', [{ name: 'capital', label: 'Kapital (SEK, simulerat)', type: 'number', value: a.capital }],
    async v => { await api('/api/paper/account', { method: 'POST', body: { capital: num(v.capital) } }); renderRight(); });
}
$('#addAsset').onclick = () => modal('Lägg till tillgång', [
  { name: 'id', label: 'Id (a–z, 0–9, bindestreck)', hint: 't.ex. platina' }, { name: 'name', label: 'Namn' }, { name: 'group', label: 'Grupp', value: 'Övrigt' },
  { name: 'yahoo', label: 'Yahoo-symbol', hint: 'Verifieras mot datakällan innan den läggs till' }, { name: 'stooq', label: 'Stooq-symbol (reserv, valfri)' }],
  async v => { await api('/api/assets', { method: 'POST', body: { id: v.id, name: v.name, group: v.group, yahoo: v.yahoo || null, stooq: v.stooq || null } }); await pollOverview(); selectAsset(v.id); }, 'Lägg till');

/* --------------------------------------------------------------- chat */
const CHIPS = ['Varför är {a} intressant just nu?', 'Vilken tillgång har bäst risk/reward?', 'Vad väntar du på innan du bekräftar en entry?', 'Har Nasdaq 100 en starkare trend än Guld?', 'När ska vi ta hem vinsten?', 'Vad skulle få dig att ändra analysen?'];
let moreChips = false;
function renderChatChips() {
  const n = (S.overview?.assets.find(a => a.id === S.assetId)?.name) || 'tillgången';
  const BEG = ['Förklara det jag ser', 'Vad ska jag göra nu?', 'Vad betyder stop-loss?', 'Vad är hävstång?'];
  $('#chatChips').innerHTML = '<div class="lab">Ny här? Börja med dessa</div><div class="beg" style="display:contents">' + BEG.map(c => `<button>${esc(c)}</button>`).join('') + '</div>' +
    (moreChips ? '<div class="lab">Fler frågor</div>' + CHIPS.map(c => `<button>${esc(c.replace('{a}', n))}</button>`).join('') : '') +
    `<button class="more" id="moreChips">${moreChips ? 'Visa färre' : 'Fler frågor ▾'}</button>`;
  $('#chatChips').querySelectorAll('button:not(.more)').forEach(b => b.onclick = () => { $('#chatInput').value = b.textContent; $('#chatForm').requestSubmit(); });
  $('#moreChips').onclick = () => { moreChips = !moreChips; renderChatChips(); };
}
function addMsg(role, text, meta, refs) {
  const d = document.createElement('div'); d.className = 'msg ' + (role === 'user' ? 'user' : 'ai');
  d.innerHTML = esc(text).replace(/\[\[([a-z0-9_]+)\]\]/g, (m, id) => `<span class="ref" data-ref="${id}">${esc(id.replace(/_/g, ' '))}</span>`) + (meta ? `<span class="meta">${esc(meta)}</span>` : '');
  d.querySelectorAll('.ref').forEach(r => r.onclick = () => highlight([r.dataset.ref]));
  $('#chatLog').appendChild(d); $('#chatLog').scrollTop = 1e9;
  if (refs && refs.length) highlight(refs);
}
$('#chatForm').onsubmit = async e => {
  e.preventDefault(); const q = $('#chatInput').value.trim(); if (!q) return; $('#chatInput').value = ''; if (!$('#chatPanel').classList.contains('open')) { localStorage.setItem('cc.chatopen', '1'); applyChat(); }
  addMsg('user', q);
  try { const r = await api('/api/chat', { method: 'POST', body: { question: q, asset_id: S.assetId } }); addMsg('ai', r.text, r.note, r.refs); }
  catch (er) { addMsg('ai', 'Fel: ' + er.message); }
};

/* ------------------------------------------------------------ wiring */
function syncDetailTabs() { document.querySelectorAll('#detailTabs button').forEach(b => b.classList.toggle('on', b.dataset.t === S.detailTab)); renderDetail(); }
document.querySelectorAll('#detailTabs button').forEach(b => b.onclick = () => { S.detailTab = b.dataset.t; syncDetailTabs(); });
document.querySelectorAll('#rightTabs button').forEach(b => b.onclick = () => { S.rightTab = b.dataset.t; renderRight(); });
document.querySelectorAll('#layers input').forEach(i => i.onchange = () => { S.layers[i.dataset.layer] = i.checked; renderDrawings(); lastSig = ''; });
$('#bell').onclick = () => gotoPage('events');

$('#assetSearch').oninput = e => { S.q = e.target.value.trim(); renderAssets(); };
document.querySelectorAll('#viewSeg button').forEach(b => { b.classList.toggle('on', b.dataset.v === S.view); b.onclick = () => { S.view = b.dataset.v; localStorage.setItem('cc.view', S.view); document.querySelectorAll('#viewSeg button').forEach(x => x.classList.toggle('on', x === b)); renderAssets(); }; });

document.querySelectorAll('#clsSeg button').forEach(b => b.onclick = () => { S.cls = b.dataset.c; localStorage.setItem('cc.cls', S.cls); renderAssets(); });
$('#showClosed').checked = S.closed; $('#showClosed').onchange = e => { S.closed = e.target.checked; localStorage.setItem('cc.closed', S.closed ? '1' : '0'); renderAssets(); };
$('#showInactive').checked = S.inactive; $('#showInactive').onchange = e => { S.inactive = e.target.checked; localStorage.setItem('cc.inactive', S.inactive ? '1' : '0'); renderAssets(); };
/* AI-chatten: flytande knapp till höger – öppnas/stängs som en panel */
function applyChat() {
  const open = localStorage.getItem('cc.chatopen') === '1', wide = localStorage.getItem('cc.chatwide') === '1';
  $('#chatPanel').classList.toggle('open', open); $('#chatPanel').classList.toggle('wide', wide); $('#chatFab').classList.toggle('hide', open);
  $('#chatBig').textContent = wide ? '⤡' : '⤢';
  if (open) setTimeout(() => { $('#chatLog').scrollTop = 1e9; $('#chatInput').focus(); }, 50);
}
$('#chatFab').onclick = () => { localStorage.setItem('cc.chatopen', '1'); applyChat(); };
$('#chatMin').onclick = () => { localStorage.setItem('cc.chatopen', '0'); applyChat(); };
$('#chatBig').onclick = () => { localStorage.setItem('cc.chatwide', localStorage.getItem('cc.chatwide') === '1' ? '0' : '1'); applyChat(); };
document.addEventListener('keydown', e => { if (e.key === 'Escape' && $('#chatPanel').classList.contains('open') && document.activeElement === $('#chatInput')) $('#chatMin').onclick(); });
applyChat();
$('#helpBtn').onclick = openGuide;

/* ------------------------------------------------------------ Lärlabb: alla hävstångsnivåer × alla hålltider */
S.lab = { combo: localStorage.getItem('cc.lab.combo') || 'aktier|bb_studs', stop: localStorage.getItem('cc.lab.stop') ?? '', metric: localStorage.getItem('cc.lab.metric') || 'growth' };
const LABN = { 'aktier|bb_studs': 'Aktier – Bollinger-studs', 'index|bb_studs': 'Index – Bollinger-studs', 'index|manadsskifte': 'Index – månadsskifte', 'råvaror|slump': 'Råvaror – slumpat köp', 'aktier|slump': 'Aktier – slumpat köp (jämförelse)', 'index|slump': 'Index – slumpat köp (jämförelse)' };
const LABM = { growth: 'Tillväxt', kr_mean: 'Snitt kr', win: 'Vinstandel', wiped: 'Sprängda', p5: 'Sämsta 5 %' };

S.mc = { key: localStorage.getItem('cc.mc.key') || 'aktier|bb_studs', lev: Number(localStorage.getItem('cc.mc.lev')) || 3, frac: Number(localStorage.getItem('cc.mc.frac')) || 0.2, n: Number(localStorage.getItem('cc.mc.n')) || 30 };
async function renderMC() {
  const box = document.getElementById('mcBox'); if (!box) return; const Z = S.mc;
  let r; try { r = await api(`/api/montecarlo?key=${encodeURIComponent(Z.key)}&lev=${Z.lev}&frac=${Z.frac}&n=${Z.n}`); } catch (e) { box.innerHTML = ''; return; }
  const keys = [...new Set(r.options.map(o => o.key.split('|').slice(0, 2).join('|')))];
  const sg = (key, opts, f) => `<div class="seg small">${opts.map(v => `<button data-mk="${key}" data-v="${esc(v)}" class="${String(Z[key]) === String(v) ? 'on' : ''}">${f(v)}</button>`).join('')}</div>`;
  const P = x => (x >= 0 ? '+' : '−') + fmt(Math.abs(x * 100), 0) + ' %', p0 = x => fmt(x * 100, 1) + ' %';
  const row = (n, a, b, fm) => `<tr><td>${n}</td><td class="r">${fm(a)}</td><td class="r">${fm(b)}</td></tr>`;
  box.innerHTML = `<div class="panel" style="margin-top:18px"><div class="ptitle">🎲 Monte Carlo – ett år i 10 000 simulerade versioner</div>
    <div class="hist-ctl" style="margin:8px 0"><label>Strategi</label>${sg('key', keys, v => esc(LABN[v] || v))}<label>Hävstång</label>${sg('lev', [1, 2, 3, 5, 10], v => 'x' + v)}<label>Del av kapitalet per affär</label>${sg('frac', [0.05, 0.1, 0.2, 0.33], v => Math.round(v * 100) + ' %')}<label>Affärer per år</label>${sg('n', [10, 20, 30, 60], v => v)}</div>
    <table><tr><th></th><th class="r">Slumpad ordning</th><th class="r">Månadsblock (realistiskare)</th></tr>
    ${row('Typiskt år (median)', r.iid.median, r.block.median, P)}${row('Dåligt år (5:e percentilen)', r.iid.p5, r.block.p5, P)}${row('Bra år (95:e percentilen)', r.iid.p95, r.block.p95, P)}
    ${row('Andel förlustår', r.iid.loss_years, r.block.loss_years, p0)}${row('Typisk största nedgång', r.iid.dd_median, r.block.dd_median, P)}${row('Dålig största nedgång (95 %)', r.iid.dd_p95, r.block.dd_p95, P)}${row('Risk att tappa hälften av kapitalet', r.iid.lose_half, r.block.lose_half, p0)}${row('Risk att tappa 90 %', r.iid.ruin, r.block.ruin, p0)}</table>
    <div class="small mut" style="margin-top:8px">${r.trades_in_sample} historiska affärer bakom. <b>Månadsblock</b> drar hela månader åt gången, eftersom affärer i samma månad hänger ihop – det ger mer verklighetstrogen risk än ren slump. ${esc(r.note || '')}</div></div>`;
  box.querySelectorAll('[data-mk]').forEach(b => b.onclick = () => { const k = b.dataset.mk; Z[k] = k === 'key' ? b.dataset.v : Number(b.dataset.v); localStorage.setItem('cc.mc.' + k, Z[k]); renderMC(); });
}
async function renderLab() {
  const el = $('#home'), Z = S.lab; let t;
  try { t = await api('/api/leverlab'); } catch (e) { el.innerHTML = `<div class="pagewrap"><h2>🔬 Lärlabb</h2><div class="errbox">${esc(e.message)}</div></div>`; return; }
  if (S.page !== 'lab') return;
  const C = t.cells, combos = Object.keys(LABN).filter(k => Object.keys(C).some(c => c.startsWith(k + '|')));
  if (!combos.includes(Z.combo)) Z.combo = combos[0];
  const cell = (L, H) => C[`${Z.combo}|${L}|${H}|${Z.stop}`];
  const val = c => c ? ({ growth: c.growth * 100, kr_mean: c.kr_mean, win: c.win * 100, wiped: c.wiped * 100, p5: c.p5 * 100 })[Z.metric] : null;
  const fm = v => v == null ? '–' : Z.metric === 'kr_mean' ? (v >= 0 ? '+' : '−') + fmt(Math.abs(v), 0) : Z.metric === 'win' || Z.metric === 'wiped' ? fmt(v, 1) + ' %' : (v >= 0 ? '+' : '') + fmt(v, 2) + ' %';
  const colr = v => { if (v == null) return ''; if (Z.metric === 'wiped') return `background:rgba(255,92,108,${Math.min(.75, v / 12)})`;
    const ref = Z.metric === 'win' ? v - 50 : v, sc = Z.metric === 'kr_mean' ? 400 : Z.metric === 'p5' ? 40 : Z.metric === 'win' ? 10 : 1.2, a = Math.min(.7, Math.abs(ref) / sc * .7);
    return Z.metric === 'p5' ? `background:rgba(255,92,108,${Math.min(.7, Math.abs(v) / 100)})` : ref >= 0 ? `background:rgba(46,204,143,${a})` : `background:rgba(255,92,108,${a})`; };
  let best = null; for (const L of t.levs) for (const H of t.holds) { const c = cell(L, H); if (c && (!best || c.growth > best.c.growth)) best = { L, H, c }; }
  const row = L => `<tr><th>x${L}</th>${t.holds.map(H => { const v = val(cell(L, H)); return `<td style="${colr(v)}" title="${esc((cell(L, H) ? cell(L, H).n + ' affärer · snitt ' + pct(cell(L, H).mean * 100) + ' · median ' + pct(cell(L, H).median * 100) : ''))}">${fm(v)}</td>`; }).join('')}</tr>`;
  const sel = (key, opts, f) => `<div class="seg small">${opts.map(([v, l]) => `<button data-lk="${key}" data-v="${esc(v)}" class="${String(Z[key]) === String(v) ? 'on' : ''}">${l}</button>`).join('')}</div>`;
  el.innerHTML = `<div class="pagewrap"><h2>🔬 Lärlabb</h2><div class="sub">Samma insats på varje köptillfälle. Alla hävstångsnivåer mot alla hålltider – för att se vad som faktiskt är lönsamt och vad som sprängs.</div>
    <div class="hist-ctl" style="margin:12px 0"><label>Marknad</label>${sel('combo', combos.map(k => [k, LABN[k]]))}<label>Mått</label>${sel('metric', Object.entries(LABM))}<label>Stop</label>${sel('stop', [['', 'Ingen (bara tid)'], ['2', 'Stop 2 ATR']])}</div>
    <div class="panel"><table class="labtbl"><tr><th>Hävstång \ Håll</th>${t.holds.map(H => `<th>${H} d</th>`).join('')}</tr>${t.levs.map(row).join('')}</table></div>
    ${best ? `<div class="idea"><div><span>Bäst tillväxt här</span>x${best.L} med ${best.H} dagars håll: ${pct(best.c.growth * 100)} per affär · snitt ${best.c.kr_mean >= 0 ? '+' : '−'}${fmt(Math.abs(best.c.kr_mean), 0)} kr på 5 000 kr · vinstandel ${fmt(best.c.win * 100, 0)} %</div><div><span>Så läser du det</span><b>Tillväxt</b> är det som händer med ditt kapital när du upprepar samma insats: en enda förlust på −100 % väger tungt. Positivt snitt i kronor men negativ tillväxt = du går back i längden.</div></div>` : ''}
    <div class="warnbox">⚠ ${esc(t.note)}</div><div id="mcBox"></div></div>`;
  renderMC();
  el.querySelectorAll('[data-lk]').forEach(b => b.onclick = () => { Z[b.dataset.lk] = b.dataset.v; localStorage.setItem('cc.lab.' + b.dataset.lk, Z[b.dataset.lk]); renderLab(); });
}
const CLASSP = ['råvaror', 'index', 'aktier'];
function gotoPage(p) {
  if (p === 'chart') { showHome(false); return; }
  S.page = p; localStorage.setItem('cc.page', p); showHome(true);
  $('#home').innerHTML = '<div class="pagewrap"><div class="skel"></div><div class="skel"></div><div class="skel"></div></div>'; $('#home').scrollTop = 0; renderPage();
}
function renderPage() {
  const el = $('#home'), p = S.page;
  const wrap = t => { el.innerHTML = `<div class="pagewrap"><h2>${t}</h2><div id="pgBody"></div></div>`; return $('#pgBody'); };
  if (p === 'home') return renderHome();
  if (p === 'hist') return renderHistory();
  if (p === 'lab') return renderLab();
  if (CLASSP.includes(p)) return renderClassPage(p);
  const m = { fwd: ['🧪 Framåttest', renderForward], events: ['🔔 Notiser', renderEvents], research: ['🔬 Bevis', async b => { for (const f of [renderResearch, renderCalib, renderIntraday]) { try { await f(b); } catch (e) { b.insertAdjacentHTML('beforeend', `<div class="errbox">${esc(e.message)}</div>`); } } }], learn: ['🎓 Lär dig', renderLearn] }[p];
  if (!m) return renderHome();
  const b = wrap(m[0]); Promise.resolve(m[1](b)).catch(e => { b.innerHTML = `<div class="errbox">${esc(e.message)}</div>`; });
}
function renderClassPage(cls) {
  const el = $('#home'), names = { 'råvaror': 'Råvaror', index: 'Index', aktier: 'Aktier' };
  if (!S.scan) { el.innerHTML = `<h2>${names[cls]}</h2><div class="skel"></div>`; return; }
  const live = Object.fromEntries((S.overview?.assets || []).map(a => [a.id, a]));
  const all = S.scan.items.filter(i => i.cls === cls).map(i => ({ ...i, ...(live[i.id] ? { price: live[i.id].price, change_pct: live[i.id].change_pct } : {}) }));
  const on = all.filter(i => i.market_open === true), off = all.length - on.length;
  const rank = i => (i.signal?.kind === 'buy' ? 0 : ['watch', 'blocked'].includes(i.signal?.kind) ? 1 : 2);
  on.sort((a, b) => rank(a) - rank(b) || (b.heat || 0) - (a.heat || 0));
  const buys = on.filter(i => i.signal?.kind === 'buy').length;
  el.innerHTML = `<div class="pagewrap"><h2>${names[cls]}</h2><div class="sub">${on.length} öppna just nu${buys ? ` · <b class="up">${buys} köpläge${buys > 1 ? 'n' : ''}</b>` : ''}${off ? ` · ${off} stängda är dolda och dyker upp när marknaden öppnar` : ''}</div>
    <div class="clsgrid">${on.map(i => assetRow(i, true)).join('') || '<div class="mut">Inga marknader är öppna just nu.</div>'}</div></div>`;
  el.querySelectorAll('.asset').forEach(e => e.onclick = () => selectAsset(e.dataset.id));
}
document.querySelectorAll('#pages button').forEach(b => b.onclick = () => gotoPage(b.dataset.p));
$('#layBtn').onclick = e => { e.stopPropagation(); $('#layers').hidden = !$('#layers').hidden; };
document.addEventListener('click', e => { if (!e.target.closest('.lay-wrap')) $('#layers').hidden = true; });
$('#modeBtn').onclick = () => { localStorage.setItem('cc.mode', (localStorage.getItem('cc.mode') || 'simple') === 'simple' ? 'adv' : 'simple'); applyMode(); renderRight(); renderDetail(); };

(async function boot() {
  initChart(); renderTfs(); await loadGlossary(); applyMode(); showWelcome();
  await pollOverview();
  if (!S.overview?.assets.find(a => a.id === S.assetId)) S.assetId = S.overview?.assets[0]?.id;
  renderAssets(); renderChatChips();
  try { const hist = await api('/api/chat/history'); hist.forEach(m => addMsg(m.role === 'user' ? 'user' : 'ai', m.content, m.role === 'user' ? '' : (m.mode || '')));
    if (!hist.length) addMsg('ai', 'Hej! 👋 Fråga mig vad som helst om det du ser. Tryck på en fråga nedan eller skriv egen.'); } catch (e) { }
  if (S.assetId) { await loadBars(); await loadAnalysis(); }
  renderRight();
  if (isSimple()) { const sp = localStorage.getItem('cc.page'); S.page = ['home', 'hist', 'lab', ...CLASSP].includes(sp) ? sp : 'home'; showHome(true); renderPage(); }
  else showHome(false);
  setInterval(() => { if (S.home && S.page === 'home') renderHome(); }, 60000);
  pollScanner(); setInterval(pollOverview, 15000); setInterval(pollScanner, 30000);
  setInterval(() => { if (S.assetId) loadBars(false, true); }, 10000);
  setInterval(() => { if (S.assetId) loadAnalysis(); }, 60000);
  setInterval(() => { if (S.rightTab !== 'stats' || true) renderRight(); }, 30000);
})();
