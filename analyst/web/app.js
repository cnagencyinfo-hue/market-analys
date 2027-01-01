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
S.cls = ['råvaror', 'index', 'aktier'].includes(localStorage.getItem('cc.cls')) ? localStorage.getItem('cc.cls') : 'aktier'; S.inactive = localStorage.getItem('cc.inactive') === '1'; S.closed = localStorage.getItem('cc.closed') === '1'; S.goal = Number(localStorage.getItem('cc.goal')) || 0; S.lev = {};
const CACHE = {};   // senaste analys + staplar per tillgång: byte mellan tillgångar visas direkt, uppdateras i bakgrunden
const G = { chart: null, candle: null, vol: null, lines: new Map(), series: [], zones: [], lastBarTime: null, futureTimes: [], cone: null, hi: null };

const EMOJI = /[\u{1F000}-\u{1FAFF}\u26A0\u26D4\u2705\u2714\u2B50\u2696\u23F1\u23F3\u26AA\u2699\uFE0F]/gu;
async function api(path, opt = {}) {
  let r;
  try {
    r = await fetch(path, { method: opt.method || 'GET', headers: { 'X-Requested-With': 'cc', 'Content-Type': 'application/json' },
      body: opt.body ? JSON.stringify(opt.body) : undefined, credentials: 'same-origin' });
  } catch (e) { throw new Error('Kunde inte nå servern. Kontrollera uppkopplingen och försök igen.'); }
  if (!r.ok) {
    let m = r.statusText;
    try { m = (await r.json()).detail || m; } catch (e) { }
    if (Array.isArray(m)) {
      const FN = { qty: 'antal', price: 'pris', fees: 'courtage', stake: 'insats', capital: 'kapital', note: 'anteckning', name: 'namn' };
      m = 'Ogiltig inmatning: ' + m.map(x => { const f = (x.loc || []).slice(1).join('.'); return FN[f] || f || x.msg; }).join(', ');
    }
    if (r.status === 400 && typeof m === 'string' && m.includes('dubbeltryck') && opt.body && !opt.body.allow_duplicate && path === '/api/real/trades' && confirm('Exakt samma affär (antal, pris och tid) är redan registrerad. Har du verkligen gjort två lika affärer (t.ex. två delfyllningar)? Tryck OK för att registrera den ändå.'))
      return api(path, { ...opt, body: { ...opt.body, allow_duplicate: true } });
    if (r.status === 401) m = 'Du är inte inloggad. Öppna adressen med ?token=… igen.';
    throw new Error(typeof m === 'string' ? m : JSON.stringify(m));
  }
  return JSON.parse((await r.text()).replace(EMOJI, ''));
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
    for (const e of G.events) { const x = ts.timeToCoordinate(Math.floor(e.ts)); if (x == null) continue; ctx.beginPath(); ctx.moveTo(x, 0); ctx.lineTo(x, h); ctx.stroke(); ctx.save(); ctx.translate(x - 4, 70); ctx.rotate(-Math.PI / 2); ctx.fillText(' ' + e.name + (e.verified ? '' : ' (uppsk.)'), 0, 0); ctx.restore(); }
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
    showMsg(null);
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
  S.assetId = id; localStorage.setItem('cc.asset', id); S.stake3 = null;
  clearTimeout(S.pend);
  S.analysis = null; S.bars = null; G._key = null; clearDrawings(); G.candle.setData([]); G.vol.setData([]);   // rensa allt tidigare asset
  const cached = CACHE[id];
  if (cached && cached.analysis && cached.analysis.asset_id === id) { S.analysis = cached.analysis; renderDetail(); }   // visa direkt, uppdatera sedan
  else $('#detailBody').innerHTML = '<div class="mut">Laddar analys…</div>';
  renderAssets(); renderHead(); renderChatChips();
  loadBars().then(() => loadAnalysis());
}
function setTf(tf) { S.tf = tf; localStorage.setItem('cc.tf', tf); G._key = null; renderTfs(); loadBars().then(renderDrawings); }


/* ------------------------------------------------------- nybörjarhjälp */
S.gl = null;
async function loadGlossary() { try { S.gl = await api('/api/glossary'); } catch (e) { S.gl = { terms: {}, status: {} }; } }
function term(label, key) { const t = S.gl && S.gl.terms && S.gl.terms[key]; return t ? `<span class="term" data-tip="${esc(t.text)}">${label}</span>` : label; }
const HIST = {};
function riskLevel(a) {
  const p = a.plan, e = p.entries[0].price, risk = Math.abs((p.stop / e - 1) * 100);
  return risk < 3 ? { lvl: 'Låg', cls: 'lo' } : risk < 6 ? { lvl: 'Medel', cls: 'mid' } : { lvl: 'Hög', cls: 'hi' };
}
function detailSummary(a, el) {
  const blocked = (a.new_blocked || []).length > 0, active = ['MÖJLIG ENTRY', 'BEVAKA'].includes(a.status) && !blocked && a.plan;
  const head = (S.gl && S.gl.status && S.gl.status[a.status] || {}).head || a.status;
  const trend = a.uptrend ? 'Trend upp' : a.downtrend ? 'Trend ned' : 'Trend blandad';
  let h = `<div class="d-top"><span class="verdict">${esc(head)}</span><span class="chip2">${trend}</span>${active ? `<span class="rl ${riskLevel(a).cls}">Risk ${riskLevel(a).lvl.toLowerCase()}</span>` : ''}</div>`;
  if (blocked) h += `<div class="blk">${esc(String(a.new_blocked[0]).split('. ')[0])}.</div>`;
  else if (active) { const p = a.plan, e = p.entries[0].price, dn = (p.stop / e - 1) * 100, up = (p.t1 / e - 1) * 100, watch = a.status === 'BEVAKA';
    if (watch) h += `<div class="small mut" style="margin:4px 0">Ingen köpsignal än – gör inget. Nivåerna nedan är bara vad som skulle gälla om signalen kommer.</div>`;
    h += `<div class="d-plan"><div><span>${watch ? 'Nivå om köp' : 'Köp runt'}</span><b>${fmt(e)}</b></div><div><span>Stop</span><b class="dn">${fmt(p.stop)}</b><em>${pct(dn)}</em></div><div><span>Mål</span><b class="up">${fmt(p.t1)}</b><em>${pct(up)}</em></div><div><span>Horisont</span><b>${esc(p.horizon)}</b></div></div>`; }
  h += `<div class="idea"><div><span>Tanken</span>${esc(a.reasons[0] ? a.reasons[0][2] : 'Inga starka skäl just nu.')}</div><div><span>Risken</span>${esc(a.against[0] || '–')}</div></div>`;
  el.innerHTML = `<div class="dsum">${h}</div>`;
}
function dayMoves(id) {
  const c = S.overview?.assets.find(x => x.id === id)?.change_pct; if (c == null) return '';
  return `<div class="daymv"><span class="lbl">Beräknad dagsrörelse i produkten idag (underliggande ${pct(c)})</span>${[2, 3, 4, 5, 8, 10, 12, 15, 20].map(l => `<span class="dm ${c * l >= 0 ? 'up' : 'dn'}">x${l} ${pct(c * l)}</span>`).join('')}</div>`;
}
function bullBlock(b, compact) {
  if (!b || !b.lev || b.lev <= 1) return '';
  const sb = b.sell_by || {}, warn = b.intraday_only;
  const head = `<div class="bullhd"><b>BULL-experten</b><span class="mut small">x${b.lev} · certifikatet handlas ${esc(b.window[0])}–${esc(b.window[1])}</span></div>`;
  const verdict = `<div class="${warn ? 'blk' : 'planline'}">${esc(b.verdict)}</div>`;
  if (compact) return `<div class="bullbox">${verdict}${sb.open_now ? `<div class="small mut">Sälj senast ${esc(sb.sell_by)} om du inte ska hålla över natten${sb.weekend ? ` – sedan låst i ${fmt(sb.locked_hours, 0)} h (${esc(sb.weekend_reason)})` : ''}.</div>` : ''}</div>`;
  const pts = (b.points || []).map(t => `<li>${esc(t)}</li>`).join('');
  const isin = `<div class="row small"><input id="bullIsin" placeholder="ISIN, t.ex. GB00BVZV9K78" maxlength="12" style="width:170px"><button class="btn sec small" id="bullIsinBtn">Läs produktens nivåer</button><span id="bullIsinOut" class="mut"></span></div>`;
  return `<div class="bullbox">${head}${verdict}<ul class="bullpts">${pts}</ul>${isin}<div class="small mut">${b.reset_estimated ? 'Återställningsnivån är uppskattad – läs produktens egen (ISIN ovan). ' : ''}Modell, inte facit: produktens sida hos Avanza/Morgan Stanley gäller.</div></div>`;
}
function bindBullIsin(el, id) {
  const btn = el.querySelector('#bullIsinBtn'); if (!btn) return;
  btn.onclick = async () => { const out = el.querySelector('#bullIsinOut'), v = (el.querySelector('#bullIsin').value || '').trim().toUpperCase();
    out.textContent = 'läser…';
    try { const r = await api(`/api/bull/product/${encodeURIComponent(v)}?asset=${encodeURIComponent(id)}`);
      if (!r.ok) { out.textContent = r.note || 'kunde inte läsa'; return; }
      out.innerHTML = `${esc(r.name || v)}: finansiering ${fmt(r.financing_level)}, återställning ${r.reset_level ? fmt(r.reset_level) : '–'}${r.to_reset_pct != null ? ` (${fmt(r.to_reset_pct, 1)} % från kursen)` : ''}${r.effective_leverage ? `, effektiv hävstång x${fmt(r.effective_leverage, 1)}` : ''}${r.called ? ' · <b class="dn">UPPSAGD av utställaren</b>' : ''}${r.reset_hit ? ' · <b class="dn">kursen är under återställningsnivån</b>' : ''}`;
    } catch (e) { out.textContent = e.message; } };
}
async function detailPlan(a, el) {
  const id = a.asset_id;
  if (!a.leverage_plan) { el.innerHTML = '<div class="mut">Ingen plan just nu.</div>'; return; }
  let p; try { p = await api(`/api/asset/${id}/playbook${S.lev[id] ? '?lev=' + S.lev[id] : ''}`); } catch (e) { el.innerHTML = `<div class="mut">${esc(e.message)}</div>`; return; }
  if (S.assetId !== id || S.detailTab !== 'lev') return;
  const z = p.sizing, stake = S.stake3 || z.stake, gain = stake * p.t1_product_pct / 100, loss = stake * p.stop_product_pct / 100;
  const nm = (S.overview?.assets.find(x => x.id === id) || {}).name || id;
  el.innerHTML = `<div class="dsum"><div class="d-top"><b>BULL ${esc(nm.split(' ')[0].toUpperCase())} X${p.lev}</b><span class="mut">${esc(p.strategy)}</span></div>
    <div class="tc-row"><span class="lbl">Hävstång</span>${p.levs.filter(r => [1, 2, 3, 5, 10].includes(r.lev)).map(r => `<button class="levbtn ${r.lev === p.lev ? 'on' : ''} ${r.ok ? '' : 'off'}" data-l="${r.lev}">x${r.lev}</button>`).join('')}
      <span class="lbl" style="margin-left:14px">Insats</span>${[1000, 2500, 5000, 10000].map(v => `<button class="levbtn ${v === stake ? 'on' : ''}" data-st="${v}">${fmt(v, 0)}</button>`).join('')}${S.stake3 ? '' : `<span class="mut small">förslag ${fmt(z.stake, 0)} kr</span>`}</div>
    <div class="d-plan"><div><span>Förlust vid stop</span><b class="dn">−${fmt(loss, 0)} kr</b><em>${fmt(p.stop)}</em></div><div><span>Vinst vid mål</span><b class="up">+${fmt(gain, 0)} kr</b><em>${fmt(p.t1)}</em></div><div><span>Förväntad tid</span><b>${p.timing ? 'ca ' + fmt(p.timing.median, 0) + ' dagar' : '–'}</b></div><div><span>Ge upp efter</span><b>${p.hold_days} dagar</b></div></div>
    <div class="row"><button class="btn sec small" id="tmBtn">Time Machine: spela upp affären 10 000 gånger</button></div>
    ${bullBlock(p.bull)}
    ${trackBlock(p)}
    ${dayMoves(id)}
    ${a.status === 'BEVAKA' ? `<div class="blk">Ingen köpsignal än – vänta. Siffrorna visar bara hur det skulle se ut om signalen kommer.</div>` : ''}
    ${loss > z.risk_kr * 1.01 + 1 ? `<div class="blk">Med ${fmt(stake, 0)} kr förlorar du ${fmt(loss, 0)} kr vid stop – mer än de ${fmt(z.risk_kr, 0)} kr som passar din risknivå.</div>` : ''}
    ${!p.ok_rules ? `<div class="blk">x${p.lev} bryter mot dina riskregler: ${esc((p.reasons || []).join('; '))}</div>` : ''}</div>`;
  el.querySelectorAll('[data-l]').forEach(b => b.onclick = () => { S.lev[id] = Number(b.dataset.l); detailPlan(a, el); });
  bindBullIsin(el, id);
  $('#tmBtn').onclick = () => timeMachineModal(id, nm);
  el.querySelectorAll('[data-st]').forEach(b => b.onclick = () => { S.stake3 = Number(b.dataset.st); detailPlan(a, el); });
}
function applyMode() {
  document.body.classList.add('simple');
  if (!['1d', '1wk'].includes(S.tf)) { S.tf = '1d'; localStorage.setItem('cc.tf', '1d'); G._key = null; if (S.assetId) loadBars(); }
  renderTfs(); if (S.analysis) renderDrawings();
  if (!DGROUPS[S.detailTab]) { S.detailTab = 'analysis'; syncDetailTabs(); }
}
const isSimple = () => true;
function showWelcome() { const w = $('#welcome'); if (w) w.style.display = 'none'; }
function showHome(on) { document.querySelectorAll('#pages button').forEach(b => { b.classList.toggle('on', on ? b.dataset.p === S.page : b.dataset.p === 'chart'); if (b.classList.contains('on') && b.scrollIntoView) b.scrollIntoView({ block: 'nearest', inline: 'center' }); });
  S.home = on; $('#center').classList.toggle('homeon', on); $('#home').style.display = on ? '' : 'none'; if (!on) window.dispatchEvent(new Event('resize')); }

