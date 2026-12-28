// Controlled mock test for tools/wake_app.js (no network, never touches the real app).
// 1) asleep page: wake button; marker appears only after the click -> exit 0, wake_clicked true.
// 2) no marker at all -> nonzero exit. Usage: node tools/wake_app_test.js
const { execFileSync } = require('child_process');
const fs = require('fs'); const os = require('os'); const path = require('path');
const dir = fs.mkdtempSync(path.join(os.tmpdir(), 'wake-'));
const asleep = path.join(dir, 'asleep.html'); const broken = path.join(dir, 'broken.html');
fs.writeFileSync(asleep, `<p>Zzzz</p><button onclick="setTimeout(()=>{document.body.innerHTML='<h1>Georgia DemandCast</h1>'},1500)">Yes, get this app back up!</button>`);
fs.writeFileSync(broken, `<h1>Something else</h1>`);
const script = path.join(__dirname, 'wake_app.js');
function run(file) {
  try {
    const out = execFileSync('node', [script, 'file://' + file], { env: { ...process.env, WAKE_WAIT_SCALE: '0.05' }, encoding: 'utf8', stdio: ['ignore', 'pipe', 'pipe'] });
    return { code: 0, out };
  } catch (e) { return { code: e.status, out: String(e.stdout) }; }
}
let fail = 0;
const a = run(asleep);
const ja = JSON.parse(a.out.trim().split('\n').pop());
if (a.code !== 0 || !ja.wake_clicked || !ja.app_marker) { console.error('FAIL click-to-wake', a); fail++; } else console.log('ok click-to-wake', a.out.trim());
const b = run(broken);
if (b.code === 0) { console.error('FAIL missing marker exited 0', b); fail++; } else console.log('ok missing marker -> exit', b.code);
fs.rmSync(dir, { recursive: true, force: true });
process.exit(fail ? 1 : 0);
