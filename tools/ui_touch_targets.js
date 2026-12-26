// Browser check: lists interactive controls under 44x44 px (excluding none). Usage: node tools/ui_touch_targets.js with the app on :8599. Must print only "modebar 44x44" entries.
const { chromium } = require('playwright');
const SEL = 'button, label[data-testid="stRadioOption"], [role="tab"], a[href], [data-baseweb="input"], [data-baseweb="select"], [data-testid="stWidgetLabel"] + div [role="switch"], label:has(input[type=checkbox])';
async function measure(p, scope) { return p.evaluate(([sel, scope]) => [...document.querySelectorAll(scope + ' ' + sel)]
  .filter(e => { const r = e.getBoundingClientRect(); return r.width > 2 && r.height > 2 && getComputedStyle(e).visibility !== 'hidden' && !e.closest('.modebar'); })
  .map(e => { const r = e.getBoundingClientRect(); return (e.innerText || e.getAttribute('aria-label') || e.tagName).slice(0, 24).replace(/\n/g, ' ') + ` ${Math.round(r.width)}x${Math.round(r.height)}`; })
  .filter(s => { const [w, h] = s.split(' ').pop().split('x').map(Number); return w < 44 || h < 44; }), [SEL, scope]); }
(async () => { const b = await chromium.launch(); const out = {};
  for (const w of [390, 1440]) { const p = await b.newPage({ viewport: { width: w, height: 900 } });
    for (const k of ['overview', 'actual', 'history', 'profiles', 'downloads', 'quality', 'consumption', 'models']) {
      await p.goto('http://localhost:8599/?page=' + k, { waitUntil: 'load' }); await p.waitForTimeout(3000);
      out[`${w}-${k}-main`] = await measure(p, '[data-testid="stMain"]');
      if (k === 'overview') { if (w === 390) { await p.locator('[data-testid="stExpandSidebarButton"]').click(); await p.waitForTimeout(800); }
        out[`${w}-sidebar`] = await measure(p, '[data-testid="stSidebar"]'); }
      out[`${w}-${k}-modebar`] = await p.evaluate(() => { const e = document.querySelector('.modebar-btn'); if (!e) return null; const r = e.getBoundingClientRect(); return `${Math.round(r.width)}x${Math.round(r.height)}`; });
    } await p.close(); }
  console.log(JSON.stringify(out, null, 1)); await b.close(); })();