async function renderBuyBlock() {
  const box = document.getElementById('buyBlock'); if (!box) return;
  const det = box.closest('details'); if (det && !det.open) return;                       // tunga planer räknas först när du öppnar rutan
  const seq = S.buySeq = (S.buySeq || 0) + 1;
  const allBuys = (S.scan?.items || []).filter(i => i.signal && i.signal.kind === 'buy').slice(0, 12);
  const owned = new Set((await api('/api/positions?mode=real&state=open').catch(() => [])).map(x => x.asset_id));
  let buys = allBuys.filter(i => !owned.has(i.id));
  if (seq !== S.buySeq) return;
  if (!buys.length) { box.innerHTML = ''; return; }
  const ven = await api('/api/venue').catch(() => null);
  const qd = await api('/api/buy/queue?ids=' + buys.map(x => x.id).join(',')).catch(() => []), Q = Object.fromEntries(qd.map(q => [q.asset_id, q])), order = qd.map(q => q.asset_id);
  buys.sort((a, b) => order.indexOf(a.id) - order.indexOf(b.id));
  { let held = 0; buys = buys.filter(i => !(Q[i.id] && !Q[i.id].allowed) || ++held <= 2); }
  const cards = await Promise.all(buys.map(async i => { try { const L = S.lev[i.id], p = await api(`/api/asset/${i.id}/playbook${L ? '?lev=' + L : ''}`);
    const z = p.sizing, stake = z.stake, gain = stake * p.t1_product_pct / 100, loss = stake * p.stop_product_pct / 100;
    const v = z.vol ? `<div class="small mut">Volatilitet ${z.vol.ratio > 1.25 ? 'hög, lägre hävstång' : z.vol.ratio < 0.75 ? 'låg' : 'normal'}</div>` : '';
    return `<div class="buycard ${Q[i.id] && !Q[i.id].allowed ? 'held' : ''}"><div class="bc-top"><span class="bc-tag">${Q[i.id] && !Q[i.id].allowed ? 'VÄNTA' : 'KÖPLÄGE'}</span><b>${esc(i.name)}</b><span class="mut small">${esc(p.strategy)}</span></div>
      <div class="bc-prod">Din plan (övning): <b>BULL ${esc(i.name.split(' ')[0].toUpperCase())} X${p.lev}</b>, insats <b>${fmt(stake, 0)} kr</b></div>
      <div class="small mut">Förlust vid stop ca ${fmt(z.risk_kr, 0)} kr (${fmt(z.risk_pct, 1)} % av kapitalet)${p.lev > 1 ? `. Med hävstång kan det bli upp till ca ${fmt(z.risk_kr * 1.5, 0)} kr: dagligt ombalanserade certifikat slits av svängningar före stoppet, och kursen kan gappa förbi stoppet.` : ''}</div>
      <div class="bc-nums"><div><span>Mål enligt plan</span><b class="up">+${fmt(gain, 0)} kr</b><em>${fmt(p.t1)}</em></div><div><span>Stop-loss</span><b class="dn">−${fmt(loss, 0)} kr</b><em>${fmt(p.stop)}</em></div><div><span>Förväntad tid</span><b>${p.timing ? 'ca ' + fmt(p.timing.median, 0) + ' dagar' : '–'}</b></div><div><span>Ge upp efter</span><b>${p.hold_days} dagar</b></div></div>
      ${ven && !ven.open ? `<div class="blk">Certifikaten går inte att handla nu: ${esc(ven.reason)} Order kan inte läggas förrän det öppnar, och kursen kan gappa.</div>` : ''}
      <div class="small mut">${esc(timingLine(p))}</div>
      ${bullBlock(p.bull, true)}
      ${trackBlock(p)}
      ${v}
      ${Q[i.id] && !Q[i.id].allowed ? `<div class="blk">Köp inte nu: ${esc(Q[i.id].blocks[0])}</div>` : ''}
      <div class="row">${Q[i.id] && !Q[i.id].allowed ? '' : `<button class="btn" data-bought="${esc(i.id)}"> Jag köpte</button>`}<button class="btn sec small" data-open="${esc(i.id)}">Visa hela planen →</button></div></div>`; } catch (e) { return ''; } }));
  if (seq !== S.buySeq) return;
  box.innerHTML = `<div class="buyblock">${cards.join('')}</div>`;
  box.querySelectorAll('[data-open]').forEach(b => b.onclick = () => selectAsset(b.dataset.open));
  box.querySelectorAll('[data-bought]').forEach(b => b.onclick = async () => { const i = buys.find(x => x.id === b.dataset.bought), L = S.lev[i.id]; const p = await api(`/api/asset/${i.id}/playbook${L ? '?lev=' + L : ''}`); boughtModal(i, p); });
}
const sg = v => (v >= 0 ? '+' : '−') + fmt(Math.abs(v) * 100, 1) + ' %';
function edgeLine(g) {
  if (!g) return '';
  const f = v => (v >= 0 ? '+' : '−') + fmt(Math.abs(v) * 100, 2) + ' %', clear = g.ci && g.ci[0] > 0;
  return `<div class="small ${clear ? '' : 'mut'}" style="margin-top:4px"><b>Mot slumpköp</b> (samma tillgång, samma stop/mål/tid, samma år): ${f(g.excess)} per affär (${f(g.ci[0])} till ${f(g.ci[1])}). ${clear ? 'Skilt från noll, men var försiktig – urvalet gjordes på samma historik.' : 'Går inte att skilja från noll: det mesta av vinsten kommer från att marknaden stigit, inte från signalen.'}</div>`;
}
function trackBlock(p) {
  const t = p.track; if (!t) return '';
  const e = t.ended;
  return `<div class="track"><div class="tr-h">Så gick liknande lägen <span class="mut">(historik/in-sample, ${t.n} affärer sedan ${t.from}, x${t.lev}, före courtage, aktier med överlevnadsbias)</span></div>
    <div class="tr-g"><div><span>Vinst i</span><b>${fmt(t.win * 10, 0)} av 10</b></div><div><span>Snitt per affär</span><b class="${t.mean >= 0 ? 'up' : 'dn'}">${sg(t.mean)}</b></div><div><span>1 av 10 sämre än</span><b class="dn">${sg(t.p10)}</b></div><div><span>Sämsta</span><b class="dn">${sg(t.worst)}</b></div></div>
    ${edgeLine(t.edge)}
    <div class="small mut">Slutade: mål ${fmt(e['mål'] * 100, 0)} %, stop ${fmt(e.stop * 100, 0)} %, tidsgräns ${fmt(e.tid * 100, 0)} %. Positivt snitt ${t.years_pos} av ${t.years} år. Testat bara bakåt i tiden: inget bevis att det håller framåt, räkna med sämre.</div></div>`;
}
const timingLine = p => p.timing ? `Förväntad tid till mål ca ${fmt(p.timing.median, 0)} dagar när det händer. Målet nås i ca ${fmt(p.timing.hit_share * 100, 0)} % av affärerna, annars avslutas de av stop eller tid.` : '';
function manualBuyModal(id) {
  const as = S.overview?.assets.find(x => x.id === id) || { name: id }, a = S.analysis, pl = a && a.ok && a.plan && ['MÖJLIG ENTRY', 'BEVAKA'].includes(a.status) ? a.plan : null;
  modal('Registrera ett köp du gjort hos Avanza', [
    { name: 'iname', label: 'Produkt', value: as.name }, { name: 'lev', label: 'Hävstång (1 = vanlig aktie)', type: 'number', value: 1, step: 'any' },
    { name: 'qty', label: 'Antal köpta', type: 'number', step: 'any' }, { name: 'price', label: 'Pris per styck i SEK (produktens kurs hos Avanza, inte tillgångens kurs i diagrammet)', type: 'number', step: 'any' }, { name: 'fees', label: 'Courtage (SEK)', type: 'number', step: 'any', value: 0 }],
  async v => {
    if (!num(v.qty) || !num(v.price)) throw new Error('Fyll i antal och pris.');
    const xm = /\bX(\d+)\b/i.exec(v.iname), lev = xm ? Number(xm[1]) : (num(v.lev) || 1);
    const body = { side: 'buy', asset_id: id, qty: num(v.qty), price: num(v.price), fees: num(v.fees) || 0, broker: 'Avanza', instrument_name: v.iname, instrument_type: lev > 1 ? 'daily_leveraged' : 'plain', direction: 1, leverage: lev,
      plan: pl ? { entry: pl.entries[0].price, stop: pl.stop, t1: pl.t1, t2: pl.t2, hold_days: 20 } : null, note: 'Registrerad från diagrammet' };
    await api('/api/real/trades', { method: 'POST', body }); S.rightTab = 'pos'; renderRight(); renderDeals(); renderBuyBlock();
  }, 'Lägg i Mina affärer');
}
async function chartBuy() {
  const id = S.assetId; if (!id) return;
  try { const L = S.lev[id], p = await api(`/api/asset/${id}/playbook${L ? '?lev=' + L : ''}`); const as = S.overview.assets.find(x => x.id === id); boughtModal({ id, name: as.name }, p); }
  catch (e) { manualBuyModal(id); }
}
$('#chBuy').onclick = chartBuy;
async function tvOpen(iv = '15') {
  const root = $('#modalRoot');
  try {
    const t = await api(`/api/tv/${encodeURIComponent(S.assetId)}?interval=${encodeURIComponent(iv)}`);
    const btn = (v, l) => `<button class="btn ${v === iv ? '' : 'sec'} small" data-iv="${v}">${l}</button>`;
    root.innerHTML = `<div class="back"><div class="tvbox"><div class="tvtop"><b>${esc(t.symbol)}</b>${btn('5', '5 min')}${btn('15', '15 min')}${btn('60', '1 tim')}${btn('D', 'Dag')}<span class="mut small">TradingView – bara visning (för råvaror/index kan det vara spot/CFD-pris, lite annat än terminen). Larm och stop-bevakning använder appens egna kurser.</span><a class="btn sec small" href="${esc(t.page)}" target="_blank" rel="noopener noreferrer">Öppna i TradingView ↗</a><button class="btn small" id="tvClose">Stäng</button></div><iframe class="tvframe" src="${esc(t.embed)}" title="TradingView" referrerpolicy="no-referrer" allowfullscreen></iframe></div></div>`;
    root.querySelectorAll('[data-iv]').forEach(b => b.onclick = () => tvOpen(b.dataset.iv));
    $('#tvClose').onclick = () => root.innerHTML = '';
  } catch (e) { alert('TradingView har inget gratisdiagram för den här tillgången – använd appens eget diagram.'); }
}
$('#chTv').onclick = () => tvOpen('15');
function boughtModal(i, p) {
  const z = p.sizing, name = localStorage.getItem('cc.prod.' + i.id) || `BULL ${i.name.split(' ')[0].toUpperCase()} X${p.lev}`;
  const gain = z.stake * p.t1_product_pct / 100, loss = z.stake * p.stop_product_pct / 100;
  const info = `<div class="regplan"><div class="rp-t">Planen att lägga in</div>
    <div><span>Köp</span><b>BULL ${esc(i.name.split(' ')[0].toUpperCase())} X${p.lev}</b></div><div><span>Insats</span><b>${fmt(z.stake, 0)} kr</b></div>
    <div><span>Ingång</span><b>${fmt(p.entry)}</b></div><div><span>Mål</span><b class="up">${fmt(p.t1)} (+${fmt(gain, 0)} kr)</b></div>
    <div><span>Stop</span><b class="dn">${fmt(p.stop)} (−${fmt(loss, 0)} kr)</b></div><div><span>Förväntad tid till mål</span><b>${p.timing ? 'ca ' + fmt(p.timing.median, 0) + ' dagar' : '–'}</b></div>
    <div><span>Ge upp efter</span><b>${p.hold_days} dagar, oavsett resultat</b></div>
    ${p.timing ? `<div class="rp-note">Målet nås i ca ${fmt(p.timing.hit_share * 100, 0)} % av affärerna. Resten avslutas av stop eller tidsgränsen.</div>` : ''}</div>`;
  modal('Registrera köp', [
    { type: 'info', html: info },
    { name: 'iname', label: 'Produkt exakt som på Avanza (t.ex. BULL COSTCO X12 VT2)', value: name }, { name: 'qty', label: 'Antal köpta', type: 'number', step: 'any', hint: `Förslag: insats ca ${fmt(z.stake, 0)} kr` },
    { name: 'price', label: 'Pris per styck (SEK)', type: 'number', step: 'any' }, { name: 'fees', label: 'Courtage (SEK)', type: 'number', step: 'any', value: 0 }],
  async v => {
    if (!num(v.qty) || !num(v.price)) throw new Error('Fyll i antal och pris.');
    localStorage.setItem('cc.prod.' + i.id, v.iname);
    const xm = /\bX(\d+)\b/i.exec(v.iname), lv = xm ? Number(xm[1]) : p.lev;
    const body = { side: 'buy', asset_id: i.id, qty: num(v.qty), price: num(v.price), fees: num(v.fees) || 0, broker: 'Avanza', instrument_name: v.iname, instrument_type: 'daily_leveraged', direction: 1, leverage: lv,
      strategy: p.strategy, plan: { entry: p.entry, stop: p.stop, t1: p.t1, t2: p.t2, hold_days: p.hold_days }, note: 'Registrerad från köpläge' };
    const rr = await api('/api/real/trades', { method: 'POST', body }); if ((rr.rule_warnings || []).length) alert('OBS – affären bryter mot dina regler:\n' + rr.rule_warnings.join('\n'));
    S.rightTab = 'pos'; renderRight(); renderBuyBlock();
  }, 'Lägg i Mina affärer');
  const form = $('#modalRoot .modal'), tot = document.createElement('div'); tot.className = 'small'; tot.style.cssText = 'margin:6px 0;grid-column:1/-1';
  form.querySelector('#mErr').before(tot);
  const upd2 = () => { const q = num(form.qty.value), pr = num(form.price.value); if (!q || !pr) { tot.textContent = ''; return; }
    const sum = q * pr, ratio = sum / z.stake; tot.className = 'small ' + (ratio > 1.2 ? 'dn' : 'mut');
    tot.textContent = `Du köper ${fmt(q, 0)} st × ${fmt(pr)} = ${fmt(sum, 0)} kr (förslag ${fmt(z.stake, 0)} kr)` + (ratio > 1.2 ? ' – över 120 % av förslaget, kontrollera antal och pris (pris = certifikatets kurs, inte kursen på tillgången).' : ''); };
  form.addEventListener('input', upd2);
}
/* Målräknare: vad skulle krävas för 20 000 kr/vecka? Bara aritmetik på uppmätta, kostnadsjusterade veckoresultat – aldrig en prognos. */
const WEEK_GOAL = 20000;
function goalCard(r) {
  const w = r.weekly, cap = r.capital, wk = w.avg / cap;                       // uppmätt snitt per vecka som andel av kapitalet
  const need = x => x > 0 ? WEEK_GOAL / x : null, m = v => v == null ? 'går inte att räkna' : fmt(v / 1e6, 1) + ' milj kr';
  const lo = w.avg_ci ? need(w.avg_ci[1] / cap) : null, hi = w.avg_ci ? need(w.avg_ci[0] / cap) : null;
  const yr = [10, 20, 40, 100].map(p => `<tr><td>${p} % per år</td><td class="r">${m(WEEK_GOAL * 52 / (p / 100))}</td></tr>`).join('');
  return `<div class="infobox"><b>Mål: ${fmt(WEEK_GOAL, 0)} kr per vecka – vad krävs?</b> Mätt resultat sedan ${new Date((r.first_ts || 0) * 1000).getFullYear()} (efter courtage och spread, före skatt): snitt <b>${kr(w.avg)}</b> per vecka på ${fmt(cap, 0)} kr = ${fmt(wk * 100, 2)} % av kapitalet per vecka.
    <div>För ${fmt(WEEK_GOAL, 0)} kr/vecka med samma resultat krävs ett kapital på ca <b>${m(need(wk))}</b>${lo && hi ? ` (osäkerhet: ${m(lo)} till ${m(hi)})` : ''}. Att skruva upp hävstången eller insatsen i stället för kapitalet höjer risken lika mycket som vinsten.</div>
    <table><tr><th>Om systemet gav</th><th class="r">kapital som krävs</th></tr>${yr}</table>
    <div class="small mut">Det är ett räkneexempel, inte en prognos eller en inkomstgaranti. Veckomålet får aldrig leda till större risk, jakt på förluster eller fler affärer. Minusveckor förekommer (${fmt(w.red * 10, 0)} av 10), och uttagbar vinst är först den som är realiserad och beskattad.</div></div>`;
}

