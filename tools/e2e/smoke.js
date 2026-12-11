// Röktest av hela gränssnittet med Playwright (kräver `npm i -g playwright` och en körande server).
//   BASE=http://127.0.0.1:8765 TOKEN=<ANALYST_ACCESS_TOKEN eller innehållet i .token> NODE_PATH=$(npm root -g) node tools/e2e/smoke.js
// Besöker alla sidor i tre skärmbredder och rapporterar JS-fel, synliga felrutor och sidled scroll.
const { chromium } = require('playwright');
const BASE = process.env.BASE || 'http://127.0.0.1:8765', TOKEN = process.env.TOKEN || '';
(async () => {
  const b = await chromium.launch(); let bad = 0;
  for (const [w, h] of [[375, 800], [768, 900], [1366, 800]]) {
    const p = await (await b.newContext({ viewport: { width: w, height: h } })).newPage(); const errs = [];
    p.on('pageerror', e => errs.push(e.message)); p.on('console', m => { if (m.type() === 'error') errs.push('console: ' + m.text().slice(0, 100)); });
    await p.goto(BASE + '/?token=' + TOKEN); await p.waitForTimeout(2000);
    const pages = await p.$$eval('[data-p]', els => [...new Set(els.map(e => e.dataset.p))]);
    for (const pg of pages) {
      await p.evaluate(x => { const e = document.querySelector('[data-p="' + x + '"]'); e && e.click(); }, pg); await p.waitForTimeout(1500);
      const r = await p.evaluate(() => ({ err: [...document.querySelectorAll('.errbox:not([hidden])')].map(e => e.textContent.trim().slice(0, 80)).filter(Boolean), sw: document.documentElement.scrollWidth, cw: document.documentElement.clientWidth }));
      if (r.err.length || r.sw > r.cw + 1) { bad++; console.log('PROBLEM', w, pg, JSON.stringify(r)); }
    }
    if (errs.length) { bad++; console.log('JS-FEL', w, errs); }
  }
  console.log(bad ? `${bad} problem` : 'OK: inga fel'); await b.close(); process.exit(bad ? 1 : 0);
})();
