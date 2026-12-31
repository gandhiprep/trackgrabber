// Takes the screenshots for a design review: phone (390 by 664, what's left inside Instagram's browser) and desktop (1440 by 900).
//   node scripts/design_shots.mjs NAME http://localhost:3000
// Fills in every entry of design-review/NAME/review.json that has a url and no screenshots yet. For a state you reach by tapping,
// add "steps" to that entry: [["tap", "text=Get my score"], ["fill", "textarea", "my answer"], ["wait", "[data-score]"]].
import { createRequire } from 'node:module';
import { readFileSync, writeFileSync } from 'node:fs';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';
const { chromium } = createRequire(import.meta.url)('playwright');
const [name, base] = process.argv.slice(2), dir = join(dirname(fileURLToPath(import.meta.url)), '..', 'design-review', name);
const file = join(dir, 'review.json'), review = JSON.parse(readFileSync(file, 'utf8'));
const SIZES = { phone: { viewport: { width: 390, height: 664 }, isMobile: true, hasTouch: true }, desktop: { viewport: { width: 1440, height: 900 } } };
const b = await chromium.launch(); let bad = 0;
for (const [i, s] of review.screens.entries()) {
  if (!s.url) { console.log(`needs a url: ${s.screen}`); bad++; continue; }
  for (const [size, opts] of Object.entries(SIZES)) {
    if (s[size]) continue;
    const c = await b.newContext(opts), p = await c.newPage(); p.setDefaultTimeout(15000);
    let broke = ''; p.on('pageerror', (e) => { broke = e.message; });
    try {
      await p.goto(new URL(s.url, base).href, { waitUntil: 'load' }); await p.waitForTimeout(1200);
      for (const [act, at, text] of s.steps ?? []) {
        const l = p.locator(at).first();
        if (act === 'fill') await l.fill(text); else if (act === 'wait') await l.waitFor(); else await l.click();
        await p.waitForTimeout(600);
      }
      if (broke) throw new Error(`the page crashed: ${broke}`);
      const shot = `${String(i + 1).padStart(2, '0')}-${size}.jpg`;
      await p.screenshot({ path: join(dir, shot), type: 'jpeg', quality: 60, fullPage: true });
      s[size] = shot; console.log(`${shot}  ${s.screen}, ${s.state}`);
    } catch (e) { bad++; console.log(`FAILED ${s.screen}, ${s.state}, ${size}: ${e.message.split('\n')[0]}`); }
    await c.close();
  }
}
await b.close(); writeFileSync(file, JSON.stringify(review, null, 2) + '\n'); process.exit(bad ? 1 : 0);