async function renderHome() {
  const el = $('#home');
  let t; try { t = await api('/api/today'); } catch (e) { el.innerHTML = `<div class="errbox">${esc(e.message)}</div>`; return; }
  const gl = (S.gl && S.gl.status) || {};
  const ev = t.next_event ? `<div class="evline">Nästa stora händelse: <b>${esc(t.next_event.name)}</b> om ca ${t.next_event.hours_to < 48 ? Math.round(t.next_event.hours_to) + ' timmar' : Math.round(t.next_event.hours_to / 24) + ' dagar'}</div>` : '';
  const n = buyItems().length, total = (S.scan?.items || []).length;
  el.innerHTML = `<h2>Översikt</h2>
    <div id="focusBox"></div>
    <div id="dealsBox"></div>
    <details class="fullplans"><summary>Fullständiga planer (alla köplägen)</summary><div id="buyBlock"></div></details>
    <div id="capBox"></div>
    <div id="profBox"></div>
    ${n ? '' : `<div class="quiet">Inga köplägen just nu. ${total} tillgångar bevakas och dyker upp här direkt när de går in i köpläge.</div>`}
    ${t.hot.length ? `<h3>Rör sig just nu</h3><div class="hotgrid">${t.hot.map(h => { const g = gl[h.status] || { head: h.status || '' }; return `<div class="hotcard"><b>${esc(h.name)}</b><div><span class="chip ${CLS(h.status)}">${esc(g.head)}</span> <span class="small ${(h.change_pct ?? 0) >= 0 ? 'up' : 'dn'}">${pct(h.change_pct)}</span></div><button class="btn small" data-open="${esc(h.id)}">Öppna</button></div>`; }).join('')}</div>` : ''}
    ${ev}`;
  { const fp = el.querySelector('details.fullplans'); if (fp) fp.addEventListener('toggle', () => { if (fp.open) renderBuyBlock(); }); }
  renderFocus(); renderDeals(); renderBuyBlock(); renderCapital(); renderProfile(); el.querySelectorAll('[data-open]').forEach(b => b.onclick = () => selectAsset(b.dataset.open));
}
/* Dagens bästa affärer: EN lista (samma som köpnotiserna). Beslutet först, siffrorna i kronor, ärlig rad om bevisen. */
const _hhmm = iso => { try { const d = new Date(iso); return d.toLocaleString('sv-SE', { weekday: 'long', hour: '2-digit', minute: '2-digit' }); } catch (e) { return ''; } };
function dealCard(d, big) {
  const ed = d.edge ? (d.edge.confirmed ? 'Fördel mot slump syns i historiken (osäker)' : 'Fördel mot slump ej bekräftad') : 'Bevisprövning ej klar';
  const rr = d.reward_risk ? `${fmt(d.reward_risk, 1)} : 1` : '–';
  return `<div class="deal ${d.verdict === 'KÖP' ? 'buy' : 'wait'}">
    <div class="dl-top"><span class="dl-rank">${d.rank ? '#' + d.rank : ''}</span><span class="bc-tag ${d.verdict === 'KÖP' ? '' : 'w'}">${esc(d.verdict)}</span><b class="dl-name">${esc(d.product)}</b></div>
    <div class="dl-sub mut small">${esc(d.strategy)} · insats <b>${fmt(d.stake, 0)} kr</b> · max ${d.hold_days} dagar</div>
    <div class="dl-nums"><div><span>Ingång</span><b>${fmt(d.entry)}</b></div><div><span>Mål</span><b class="up">+${fmt(d.gain_kr, 0)} kr</b><em>${fmt(d.target)}</em></div><div><span>Stop</span><b class="dn">−${fmt(d.loss_kr, 0)} kr</b><em>${fmt(d.stop)}</em></div><div><span>Vinst : risk</span><b>${rr}</b></div></div>
    <div class="small mut">${d.days_to_target ? `Brukar nå målet på ca ${fmt(d.days_to_target.median, 0)} dagar (${fmt(d.days_to_target.hit_share * 100, 0)} % av fallen). ` : ''}${esc(ed)}.${d.history ? ' ' + esc(d.history) : ''}</div>
    ${d.report ? `<div class="warnbox"><b>Rapport på gång.</b> ${esc(d.report.text)}</div>` : ''}
    ${d.blocks && d.blocks.length ? `<div class="blk">${d.verdict === 'KÖP' ? '' : 'Köp inte nu: '}${esc(d.blocks[0])}</div>` : ''}
    <div class="row">${d.verdict === 'KÖP' ? `<button class="btn" data-dbought="${esc(d.asset_id)}">Jag köpte</button>` : ''}<button class="btn sec small" data-bull="${esc(d.asset_id)}" data-bn="${esc(d.name)}">Vilken BULL?</button><button class="btn sec small" data-tm="${esc(d.asset_id)}" data-tn="${esc(d.name)}">Time Machine</button><button class="btn sec small" data-open="${esc(d.asset_id)}">Diagram &amp; plan →</button></div></div>`;
}
/* Time Machine: samma plan uppspelad 10 000 gånger (simulering) bredvid strategins riktiga signaler. */
const kr0 = x => x == null ? '–' : (x >= 0 ? '+' : '−') + fmt(Math.abs(x), 0) + ' kr';
const p0 = x => x == null ? '–' : fmt(x * 100, 0) + ' %';
function tmChart(t) {
  const small = innerWidth < 700, W = small ? 340 : 640, H = small ? 220 : 250, L = 4, R = small ? 86 : 96, T = 12, B = 24, all = t.paths.flatMap(q => q.p).concat([t.stop, t.target]), lo = Math.min(...all), hi = Math.max(...all);
  const x = i => L + i / t.hold * (W - L - R), y = v => T + (hi - v) / (hi - lo || 1) * (H - T - B), col = { target: 'var(--up)', stop: 'var(--dn)', time: 'var(--mut)' };
  const line = (v, c, s) => `<line x1="${L}" x2="${W - R}" y1="${y(v)}" y2="${y(v)}" stroke="${c}" stroke-width="1.5" stroke-dasharray="5 4"/><text x="${W - R + 6}" y="${y(v) + 4}" class="tmlab">${s} ${fmt(v)}</text>`;
  return `<svg class="tmsvg" viewBox="0 0 ${W} ${H}" role="img" aria-label="Exempel på 48 av de simulerade banorna mellan stop och mål">
    ${t.paths.map(q => `<polyline fill="none" stroke="${col[q.end]}" stroke-width="1.4" stroke-opacity=".5" points="${q.p.map((v, i) => x(i).toFixed(1) + ',' + y(v).toFixed(1)).join(' ')}"/>`).join('')}
    ${line(t.target, 'var(--up)', 'Mål')}${line(t.stop, 'var(--dn)', 'Stop')}<text x="${W - R + 6}" y="${y(t.entry) + 4}" class="tmlab">Ingång ${fmt(t.entry)}</text>
    <text x="${L}" y="${H - 6}" class="tmlab">köp</text><text x="${W - R}" y="${H - 6}" class="tmlab" text-anchor="end">dag ${t.hold}</text></svg>`;
}
function tmBar(r) {
  const seg = [['target', r.target, 'Mål först', 'var(--up)'], ['time', r.time, 'Tiden tar slut', 'var(--mut)'], ['stop', r.stop, 'Stop först', 'var(--dn)']];
  return `<div class="tmbar">${seg.map(s => `<i title="${s[2]}: ${fmt(s[1] * 100, 1)} %" style="flex:${Math.max(s[1], 0.004)};background:${s[3]}"></i>`).join('')}</div>
    <div class="tmleg">${seg.map(s => `<span><i style="background:${s[3]}"></i>${s[2]} <b>${p0(s[1])}</b></span>`).join('')}</div>`;
}
async function timeMachineModal(aid, name) {
  infoModal(`Time Machine – ${esc(name)}`, '<div class="mut">Spelar upp affären 10 000 gånger…</div>');
  let t; try { t = await api(`/api/asset/${encodeURIComponent(aid)}/timemachine${S.lev[aid] ? '?lev=' + S.lev[aid] : ''}`); } catch (e) { infoModal(`Time Machine – ${esc(name)}`, `<div class="quiet">${esc(e.message)}</div>`); return; }
  if (!t.available) { infoModal(`Time Machine – ${esc(name)}`, `<div class="quiet">Går inte att spela upp: ${esc(t.reason)}.</div>`); return; }
  const h = t.history, row = (n, r) => `<tr><td>${n}</td><td class="r">${p0(r.target)}</td><td class="r">${p0(r.stop)}</td><td class="r">${p0(r.plus)}</td><td class="r ${r.mean_kr >= 0 ? 'up' : 'dn'}">${kr0(r.mean_kr)}</td><td class="r">${kr0(r.p5_kr)}</td></tr>`;
  infoModal(`Time Machine – ${esc(name)}`, `<div class="small mut">${t.lev > 1 ? `BULL x${t.lev}` : 'Utan hävstång'} · insats ${fmt(t.stake, 0)} kr · max ${t.hold} dagar${t.signal ? '' : ' · <b>ingen köpsignal just nu</b>, bara en provräkning'}</div>
    <div class="tmverd ${esc(t.verdict.key)}">${esc(t.history_pending ? 'Historiken räknas fortfarande efter omstarten. Prova igen om några minuter för att se om signalen slår slumpen.' : t.verdict.text)}</div>
    <h3>Så slutar affären om bara slumpen styr</h3>${tmBar(t.luck)}${tmChart(t)}<div class="small mut">48 av ${fmt(t.n, 0)} simulerade banor.</div>
    <div style="overflow-x:auto"><table class="bulltbl rdr"><tr><th></th><th class="r">Når mål</th><th class="r">Når stop</th><th class="r">Slutar på plus</th><th class="r">Snitt</th><th class="r">Dålig affär (1 av 20)</th></tr>
      ${row('Ren slump', t.luck)}${row('Slump + normal uppgång', t.trend)}${h ? row(`Riktiga signaler (${h.n} st${h.lev !== t.lev ? `, x${h.lev}` : ''})`, h) : ''}</table></div>
    <div class="small mut">${h ? `Snittet för riktiga signaler är osäkert: mellan ${kr0(h.mean_ci_kr[0])} och ${kr0(h.mean_ci_kr[1])}. ` : ''}Efter uppskattad spread och avgifter, före courtage. ${esc(t.note)}</div>`, 'Stäng');
}
/* Nyheter, rapporter och kongressaffärer för en tillgång */
const mdr = x => x == null ? '–' : fmt(x / 1e9, Math.abs(x) >= 1e10 ? 0 : 1) + ' md USD';
const spanUsd = r => r.low == null ? '–' : `${fmt(r.low / 1000, 0)}${r.high ? '–' + fmt(r.high / 1000, 0) : '+'} tusen USD`;
const extLink = (u, t) => /^https?:\/\//.test(u || '') ? `<a href="${esc(u)}" target="_blank" rel="noopener noreferrer">${t}</a>` : t;
async function detailNews(a, el) {
  const id = a.asset_id; el.innerHTML = '<div class="mut nwbox">Hämtar nyheter…</div>';
  let r; try { r = await api(`/api/asset/${encodeURIComponent(id)}/news`); } catch (e) { el.innerHTML = `<div class="mut">${esc(e.message)}</div>`; return; }
  if (S.assetId !== id || S.detailTab !== 'news') return;
  const e = r.earnings, q = e && e.quarter, yo = x => x == null ? '–' : `<span class="${x >= 0 ? 'up' : 'dn'}">${pct(x)}</span>`;
  el.innerHTML = `<div class="dsum nwbox">${e ? `<h3>Kvartalsrapport</h3><div>${e.next_est ? `Nästa väntas runt <b>${esc(e.next_est)}</b> (uppskattat, ±${e.window} dagar).` : 'Nästa datum går inte att uppskatta.'} Senaste kom ${esc(e.last)}.</div>
      ${q ? `<div class="d-plan"><div><span>Omsättning</span><b>${mdr(q.revenue)}</b><em>${yo(q.revenue_yoy)} mot i fjol</em></div><div><span>Vinst</span><b>${mdr(q.net_income)}</b><em>${yo(q.net_income_yoy)} mot i fjol</em></div><div><span>Vinst per aktie</span><b>${fmt(q.eps_diluted)} USD</b><em>${yo(q.eps_yoy)}</em></div><div><span>Kvartal till</span><b>${esc(q.end)}</b><em>källa: SEC</em></div></div>` : ''}` : ''}
    <h3>Senaste nytt</h3>${r.news.error ? `<div class="small mut">${esc(r.news.error)}</div>` : ''}${r.news.items.map(n => `<div class="nwrow">${extLink(n.link, esc(n.title))}<span class="small mut">${ago(n.age_s)} · ${esc(n.source.replace(/^www\./, ''))}</span></div>`).join('') || '<div class="mut">Inga rubriker.</div>'}
    ${r.congress.length ? `<h3>Affärer i USA:s kongress</h3>${congressTable(r.congress)}` : ''}
    <div class="small mut">Rubrikerna kommer från Yahoo Finance och är på engelska. Automatisk koppling, så någon kan handla om något annat.</div></div>`;
}
function congressTable(rows) {
  const ty = { P: '<span class="up">Köp</span>', S: '<span class="dn">Sälj</span>', E: 'Byte' };
  return `<div style="overflow-x:auto"><table class="bulltbl rdr"><tr><th>Ledamot</th><th>Affär</th><th>Tillgång</th><th class="r">Belopp</th><th>Handlat</th><th>Redovisat</th></tr>${rows.map(c => `<tr><td>${esc((c.member || '').replace(/^Hon\. /, ''))}</td><td>${ty[c.type] || esc(c.type)}${c.option ? ' <span class="small mut">option</span>' : ''}</td><td>${c.asset_id ? `<button class="btn sec small" data-open="${esc(c.asset_id)}">${esc(c.ticker)}</button>` : esc(c.ticker || '')} <span class="small mut">${esc(c.asset)}</span></td><td class="r">${spanUsd(c)}</td><td class="nw">${esc(c.date)}</td><td class="nw">${extLink(c.url, esc(c.filed))}</td></tr>`).join('')}</table></div>`;
}
/* Nasdaq-sidan: fokusläget, resten av dagen uppspelad 10 000 gånger, videons regel med facit, dagsrytm och nyheter */
function dayChart(d) {
  const small = innerWidth < 700, W = small ? 340 : 640, H = small ? 230 : 270, L = 4, R = small ? 62 : 70, T = 12, B = 24, n = d.bars - 1;
  const all = d.band.flat().concat(d.actual, d.plan ? [d.plan.stop, d.plan.target] : []), lo = Math.min(...all), hi = Math.max(...all);
  const x = i => L + i / n * (W - L - R), y = v => T + (hi - v) / (hi - lo || 1) * (H - T - B), at = (q, i) => `${x(d.k + i).toFixed(1)},${y(d.band[i][q]).toFixed(1)}`, ix = d.band.map((_, i) => i);
  const area = (a, b, o) => `<polygon fill="var(--acc)" fill-opacity="${o}" points="${ix.map(i => at(a, i)).join(' ')} ${ix.slice().reverse().map(i => at(b, i)).join(' ')}"/>`;
  const e = d.band[ix.length - 1], lab = (v, t) => `<text x="${W - R + 6}" y="${y(v) + 4}" class="tmlab">${t}</text>`, pc = v => { const q = (v / d.start - 1) * 100; if (Math.abs(q) < 0.05) return '0 %'; return (q >= 0 ? '+' : '−') + fmt(Math.abs(q), 1) + ' %'; };
  return `<svg class="tmsvg" id="dayFan" viewBox="0 0 ${W} ${H}" role="img" aria-label="Nasdaq under dagen med simulerat spann till stängning">${area(0, 4, .14)}${area(1, 3, .22)}
    ${d.plan ? ['target', 'stop'].map(k => `<line x1="${L}" x2="${W - R}" y1="${y(d.plan[k])}" y2="${y(d.plan[k])}" stroke="var(--${k === 'target' ? 'up' : 'dn'})" stroke-width="1.5" stroke-dasharray="5 4"/>`).join('') : ''}
    <polyline fill="none" stroke="var(--tx)" stroke-width="2" stroke-linejoin="round" points="${d.actual.map((v, i) => x(i).toFixed(1) + ',' + y(v).toFixed(1)).join(' ')}"/>
    <circle cx="${x(d.k)}" cy="${y(d.start)}" r="4.5" fill="var(--acc)" stroke="var(--p1)" stroke-width="2"/>${lab(e[4], pc(e[4]))}${lab(e[2], pc(e[2]))}${lab(e[0], pc(e[0]))}
    <text x="${L}" y="${H - 6}" class="tmlab">15:30</text><text x="${W - R}" y="${H - 6}" class="tmlab" text-anchor="end">${esc(d.end_time)}</text></svg>
    <div class="tmleg"><span><i style="background:var(--tx)"></i>Verklig kurs</span><span><i style="background:var(--acc);opacity:.45"></i>Hälften av uppspelningarna</span><span><i style="background:var(--acc);opacity:.2"></i>9 av 10 uppspelningar</span>${d.plan ? '<span><i style="background:var(--up)"></i>Mål</span><span><i style="background:var(--dn)"></i>Stop</span>' : ''}</div>`;
}
async function renderNasdaq(el) {
  el.innerHTML = '<div id="focusBox"></div><div id="nqMode"></div><div id="nqDay"><div class="mut">Spelar upp Nasdaq-dagen…</div></div><div id="nqNews"></div>';
  renderFocus();
  const mode = m => { const b = $('#nqMode'); if (!b) return; b.innerHTML = `<div class="planline"><b>${m === 'nasdaq' ? 'Bara Nasdaq ger köplägen och köpnotiser.' : 'Alla tillgångar ger köplägen och köpnotiser.'}</b> Larm om affärer du redan har kommer alltid.
      <div class="seg tmseg"><button data-fm="nasdaq" class="${m === 'nasdaq' ? 'on' : ''}">Bara Nasdaq</button><button data-fm="alla" class="${m === 'alla' ? 'on' : ''}">Alla tillgångar</button></div>
      <div class="small mut">Nasdaq ger ungefär ett köpläge i månaden: månadsskiftet. Studsen är avstängd här, för den har inte slagit en vanlig dag på Nasdaq. Månadsskiftet har varit lite bättre än en slumpdag sedan 1986, men det är inte bevisat.</div></div>`;
    b.querySelectorAll('[data-fm]').forEach(q => q.onclick = async () => { try { mode((await api('/api/focus/mode', { method: 'POST', body: { mode: q.dataset.fm } })).mode); } catch (e) { alert(e.message); } }); };
  api('/api/deals').then(r => mode(r.focus_mode || 'nasdaq')).catch(() => mode('nasdaq'));
  api('/api/asset/nasdaq-100/news').then(r => { const b = $('#nqNews'); if (b) b.innerHTML = `<h3>Nyheter om Nasdaq</h3>${r.news.error ? `<div class="small mut">${esc(r.news.error)}</div>` : ''}${r.news.items.slice(0, 8).map(n => `<div class="nwrow">${extLink(n.link, esc(n.title))}<span class="small mut">${ago(n.age_s)} · ${esc(n.source.replace(/^www\./, ''))}</span></div>`).join('') || '<div class="mut">Inga rubriker.</div>'}`; }).catch(() => {});
  let d; try { d = await api('/api/nasdaq/day'); } catch (e) { $('#nqDay').innerHTML = `<div class="quiet">${esc(e.message)}</div>`; return; }
  const box = $('#nqDay'); if (!box) return;
  if (!d.available) { box.innerHTML = `<div class="quiet">Kan inte spela upp dagen: ${esc(d.reason)}.</div>`; return; }
  const h = d.history, p = d.plan, s = x => (x >= 0 ? '+' : '−') + fmt(Math.abs(x), 1) + ' %', mx = Math.max(...d.rhythm.map(q => q.range)), res = { target: 'målet nåddes', stop: 'stoppen nåddes', neither: 'varken mål eller stop' };
  box.innerHTML = `<h3>${d.live ? `Resten av dagen, från kl ${esc(d.start_time)}` : `Repris av senaste hela börsdagen, ${esc(d.date)}`}</h3>
    <div class="small mut">${d.live ? `Kursen är ${ago(d.age_s)} gammal.` : `Börsen är stängd eller har precis öppnat. Uppspelningen startar kl ${esc(d.start_time)} och den vita linjen visar vad som verkligen hände.`}</div>
    ${dayChart(d)}
    <div class="planline">Från kl ${esc(d.start_time)} slutade 9 av 10 uppspelningar mellan <b>${s(d.end_pct[0])}</b> och <b>${s(d.end_pct[2])}</b> vid stängning. ${fmt(d.p_up * 100, 0)} % slutade högre. Det säger hur mycket Nasdaq kan röra sig, inte åt vilket håll.</div>
    <h3>Regeln från videon, testad på Nasdaq</h3>
    <div class="small mut">Köp när kursen stänger över de första 15 minuternas högsta. Stop mitt i intervallet, mål lika långt upp.</div>
    ${p ? `<div class="d-plan"><div><span>Ingång kl ${esc(p.time)}</span><b>${fmt(p.entry, 0)}</b></div><div><span>Mål</span><b class="up">${fmt(p.target, 0)}</b><em>${p0(p.p_target)} av uppspelningarna</em></div><div><span>Stop</span><b class="dn">${fmt(p.stop, 0)}</b><em>${p0(p.p_stop)} av uppspelningarna</em></div><div><span>Så gick det</span><b>${p.result ? res[p.result] : 'pågår'}</b></div></div>` : `<div class="quiet">Regeln har inte slagit till ${d.live ? 'än i dag' : 'den dagen'}. Den kräver en stängning över ${fmt(d.opening.hi, 0)}.</div>`}
    <div class="tmverd ${h.ci_r && h.ci_r[0] > 0 ? 'better' : h.ci_r && h.ci_r[1] < 0 ? 'worse' : ''}">Facit på ${h.days} riktiga dagar: regeln slog till ${h.n} gånger. ${h.target} nådde målet, ${h.stop} stoppades och ${h.neither} blev inget av det. ${h.ci_r && h.ci_r[0] > 0 ? 'Det ser bättre ut än noll, men det är få dagar.' : h.ci_r && h.ci_r[1] < 0 ? 'Den har förlorat pengar.' : 'Det går inte att skilja från en slantsingling, så appen använder den inte som köpsignal.'}</div>
    <h3>När rör sig Nasdaq mest?</h3><div class="small mut">Genomsnittligt spann per halvtimme, svensk tid.</div>
    <div class="rhy">${d.rhythm.map(q => `<div title="${esc(q.t)}: ${fmt(q.range, 2)} %"><span>${esc(q.t)}</span><i style="width:${(q.range / mx * 100).toFixed(1)}%"></i><b>${fmt(q.range, 2)} %</b></div>`).join('')}</div>
    <div class="small mut">Bygger på Nasdaq 100-terminen, ${h.days} dagar (${esc(d.from)} till ${esc(d.to)}), och växer med en dag varje börsdag. ${d.coverage != null ? `Kontroll: stängningen hamnade i spannet ${p0(d.coverage)} av dagarna, målet är 90 %. ` : ''}Simulering, ingen prognos.</div>`;
}
const SETUPS = { breakout_20d: 'Utbrott (20 dagar)', bull_flag: 'Flagga', reclaim_ma20: 'Över 20-dagarssnitt', oversold: 'Översåld', oversold_bounce: 'Studs från översåld' };
async function renderRadar(el) {
  const r = await api('/api/radar');
  if (!r.available) { el.innerHTML = '<div class="quiet">Radarn har ingen data än. Den fylls på en gång per dygn.</div>'; return; }
  const s = r.scan, c = r.congress, ev = s.evidence || {}; S.rset = S.rset || 'alla'; S.rtr = S.rtr || 'stock';
  const draw = () => {
    const hits = (s.hits || []).filter(h => S.rset === 'alla' || h.setups.includes(S.rset)), own = hits.filter(h => h.asset_id), rest = hits.filter(h => !h.asset_id);
    const rows = [...own, ...rest].slice(0, 60).map(h => `<tr><td>${h.asset_id ? `<button class="btn sec small" data-open="${esc(h.asset_id)}">${esc(h.s)}</button>` : esc(h.s)}</td><td>${esc(h.n)}</td><td class="small">${h.setups.map(k => esc(SETUPS[k] || k)).join(', ')}</td><td class="r">${fmt(h.price)}</td><td class="r">${fmt(h.rsi, 0)}</td></tr>`).join('');
    const e = ev[S.rset], cr = (c.rows || []).filter(x => S.rtr !== 'stock' || x.ticker).slice(0, 60);
    el.innerHTML = `<div class="small mut">Uppdaterad ${dt(r.generated)}${r.age_h > 96 ? ' · <b class="dn">gammal data</b>' : ''}. Radarn visar vad som händer. Den ger inga köpsignaler.</div>
      <h3>Kvartalsrapporter de närmaste tre veckorna</h3>${r.reports.length ? `<table class="bulltbl rdr"><tr><th>Bolag</th><th class="r">Väntas runt</th></tr>${r.reports.map(x => `<tr><td><button class="btn sec small" data-open="${esc(x.asset_id)}">${esc(x.name)}</button></td><td class="r">${esc(x.date)}${x.days_to < 0 ? '<div class="small mut">kan redan ha kommit</div>' : ''}</td></tr>`).join('')}</table>` : '<div class="quiet">Inga väntade rapporter bland dina amerikanska aktier.</div>'}
      <div class="small mut">Datumen är uppskattade från tidigare år${r.est_accuracy && r.est_accuracy.n ? ` (rätt inom ±${r.window} dagar i ${p0(r.est_accuracy.within7)} av ${fmt(r.est_accuracy.n, 0)} gamla rapporter)` : ''}. Svenska bolag saknas.</div>
      <h3>Hela USA-börsen</h3><div class="small mut">${fmt(s.universe, 0)} aktier hämtade, ${fmt(s.scanned, 0)} med tillräcklig omsättning skannade, ${fmt(s.total_hits, 0)} träffar. Stängning ${esc(s.as_of)}. Aktier som finns i appen visas först.</div>
      <div class="seg tmseg">${['alla', ...Object.keys(SETUPS)].map(k => `<button data-rset="${k}" class="${S.rset === k ? 'on' : ''}">${k === 'alla' ? 'Alla' : SETUPS[k]}</button>`).join('')}</div>
      ${e ? `<div class="planline">Mönstret i historiken: 5 dagar senare ${pct(e.excess2012 * 100)} jämfört med snittaktien sedan 2012. ${esc(e.text)}</div>` : '<div class="planline">Inget av mönstren har gett någon användbar fördel mot snittaktien sedan 2012. Använd listan för idéer, inte som köpläge.</div>'}
      ${rows ? `<div style="overflow-x:auto"><table class="bulltbl"><tr><th>Aktie</th><th>Namn</th><th>Mönster</th><th class="r">Kurs USD</th><th class="r">RSI</th></tr>${rows}</table></div>` : '<div class="mut">Inga träffar.</div>'}
      <h3>Vad USA:s politiker handlar</h3><div class="small mut">Från representanthusets offentliga register sedan ${esc(c.since)}. Affärerna redovisas ofta veckor i efterhand, så kursen kan redan ha rört sig.${c.unread ? ` ${c.unread} inskannade blanketter gick inte att läsa.` : ''} Senaten ingår inte.</div>
      <div class="seg tmseg"><button data-rtr="stock" class="${S.rtr === 'stock' ? 'on' : ''}">Bara aktier</button><button data-rtr="all" class="${S.rtr === 'all' ? 'on' : ''}">Allt</button></div>${cr.length ? congressTable(cr) : '<div class="mut">Inga affärer.</div>'}`;
    el.querySelectorAll('[data-open]').forEach(b => b.onclick = () => selectAsset(b.dataset.open));
    el.querySelectorAll('[data-rset]').forEach(b => b.onclick = () => { S.rset = b.dataset.rset; draw(); });
    el.querySelectorAll('[data-rtr]').forEach(b => b.onclick = () => { S.rtr = b.dataset.rtr; draw(); });
  };
  draw();
}
async function bullModal(aid, name) {
  let r; try { r = await api('/api/bulls/' + encodeURIComponent(aid)); } catch (e) { alert(e.message); return; }
  const rows = r.products.map(p => `<tr class="${p.best ? 'bestrow' : ''}"><td>${p.rank ? '#' + p.rank : ''} ${p.best ? '<b class="up">BÄST</b>' : ''}</td><td>${esc(p.name)}${p.ok === false ? `<div class="small dn">${esc((p.reasons || []).join('; '))}</div>` : ''}${p.age_h > 24 ? `<div class="small mut">gammal kurs (${fmt(p.age_h / 24, 0)} d)</div>` : ''}</td><td class="r">x${fmt(p.leverage, 0)}</td><td class="r">${fmt(p.spread_pct, 2)} %</td><td class="r up">${p.gain_pct != null ? '+' + fmt(p.gain_pct, 0) + ' %' : '–'}</td><td class="r dn">${p.loss_pct != null ? '−' + fmt(p.loss_pct, 0) + ' %' : '–'}</td><td class="r">${p.reward_risk != null ? fmt(p.reward_risk, 1) + ':1' : '–'}</td><td>${p.ok === false ? `<button type="button" class="btn sec small" data-bforce="${p.id}" title="Välj ändå – bryter mot dina regler">Välj ändå</button> ` : ''}<button type="button" class="btn sec small" data-bdel="${p.id}" title="Ta bort" aria-label="Ta bort">✕</button></td></tr>`).join('');
  const info = `<div class="small mut">Skriv in de BULL-certifikat du överväger (namn, hävstång och köp-/säljkurs precis som på Avanza). Appen hämtar aldrig produktdata själv. ${r.plan ? `Planen: ingång ${fmt(r.plan.entry)}, stop ${fmt(r.plan.stop)}, mål ${fmt(r.plan.target)}, max ${r.plan.hold} dagar${r.plan.recommended_lev ? `, din rekommenderade hävstång x${r.plan.recommended_lev}` : ''}.` : esc(r.note || '')}</div>
    ${rows ? `<div style="overflow-x:auto"><table class="bulltbl"><tr><th></th><th>Produkt</th><th class="r">Häv.</th><th class="r">Spread</th><th class="r">Mål</th><th class="r">Stop</th><th class="r">V:R</th><th></th></tr>${rows}</table></div><div class="small mut">Vinst/förlust är i produkten efter spread (före courtage). Spreaden ändras under dagen och är mycket bredare när marknaden är stängd – kontrollera precis innan du handlar.</div>` : '<div class="small mut">Inga produkter inlagda än.</div>'}`;
  modal('Vilken BULL är bäst – ' + name, [{ type: 'info', html: info },
    { name: 'pname', label: 'Produktnamn (t.ex. BULL NASDAQ X5 AVA 12)' }, { name: 'lev', label: 'Hävstång', type: 'number', step: 'any' },
    { name: 'bid', label: 'Säljkurs (bid)', type: 'number', step: 'any' }, { name: 'ask', label: 'Köpkurs (ask)', type: 'number', step: 'any' }],
    async v => { if (!v.pname || !num(v.lev) || !num(v.bid) || !num(v.ask)) throw new Error('Fyll i namn, hävstång, säljkurs och köpkurs.');
      await api('/api/bulls', { method: 'POST', body: { asset_id: aid, name: v.pname, leverage: num(v.lev), bid: num(v.bid), ask: num(v.ask) } }); setTimeout(() => bullModal(aid, name), 0); }, 'Lägg till & ranka');
  document.querySelectorAll('#modalRoot [data-bforce]').forEach(b => b.onclick = async () => { const pr = r.products.find(x => String(x.id) === b.dataset.bforce); if (!pr) return;
    if (!confirm(`Den här produkten bryter mot dina regler:\n\n• ${(pr.reasons || []).join('\n• ')}\n\nDet innebär större risk än du själv bestämt. Vid stop förlorar du ca ${fmt(pr.loss_pct, 0)} % av insatsen, och en vanlig dagsrörelse kan ta ut stopet. Appen sänker insatsen så att förlusten i kronor blir densamma som i planen.\n\nVälja den ändå? Valet loggas i minnet.`)) return;
    try { await api('/api/bulls/override', { method: 'POST', body: { asset_id: aid, name: pr.name, leverage: pr.leverage, reasons: pr.reasons || [] } });
      const p0 = await api(`/api/asset/${aid}/playbook`), rec = p0.lev || 1, k = pr.leverage / rec, z = { ...p0.sizing, stake: p0.sizing.stake / k, risk_kr: p0.sizing.risk_kr };
      localStorage.setItem('cc.prod.' + aid, pr.name); $('#modalRoot').innerHTML = '';
      boughtModal({ id: aid, name }, { ...p0, lev: pr.leverage, sizing: z, t1_product_pct: pr.gain_pct, stop_product_pct: pr.loss_pct }); } catch (e) { alert(e.message); } });
  document.querySelectorAll('#modalRoot [data-bdel]').forEach(b => b.onclick = async () => { await api('/api/bulls/' + b.dataset.bdel, { method: 'DELETE' }); bullModal(aid, name); });
}
async function logModal(aid, name) {
  let r; try { r = await api('/api/memory/log?asset_id=' + encodeURIComponent(aid) + '&limit=40'); } catch (e) { alert(e.message); return; }
  const rows = r.signals.map(x => `<tr><td>${esc(new Date(x.bar_ts * 1000).toLocaleDateString('sv-SE'))}</td><td>${esc(x.strategy)}</td><td class="small">${esc(x.status)}</td><td>${x.state === 'ÖPPEN' ? 'pågår' : esc(x.state)}</td><td class="r ${x.ret >= 0 ? 'up' : 'dn'}">${x.ret != null ? (x.ret >= 0 ? '+' : '−') + fmt(Math.abs(x.ret) * 100, 1) + ' %' : ''}</td><td class="r">${x.x3 != null ? (x.x3 >= 0 ? '+' : '−') + fmt(Math.abs(x.x3) * 100, 0) + ' %' : ''}</td><td>${x.mine ? 'ja' : ''}</td></tr>`).join('');
  infoModal(`Loggbok – ${esc(name)}`, `<div class="small mut">${esc(r.note)}</div>${rows ? `<div style="overflow-x:auto"><table class="bulltbl"><tr><th>Signal</th><th>Strategi</th><th>Status</th><th>Utfall</th><th class="r">Underl.</th><th class="r">x3</th><th>Du</th></tr>${rows}</table></div>` : '<div class="small mut">Inga signaler loggade än – nästa loggas automatiskt när den uppstår.</div>'}`);
}
async function renderFocus() {
  const box = $('#focusBox'); if (!box) return;
  let f; try { f = await api('/api/focus'); } catch (e) { box.innerHTML = ''; return; }
  if (!f.available) { box.innerHTML = ''; return; }
  const h = (f.history || []).map(x => `${esc(x.strategy === 'manadsskifte' ? 'månadsskifte' : x.strategy)}: ${fmt(x.per_year, 0)} signaler/år, vinst i ${fmt(x.win * 100, 0)} %, snitt ${(x.mean >= 0 ? '+' : '−') + fmt(Math.abs(x.mean) * 100, 2)} % per affär`).join(' · ');
  const st = f.signal ? '<span class="chip ENTRY">KÖPLÄGE</span>' : '<span class="chip">inget läge nu</span>';
  const mk = f.tradable ? '<span class="up small">● BULL öppen</span>' : `<span class="mut small">● ${esc((f.reasons && f.reasons[0]) || 'stängd')}</span>`;
  box.innerHTML = `<div class="focusbox"><div class="fb-top"><b>Nasdaq 100 – i fokus</b> ${st} ${mk}${f.price ? `<span class="mut small"> · ${fmt(f.price)} ${f.change_pct != null ? `(<span class="${f.change_pct >= 0 ? 'up' : 'dn'}">${f.change_pct >= 0 ? '+' : '−'}${fmt(Math.abs(f.change_pct), 2)} %</span>)` : ''}</span>` : ''}
    <button class="btn sec small" data-open="${esc(f.asset_id)}">Diagram</button></div>
    <div class="small mut">${f.next_month_turn ? `Nästa kända signaldag (månadsskifte): <b>${esc(f.next_month_turn)}</b> (USA:s kalender; notis ca 20 min före stängning). ${f.next_month_turn_note ? esc(f.next_month_turn_note) + ' ' : ''}` : ''}${h ? 'Historik (in-sample, före spread): ' + h + '.' : ''}</div>
    ${f.log ? `<div class="small" style="margin-top:6px"><b>Loggbok</b> (automatisk, ren framåtstatistik): ${f.log.counts.signals} signaler loggade, ${f.log.counts.resolved} avgjorda${f.log.summary && f.log.summary.n ? `, vinst i ${fmt(f.log.summary.win * 100, 0)} % (${fmt(f.log.summary.win_ci[0] * 100, 0)}–${fmt(f.log.summary.win_ci[1] * 100, 0)} %)` : ''}, ${f.log.counts.taken_by_you} av dina egna affärer. ${f.log.counts.resolved < 30 ? '<span class="mut">Under 30 avgjorda säger siffrorna lite.</span>' : ''} <button class="btn sec small" id="logOpen">Visa loggboken</button></div>` : ''}</div>`;
  box.querySelectorAll('[data-open]').forEach(b => b.onclick = () => selectAsset(b.dataset.open));
  const lo = $('#logOpen'); if (lo) lo.onclick = () => logModal(f.asset_id, f.name);
}
async function renderDeals() {
  const box = $('#dealsBox'); if (!box) return;
  if (!box.innerHTML.trim()) box.innerHTML = '<div class="mut small">Räknar dagens läge…</div>';
  let r; try { r = await api('/api/deals'); } catch (e) { box.innerHTML = ''; return; }
  const head = r.verdict === 'KÖP' ? `<h3 class="dl-h">Dagens bästa affärer <span class="chip ENTRY">${r.deals.length} att köpa nu</span></h3>`
    : r.verdict === 'VÄNTA' ? '<h3 class="dl-h">Dagens bästa affärer <span class="chip">vänta</span></h3>' : '<h3 class="dl-h">Dagens bästa affärer <span class="chip">avvakta</span></h3>';
  let body = '';
  if (r.blackout) body = `<div class="quiet"><b>Avvakta.</b> ${esc(r.blackout)}</div>`;
  else if (r.deals.length) body = `<div class="dealgrid">${r.deals.map(d => dealCard(d)).join('')}</div>${r.more ? `<div class="small mut">+${r.more} fler lägen finns under Fullständiga planer.</div>` : ''}`;
  else if (r.waiting.length) body = `<div class="quiet"><b>Köpläge finns men marknaden är stängd.</b> ${esc((r.venue && r.venue.reason) || '')}${r.venue && r.venue.next_open ? ` Öppnar ${esc(_hhmm(r.venue.next_open))}.` : ''} Notisen kommer när det går att handla.</div><div class="dealgrid">${r.waiting.map(d => dealCard(d)).join('')}</div>`;
  else if (r.held.length) body = `<div class="quiet"><b>Köpläge finns, men dina riskregler säger vänta.</b></div><div class="dealgrid">${r.held.map(d => dealCard(d)).join('')}</div>`;
  else body = `<div class="quiet"><b>Inget köpläge just nu – avvakta.</b> Att inte handla är också ett beslut. Notis kommer när ${r.focus_mode === 'alla' ? 'något' : 'Nasdaq'} går in i köpläge och går att handla.</div>`;
  const out = r.outside || [], hid = out.length ? `<div class="small mut">${out.length} ${out.length === 1 ? 'läge' : 'lägen'} i andra tillgångar visas inte, eftersom du fokuserar på Nasdaq (${esc(out.slice(0, 4).join(', '))}${out.length > 4 ? ' m.fl.' : ''}). Ändra under fliken Nasdaq.</div>` : '';
  box.innerHTML = `<div class="dealsbox">${head}${body}${hid}<div class="small mut dl-foot">Inga order läggs av appen – du köper själv hos Avanza och trycker sedan ”Jag köpte”. Planen är ingen prognos och ingen garanti.</div></div>`;
  box.querySelectorAll('[data-open]').forEach(b => b.onclick = () => selectAsset(b.dataset.open));
  box.querySelectorAll('[data-bull]').forEach(b => b.onclick = () => bullModal(b.dataset.bull, b.dataset.bn));
  box.querySelectorAll('[data-tm]').forEach(b => b.onclick = () => timeMachineModal(b.dataset.tm, b.dataset.tn));
  box.querySelectorAll('[data-dbought]').forEach(b => b.onclick = async () => { const d = r.deals.find(x => x.asset_id === b.dataset.dbought); const L = S.lev[d.asset_id];
    try { const p = await api(`/api/asset/${d.asset_id}/playbook${L ? '?lev=' + L : ''}`); boughtModal({ id: d.asset_id, name: d.name }, p); } catch (e) { alert(e.message); } });
}
async function renderCapital() {
  const box = $('#capBox'); if (!box) return;
  let r; try { r = await api('/api/risk'); } catch (e) { box.innerHTML = ''; return; }
  const p = r.profile;
  box.innerHTML = `<div class="capline">Kapital <b>${fmt(p.capital, 0)} kr</b> · risk per affär högst <b>${fmt(p.max_loss_per_trade, 0)} kr</b> · total öppen risk högst <b>${fmt(p.max_open_risk, 0)} kr</b> · dagsförlust högst <b>${fmt(p.daily_loss_limit, 0)} kr</b> <button class="btn sec small" id="capEdit">Ändra kapital</button></div>`;
  $('#capEdit').onclick = () => modal('Ditt kapital för den här strategin', [{ type: 'info', html: '<div class="mut small">Insats och alla förlustgränser räknas om efter kapitalet: 1 % per affär, 3 % total öppen risk, 2 % per dag, 4 % per vecka. Du kan finjustera under Notiser → Dina regler.</div>' }, { name: 'capital', label: 'Kapital (kr)', type: 'number', value: p.capital, step: 'any' }],
    async v => { await api('/api/capital', { method: 'POST', body: { capital: num(v.capital) } }); S._listSig = null; renderCapital(); renderBuyBlock(); }, 'Spara');
}
async function renderProfile(set) {
  const box = $('#profBox'); if (!box) return;
  if (!S._prof) box.innerHTML = '<div class="mut small">Handelsprofiler räknas i bakgrunden – visas så fort de är klara.</div>';
  let r; try { r = set ? await api('/api/profile', { method: 'POST', body: { profile: set } }) : await api('/api/profile'); } catch (e) { if (!S._prof) box.innerHTML = ''; return; }
  clearTimeout(S._profT);
  if (r.pending) S._profT = setTimeout(() => { if ($('#profBox')) renderProfile(); }, 15000);     // frågar igen tills bakgrundsräkningen är klar (blockerar inget)
  if (Object.keys(r.profiles).length) S._prof = r; else if (S._prof) r = { ...S._prof, current: r.current };
  if (!Object.keys(r.profiles).length) { if (!r.pending) box.innerHTML = ''; return; }
  const nm = { standard: 'Standard', stabil: 'Stabil', jamn: 'Jämn', vecka: 'Max 7 dagar' };
  box.innerHTML = `<div class="profbox"><div class="tr-h">Handelsprofil <span class="mut">(samma signaler, olika stop och mål, efter kostnader)</span></div><div class="profrow">${Object.entries(r.profiles).map(([k, v]) => `<button class="prof ${k === r.current ? 'on' : ''}" data-pf="${k}"><b>${nm[k] || k}</b><span>${esc(v.text)}</span>${v.weekly ? `<span class="pf-big"><b class="${v.weekly.avg >= 0 ? 'up' : 'dn'}">${kr(v.weekly.avg)} per vecka</b> · plus i ${fmt(v.weekly.green * 10, 0)} av 10 veckor</span><span class="mut">Sämsta veckan ${kr(v.weekly.worst)}, sämsta fyra veckor ${kr(v.weekly.worst4)}. ${fmt(v.weekly.trades_per_week, 1)} avslut per vecka. Sedan 2016 på ditt kapital.</span>` : ''}</button>`).join('')}</div></div>`;
  box.querySelectorAll('[data-pf]').forEach(b => b.onclick = async () => { if (b.dataset.pf !== r.current) { await renderProfile(b.dataset.pf); S._listSig = null; renderBuyBlock(); } });
}

