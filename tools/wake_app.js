// Visit the public Streamlit app so it does not fall asleep; press the wake button if it is asleep.
// Reads nothing private and sends no data. Usage: node tools/wake_app.js [url]
const { chromium } = require('playwright');
const URL = process.argv[2] || 'https://georgia-demandcast.streamlit.app/';
(async () => {
  const b = await chromium.launch(); const p = await b.newPage();
  await p.goto(URL, { waitUntil: 'domcontentloaded', timeout: 90000 });
  await p.waitForTimeout(8000);
  const wake = p.getByRole('button', { name: /get this app back up/i });
  let state = 'awake';
  if (await wake.count()) { await wake.first().click(); state = 'was asleep: wake requested'; await p.waitForTimeout(60000); }
  const frames = p.frames().length;
  const app = await p.locator('iframe[title*="streamlit" i], [data-testid="stApp"]').count();
  console.log(JSON.stringify({ url: URL, state, final_url: p.url(), app_elements: app, frames }));
  await b.close();
})().catch((e) => { console.error(String(e)); process.exit(1); });
