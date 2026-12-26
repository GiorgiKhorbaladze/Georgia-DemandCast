// Issue #4 browser gates on synthetic data. Exits 1 on any failure. App must run on $DC_URL (default :8599).
// Checks every route at 390 and 1440 px: rendered hit boxes >= 44x44 for every visible interactive
// control (page controls, date/select affordances, help icons, tabs, sidebar open/close, Plotly modebar),
// no horizontal overflow, no app exception, no provider request, visible keyboard focus,
// and language/page kept across a full reload.
const { chromium } = require('playwright');
const URL = process.env.DC_URL || 'http://localhost:8599';
const ROUTES = ['overview','consumption','plan_fact','forecast_fact','methodology','actual','forecasts','history',
                'weather','profiles','models','downloads','quality'];
const PROVIDERS = /gse\.com\.ge|pipeworx|open-meteo|esco\.ge/i;
const SEL = ['button', 'a[href]', '[role="tab"]', '[role="radio"]', 'label[data-testid="stRadioOption"]',
  '[data-testid="stCheckbox"] label', '[data-testid="stToggle"] label', '[data-baseweb="select"] > div',
  '[data-testid="stDateInput"] [data-baseweb="input"]', '[aria-label^="Help for"]', '[data-testid="stTooltipHoverTarget"]',
  '[aria-label="Choose date range"]', '[aria-label="Open"]', '[aria-label^="Scroll tabs"]', '.modebar-btn',
  '[data-testid="stExpandSidebarButton"]', '[data-testid="stSidebarCollapseButton"] button', 'summary'].join(',');
const fails = []; const report = { routes: 0, controls: 0, provider_requests: [] };

async function measure(p) {
  return p.evaluate((sel) => [...document.querySelectorAll(sel)].filter((e) => {
      const r = e.getBoundingClientRect(), s = getComputedStyle(e);
      if (r.width < 1 || r.height < 1 || s.visibility === 'hidden' || s.display === 'none') return false;
      if (e.closest('[data-testid="stSkipLink"], .stSkipLink') || /skip to main/i.test(e.innerText || '')) return false;
      const sb = e.closest('[data-testid="stSidebar"]');               // collapsed sidebar is off-screen
      if (sb && sb.getBoundingClientRect().right <= 0) return false;
      return r.right > 0 && r.left < innerWidth;
    }).map((e) => { const r = e.getBoundingClientRect();
      return { t: (e.getAttribute('aria-label') || e.innerText || e.tagName).slice(0, 30).replace(/\n/g, ' '),
               w: Math.round(r.width * 10) / 10, h: Math.round(r.height * 10) / 10 }; }), SEL);
}

(async () => {
  const b = await chromium.launch();
  for (const width of [390, 1440]) {
    const ctx = await b.newContext({ viewport: { width, height: 900 } });
    const p = await ctx.newPage();
    p.on('request', (r) => { if (PROVIDERS.test(r.url())) report.provider_requests.push(r.url()); });
    for (const route of ROUTES) {
      await p.goto(`${URL}/?page=${route}&lang=en`, { waitUntil: 'load' });
      await p.waitForSelector('[data-testid="stMain"]'); await p.waitForTimeout(2500);
      const where = `${width}px ${route}`;
      if (await p.locator('[data-testid="stException"]').count()) fails.push(`${where}: app exception`);
      const over = await p.evaluate(() => document.documentElement.scrollWidth - innerWidth);
      if (over > 1) fails.push(`${where}: horizontal overflow ${over}px`);
      const clash = await p.evaluate(() => { let n = 0; for (const l of document.querySelectorAll('[role="tablist"]')) {
          const ts = [...l.querySelectorAll('[role="tab"]')];
          for (const t of ts) if (t.scrollWidth > t.clientWidth + 1) n++;             // label clipped or spilling
          for (let i = 1; i < ts.length; i++) if (ts[i].getBoundingClientRect().left < ts[i - 1].getBoundingClientRect().right - 1) n++; }
        return n; });
      if (clash) fails.push(`${where}: ${clash} overlapping/clipped tab label(s)`);
      const plot = p.locator('[data-testid="stPlotlyChart"]').first();
      if (await plot.count()) { await plot.hover(); await p.waitForTimeout(300); }   // reveal the modebar
      let items = await measure(p);
      if (width === 390) {                                               // open the sidebar, measure it, close it
        const open = p.locator('[data-testid="stExpandSidebarButton"]');
        if (await open.count()) { await open.click(); await p.waitForTimeout(700); items = items.concat(await measure(p));
          const close = p.locator('[data-testid="stSidebarCollapseButton"] button');
          if (await close.count()) await close.click(); await p.waitForTimeout(400); }
      }
      report.controls += items.length;
      for (const x of items) if (x.w < 44 || x.h < 44) fails.push(`${where}: "${x.t}" ${x.w}x${x.h}`);
      report.routes++;
    }
    // keyboard: focus ring visible on the first 15 tab stops
    await p.goto(`${URL}/?page=history&lang=en`, { waitUntil: 'load' }); await p.waitForTimeout(2500);
    for (let i = 0; i < 15; i++) { await p.keyboard.press('Tab');
      const ok = await p.evaluate(() => { const e = document.activeElement; if (!e || e === document.body) return true;
        const s = getComputedStyle(e); return (s.outlineStyle !== 'none' && parseFloat(s.outlineWidth) > 0) || s.boxShadow !== 'none'; });
      if (!ok) fails.push(`${width}px keyboard: tab stop ${i + 1} has no visible focus`); }
    // reload keeps language and page
    await p.goto(`${URL}/?page=profiles&lang=en`, { waitUntil: 'load' }); await p.waitForTimeout(2000);
    await p.reload({ waitUntil: 'load' }); await p.waitForTimeout(2500);
    const u = new globalThis.URL(p.url());
    if (u.searchParams.get('lang') !== 'en' || u.searchParams.get('page') !== 'profiles') fails.push(`${width}px reload lost lang/page: ${p.url()}`);
    await ctx.close();
  }
  await b.close();
  if (report.provider_requests.length) fails.push('provider requests: ' + report.provider_requests.join(' '));
  console.log(JSON.stringify({ ...report, failures: fails }, null, 1));
  process.exit(fails.length ? 1 : 0);
})();