/* ------------------------------------------------------------ Historik: vinster/förluster i kronor */
S.h = { days: Number(localStorage.getItem('cc.h.days')) || 365, lev: Number(localStorage.getItem('cc.h.lev')) || 5, stake: Number(localStorage.getItem('cc.h.stake')) || 5000, max_open: Number(localStorage.getItem('cc.h.mo')) || 5 };
const kr = x => x == null ? '–' : Math.abs(x) < 0.5 ? '0 kr' : (x >= 0 ? '+' : '−') + fmt(Math.abs(x), 0) + ' kr';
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
const ymd = t => new Date(t * 1000).toLocaleDateString('sv-SE');
async function calendarPanel(r) {
  let closed = []; try { closed = await api('/api/positions?mode=real&state=closed'); } catch (e) { }
  const src = S.h.src || (closed.length ? 'mine' : 'sys'), daily = {};
  if (src === 'mine') closed.forEach(p => { if (p.closed_at) daily[ymd(p.closed_at)] = (daily[ymd(p.closed_at)] || 0) + p.realized; });
  else r.trades.filter(x => x.exit_ts && x.state === 'stängd').forEach(x => { daily[ymd(x.exit_ts)] = (daily[ymd(x.exit_ts)] || 0) + x.pnl; });
  const now = new Date(), nm = S.h.days <= 90 ? 3 : 6, mx = Math.max(1, ...Object.values(daily).map(Math.abs));
  const months = [...Array(nm)].map((_, k) => new Date(now.getFullYear(), now.getMonth() - k, 1));
  const mhtml = months.map(m => {
    const y = m.getFullYear(), mo = m.getMonth(), nd = new Date(y, mo + 1, 0).getDate(), off = (new Date(y, mo, 1).getDay() + 6) % 7;
    let tot = 0, g = 0, rd = 0, cells = '<i></i>'.repeat(off);
    for (let d = 1; d <= nd; d++) {
      const key = `${y}-${String(mo + 1).padStart(2, '0')}-${String(d).padStart(2, '0')}`, v = daily[key];
      if (v != null) { tot += v; v >= 0 ? g++ : rd++; }
      cells += v == null ? `<b class="cd"><u>${d}</u></b>` : `<b class="cd ${v >= 0 ? 'cg' : 'cr'}" style="--a:${(0.18 + 0.5 * Math.abs(v) / mx).toFixed(2)}"><u>${d}</u><span>${kr(v)}</span></b>`;
    }
    return `<div class="calm"><div class="calh"><b>${m.toLocaleDateString('sv-SE', { month: 'long', year: 'numeric' })}</b><span class="${tot >= 0 ? 'up' : 'dn'}">${kr(tot)}</span><span class="mut small">${g} gröna · ${rd} röda dagar</span></div><div class="calg"><em>mån</em><em>tis</em><em>ons</em><em>tors</em><em>fre</em><em>lör</em><em>sön</em>${cells}</div></div>`;
  }).join('');
  return `<div class="panel"><div class="ptitle">Dag för dag <span class="seg small"><button data-src="mine" class="${src === 'mine' ? 'on' : ''}">Mina affärer</button><button data-src="sys" class="${src === 'sys' ? 'on' : ''}">Systemets uppspelning</button></span></div>
    ${Object.keys(daily).length ? '' : '<div class="mut small">Inga avslutade affärer att visa.</div>'}<div class="calwrap">${mhtml}</div></div>`;
}
async function myTradesPanel() {
  try {
    const [st, closed, open] = await Promise.all([api('/api/stats?mode=real'), api('/api/positions?mode=real&state=closed'), api('/api/positions?mode=real&state=open')]);
    if (!closed.length && !open.length) return '<div class="panel"><div class="ptitle">Mina affärer</div><div class="mut small">Inga registrerade affärer än. Varje köp du registrerar hamnar här och i statistiken.</div></div>';
    const d = t => t ? new Date(t * 1000).toLocaleDateString('sv-SE', { day: 'numeric', month: 'short' }) : '–';
    const row = p => `<tr><td>${esc(p.instrument.name)}</td><td>${d(p.opened_at)}</td><td>${p.state === 'closed' ? d(p.closed_at) : 'öppen'}</td><td>${esc(p.strategy || '–')}</td><td class="r ${(p.state === 'closed' ? p.realized : p.unrealized ?? 0) >= 0 ? 'up' : 'dn'}">${p.state === 'closed' ? kr(p.realized) : p.unrealized == null ? 'ej värderad' : kr(p.unrealized)}</td></tr>`;
    return `<div class="panel"><div class="ptitle">Mina affärer (verkliga)</div>
      <div class="kpis">${[['Resultat', kr(st.realized), st.realized >= 0 ? 'good' : 'bad'], ['Avslutade', st.n_closed, ''], ['Vinstandel', st.win_rate == null ? '–' : fmt(st.win_rate * 100, 0) + ' %', ''], ['Öppna', open.length, '']].map(([l, v, c]) => `<div class="kpi ${c}"><div class="kl">${l}</div><div class="kv2">${v}</div></div>`).join('')}</div>
      <table><tr><th>Produkt</th><th>In</th><th>Ut</th><th>Strategi</th><th class="r">Resultat</th></tr>${[...open, ...closed].slice(0, 30).map(row).join('')}</table></div>`;
  } catch (e) { return ''; }
}
async function renderHistory() {
  const el = $('#home'), H = S.h;
  el.innerHTML = '<h2> Historik</h2><div class="skel"></div><div class="skel"></div>';
  let r; try { r = await api(`/api/history?days=${H.days}&lev=${H.lev}&stake=${H.stake}&max_open=${H.max_open}`); } catch (e) { el.innerHTML = `<div class="errbox">${esc(e.message)}</div>`; return; }
  if (S.page !== 'hist') return;
  const k = r.kpi, seg = (key, opts, fmtf) => `<div class="seg small">${opts.map(o => `<button data-hk="${key}" data-v="${o}" class="${H[key] === o ? 'on' : ''}">${fmtf(o)}</button>`).join('')}</div>`;
  const clsN = { index: 'Index', aktier: 'Aktier', 'råvaror': 'Råvaror' };
  const kpi = (lab, val, cls = '', sub = '') => `<div class="kpi ${cls}"><div class="kl">${lab}</div><div class="kv2">${val}</div>${sub ? `<div class="ks">${sub}</div>` : ''}</div>`;
  const tab = (obj, nm) => Object.entries(obj).sort((a, b) => b[1].pnl - a[1].pnl).map(([n, v]) => `<tr><td>${esc(nm[n] || n)}</td><td class="r">${v.n}</td><td class="r">${fmt(v.wins / v.n * 100, 0)} %</td><td class="r ${v.pnl >= 0 ? 'up' : 'dn'}"><b>${kr(v.pnl)}</b></td></tr>`).join('');
  const maxm = Math.max(1, ...r.months.map(m => Math.abs(m.pnl)));
  const mine = await myTradesPanel(), cal = await calendarPanel(r);
  el.innerHTML = `<div class="hist-head"><div><h2> Historik</h2><div class="sub">Vad systemets köplägen hade gett – vinster och förluster i kronor.</div></div>
    <div class="hist-ctl"><label>Period</label>${seg('days', [90, 365, 1095], v => v === 90 ? '3 mån' : v === 365 ? '1 år' : '3 år')}<label>Hävstång</label>${seg('lev', [1, 2, 3, 5, 10, 20], v => 'x' + v)}<label>Insats/affär</label>${seg('stake', [1000, 5000, 10000], v => fmt(v, 0))}<label>Max samtidiga</label>${seg('max_open', [1, 3, 5, 10], v => v)}</div></div>
    ${cal}
    ${mine}
    <div class="warnbox"> ${esc(r.note)}</div>
    <div class="kpis">${kpi('Resultat', kr(k.pnl), k.pnl >= 0 ? 'good' : 'bad', `${k.trades} avslutade affärer${k.open ? ' · ' + k.open + ' öppen' : ''}`)}${kpi('Vinstandel', k.win_rate == null ? '–' : fmt(k.win_rate * 100, 0) + ' %', '', `${k.stops} stop · ${k.targets} mål · ${k.timeouts} tid`)}${kpi('Snitt vinst / förlust', `<span class="up">${kr(k.avg_win)}</span><br><span class="dn">${kr(k.avg_loss)}</span>`, 'two')}${kpi('Vinstfaktor', k.profit_factor == null ? '–' : fmt(k.profit_factor, 2), '', 'vinster ÷ förluster')}${kpi('Största nedgång', kr(k.max_drawdown), 'bad', `sämsta affär ${kr(k.worst)}`)}</div>
    <div class="panel"><div class="ptitle">Ackumulerat resultat</div>${equitySvg(r.curve)}</div>
    <div class="panel"><div class="ptitle">Per månad</div><div class="months">${r.months.map(m => `<div class="mcol" title="${esc(m.month)}: ${kr(m.pnl)} (${m.n} affärer)"><div class="mbar ${m.pnl >= 0 ? 'up' : 'dn'}" style="height:${Math.max(3, Math.abs(m.pnl) / maxm * 70)}px"></div><div class="ml">${esc(m.month.slice(2))}</div></div>`).join('') || '<div class="mut small">–</div>'}</div></div>
    <div class="two-col"><div class="panel"><div class="ptitle">Inriktning</div><table><tr><th></th><th class="r">Affärer</th><th class="r">Vinst</th><th class="r">Resultat</th></tr>${tab(r.by_class, clsN)}</table></div>
    <div class="panel"><div class="ptitle">Strategi</div><table><tr><th></th><th class="r">Affärer</th><th class="r">Vinst</th><th class="r">Resultat</th></tr>${tab(r.by_strategy, {})}</table></div></div>
    <div class="panel"><div class="ptitle">Affärer – in och ut</div><table><tr><th>Marknad</th><th>In</th><th>Ut</th><th>Hur</th><th class="r">Resultat</th></tr>${r.trades.slice(0, 40).map(x => { const d = t => new Date(t * 1000).toLocaleDateString('sv-SE', { day: 'numeric', month: 'short' }); return `<tr><td>${esc(x.name)}<div class="mut small">${esc(x.strategy_name)}</div></td><td>${d(x.signal_ts)}<div class="mut small">${fmt(x.entry)}</div></td><td>${x.exit_ts ? d(x.exit_ts) : 'pågår'}<div class="mut small">${fmt(x.exit_px)}</div></td><td>${esc(x.reason)}${x.bars ? '<div class="mut small">' + x.bars + ' dagar</div>' : ''}</td><td class="r ${x.pnl >= 0 ? 'up' : 'dn'}"><b>${kr(x.pnl)}</b><div class="mut small">${pct(x.ret * 100)}</div></td></tr>`; }).join('')}</table></div>
    <div class="safety">Förra utfallet är ingen prognos. Strategierna är valda på denna historik och har ingen bevisad fördel mot slump totalt sett. Följ utvecklingen i fliken Framåttest.</div>`;
  el.querySelectorAll('[data-src]').forEach(b => b.onclick = () => { S.h.src = b.dataset.src; renderHistory(); });
  el.querySelectorAll('[data-hk]').forEach(b => b.onclick = () => { const key = b.dataset.hk; H[key] = Number(b.dataset.v); localStorage.setItem('cc.h.' + (key === 'max_open' ? 'mo' : key), H[key]); renderHistory(); });
}
const LESSONS = [
  [' Så läser du ett diagram', `<p>Varje <b>stapel</b> är en dag. Grön = priset steg, röd = priset föll. Streckerna upp och ner visar dagens högsta och lägsta pris.</p><p><b>Stöd</b> är en nivå där priset ofta vänt uppåt förut (ett golv). <b>Motstånd</b> är där det ofta vänt nedåt (ett tak). Ju fler gånger en nivå hållit, desto starkare.</p><p>Staplarna längst ned är <b>volym</b> – hur mycket som handlades. Hög volym vid en stor rörelse betyder att många brydde sig.</p>`, 'Förklara det jag ser'],
  [' Stop-loss – din nödbroms', `<p>Innan du köper bestämmer du <b>vilket pris du ger upp vid</b>. Går priset dit säljer du direkt och accepterar en liten förlust i stället för att hoppas.</p><p><b>Exempel:</b> du köper för 10 000 kr och sätter stop 3 % under. Utlöses den förlorar du ca 300 kr. Utan stop kan förlusten växa till 2 000 kr, 5 000 kr eller mer.</p><p>Viktigt: över natten och helger kan priset <b>hoppa förbi</b> din stop (gap). Den skyddar inte helt.</p>`, 'Vad betyder stop-loss?'],
  [' Hur mycket ska jag satsa?', `<p>En vanlig tumregel: riskera <b>högst 1 %</b> av dina pengar per affär. Har du 100 000 kr är det 1 000 kr som du kan förlora om stoppen utlöses.</p><p>Satsningen räknas baklänges: <i>insats = det du accepterar att förlora ÷ stop-avståndet</i>. Med stop 4 under och 1 000 kr risk blir insatsen 25 000 kr.</p><p>Börja <b>mycket mindre</b> än så när du lär dig.</p>`, 'Hur mycket bör jag satsa?'],
  [' Risk/reward på en minut', `<p>Jämför hur mycket du kan <b>förlora</b> med hur mycket du kan <b>vinna</b>. Förlorar du 2 % om det går fel och vinner 6 % om det går rätt är det 1 : 3.</p><p>Även med 1 : 3 behöver du inte ha rätt varje gång – men om målet är nära och stoppen är långt bort är affären sällan värd det. Systemet kräver minst ungefär 1 : 2.</p>`, 'Vad är risk/reward?'],
  [' Varför hävstång är farligt', `<p><b>Hävstång</b> förstorar rörelsen. Med x10 blir 1 % i tillgången ca 10 % i din produkt – åt båda hållen.</p><p>Guldet kan lätt röra sig 3 % på en dag. Med x10 är det <b>±30 %</b> på en dag, och faller det 10 % är produkten i princip värdelös. Dagliga BULL/BEAR-produkter tappar dessutom värde i hackig marknad även om priset står still.</p><p>Våra tester visar att systemets regler <b>inte</b> är bevisat bättre än slump – därför är hävstång extra riskabelt.</p>`, 'Vad är hävstång?'],
  [' Framåttest – så övar du utan pengar', `<p>Framåttestet är <b>låtsashandel som sker av sig självt</b>: varje gång systemet ger ett köpläge skrivs det upp, och när det avslutats (mål, stop eller tid) ser du vad det hade gett – med riktiga kurser och utan att riskera något.</p><ol><li>Öppna <b>Framåttest</b>.</li><li>Titta på <b>Köpkorten uppspelade i kronor</b> och <b>Är det bevisat?</b>.</li><li>Låt det gå ett par månader. Under tiden: håll dig borta från riktiga pengar om du inte vet vad du gör.</li></ol><p>Vänta tills det finns minst <b>30 avslutade affärer</b> och beviskortet ser bra ut innan du ens överväger riktiga pengar. Handlar du på riktigt: registrera affären i appen så larmar den vid stop och mål.</p>`, 'Vad är Framåttestet?'],
  [' Känslor: tre regler', `<p><b>FOMO</b> (rädsla att missa något) får dig att köpa när priset redan rusat. <b>Hämnd</b> får dig att öka satsningen efter en förlust. Båda är de vanligaste sätten att förlora pengar.</p><p>Tre regler: 1) Följ planen du skrev <i>innan</i> du köpte. 2) Efter två förluster i rad: pausa. 3) Öka aldrig risken för att ta igen en förlust.</p>`, 'Hur undviker jag att handla på känslor?'],
  [' Vad systemet kan – och inte kan', `<p><b>Kan:</b> visa var det händer, förklara lägen i klartext, räkna ut stop och mål, varna när något förändras.</p><p><b>Kan inte:</b> förutsäga marknaden. Alla våra tester på 10–50 års data visar att reglerna ännu <b>inte</b> slår slumpen. Använd det som övning och som en prioriteringslista för vad du bör titta på – aldrig som en garanti.</p><p>Systemet köper och säljer aldrig något åt dig, och det är inte finansiell rådgivning.</p>`, 'Kan jag lita på analysen?'],
];
function renderLearn(el) {
  el.innerHTML = `<div class="mut small" style="margin-bottom:8px">Åtta korta lektioner. Klicka för att öppna – och fråga AI:n om något är oklart.</div>` +
    LESSONS.map((l, i) => `<details class="lesson" ${i === 0 ? 'open' : ''}><summary>${l[0]}</summary><div class="lb">${l[1]}<p><button class="btn sec small" data-q="${esc(l[2])}"> Fråga AI om detta</button></p></div></details>`).join('');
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
  $('#bellCount').textContent = o.alerts_unack; const fv = $('#foot'); if (fv && o.version && !fv.dataset.v) { fv.dataset.v = 1; fv.insertAdjacentHTML('beforeend', ` · version ${esc(o.version)}`); }
  const st = $('#stor'); if (o.storage_warning) { st.style.display = ''; st.textContent = ' Data sparas inte permanent'; st.title = o.storage_warning; } else st.style.display = 'none';
  const ev = o.evidence, pe = $('#evid');
  if (!ev) { pe.textContent = 'Strategi: ej testad ⓘ'; pe.className = 'pill evidwarn'; pe.title = 'Systemets regler har inte testats mot slump än. Behandla förslagen som övningsmaterial. (Kör testet i avancerat läge → fliken Bevis.)'; }
  else { pe.textContent = 'Strategi: ' + ({ PRELIMINÄRT_OK: 'preliminärt OK', EJ_BEVISAD: 'ej bevisad', OTILLRÄCKLIGT: 'för lite data' }[ev.verdict] || ev.verdict) + ' ⓘ';
    pe.className = 'pill ' + (ev.verdict === 'PRELIMINÄRT_OK' ? 'evidok' : ev.verdict === 'EJ_BEVISAD' ? 'evidbad' : 'evidwarn'); pe.title = ev.text + ' Förenklat: en "ej bevisad" strategi har i tester inte varit bättre än slump. Öva med paper trading.'; }
}
const CLSL = ['råvaror', 'index', 'aktier'], CLSN = { 'råvaror': 'Råvaror', index: 'Index', aktier: 'Aktier' };
const buyItems = () => (S.scan?.items || []).filter(i => i.signal && i.signal.kind === 'buy');
function renderAssets() {
  const o = S.overview; if (!o) return;
  if (S.q) return renderSearch();
  const live = Object.fromEntries(o.assets.map(a => [a.id, a])), mg = i => ({ ...i, ...(live[i.id] ? { price: live[i.id].price, change_pct: live[i.id].change_pct } : {}) });
  const items = (S.scan?.items || []).filter(i => i.cls === S.cls).map(mg), buys = buyItems().map(mg), bid = new Set(buys.map(i => i.id));
  const rest = items.filter(i => !bid.has(i.id)).sort((a, b) => (b.heat || 0) - (a.heat || 0));
  $('#clsName').textContent = `${CLSN[S.cls]} · ${items.length}`;
  const sig = JSON.stringify([S.cls, S.assetId, S.bq, buys.map(i => [i.id, i.change_pct]), rest.map(i => [i.id, i.change_pct, i.market_open, i.bull])]);
  if (sig === S._listSig) return; S._listSig = sig;
  const pend = items.filter(i => i.tier === 'pending').length;
  $('#assetList').innerHTML = `<div class="hsec buyh"><span>Köpläge nu</span><b>${S.bq ? buys.filter(i => S.bq[i.id] !== false).length : buys.length}${S.bq && buys.some(i => S.bq[i.id] === false) ? ' <small class="mut">+' + buys.filter(i => S.bq[i.id] === false).length + ' väntar</small>' : ''}</b></div>` + (buys.map(i => assetRow(i, true)).join('') || '<div class="inact-note">Inga just nu</div>') +
    `<div class="hsec"><span>${CLSN[S.cls]} – bevakas</span><b>${rest.length}</b></div><div class="inact-note">Går in i köpläge direkt när de uppfyller strategin${pend ? ` · ${pend} analyseras` : ''}</div>` + rest.map(i => assetRow(i, false)).join('');
  bindAssetClicks();
}
function stepCls(d) { S.cls = CLSL[(CLSL.indexOf(S.cls) + d + CLSL.length) % CLSL.length]; localStorage.setItem('cc.cls', S.cls); S._listSig = null; $('#assetList').scrollTop = 0; renderAssets(); }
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
const mkt = i => i.bull === 'open' ? '<span class="mk on" title="Marknaden och certifikatens handelsplats är öppna – BULL går att handla nu">● BULL öppen</span>' : i.bull === 'venue' ? '<span class="mk warn" title="Underliggande marknad rör sig men BULL/BEAR-handeln är stängd (kväll/natt/helg/helgdag) – du kan inte köpa eller sälja nu">● marknad öppen · BULL stängd</span>' : mktOld(i);
const mktOld = i => i.market_open === false ? '<span class="mk off" title="Marknaden är stängd – kursen rör sig inte just nu">● stängd</span>' : i.market_open ? '<span class="mk on" title="Marknaden är öppen – kursen rör sig live">● online</span>' : '';
function sigBadge(i) { const g = SIG[(i.signal || {}).kind || 'none']; return g[1] ? `<span class="sig ${g[0]}" title="${esc(i.signal.text)}">${esc(i.signal.text)}</span>` : ''; }
function assetRow(i, big) {
  const up = (i.spark && i.spark.length > 1) ? i.spark[i.spark.length - 1] >= i.spark[0] : (i.change_pct ?? 0) >= 0;
  return `<div class="asset heat ${big ? '' : 'compact'} ${isActive(i) ? '' : 'dim'} ${i.signal && i.signal.kind === 'buy' ? 'buyrow' : ''} ${i.id === S.assetId ? 'sel' : ''}" data-id="${i.id}">
    <div><div class="nm">${esc(i.name)}</div>
    <div class="sub">${i.signal && i.signal.kind === 'buy' ? sigBadge(i) : ''}${mkt(i)}</div></div>
    <div class="pr">${spark(i.spark, up)}<div class="${(i.change_pct ?? 0) >= 0 ? 'up' : 'dn'} small">${pct(i.change_pct)}</div></div>
    </div>`;
}
window.addEventListener('unhandledrejection', ev => {
  const b = $('#netBanner'); if (!b) return; ev.preventDefault();
  b.hidden = false; b.textContent = 'Något gick fel: ' + String((ev.reason && ev.reason.message) || ev.reason || 'okänt fel') + ' – försök igen.';
  clearTimeout(window._ubT); window._ubT = setTimeout(() => { if (!netFail.scan && !netFail.ov) b.hidden = true; }, 8000);
});
const netFail = { scan: 0, ov: 0, at: { scan: 0, ov: 0 } };
function netMark(k, ok) {
  netFail[k] = ok ? 0 : netFail[k] + 1; if (ok) netFail.at[k] = Date.now();
  const b = $('#netBanner'); if (!b) return;
  const bad = netFail.scan >= 2 || netFail.ov >= 2;
  if (bad) { const t = Math.max(netFail.at.scan, netFail.at.ov); b.hidden = false; b.textContent = `Ingen kontakt med servern${t ? ' sedan ' + new Date(t).toLocaleTimeString('sv-SE', { hour: '2-digit', minute: '2-digit' }) : ''} – kurserna du ser kan vara gamla. Försöker igen automatiskt.`; }
  else if (netFail.stale && netFail.stale.length) { b.hidden = false; b.textContent = `Bakgrundsjobb har stannat (${netFail.stale.join(', ')}) – larm och köpsignaler kan utebli. Servern bör startas om.`; }
  else if (!netFail.scan && !netFail.ov) b.hidden = true;
}
async function pollScanner() {
  if (document.hidden) return;
  try { S.scan = await api('/api/scanner'); netMark('scan', true); } catch (e) { netMark('scan', false); return; }
  try {
    const all = buyItems(); S.bq = {};
    if (all.length) { try { (await api('/api/buy/queue?ids=' + all.map(x => x.id).join(','))).forEach(q => S.bq[q.asset_id] = q.allowed); } catch (e) { S.bq = null; } }
    const ok = all.filter(i => !S.bq || S.bq[i.id] !== false), held = all.length - ok.length, el = $('#buyNow');
    el.style.display = all.length ? '' : 'none';
    el.textContent = ok.length ? `${ok.length} köpläge${ok.length > 1 ? 'n' : ''} nu` : `${held} köpläge${held > 1 ? 'n' : ''} väntar (riskregler)`;
    el.title = ok.map(i => i.name).join(', ') + (held ? ` · väntar: ${all.filter(i => S.bq && S.bq[i.id] === false).map(i => i.name).join(', ')}` : '');
    el.onclick = () => { S.q = ''; $('#assetSearch').value = ''; gotoPage('home'); };
    renderAssets(); if (S.home && S.page === 'home') renderBuyBlock();
    if (S.scan.items.some(i => i.tier === 'pending')) { clearTimeout(S.scanT); S.scanT = setTimeout(pollScanner, 5000); }
  } catch (e) { console.error(e); }                       // renderfel är inget nätverksfel
}
async function pollOverview() {
  if (document.hidden) return;
  try { S.overview = await api('/api/overview'); netFail.stale = S.overview.stale_jobs || []; netMark('ov', true); } catch (e) { netMark('ov', false); return; }
  try { if (!S.assetId) S.assetId = S.overview.assets[0]?.id; renderTicker(); renderAssets(); renderHead(); } catch (e) { console.error(e); }
}

