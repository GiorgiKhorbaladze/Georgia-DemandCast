// Visit the public Streamlit app so it does not fall asleep (Community Cloud sleeps apps after
// 12 h without traffic). Presses the wake button if shown, then requires the app's own marker
// (the "Georgia DemandCast" title) to appear; exits nonzero otherwise. Sends no data.
// Usage: node tools/wake_app.js [url]
const { chromium } = require('playwright');
const URL = process.argv[2] || 'https://georgia-demandcast.streamlit.app/';
const MARKER = /Georgia\s*DemandCast/;
// Test hook only: scales the marker waits (default 1). tools/wake_app_test.js uses it.
const SCALE = Number(process.env.WAKE_WAIT_SCALE || 1);

async function findMarker(page, ms) {
  const end = Date.now() + ms;
  while (Date.now() < end) {
    for (const f of page.frames()) {
      try {
        if (MARKER.test(await f.locator('h1').allInnerTexts().then((t) => t.join(' ')))) return true;
      } catch (e) { /* frame detached */ }
    }
    await page.waitForTimeout(3000);
  }
  return false;
}

(async () => {
  const b = await chromium.launch();
  const p = await b.newPage();
  await p.goto(URL, { waitUntil: 'domcontentloaded', timeout: 90000 });
  await p.waitForTimeout(5000);
  let clicked = false;
  const wake = p.getByRole('button', { name: /get this app back up/i });
  if (await wake.count()) { await wake.first().click(); clicked = true; }
  const ok = await findMarker(p, (clicked ? 240000 : 90000) * SCALE);
  console.log(JSON.stringify({ url: URL, wake_clicked: clicked, app_marker: ok }));
  await b.close();
  if (!ok) { console.error('App marker not found: app did not load'); process.exit(1); }
})().catch((e) => { console.error(String(e)); process.exit(1); });
