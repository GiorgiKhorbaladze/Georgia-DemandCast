const { chromium } = require('playwright');
(async () => {
  const b = await chromium.launch();
  const keys = "overview consumption plan_fact forecast_fact methodology actual forecasts history weather profiles models downloads quality".split(' ');
  const res = [];
  for (const w of [390, 1440]) for (const lang of ['ka','en']) {
    const ctx = await b.newContext({ viewport: { width: w, height: w === 390 ? 844 : 900 }, deviceScaleFactor: 1 });
    const p = await ctx.newPage();
    for (const k of keys) {
      await p.goto('http://localhost:8599/?page=' + k, { waitUntil: 'load' });
      await p.waitForSelector('[data-testid="stApp"]'); await p.waitForTimeout(2500);
      if (lang === 'en') {
        await p.getByText('English', { exact: true }).first().evaluate(e => e.click());
        await p.waitForTimeout(3500);
      }
      const exc = await p.locator('[data-testid="stException"]').count();
      const months = await p.evaluate(() => (document.body.innerText.match(/\b(Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)\b/g) || []).length);
      const overflow = await p.evaluate(() => document.documentElement.scrollWidth > window.innerWidth + 1);
      const deploy = await p.locator('[data-testid="stAppDeployButton"]').count();
      const f = `/tmp/claude-0/s/905596678490/scratchpad/shots/${w}-${lang}-${k}.png`;
      await p.screenshot({ path: f, fullPage: true });
      res.push({w, lang, k, exc, months, overflow, deploy});
    }
    await ctx.close();
  }
  console.log(JSON.stringify(res));
  await b.close();
})();