/* detail tabs under chart */
const DGROUPS = { analysis: 1, lev: 1, news: 1 };
function renderDetail() {
  const a = S.analysis, el = $('#detailBody');
  if (!a) return;
  if (!a.ok) { el.innerHTML = a.pending ? `<div class="mut">${esc(a.error)}</div>` : `<div class="errbox">${esc(a.error || 'Ingen analys')}</div>`; return; }
  if (S.detailTab === 'news') { const k = a.asset_id + ':' + Math.floor(Date.now() / 6e5); if (S.newsKey !== k || !el.querySelector('.nwbox')) { S.newsKey = k; detailNews(a, el); } }      // ritas inte om vid varje analysuppdatering
  else if (S.detailTab === 'lev') detailPlan(a, el); else detailSummary(a, el);
}

/* right column */
async function renderRight() {
  const T = S.rightTab, el = $('#rightBody');
  document.querySelectorAll('#rightTabs button').forEach(b => b.classList.toggle('on', b.dataset.t === T));
  try {
    if (T === 'stats') await renderStats(el); else await renderPositions(el);
  } catch (e) { el.innerHTML = `<div class="errbox">${esc(e.message)}</div>`; }
}
const ST = { OK: 'OK', MANUELL: 'manuell kurs', GAMMAL: 'gammal kurs', SAKNAS: 'kurs saknas', MODELL: 'modell' };
function planBlock(p) {
  const L = p.levels, u = p.underlying?.price, e = p.underlying?.entry || L.entry, lev = p.instrument.type !== 'plain' ? p.instrument.leverage : 1;
  const frac = u != null ? Math.max(0, Math.min(1, (u - L.stop) / (L.t1 - L.stop))) : null;
  const hold = p.plan?.plan?.horizon_bars, days = Math.floor((Date.now() / 1000 - p.opened_at) / 86400 * 5 / 7);
  const est = u != null && e ? (u / e - 1) * 100 * lev : null, chg = S.overview?.assets.find(x => x.id === p.asset_id)?.change_pct;
  return `<div class="planbox"><div class="plan-row"><span class="dn">Stop ${fmt(L.stop)}</span><span class="mut">Entry ${fmt(e)}</span><span class="up">Mål ${fmt(L.t1)}</span></div>
    ${frac != null ? `<div class="plan-bar"><i style="width:${(frac * 100).toFixed(0)}%"></i></div>` : ''}
    <div class="small mut">${hold ? `Handelsdag ca ${days}. Ge upp efter ${hold} handelsdagar oavsett resultat${days >= hold ? ' – tiden är slut, sälj' : ''}` : ''}</div>
    ${chg != null && lev > 1 ? `<div class="small mut">Idag beräknat <b class="${chg >= 0 ? 'up' : 'dn'}">${pct(chg * lev)}</b> (underliggande ${pct(chg)} × ${lev}). Visar Avanza 0,00 % har produkten inte uppdaterats.</div>` : ''}
    ${est != null && lev > 1 ? `<div class="small mut">Produkten ca <b class="${est >= 0 ? 'up' : 'dn'}">${est >= 0 ? '+' : ''}${fmt(est, 1)} %</b> (uppskattning, x${lev}).</div>` : ''}</div>`;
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
  <div class="small mut">Produktkurs: <b>${pr.price != null ? fmt(pr.price, 4) : '–'}</b> <span class="badge">${ST[pr.status] || pr.status}</span>${pr.ts ? ' · ' + dt(pr.ts) : ''} · underliggande ${fmt(p.underlying?.price)}${(() => { const f = p.underlying?.freshness; if (!f) return ''; const bad = ['CACHAD', 'NO_DATA'].includes(f.state) || (f.state === 'FÖRSENAD' && (f.age_s || 0) > 900); return ` <span class="badge ${bad ? 'dn' : ''}" title="${esc(f.note || '')}">${esc(f.label || f.state)}${f.age_s > 300 && ['FÖRSENAD', 'CACHAD'].includes(f.state) && f.age_s < 86400 ? ' · ' + Math.round(f.age_s / 60) + ' min gammal' : ''}</span>`; })()} (${pct(p.underlying?.move_pct)} sedan entry)</div>
  <div class="small mut">Realiserat hittills ${fmt(p.realized)} · avgifter ${fmt(p.fees_total)}</div>`}
  ${(p.warnings || []).map(w => w.startsWith('Ingen tillförlitlig kurs') ? '<div class="small mut">Ange produktkursen för exakt värde.</div>' : `<div class="warnbox">${esc(w)}</div>`).join('')}
  ${p.levels ? planBlock(p) : ''}
  ${real && (p.trades || []).length ? `<details class="more"><summary>Registrerade affärer (${p.trades.length})</summary><table>${p.trades.map(t => `<tr><td>${t.side === 'buy' ? 'Köp' : 'Sälj'}</td><td class="r">${fmt(t.qty, 4)} st</td><td class="r">@ ${fmt(t.price, 4)}</td><td class="mut small">${dt(t.ts)}</td><td class="r"><button class="btn sec small" data-deltrade="${t.id}" title="Ta bort felregistrerad affär ur appens logg (påverkar inte mäklaren)">Ta bort</button></td></tr>`).join('')}</table></details>` : ''}
  ${(p.hints || []).filter(h => ['critical', 'high'].includes(h.sev)).slice(0, 2).map(h => `<div class="hint ${h.sev}">${esc(h.text)}</div>`).join('')}
  ${p.pending_version ? `<div class="warnbox">AI föreslår ändrad plan (v${p.pending_version}). Din plan är oförändrad tills du godkänner.<div class="row"><button class="btn small" data-a="accept">Godkänn ändring</button><button class="btn sec small" data-a="dismiss">Behåll min plan</button><button class="btn sec small" data-a="why">Visa orsak</button></div></div>` : ''}
  ${p.state === 'open' || p.state === 'PENDING' ? `<div class="row">${real ? '<button class="btn small" data-a="sell">Registrera försäljning</button><button class="btn sec small" data-a="buy">Registrera köp</button><button class="btn sec small" data-a="quote">Ange produktkurs</button>' : '<button class="btn small" data-a="close">Stäng virtuellt</button>'}<button class="btn sec small" data-a="chart">Visa i chart</button></div>` : ''}</div>`;
}
async function renderPositions(el) {
  const [paper, real] = await Promise.all([api('/api/positions?mode=paper'), api('/api/positions?mode=real')]);
  const sect = (t, cls, arr, hint) => `<div class="sec-t"><span class="badge ${cls}">${t}</span> ${hint}</div>` + (arr.length ? arr.map(posCard).join('') : '<div class="mut small">Inga.</div>');
  const simple = isSimple();
  const realEmpty = '<div class="mut small">Inga affärer än.</div>';
  el.innerHTML = `<div class="row" style="margin:0 0 8px"><button class="btn small" id="newReal">+ Registrera affär manuellt</button>${simple ? '' : '<button class="btn sec small" id="acct">Virtuellt kapital</button>'}</div>` +
    `<div class="sec-t"><span class="badge real">MINA AFFÄRER</span></div>` + (real.length ? real.map(posCard).join('') : realEmpty) +
    ((!simple || paper.length) ? sect('ÖVNING (låtsas)', 'paper', paper, '') : '');
  if ($('#newReal')) $('#newReal').onclick = () => realModal({}); if ($('#acct')) $('#acct').onclick = acctModal;
  const all = [...paper, ...real];
  el.querySelectorAll('.card').forEach(c => {
    const p = all.find(x => String(x.id) === c.dataset.id); if (!p) return;
    const on = (a, f) => { const b = c.querySelector(`[data-a=${a}]`); if (b) b.onclick = f; };
    c.querySelectorAll('[data-deltrade]').forEach(b => b.onclick = async () => {
      if (!confirm('Ta bort den här affären ur appens logg? Det påverkar inte din verkliga handel hos mäklaren, bara loggen här.')) return;
      b.disabled = true;
      try { await api('/api/real/trades/' + b.dataset.deltrade, { method: 'DELETE' }); } catch (e) { alert(e.message); }
      renderRight();
    });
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
  ${k('Avkastning', s.return_pct_on_deployed == null ? '–' : pct(s.return_pct_on_deployed))}${k('Avslutade', s.n_closed)}${k('Vinstprocent', s.win_rate == null ? '–' : fmt(s.win_rate * 100, 0) + '%')}${k('Största nedgång', fmt(s.max_drawdown) + (s.max_drawdown_pct_of_capital != null ? ' (' + fmt(s.max_drawdown_pct_of_capital, 1) + '%)' : ''))}
  ${k('Snitt vinst', fmt(s.avg_win))}${k('Snitt förlust', fmt(s.avg_loss))}${k('Vinstfaktor', fmt(s.profit_factor))}${k('Totalt insatt', fmt(s.total_deployed))}</div>
  ${s.mode === 'paper' ? `<div class="small mut">Virtuellt kapital ${fmt(s.capital)} · ledigt ${fmt(s.cash)}</div>` : ''}
  ${s.note ? `<div class="warnbox">${esc(s.note)} (position ${s.positions_without_price.join(', ')})</div>` : ''}
  ${['asset', 'strategy'].map(g => Object.keys(s['by_' + g]).length ? `<div class="sec-t">Per ${g === 'asset' ? 'tillgång' : 'strategi'}</div><table>${Object.entries(s['by_' + g]).map(([n, v]) => `<tr><td>${esc(n)}</td><td class="r">${v.n} st</td><td class="r ${v.pnl >= 0 ? 'up' : 'dn'}">${fmt(v.pnl)}</td></tr>`).join('')}</table>` : '').join('')}
  ${s.plan_vs_outcome.length ? `<div class="sec-t">AI-förslag vs utfall</div><table><tr><th>Tillgång</th><th class="r">Planerad R/R</th><th class="r">Utfall (R, underl.)</th><th class="r">P/L</th></tr>${s.plan_vs_outcome.map(x => `<tr><td>${esc(x.asset)}</td><td class="r">${fmt(x.planned_rr, 1)}</td><td class="r">${x.underlying_result_R == null ? '–' : fmt(x.underlying_result_R, 1)}</td><td class="r">${fmt(x.realized_pnl)}</td></tr>`).join('')}</table>` : ''}</div>`;
}
async function renderStats(el) {
  const [r, p] = await Promise.all([api('/api/stats?mode=real'), api('/api/stats?mode=paper')]);
  el.innerHTML = '<div class="warnbox">Verkliga och simulerade resultat redovisas alltid separat och summeras aldrig ihop.</div>' + statBlock(r) + statBlock(p);
}
const HOLDP = x => (x >= 0 ? '+' : '−') + fmt(Math.abs(x) * 100, 1) + ' %';
function holdLine(h, when) {
  if (!h) return '';
  return `<div class="infobox"><b>Jämför: bara äga Nasdaq 100</b> utan hävstång. ${esc(when)}: <b class="${h.ret >= 0 ? 'up' : 'dn'}">${HOLDP(h.ret)}</b>${h.pnl != null ? `. Med lika mycket pengar i marknaden som affärerna hade i snitt (${fmt(h.exposure, 0)} kr) blir det <b class="${h.pnl >= 0 ? 'up' : 'dn'}">${kr(h.pnl)}</b>, med största nedgång ${kr(h.max_drawdown)}` : ''}.</div>`;
}
function lockCard(r) {
  const l = r.lock, v = r.verdict; if (!l) return '';
  const p = l.previous, c = { 'FORTSÄTT': 'ok', 'STOPPA': 'bad', 'OGILTIGT': 'bad' }[v.code] || '';
  return `<div class="card" id="lockCard"><h3><span>Låst test</span><span class="badge ${l.ok ? 'ok' : 'bad'}">${l.ok ? 'Reglerna är låsta' : 'Reglerna har ändrats'}</span></h3>
    <ul class="ul">${l.rules.map(t => `<li class="small">${esc(t)}</li>`).join('')}</ul>
    <div class="small"><b>Gränsen, bestämd ${esc(l.locked)}:</b> ${esc(l.pass.why)}</div>
    <div class="small" style="margin-top:6px"><b>Läget nu:</b> <span class="badge ${c}">${esc(v.code)}</span> ${esc(v.text)}${v.mean != null ? ` Snitt ${HOLDP(v.mean)} på ${v.n} indexaffärer, ${v.turns} månadsskiften av 3.` : ''}</div>
    ${v.nasdaq.n ? `<div class="small" style="margin-top:6px"><b>Nasdaq 100 i X${v.nasdaq.lev}, ${fmt(v.nasdaq.stake, 0)} kr per köp:</b> ${v.nasdaq.n} avslutade, <b class="${v.nasdaq.kr >= 0 ? 'up' : 'dn'}">${kr(v.nasdaq.kr)}</b></div>` : ''}
    <div class="small mut" style="margin-top:6px">${esc(l.pass.limits)}</div>
    <div class="small mut" style="margin-top:6px">Förra testet (${esc(p.period)}): ${p.closed} avslutade affärer, ${p.wins} med vinst, totalt ${kr(p.sum_kr)}. ${esc(p.note)}</div></div>`;
}
async function renderForward(el) {
  const r = await api('/api/forward'), w = r.window, pc = x => x == null ? '–' : (x >= 0 ? '+' : '') + fmt(x * 100, 1) + ' %';
  const clsN = { 'index': 'Index', 'aktier': 'Aktier', 'råvaror': 'Råvaror' };
  const head = `<div class="card"><h3><span> Framåttest ${esc(w.start)} → ${r.lock ? esc(r.lock.end) : w.days + ' dagar'}</span><span class="badge">${w.finished ? 'KLART' : w.started ? 'dag ' + w.day + ' av ' + w.days : 'startar ' + esc(w.start)}</span></h3>
    <div class="prog"><i style="width:${Math.round(w.day / w.days * 100)}%"></i></div>
    <div class="small mut">Systemet spelar upp alla köplägen sedan start och räknar vad de hade gett (stop/mål/tid, kostnader). Ingen order läggs. Efter ${w.days} dagar får du en utvärdering av vad som funkade och missade.</div></div>` + lockCard(r) + holdLine(r.nasdaq_hold, 'Under testet hittills');
  const notes = r.notes.map(n => `<div class="warnbox">${esc(n)}</div>`).join('');
  const t = r.total, lv = L => t[L];
  const sum = r.trades.length ? `<div class="card"><h3>Totalt</h3><table><tr><th></th><th class="r">Signaler</th><th class="r">Dagar</th><th class="r">Avslutade</th><th class="r">Vinst</th><th class="r">Snitt</th><th class="r">Mittersta</th><th class="r">Sämsta</th></tr>
    ${['1', '2', '3', '4', '5', '10', '15', '20'].map(L => `<tr><td>x${L}</td><td class="r">${lv(L).signals}</td><td class="r">${lv(L).days}</td><td class="r">${lv(L).closed}</td><td class="r">${lv(L).win == null ? '–' : fmt(lv(L).win * 100, 0) + ' %'}</td><td class="r ${lv(L).mean >= 0 ? 'up' : 'dn'}">${pc(lv(L).mean)}</td><td class="r">${pc(lv(L).median)}</td><td class="r dn">${pc(lv(L).worst)}</td></tr>`).join('')}</table></div>` : '';
  const cls = Object.entries(r.by_class).map(([c, v]) => `<tr><td><b>${esc(clsN[c] || c)}</b></td><td class="r">${v['5'].signals}</td><td class="r">${v['5'].closed}</td><td class="r">${v['5'].win == null ? '–' : fmt(v['5'].win * 100, 0) + ' %'}</td><td class="r ${v['5'].mean >= 0 ? 'up' : 'dn'}">${pc(v['5'].mean)}</td><td class="r">${v['5'].stops}/${v['5'].targets}/${v['5'].timeouts}</td></tr>`).join('');
  const byc = cls ? `<div class="card"><h3>Inriktning (x5)</h3><table><tr><th>Klass</th><th class="r">Signaler</th><th class="r">Klara</th><th class="r">Vinst</th><th class="r">Snitt</th><th class="r" title="stop / mål / tid">S/M/T</th></tr>${cls}</table></div>` : '';
  const vs = r.vs_backtest.length ? `<div class="card"><h3>Live mot backtest (x5)</h3><table><tr><th>Strategi</th><th class="r">Live</th><th class="r">Backtest</th></tr>${r.vs_backtest.map(x => `<tr><td>${esc(clsN[x.cls] || x.cls)} · ${esc(x.name)}${x.enough ? '' : ' <span class="mut small">(för få)</span>'}</td><td class="r">${pc(x.live_mean)} <span class="mut small">n=${x.live_n}, ${x.signal_days} dagar</span></td><td class="r">${pc(x.backtest_mean)}</td></tr>`).join('')}</table></div>` : '';
  const tr = r.trades.length ? `<div class="sec-t">Senaste signaler</div><table><tr><th>Datum</th><th>Marknad</th><th>Utfall</th><th class="r">x5</th></tr>${r.trades.slice().reverse().map(x => `<tr><td>${new Date(x.signal_ts * 1000).toLocaleDateString('sv-SE')}</td><td>${esc(x.name)}<div class="mut small">${esc(x.strategy_name)}</div></td><td>${esc(x.reason)}${x.bars ? ' · ' + x.bars + ' d' : ''}</td><td class="r ${x.ret['5'] >= 0 ? 'up' : 'dn'}">${pc(x.ret['5'])}</td></tr>`).join('')}</table>` : '';
  const ki = `<details class="more"><summary>Kända svagheter (${r.known_issues.length})</summary><ul class="ul">${r.known_issues.map(k => `<li class="small">${esc(k)}</li>`).join('')}</ul></details>`;
  el.innerHTML = head + '<div id="fwdRep"></div><div id="fwdEv"></div>' + notes + sum + byc + vs + tr + ki;
  el.insertAdjacentHTML('beforeend', '<div id="fwdAuto"></div>');
  el.insertAdjacentHTML('afterbegin', '<div id="fwdExec"></div>');
  renderExecLab();
  renderReplay();
  renderEvidence();
  renderAutopsy();
}
async function renderExecLab() {
  const box = $('#fwdExec'); if (!box) return;
  box.innerHTML = '<div class="card"><h3>Utförandelabb: hur ska man köpa?</h3><div class="mut small">Räknar 400 sätt att köpa och gå ur på hela historiken…</div></div>';
  let r; try { r = await api('/api/execlab'); } catch (e) { box.innerHTML = `<div class="errbox">${esc(e.message)}</div>`; return; }
  if (!$('#fwdExec')) return;
  const pc = (x, d = 2) => x == null ? '–' : (x >= 0 ? '+' : '−') + fmt(Math.abs(x) * 100, d) + ' %';
  const nm = { 'nasdaq-100': 'Nasdaq 100', xixic: 'Nasdaq Composite', sp500: 'S&P 500' };
  const tbl = r.results.map(x => `<details class="more"><summary>${esc(nm[x.asset_id] || x.asset_id)} · ${esc(x.strategy)} <span class="mut small">${x.n_signals} signaler ${x.from}–${x.to}${x.walk_forward ? ' · walk-forward: <b>' + esc(x.walk_forward.verdict) + '</b>' : ''}</span></summary>
    <div style="overflow-x:auto"><table class="bulltbl"><tr><th>Ingång</th><th class="r">Fylls</th><th class="r">Snitt x1</th><th class="r">Snitt x5</th><th class="r">mot signalkurs (x5)</th></tr>${x.entries.map(e => `<tr><td>${esc(e.label)}</td><td class="r">${fmt(e.fill_rate * 100, 0)} %</td><td class="r">${pc(e.mean_x1)}</td><td class="r ${e.mean_x5 >= 0 ? 'up' : 'dn'}">${pc(e.mean_x5)}</td><td class="r">${e.diff_x5_ci ? pc(e.diff_x5) + ' <span class="mut small">(' + pc(e.diff_x5_ci[0], 1) + ' … ' + pc(e.diff_x5_ci[1], 1) + ')</span>' : '–'}</td></tr>`).join('')}</table></div>
    ${x.walk_forward ? `<div class="small" style="margin:6px 0">Walk-forward ${x.walk_forward.years[0]}–${x.walk_forward.years[1]} (${x.walk_forward.n_oos} affärer): valt utförande ${pc(x.walk_forward.selected_mean_x3)} mot standardplanen ${pc(x.walk_forward.baseline_mean_x3)} per affär i X3. Skillnad ${pc(x.walk_forward.diff_x3)} (intervall ${pc(x.walk_forward.diff_ci[0])} … ${pc(x.walk_forward.diff_ci[1])}).</div>` : ''}
    <div class="small mut">Känslighet, stop (rader) × mål (kolumner), snitt per signal i X3, köp på signalkursen:</div><div style="overflow-x:auto"><table class="bulltbl"><tr><th></th>${x.heatmap.targets.map(t => `<th class="r">${t == null ? 'inget mål' : 'mål ' + t}</th>`).join('')}</tr>${x.heatmap.close0.map((row, i) => `<tr><td>stop ${x.heatmap.stops[i]}</td>${row.map((v, j) => `<td class="r ${v >= 0 ? 'up' : 'dn'}${x.plan.stop_atr === x.heatmap.stops[i] && x.plan.target_atr === x.heatmap.targets[j] ? ' bestrow' : ''}">${pc(v)}</td>`).join('')}</tr>`).join('')}</table></div></details>`).join('');
  box.innerHTML = `<div class="card"><h3>Utförandelabb: hur ska man köpa?</h3><div style="font-size:16px;margin:4px 0 8px"><b>${esc(r.recommendation.headline)}</b></div><ul class="ul">${r.recommendation.lines.map(l => `<li class="small">${esc(l.trim())}</li>`).join('')}</ul>${tbl}<div class="small mut" style="margin-top:6px">Hela historiken (US-index sedan 1970-talet), 400 sätt att köpa/gå ur, kostnader inräknade, före courtage. Beslut tas bara på walk-forward (varje år väljs på tidigare år) med intervall klustrade per månad – aldrig på det som ser bäst ut i efterhand.</div></div>`;
}
async function renderAutopsy() {
  const box = $('#fwdAuto'); if (!box) return;
  box.innerHTML = '<div class="mut small">Analyserar varje köpläge…</div>';
  let r; try { r = await api('/api/forward/autopsy'); } catch (e) { box.innerHTML = `<div class="errbox">${esc(e.message)}</div>`; return; }
  if (!$('#fwdAuto')) return;
  const pc = x => x == null ? '–' : (x >= 0 ? '+' : '−') + fmt(Math.abs(x) * 100, 1) + ' %';
  if (!r.signals.length) { box.innerHTML = '<div class="card"><h3>Efterhandsanalys</h3><div class="small mut">Inga köplägen i testfönstret än. Varje läge analyseras här automatiskt när det uppstått: samma signal testad med olika köp, och vad charten gjorde.</div></div>'; return; }
  const vs = r.variant_summary.map(v => `<tr><td>${esc(v.entry)}</td><td>${esc(v.exit)}</td><td class="r">${v.n}</td><td class="r">${fmt(v.win * 100, 0)} %</td><td class="r ${v.mean >= 0 ? 'up' : 'dn'}">${pc(v.mean)}</td><td class="r ${v.mean_x5 >= 0 ? 'up' : 'dn'}">${pc(v.mean_x5)}</td><td class="r dn">${pc(v.worst_x5)}</td></tr>`).join('');
  const sg = r.signals.slice().reverse().map(s => `<details class="more"><summary>${new Date(s.signal_ts * 1000).toLocaleDateString('sv-SE')} · ${esc(s.name)} <span class="mut small">${esc(s.strategy_name || '')}</span></summary><ul class="ul">${s.lines.map(l => `<li class="small">${esc(l)}</li>`).join('')}</ul><div style="overflow-x:auto"><table class="bulltbl"><tr><th>Ingång</th><th>Utgång</th><th>Utfall</th><th class="r">Tillgång</th><th class="r">x3</th><th class="r">x5</th><th class="r">x10</th></tr>${s.variants.map(v => `<tr><td>${esc(v.entry)}</td><td>${esc(v.exit)}</td><td>${esc(v.state)}${v.days ? ' · ' + v.days + ' d' : ''}</td><td class="r ${v.ret >= 0 ? 'up' : 'dn'}">${pc(v.ret)}</td><td class="r">${pc(v.lev['3'])}</td><td class="r">${pc(v.lev['5'])}</td><td class="r">${pc(v.lev['10'])}</td></tr>`).join('')}</table></div></details>`).join('');
  box.innerHTML = `<div class="card"><h3>Efterhandsanalys: samma läge, olika köp</h3><div class="small mut">${esc(r.note)}</div>${vs ? `<div style="overflow-x:auto"><table class="bulltbl"><tr><th>Ingång</th><th>Utgång</th><th class="r">n</th><th class="r">Vinst</th><th class="r">Snitt</th><th class="r">Snitt x5</th><th class="r">Sämsta x5</th></tr>${vs}</table></div>` : ''}</div><div class="card"><h3>Varje köpläge: vad hände i charten?</h3>${sg}</div>`;
}
S.fwdSince = localStorage.getItem('cc.fwd.since') || 'start';
const REASON = s => String(s).startsWith('mål') ? 'Mål' : String(s).startsWith('stop') ? 'Stop' : s === 'tid' ? 'Tid ut' : s === 'öppen' ? 'Öppen' : s;
async function renderReplay() {
  const box = $('#fwdRep'); if (!box) return;
  box.innerHTML = '<div class="skel"></div>';
  let r; try { r = await api('/api/forward/replay?since=' + S.fwdSince); } catch (e) { box.innerHTML = `<div class="errbox">${esc(e.message)}</div>`; return; }
  if (!$('#fwdRep')) return;
  const k = r.kpi, opts = [['start', 'Sedan teststart'], ['90', '3 mån bakåt'], ['180', '6 mån bakåt'], ['365', '1 år bakåt'], ['all', 'Allt (2016→)']];
  const kp = (lab, val, cls = '', sub = '') => `<div class="kpi ${cls}"><div class="kl">${lab}</div><div class="kv2">${val}</div>${sub ? `<div class="ks">${sub}</div>` : ''}</div>`;
  const rows = r.trades.slice(0, 60).map(x => `<tr><td>${new Date(x.signal_ts * 1000).toLocaleDateString('sv-SE')}</td><td>${esc(x.name)}<div class="mut small">BULL X${x.lev} · ${esc(x.strategy_name)}</div></td><td class="r">${fmt(x.stake, 0)}</td>
    <td>${REASON(x.reason)}${x.state === 'öppen' ? '' : ' · ' + x.bars + ' d'}</td><td class="r ${x.pnl >= 0 ? 'up' : 'dn'}"><b>${kr(x.pnl)}</b></td></tr>`).join('');
  box.innerHTML = `<div class="card"><h3><span>Köpkorten uppspelade i kronor</span><span class="badge">${esc('profil ' + ({ standard: 'Standard', stabil: 'Stabil', jamn: 'Jämn', vecka: 'Max 7 dagar' }[r.profile] || r.profile || 'Standard'))}</span></h3>
    <div class="seg small">${opts.map(([v, t]) => `<button data-fs="${v}" class="${S.fwdSince === v ? 'on' : ''}">${t}</button>`).join('')}</div>
    <div class="small mut" style="margin:6px 0">Kapital ${fmt(r.capital, 0)} kr, risk ${fmt(r.risk_kr, 0)} kr per affär, högst ${r.max_positions} samtidiga positioner och ${fmt(r.max_open_risk, 0)} kr öppen risk, hävstång enligt köpkorten. Före teststarten är det in-sample (strategierna valdes på den historiken, men tillgångsurvalet görs utan framtidsinformation): det visar beteende och inget löfte.</div>
    ${r.before_start ? '<div class="warnbox">Bakåtblick, inte test: strategierna är valda på den här datan.</div>' : ''}
    <div class="kpis">${kp('Resultat', kr(k.pnl), k.pnl >= 0 ? 'up' : 'dn', r.kpi.pnl_pct == null ? '' : (k.pnl_pct >= 0 ? '+' : '−') + fmt(Math.abs(k.pnl_pct), 1) + ' % av kapitalet')}${kp('Avslutade', k.closed, '', `${k.open} öppna`)}${kp('Vinst i', k.win == null ? '–' : fmt(k.win * 10, 0) + ' av 10')}${kp('Mål / stop / tid', `${k.targets} / ${k.stops} / ${k.timeouts}`)}${kp('Största nedgång', kr(k.max_drawdown), 'dn')}${kp('Öppet nu', kr(k.open_pnl), k.open_pnl >= 0 ? 'up' : 'dn')}</div>
    ${r.weekly ? `<div class="kpis">${kp('Snitt per vecka', kr(r.weekly.avg), r.weekly.avg >= 0 ? 'up' : 'dn', `${r.weekly.weeks} veckor` + (r.weekly.avg_ci ? ` · 95 %: ${kr(r.weekly.avg_ci[0])} till ${kr(r.weekly.avg_ci[1])}${r.weekly.avg_ci[0] <= 0 ? ' (kan vara noll)' : ''}` : ''))}${r.weekly.dsr ? kp('Sannolikt > 0 (DSR)', fmt(r.weekly.dsr.prob_after_22_trials * 100, 0) + ' %', r.weekly.dsr.prob_after_22_trials >= 0.95 ? 'up' : '', `efter avdrag för 22 prövade strategier (utan avdrag ${fmt(r.weekly.dsr.prob_single * 100, 0)} %). Över 95 % = hållbart`) : ''}${kp('Plusveckor', fmt(r.weekly.green * 10, 0) + ' av 10', '', `${fmt(r.weekly.red * 10, 0)} minus, ${fmt(r.weekly.flat * 10, 0)} utan avslut`)}${kp('Sämsta vecka', kr(r.weekly.worst), 'dn', r.weekly.worst4 == null ? '' : 'fyra i rad ' + kr(r.weekly.worst4))}${kp('Bästa vecka', kr(r.weekly.best), 'up')}${kp('Avslut per vecka', fmt(r.weekly.trades_per_week, 1))}${r.weekly.sharpe != null ? kp('Risk/avkastning (Sharpe)', fmt(r.weekly.sharpe, 2), '', 'jämförelse: ett alltid-långt riskskalat index hade Sharpe ca 0,7 (1971–2026, andra regler; RESEARCH §3)') : ''}</div>` : ''}
    ${r.weekly && r.capital ? goalCard(r) : ''}
    ${r.weekly && r.weekly.mc ? `<div class="infobox"><b>Hur kan nästa period gå?</b> Slumpar fram nya perioder ur de verkliga veckorna (3 000 gånger, i block om 4 veckor):<table><tr><th>Period</th><th class="r">Plus</th><th class="r">Mitten</th><th class="r">1 av 20 sämre än</th><th class="r">Sämsta nedgång (1 av 20)</th></tr>${Object.entries(r.weekly.mc).filter(([h, m]) => m).map(([h, m]) => `<tr><td>${h} veckor</td><td class="r">${fmt((1 - m.p_loss) * 100, 0)} %</td><td class="r ${m.final.median >= 0 ? 'up' : 'dn'}">${(m.final.median >= 0 ? '+' : '−') + fmt(Math.abs(m.final.median) * 100, 1)} %</td><td class="r dn">${(m.final.p05 >= 0 ? '+' : '−') + fmt(Math.abs(m.final.p05) * 100, 1)} %</td><td class="r dn">−${fmt(Math.abs(m.mdd.p05) * 100, 1)} %</td></tr>`).join('')}</table><div class="small mut">Av kapitalet. Det är spridningen i historiska utfall, inte ett löfte: en sämre period än historiens sämsta är alltid möjlig.</div></div>` : ''}
    <div class="small mut">${k.signals} köpsignaler, ${k.taken} fick plats. ${r.skipped.platser} hoppades över för att alla ${r.max_positions} platser var upptagna, ${r.skipped.risk} för total risk${r.skipped.exponering ? ', ' + r.skipped.exponering + ' för hävstångsexponering' : ''}${r.skipped['samma tillgång'] ? ', ' + r.skipped['samma tillgång'] + ' för att tillgången redan var öppen' : ''}. Med dina regler och långa hållningstider blir det få affärer: platserna är flaskhalsen.</div>
    ${r.hindsight_pnl != null && k.taken > 0 ? `<div class="infobox"><b>Urval av tillgångar:</b> en tillgång får handlas först när dess egna tidigare affärer varit lönsamma (ingen framtidsinformation i det valet). Strategierna och utgångsreglerna per klass är däremot valda på hela historiken. Om man i efterhand bara hade valt tillgångar som blev bra hade resultatet blivit ${kr(r.hindsight_pnl)}${r.hindsight_pnl > k.pnl ? ' – det är för snällt och går inte att upprepa' : ' – här var efterhandsvalet inte bättre, så urvalet gör ingen stor skillnad'}.</div>` : ''}
    ${r.order_mc ? `<div class="infobox"><b>Hur mycket är tur i turordningen?</b> När flera köplägen kommer samma dag och platserna inte räcker väljer systemet de mest volatila först. Slumpas den ordningen ${r.order_mc.runs} gånger blir resultatet mellan ${kr(r.order_mc.p05)} och ${kr(r.order_mc.p95)} (mitten ${kr(r.order_mc.median)}, plus i ${fmt(r.order_mc.share_positive * 10, 0)} av 10 körningar, största nedgång i mitten ${kr(r.order_mc.mdd_median)}). Breda spann betyder att resultatet beror mycket på vilka som råkade få plats.</div>` : ''}
    ${r.cost_sensitivity ? `<div class="infobox"><b>Om handeln blir dyrare</b> (courtage ${fmt(r.fees_total, 0)} kr ingår redan, enligt dina inställningar):<table>${r.cost_sensitivity.filter(c => c.pnl != null).map(c => `<tr><td>${esc(c.label)}</td><td class="r ${c.pnl >= 0 ? 'up' : 'dn'}"><b>${kr(c.pnl)}</b></td></tr>`).join('')}</table>${r.cost_sensitivity.filter(c => c.per_trade != null).map(c => `<div class="small mut">${esc(c.label)}: ca ${fmt(c.per_trade, 0)} kr per affär. Små insatser med fast minimicourtage blir därför snabbt olönsamma.</div>`).join('')}</div>` : ''}
    ${holdLine(r.nasdaq_hold, 'Under samma tid')}
    ${equitySvg(r.curve)}
    <div class="small mut">Resultatet varierar kraftigt från vecka till vecka. Titta på hela perioden, inte på de senaste veckorna.</div>
    ${rows ? `<table><tr><th>Signal</th><th>Marknad</th><th class="r">Insats</th><th>Utfall</th><th class="r">Resultat</th></tr>${rows}</table>` : '<div class="mut small" style="padding:10px">Inga köpsignaler i perioden än.</div>'}${r.trades.length > 60 ? '<div class="small mut">Visar de 60 senaste av ' + r.trades.length + ' affärer.</div>' : ''}</div>`;
  box.querySelectorAll('[data-fs]').forEach(b => b.onclick = () => { S.fwdSince = b.dataset.fs; localStorage.setItem('cc.fwd.since', S.fwdSince); renderReplay(); });
}
async function renderEvidence() {
  const box = $('#fwdEv'); if (!box) return;
  box.innerHTML = '<div class="skel"></div>';
  let r; try { r = await api('/api/stats/evidence'); } catch (e) { box.innerHTML = `<div class="errbox">${esc(e.message)}</div>`; return; }
  if (!$('#fwdEv')) return;
  const d = r.day_level, pa = r.per_asset;
  const pct = (v, dd = 2) => v == null ? '–' : (v >= 0 ? '+' : '−') + fmt(Math.abs(v) * 100, dd) + ' %';
  const rows = r.rows.map(x => `<tr><td>${esc(CLSN[x.cls] || x.cls)} · ${esc(x.name)}</td><td class="r">${x.n}</td><td class="r">${pct(x.mean)}<div class="mut small">slumpköp ${pct(x.control)}</div></td><td class="r ${x.excess >= 0 ? 'up' : 'dn'}"><b>${pct(x.excess)}</b><div class="mut small">${x.excess_ci ? pct(x.excess_ci[0]) + ' till ' + pct(x.excess_ci[1]) : ''}</div></td><td class="r"><span class="badge ${x.holm ? 'ok' : ''}">${esc(x.verdict)}</span></td></tr>`).join('');
  box.innerHTML = `<div class="card"><h3>Är det bevisat? (matematiken)</h3>
    <div class="small mut">${r.n_trades} avslutade affärer på ${r.signal_days} olika signaldagar, utan hävstång och efter kostnader. Affärer samma dag räknas som en observation, eftersom marknader rör sig ihop. Det som mäts är hur mycket BÄTTRE strategin är än att köpa på måfå i samma tillgång, med samma stop/mål/tid och samma trendläge. Annars räknas bara marknadens uppgång som "bevis".</div>
    ${d ? `<div class="kpis"><div class="kpi"><div class="kl">Överskott mot slumpköp per signaldag</div><div class="kv2 ${d.mean >= 0 ? 'up' : 'dn'}">${pct(d.mean)}</div><div class="ks">${d.mean_ci ? pct(d.mean_ci[0]) + ' till ' + pct(d.mean_ci[1]) + ' (95 %)' : ''}</div></div>
      <div class="kpi"><div class="kl">Dagar med plus</div><div class="kv2">${fmt(d.win * 10, 1)} av 10</div><div class="ks">${d.win_ci ? fmt(d.win_ci[0] * 10, 1) + ' till ' + fmt(d.win_ci[1] * 10, 1) : ''}</div></div>
      <div class="kpi"><div class="kl">Chans att det bara är slump</div><div class="kv2">${d.p == null ? '–' : d.p < 0.001 ? 'under 0,1 %' : fmt(d.p * 100, 1) + ' %'}</div><div class="ks">Låg siffra = bättre. Räknat på överskottet, inte på snittet.</div></div></div>
      <div class="infobox">${esc(d.text)}</div>` : ''}
    <table><tr><th>Grupp</th><th class="r">Affärer</th><th class="r">Snitt per affär</th><th class="r">Överskott mot slump</th><th class="r">Dom</th></tr>${rows}</table>
    ${pa && pa.groups > 0 ? `<div class="warnbox">Per tillgång: ${pa.groups} kombinationer testade, ${pa.p05} ser bra ut, men ${fmt(pa.expected_by_chance, 0)} väntas av ren tur och ${pa.holm} klarar korrigering för många tester. Slutsats: ingen enskild tillgång håller, och inte heller grupperna ovan är mer än svaga indikationer (se Dom-kolumnen).</div>` : '<div class="warnbox">För få avslutade affärer för att säga något än – inga slutsatser dras.</div>'}
    <div class="small mut">${esc(r.note)} Starkt stöd på historik är inte en garanti: marknaden kan ändras och vi har sett resultatet innan vi valde strategi.</div></div>`;
}
async function renderEvents(el) {
  const [ev, nt] = await Promise.all([api('/api/events?limit=80'), api('/api/notify')]);
  const on = nt.channels && nt.channels.length;
  const setup = on ? `<div class="notibox ok"> Mobilnotiser <b>på</b> (${esc(nt.channels.join(', '))}). Du får en notis när ett köpläge dyker upp, när målet är nått, vid stop och när tiden är slut. Köpnotisen innehåller produkt, insats och nivåer i kr, inga kontouppgifter.
      <div class="row"><button class="btn sec small" id="ntTest">Skicka testnotis</button><button class="btn sec small" id="ntGen">Byt kanalnamn</button></div>
      <div class="small mut" style="margin-top:6px">Kanal: <code>${esc(nt.topic || '(via Telegram)')}</code></div></div>`
    : `<div class="notibox"> <b>Få notis i mobilen när det är dags att köpa</b>
      <ol class="steps"><li>Installera appen <b>ntfy</b> (gratis, iPhone/Android).</li><li>Tryck <b>Skapa min kanal</b> nedan.</li><li>I ntfy: tryck + och skriv in kanalnamnet som visas.</li></ol>
      <div class="row"><button class="btn" id="ntGen">Skapa min kanal</button></div></div>`;
  const sub = nt.topic ? `<div class="small" style="margin-top:6px">I ntfy-appen: prenumerera på <code>${esc(nt.topic)}</code> (server ${esc(nt.server.replace('https://', ''))}). Håll namnet hemligt – den som känner till det kan läsa dina notiser.</div>` : '';
  const host = nt.public ? `<div class="warnbox"> <b>Så här får du notiser på riktigt (Render):</b><br>1) Gratis Render sover efter 15 min utan besök – då skickas inga notiser. Lägg en gratis pingtjänst (t.ex. UptimeRobot) som öppnar <code>${esc(location.origin)}/healthz</code> var 5:e minut.<br>2) Appen glömmer inställningar vid ny version. ${nt.env_topic ? 'Kanalnamnet ligger redan som NTFY_TOPIC i Render ✓' : (nt.topic ? `Lägg kanalnamnet <code>${esc(nt.topic)}</code> i Render → Environment som <b>NTFY_TOPIC</b>.` : 'Skapa kanalen och lägg den sedan i Render → Environment som <b>NTFY_TOPIC</b>.')}</div>` : '';
  el.innerHTML = setup + sub + host + `<div class="row" style="margin:10px 0 8px"><button class="btn sec small" id="ack">Markera som lästa</button><a class="btn sec small" href="/api/export" download>Ladda ner säkerhetskopia (affärer, inställningar)</a><button class="btn sec small" id="impBtn">Läs in säkerhetskopia</button><input type="file" id="impFile" accept=".json,application/json" style="display:none"></div><div class="small mut" id="impMsg" style="margin-bottom:8px">Gratis Render glömmer allt vid omstart/ny version. Ladda ner en kopia efter varje registrerad affär och läs in den här efter en omstart – inget som redan finns skrivs över (utom inställningar).</div>` + (ev.length ? ev.map(e => `<div class="hint ${e.severity}"><span class="mut small">${dt(e.ts)} · ${esc(e.kind)}</span><br>${esc(e.message)}</div>`).join('') : '<div class="mut">Inga händelser ännu.</div>');
  $('#ack').onclick = async () => { await api('/api/events/ack', { method: 'POST' }); pollOverview(); renderPage(); };
  const ib = $('#impBtn'), ifl = $('#impFile');
  if (ib && ifl) {
    ib.onclick = () => ifl.click();
    ifl.onchange = async () => {
      const f = ifl.files && ifl.files[0]; if (!f) return;
      try {
        const txt = await f.text();
        const r = await fetch('/api/import', { method: 'POST', headers: { 'X-Requested-With': 'cc', 'Content-Type': 'application/json' }, body: txt });
        const j = await r.json().catch(() => ({}));
        if (!r.ok) throw new Error(j.detail || ('fel ' + r.status));
        const n = Object.entries(j.inserted || {}).filter(([, v]) => v).map(([k, v]) => `${k}: ${v}`).join(', ');
        toast('Inläst: ' + (n || 'inget nytt (allt fanns redan)'));
        renderPage();
      } catch (e) { toast('Kunde inte läsa in: ' + e.message); }
    };
  }
  const g = $('#ntGen'); if (g) g.onclick = async () => { if (on && !confirm('Byta kanalnamn? Du måste prenumerera på det nya i ntfy-appen.')) return; await api('/api/notify/generate', { method: 'POST' }); renderPage(); };
  const t = $('#ntTest'); if (t) t.onclick = async () => { try { await api('/api/notify/test', { method: 'POST' }); toast('Testnotis skickad – kolla mobilen.'); } catch (e) { toast(e.message); } };
}


const RLAB = { capital: 'Riskkapital (kr)', max_loss_per_trade: 'Max förlust per affär (kr)', max_loss_pct_of_stake: 'Max förlust vid stop (% av insats)', max_open_risk: 'Max total öppen risk (kr)', max_leveraged_exposure: 'Max hävstångsexponering (kr)',
  max_positions: 'Max samtidiga positioner', daily_loss_limit: 'Daglig förlustgräns (kr)', weekly_loss_limit: 'Veckovis förlustgräns (kr)', cooldown_losses: 'Paus efter så många förluster i rad', cooldown_hours: 'Pausens längd (timmar)',
  max_leverage: 'Max hävstång', corr_threshold: 'Korrelationsgräns', max_correlated_open: 'Max korrelerade öppna', event_blackout_before_h: 'Ingen entry X h före stor händelse', event_blackout_after_h: 'Ingen entry X h efter', max_daily_atr_swing_pct: 'Max normal dagsrörelse i produkten (%)' };
function limBox(s, t) { return `<div class="card"><h3><span>${t}</span><span class="badge ${s.mode}">${s.mode.toUpperCase()}</span></h3>
  ${s.halts.map(h => `<div class="errbox"> ${esc(h)}</div>`).join('') || '<div class="ok small">Inga spärrar aktiva</div>'}
  <div class="kv"><div>Idag<b class="${s.day_pnl >= 0 ? 'up' : 'dn'}">${fmt(s.day_pnl, 0)}</b></div><div>Veckan<b class="${s.week_pnl >= 0 ? 'up' : 'dn'}">${fmt(s.week_pnl, 0)}</b></div><div>Förluster i rad<b>${s.loss_streak}</b></div><div>Öppna pos.<b>${s.n_open}</b></div>
  <div>Öppen risk<b>${fmt(s.open_risk, 0)}</b></div><div>Exponering<b>${fmt(s.exposure, 0)}</b></div></div></div>`; }
async function renderRisk(el) {
  const [r, cal] = await Promise.all([api('/api/risk'), api('/api/calendar?days=30')]);
  el.innerHTML = limBox(r.real, 'Gränser – verkliga') + limBox(r.paper, 'Gränser – paper') +
    `<div class="sec-t">Dina regler (gäller nya förslag och paper; verkliga affärer varnas efteråt)</div><form id="riskForm" class="gridf">${Object.keys(r.defaults).map(k => `<div class="fld"><label>${esc(RLAB[k] || k)}</label><input name="${k}" type="number" step="any" value="${r.profile[k]}"></div>`).join('')}</form><div class="row"><button class="btn small" id="riskSave">Spara regler</button><span id="riskMsg" class="small"></span></div>
    <div class="sec-t">Händelsekalender (inga nya entries nära stora händelser)</div>
    ${cal.length ? `<table>${cal.map(c => `<tr><td>${dt(c.ts)}</td><td>${esc(c.name)}</td><td>${c.verified ? '<span class="ok small">verifierad</span>' : `<span class="small" style="color:var(--warn)">uppskattad</span> <button class="btn sec small" data-v="${c.id}">Bekräfta</button>`}</td><td><button class="btn dng small" data-d="${c.id}">×</button></td></tr>`).join('')}</table>` : '<div class="mut small">Inga händelser inlästa.</div>'}
    <div class="row"><button class="btn sec small" id="calRef">Uppdatera från Fed</button><button class="btn sec small" id="calAdd">+ Egen händelse</button></div><div class="mut small">FOMC hämtas från federalreserve.gov. Jobbdata och KPI är UPPSKATTADE (BLS blockerar automatisk hämtning) – bekräfta eller rätta datum själv.</div>`;
  $('#riskSave').onclick = async () => { const f = Object.fromEntries(new FormData($('#riskForm'))); Object.keys(f).forEach(k => f[k] = Number(f[k])); try { await api('/api/risk', { method: 'POST', body: f }); $('#riskMsg').textContent = ' Sparat'; renderPage(); } catch (e) { $('#riskMsg').innerHTML = `<span class="no"> ${esc(e.message)}</span>`; } };
  el.querySelectorAll('[data-v]').forEach(b => b.onclick = async () => { await api(`/api/calendar/${b.dataset.v}/verify`, { method: 'POST' }); renderPage(); });
  el.querySelectorAll('[data-d]').forEach(b => b.onclick = async () => { await api(`/api/calendar/${b.dataset.d}`, { method: 'DELETE' }); renderPage(); });
  $('#calRef').onclick = async () => { const r2 = await api('/api/calendar/refresh', { method: 'POST' }); if (r2.error) alert(r2.error); renderPage(); };
  $('#calAdd').onclick = () => modal('Egen händelse', [{ name: 'name', label: 'Namn' }, { name: 'ts', label: 'Tid', type: 'datetime-local' }], async v => { await api('/api/calendar', { method: 'POST', body: { name: v.name, ts: Math.floor(new Date(v.ts).getTime() / 1000) } }); renderPage(); });
}
async function renderCalib(el) {
  let t; try { t = await api('/api/calib'); } catch (e) { return; }
  const E = t.events, sk = k => E[k].garch.skill * 100, nm = { upp10: 'Uppåt efter 10 dagar', upp20: 'Uppåt efter 20 dagar', mal_2_3_10: 'Mål före stop (2/3 ATR, 10 d)', mal_3_6_20: 'Mål före stop (3/6 ATR, 20 d)' };
  const v = t.vol;
  el.insertAdjacentHTML('afterbegin', `<div class="panel"><div class="ptitle"> Sannolikhetsmaskinen – stämmer simuleringarna?</div>
    <div class="small mut">${esc(t.note)} ${t.n_assets} tillgångar, ${fmt(E.upp10.n, 0)} prognoser.</div>
    <table><tr><th>Vad modellen prognostiserar</th><th class="r">Skill mot grundfrekvens</th></tr>${Object.keys(nm).map(k => `<tr><td>${nm[k]}</td><td class="r ${sk(k) >= 0 ? 'up' : 'dn'}">${sk(k) >= 0 ? '+' : ''}${fmt(sk(k), 2)} %</td></tr>`).join('')}
    <tr><td><b>Svängningar (volatilitet), korrelation mot utfall</b></td><td class="r up"><b>${fmt(v.garch.korr, 2)}</b> <span class="mut small">(konstant: ${fmt(v.konstant.korr, 2)})</span></td></tr></table>
    <div class="small" style="margin-top:8px"><b>Så läser du det:</b> noll eller negativ skill = simuleringen vet inte mer än den enkla grundfrekvensen. Riktningen går inte att förutsäga bättre än så. <b>Svängningarna går däremot</b> – och det är där maskinen faktiskt tillför något (riskstorlek, stop-avstånd, hävstång).</div></div>`);
}
async function renderIntraday(el) {
  let r; try { r = await api('/api/intraday'); } catch (e) { return; }
  const t = r.stored || r.pilot, c = r.collect;
  const col = `<table><tr><th>Insamling</th><th class="r">Dagar sparade</th><th class="r">Nästa mål</th></tr>${c.items.map(i => `<tr><td>${esc(i.name)}</td><td class="r">${i.days}${i.from ? ` <span class="mut small">(${esc(i.from)} → ${esc(i.to)})</span>` : ''}</td><td class="r">${i.next_goal ? esc(i.next_goal.label) + ' – ' + i.next_goal.left + ' dagar kvar' : ''}</td></tr>`).join('')}</table>
    ${c.persistent ? '' : `<div class="warnbox"> Tjänsten saknar persistent disk – sparad data kan försvinna vid omstart, och mer än ca 60 dagar kan då inte byggas upp. ${esc(c.warning || '')}</div>`}`;
  let res = '';
  if (t) {
    const rows = Object.entries(t.results).filter(([k]) => k.endsWith('|båda')).map(([k, v]) => { const [n, tg] = k.split('|'); return `<tr><td>${esc(n)} (mål ${tg} R)</td><td class="r">${v.n}</td><td class="r ${v.mean_r >= 0 ? 'up' : 'dn'}">${v.mean_r >= 0 ? '+' : '−'}${fmt(Math.abs(v.mean_r), 2)} R</td><td class="r ${v.excess_r >= 0 ? 'up' : 'dn'}">${v.excess_r >= 0 ? '+' : '−'}${fmt(Math.abs(v.excess_r), 2)} R</td><td class="r">${v.t_excess == null ? '–' : fmt(v.t_excess, 1)}</td></tr>`; }).join('');
    res = `<div class="warnbox"> ${esc(t.note)}</div><table><tr><th>Strategi – ${esc(t.symbol)}, ${t.days} dagar (${esc(t.from)} → ${esc(t.to)})</th><th class="r">Affärer</th><th class="r">Snitt per affär</th><th class="r">Mot slump</th><th class="r">t</th></tr>${rows}</table>
      <div class="small mut" style="margin-top:6px">R = risken per affär (avståndet till stop). Mot slump = jämfört med slumpad entry med samma stop/mål. |t| &lt; 2 = ingen påvisbar skillnad.</div>`;
  }
  let hr = '';
  if (r.pilot && r.pilot.hourly) {
    const rows = Object.values(r.pilot.hourly).flatMap(h => Object.entries(h.results).filter(([k]) => k.endsWith('|båda')).map(([k, v]) => { const [n, tg] = k.split('|'); return `<tr><td>${esc(h.symbol)} · ${esc(n)} (mål ${tg} R)</td><td class="r">${v.n}</td><td class="r ${v.mean_r >= 0 ? 'up' : 'dn'}">${v.mean_r >= 0 ? '+' : '−'}${fmt(Math.abs(v.mean_r), 2)} R</td><td class="r ${v.excess_r >= 0 ? 'up' : 'dn'}">${v.excess_r >= 0 ? '+' : '−'}${fmt(Math.abs(v.excess_r), 2)} R</td><td class="r">${v.t_excess == null ? '–' : fmt(v.t_excess, 1)}</td></tr>`; })).join('');
    const h0 = Object.values(r.pilot.hourly)[0];
    hr = `<div class="sec-t">Timstaplar – ${h0.days} handelsdagar (≈ 2 år)</div><div class="small mut">${esc(h0.note)}</div><table><tr><th>Marknad · strategi</th><th class="r">Affärer</th><th class="r">Snitt</th><th class="r">Mot slump</th><th class="r">t</th></tr>${rows}</table>`;
  }
  el.insertAdjacentHTML('beforeend', `<div class="panel"><div class="ptitle"> Intradag – Nasdaq</div>${hr}${res}${col}</div>`);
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

/* ------------------------------------------------------------- modals */
function modal(title, fields, onOk, okText = 'Spara') {
  const root = $('#modalRoot');
  const html = fields.map(f => f.type === 'info' ? `<div class="fld info">${f.html}</div>` : `<div class="fld" data-f="${f.name}" ${f.showIf ? 'data-showif="' + esc(JSON.stringify(f.showIf)) + '"' : ''}><label>${esc(f.label)}</label>${f.type === 'select' ? `<select name="${f.name}">${f.options.map(o => `<option value="${esc(o[0])}" ${String(o[0]) === String(f.value) ? 'selected' : ''}>${esc(o[1])}</option>`).join('')}</select>` : `<input name="${f.name}" type="${f.type || 'text'}" value="${esc(f.value ?? '')}" ${f.step ? 'step="' + f.step + '"' : ''}>`}${f.hint ? `<div class="hint2">${esc(f.hint)}</div>` : ''}</div>`).join('');
  root.innerHTML = `<div class="back"><form class="modal"><h2>${esc(title)}</h2><div class="grid2">${html}</div><div id="mErr"></div><div class="mfoot"><button type="button" class="btn sec" id="mCancel">Avbryt</button><button class="btn">${okText}</button></div></form></div>`;
  const form = $('.modal', root);
  const vals = () => Object.fromEntries([...new FormData(form).entries()]);
  const upd = () => { const v = vals(); form.querySelectorAll('[data-showif]').forEach(d => { const c = JSON.parse(d.dataset.showif); d.style.display = Object.entries(c).every(([k, a]) => a.includes(v[k])) ? '' : 'none'; }); };
  form.addEventListener('input', upd); upd();
  $('#mCancel').onclick = () => root.innerHTML = '';
  let busy = false;
  form.onsubmit = async e => { e.preventDefault(); if (busy) return; busy = true; const sb = form.querySelector('.mfoot .btn:not(.sec)'); if (sb) { sb.disabled = true; sb.dataset.t = sb.textContent; sb.textContent = 'Sparar…'; }
    try { await onOk(vals()); root.innerHTML = ''; } catch (er) { busy = false; if (sb) { sb.disabled = false; sb.textContent = sb.dataset.t; } $('#mErr').innerHTML = `<div class="errbox">${esc(er.message)}</div>`; } };
}
const num = v => v === '' || v == null ? null : Number(String(v).replace(',', '.'));
function infoModal(title, html, okText = 'Okej', extra = '') {
  const root = $('#modalRoot');
  root.innerHTML = `<div class="back"><div class="modal guide"><h2>${title}</h2>${html}<div class="mfoot">${extra}<button class="btn" id="imOk">${esc(okText)}</button></div></div></div>`;
  $('#imOk').onclick = () => root.innerHTML = '';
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
let chatBusy = false;
$('#chatForm').onsubmit = async e => {
  e.preventDefault(); const q = $('#chatInput').value.trim(); if (!q || chatBusy) return; $('#chatInput').value = ''; if (!$('#chatPanel').classList.contains('open')) { localStorage.setItem('cc.chatopen', '1'); applyChat(); }
  addMsg('user', q);
  chatBusy = true; const btn = $('#chatForm button[type=submit]'); if (btn) btn.disabled = true;
  addMsg('ai', 'Tänker…'); const wait = $('#chatLog').lastElementChild; wait.classList.add('wait');
  const a = S.overview && S.overview.assets.find(x => x.id === S.assetId);
  try { const r = await api('/api/chat', { method: 'POST', body: { question: q, asset_id: S.assetId } }); wait.remove(); addMsg('ai', r.text, [r.note, a ? 'gäller ' + a.name : ''].filter(Boolean).join(' · '), r.refs); }
  catch (er) { wait.remove(); addMsg('ai', 'Fel: ' + er.message); }
  finally { chatBusy = false; if (btn) btn.disabled = false; }
};

/* ------------------------------------------------------------ wiring */
function syncDetailTabs() { document.querySelectorAll('#detailTabs button').forEach(b => b.classList.toggle('on', b.dataset.t === S.detailTab)); renderDetail(); }
document.querySelectorAll('#detailTabs button').forEach(b => b.onclick = () => { S.detailTab = b.dataset.t; syncDetailTabs(); });
document.querySelectorAll('#rightTabs button').forEach(b => b.onclick = () => { S.rightTab = b.dataset.t; renderRight(); });
document.querySelectorAll('#layers input').forEach(i => i.onchange = () => { S.layers[i.dataset.layer] = i.checked; renderDrawings(); lastSig = ''; });
$('#bell').onclick = () => gotoPage('events');

$('#assetSearch').oninput = e => { S.q = e.target.value.trim(); renderAssets(); };

$('#clsPrev').onclick = () => stepCls(-1); $('#clsNext').onclick = () => stepCls(1); $('#clsName').onclick = () => stepCls(1);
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

/* ------------------------------------------------------------ Lärlabb: alla hävstångsnivåer × alla hålltider */
S.lab = { combo: localStorage.getItem('cc.lab.combo') || 'aktier|bb_studs', stop: localStorage.getItem('cc.lab.stop') ?? '', metric: localStorage.getItem('cc.lab.metric') || 'growth' };
const LABN = { 'aktier|bb_studs': 'Aktier – Bollinger-studs', 'index|bb_studs': 'Index – Bollinger-studs', 'index|manadsskifte': 'Index – månadsskifte', 'råvaror|slump': 'Råvaror – slumpat köp', 'aktier|slump': 'Aktier – slumpat köp (jämförelse)', 'index|slump': 'Index – slumpat köp (jämförelse)' };
const LABM = { growth: 'Tillväxt (geometriskt snitt)', kr_mean: 'Snitt kr', win: 'Vinstandel', wiped: 'Sprängda', p5: 'Sämsta 5 %' };

S.mc = { key: localStorage.getItem('cc.mc.key') || 'aktier|bb_studs', lev: Number(localStorage.getItem('cc.mc.lev')) || 3, frac: Number(localStorage.getItem('cc.mc.frac')) || 0.2, n: Number(localStorage.getItem('cc.mc.n')) || 30 };
async function renderMC() {
  const box = document.getElementById('mcBox'); if (!box) return; const Z = S.mc;
  let r; try { r = await api(`/api/montecarlo?key=${encodeURIComponent(Z.key)}&lev=${Z.lev}&frac=${Z.frac}&n=${Z.n}`); } catch (e) { box.innerHTML = ''; return; }
  const keys = [...new Set(r.options.map(o => o.key.split('|').slice(0, 2).join('|')))];
  const sg = (key, opts, f) => `<div class="seg small">${opts.map(v => `<button data-mk="${key}" data-v="${esc(v)}" class="${String(Z[key]) === String(v) ? 'on' : ''}">${f(v)}</button>`).join('')}</div>`;
  const P = x => (x >= 0 ? '+' : '−') + fmt(Math.abs(x * 100), 0) + ' %', p0 = x => fmt(x * 100, 1) + ' %';
  const row = (n, a, b, fm) => `<tr><td>${n}</td><td class="r">${fm(a)}</td><td class="r">${fm(b)}</td></tr>`;
  box.innerHTML = `<div class="panel" style="margin-top:18px"><div class="ptitle">Hur stort kan det svänga? (simulering på gammal data, ingen prognos)</div>
    <div class="warnbox">Strategierna valdes på samma historik och har inte visat någon säker fördel mot slumpköp (se Framåttest → Är det bevisat?). Siffrorna visar spridningen, inte vad du kan förvänta dig. Läs den dåliga kolumnen först.</div>
    <div class="hist-ctl" style="margin:8px 0"><label>Strategi</label>${sg('key', keys, v => esc(LABN[v] || v))}<label>Hävstång</label>${sg('lev', [1, 2, 3, 5, 10], v => 'x' + v)}<label>Del av kapitalet per affär</label>${sg('frac', [0.05, 0.1, 0.2, 0.33], v => Math.round(v * 100) + ' %')}<label>Affärer per år</label>${sg('n', [10, 20, 30, 60], v => v)}</div>
    <table><tr><th></th><th class="r">Slumpad ordning</th><th class="r">Månadsblock (realistiskare)</th></tr>
    ${row('Typiskt år (median)', r.iid.median, r.block.median, P)}${row('Dåligt år (5:e percentilen)', r.iid.p5, r.block.p5, P)}${row('Mycket bra år (överkant, osannolikt)', r.iid.p95, r.block.p95, P)}
    ${row('Andel förlustår', r.iid.loss_years, r.block.loss_years, p0)}${row('Typisk största nedgång', r.iid.dd_median, r.block.dd_median, P)}${row('Dålig största nedgång (95 %)', r.iid.dd_p95, r.block.dd_p95, P)}${row('Risk att tappa hälften av kapitalet', r.iid.lose_half, r.block.lose_half, p0)}${row('Risk att tappa 90 %', r.iid.ruin, r.block.ruin, p0)}</table>
    <div class="small mut" style="margin-top:8px">${r.trades_in_sample} historiska affärer bakom. <b>Månadsblock</b> drar hela månader åt gången, eftersom affärer i samma månad hänger ihop – det ger mer verklighetstrogen risk än ren slump. ${esc(r.note || '')}</div></div>`;
  box.querySelectorAll('[data-mk]').forEach(b => b.onclick = () => { const k = b.dataset.mk; Z[k] = k === 'key' ? b.dataset.v : Number(b.dataset.v); localStorage.setItem('cc.mc.' + k, Z[k]); renderMC(); });
}
async function renderLab() {
  const el = $('#home'), Z = S.lab; let t;
  try { t = await api('/api/leverlab'); } catch (e) { el.innerHTML = `<div class="pagewrap"><h2> Lärlabb</h2><div class="errbox">${esc(e.message)}</div></div>`; return; }
  if (S.page !== 'lab') return;
  const C = t.cells, combos = Object.keys(LABN).filter(k => Object.keys(C).some(c => c.startsWith(k + '|')));
  if (!combos.includes(Z.combo)) Z.combo = combos[0];
  const cell = (L, H) => C[`${Z.combo}|${L}|${H}|${Z.stop}`];
  const val = c => c ? ({ growth: (Math.exp(c.growth) - 1) * 100, kr_mean: c.kr_mean, win: c.win * 100, wiped: c.wiped * 100, p5: c.p5 * 100 })[Z.metric] : null;
  const fm = v => v == null ? '–' : Z.metric === 'kr_mean' ? (v >= 0 ? '+' : '−') + fmt(Math.abs(v), 0) : Z.metric === 'win' || Z.metric === 'wiped' ? fmt(v, 1) + ' %' : (v >= 0 ? '+' : '') + fmt(v, 2) + ' %';
  const colr = v => { if (v == null) return ''; if (Z.metric === 'wiped') return `background:rgba(255,92,108,${Math.min(.75, v / 12)})`;
    const ref = Z.metric === 'win' ? v - 50 : v, sc = Z.metric === 'kr_mean' ? 400 : Z.metric === 'p5' ? 40 : Z.metric === 'win' ? 10 : 1.2, a = Math.min(.7, Math.abs(ref) / sc * .7);
    return Z.metric === 'p5' ? `background:rgba(255,92,108,${Math.min(.7, Math.abs(v) / 100)})` : ref >= 0 ? `background:rgba(46,204,143,${a})` : `background:rgba(255,92,108,${a})`; };
  let best = null; for (const L of t.levs) for (const H of t.holds) { const c = cell(L, H); if (c && (!best || c.growth > best.c.growth)) best = { L, H, c }; }
  const row = L => `<tr><th>x${L}</th>${t.holds.map(H => { const v = val(cell(L, H)); return `<td style="${colr(v)}" title="${esc((cell(L, H) ? cell(L, H).n + ' affärer · snitt ' + pct(cell(L, H).mean * 100) + ' · median ' + pct(cell(L, H).median * 100) : ''))}">${fm(v)}</td>`; }).join('')}</tr>`;
  const sel = (key, opts, f) => `<div class="seg small">${opts.map(([v, l]) => `<button data-lk="${key}" data-v="${esc(v)}" class="${String(Z[key]) === String(v) ? 'on' : ''}">${l}</button>`).join('')}</div>`;
  el.innerHTML = `<div class="pagewrap"><h2> Lärlabb</h2><div class="sub">Samma insats på varje köptillfälle. Alla hävstångsnivåer mot alla hålltider – för att se vad som faktiskt är lönsamt och vad som sprängs.</div>
    <div class="hist-ctl" style="margin:12px 0"><label>Marknad</label>${sel('combo', combos.map(k => [k, LABN[k]]))}<label>Mått</label>${sel('metric', Object.entries(LABM))}<label>Stop</label>${sel('stop', [['', 'Ingen (bara tid)'], ['2', 'Stop 2 ATR']])}</div>
    <div class="panel"><table class="labtbl"><tr><th>Hävstång \ Håll</th>${t.holds.map(H => `<th>${H} d</th>`).join('')}</tr>${t.levs.map(row).join('')}</table></div>
    ${best ? `<div class="idea"><div><span>Bäst i tabellen (vald efter att alla celler setts, in-sample, utan courtage)</span>x${best.L} med ${best.H} dagars håll: ${pct((Math.exp(best.c.growth) - 1) * 100)} per affär (geometriskt snitt) · snitt ${best.c.kr_mean >= 0 ? '+' : '−'}${fmt(Math.abs(best.c.kr_mean), 0)} kr på 5 000 kr · vinstandel ${fmt(best.c.win * 100, 0)} %</div><div><span>Så läser du det</span><b>Tillväxt</b> är det som händer med ditt kapital när du upprepar samma insats: en enda förlust på −100 % väger tungt. Positivt snitt i kronor men negativ tillväxt = du går back i längden.</div></div>` : ''}
    <div class="warnbox"> ${esc(t.note)}</div><div id="mcBox"></div></div>`;
  renderMC();
  el.querySelectorAll('[data-lk]').forEach(b => b.onclick = () => { Z[b.dataset.lk] = b.dataset.v; localStorage.setItem('cc.lab.' + b.dataset.lk, Z[b.dataset.lk]); renderLab(); });
}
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
  const m = { nasdaq: [' Nasdaq', renderNasdaq], radar: [' Radar', renderRadar], fwd: [' Framåttest', renderForward], events: [' Notiser', async b => { await renderEvents(b); const d = document.createElement('div'); d.id = 'riskBox'; b.appendChild(d); try { await renderRisk(d); } catch (e) { d.innerHTML = `<div class="errbox">${esc(e.message)}</div>`; } }], research: [' Bevis', async b => { for (const f of [renderResearch, renderCalib, renderIntraday]) { try { await f(b); } catch (e) { b.insertAdjacentHTML('beforeend', `<div class="errbox">${esc(e.message)}</div>`); } } }], learn: [' Lär dig', renderLearn] }[p];
  if (!m) return renderHome();
  const b = wrap(m[0]); Promise.resolve(m[1](b)).catch(e => { b.innerHTML = `<div class="errbox">${esc(e.message)}</div>`; });
}
document.querySelectorAll('#pages button').forEach(b => b.onclick = () => gotoPage(b.dataset.p));
$('#layBtn').onclick = e => { e.stopPropagation(); $('#layers').hidden = !$('#layers').hidden; };
document.addEventListener('click', e => { if (!e.target.closest('.lay-wrap')) $('#layers').hidden = true; });

(async function boot() {
  initChart(); renderTfs(); await loadGlossary(); applyMode(); showWelcome();
  await pollOverview();
  if (!S.overview?.assets.find(a => a.id === S.assetId)) S.assetId = S.overview?.assets[0]?.id;
  renderAssets(); renderChatChips();
  // Sidan visas FÖRST. Diagram, analys och chatthistorik laddas efteråt utan att blockera (förut väntade Översikt på första tillgångens diagram + analys – minuter på en långsam server).
  if (isSimple()) { const sp = localStorage.getItem('cc.page'); S.page = ['home', 'nasdaq', 'radar', 'hist', 'lab', 'fwd', 'events', 'research'].includes(sp) ? sp : 'home'; showHome(true); renderPage(); }
  else showHome(false);
  setInterval(() => { if (S.home && S.page === 'home') renderHome(); }, 60000);
  pollScanner(); setInterval(pollOverview, 20000); setInterval(pollScanner, 45000);
  setInterval(() => { if (S.assetId && !document.hidden) loadBars(false, true); }, 15000);
  setInterval(() => { if (S.assetId && !document.hidden) loadAnalysis(); }, 90000);
  setInterval(() => { if (!document.hidden) renderRight(); }, 45000);
  (async () => {
    try { const hist = await api('/api/chat/history'); hist.forEach(m => addMsg(m.role === 'user' ? 'user' : 'ai', m.content, m.role === 'user' ? '' : (m.mode || '')));
      if (!hist.length) addMsg('ai', 'Hej!  Fråga mig vad som helst om det du ser. Tryck på en fråga nedan eller skriv egen.'); } catch (e) { }
    try { if (S.assetId) { await loadBars(); await loadAnalysis(); } } catch (e) { console.error(e); }
    renderRight();
  })();
})();

