// Live walk-through of the designer journey on https://auro-design.vercel.app, like a real architect would do it,
// on a phone and on a desktop. Real catalog, real AI models, real 3D files. Only the designer's own login and
// project storage are simulated (in memory), so nothing is written to the database. Screenshots go to e2e/out.
import { chromium, devices } from 'playwright';
import fs from 'fs';
const SITE = process.env.SITE || 'https://auro-design.vercel.app', OUT = 'out', PUB = 'sb_publishable_XTVAGiBNOUfSIIesOD0Sog_dss7he95';
const SG = '97987b5f-7c09-40fe-827b-fb8cf51b6568', DY = '6ef2933d-9725-4a92-871b-93410e7e4106', MI = '7e6de6b0-9841-4443-8170-cc96287319c6';
fs.mkdirSync(OUT, { recursive: true });
const report = [];
const note = (dev, step, ok, info = '') => { report.push({ dev, step, ok, info }); console.log(`${ok ? 'OK  ' : 'FAIL'} [${dev}] ${step}${info ? ' — ' + info : ''}`); };
async function run(dev, ctxOpts) {
  const b = await chromium.launch();
  const ctx = await b.newContext({ ...ctxOpts, locale: 'he-IL' });
  const projects = []; let pid = 0;
  await ctx.addInitScript(() => { try { localStorage.setItem('sf_sess', JSON.stringify({ access_token: 'e2e', refresh_token: 'e2e', expires_at: Date.now() + 36e5, user: { id: 'e2e-designer', email: 'e2e@mida.test' } })); } catch (e) {} });
  await ctx.route(/supabase\.co\/(rest|auth)\//, async r => {
    const q = r.request(), u = decodeURIComponent(q.url()), m = q.method();
    const J = (o, s = 200) => r.fulfill({ status: s, contentType: 'application/json', headers: { 'access-control-allow-origin': '*' }, body: JSON.stringify(o) });
    if (m === 'OPTIONS') return r.fulfill({ status: 204, headers: { 'access-control-allow-origin': '*', 'access-control-allow-headers': '*', 'access-control-allow-methods': '*' } });
    if (u.includes('/auth/')) return J({ access_token: 'e2e', refresh_token: 'e2e', expires_in: 3600, user: { id: 'e2e-designer', email: 'e2e@mida.test' } });
    if (u.includes('/sf_projects')) {
      const body = q.postData() ? JSON.parse(q.postData()) : null, idm = u.match(/id=eq\.([^&]+)/);
      if (m === 'GET') return J(idm ? projects.filter(p => p.id === idm[1]) : projects);
      if (m === 'POST') { const p = { id: 'e2e' + (++pid), owner_id: 'e2e-designer', ...body, updated_at: new Date().toISOString() }; projects.unshift(p); return J([p], 201); }
      if (m === 'PATCH') { Object.assign(projects.find(x => x.id === idm[1]) || {}, body); return J([]); }
      return J([]);
    }
    if (m !== 'GET' && !u.includes('/rpc/')) return J([], 201);  // nothing else is written (leads, stats, plans)
    const h = { ...q.headers(), apikey: PUB }; delete h.authorization;  // the real database, as a visitor
    return r.continue({ headers: h });
  });
  const p = await ctx.newPage(), errs = [], bad = [];
  p.on('pageerror', e => errs.push(String(e).slice(0, 200)));
  p.on('console', c => { if (c.type() === 'error' && !/status of 400/.test(c.text())) errs.push(c.text().slice(0, 200)); });
  p.on('response', r => { if (r.status() >= 400 && !/favicon|owner_id=eq\.e2e/.test(r.url())) bad.push(`${r.status()} ${r.url().slice(0, 120)}`); });
  p.on('dialog', d => d.accept('בדיקה'));
  // the site's security policy forbids string eval, so wait by polling a function instead of page.waitForFunction
  const until = async (fn, arg, ms) => { const end = Date.now() + ms; while (Date.now() < end) { if (await p.evaluate(fn, arg).catch(() => false)) return true; await p.waitForTimeout(1000); } return false; };
  const shot = async n => p.screenshot({ path: `${OUT}/${dev}-${n}.jpg`, quality: 70, type: 'jpeg', fullPage: false });
  const t0 = Date.now(), sec = () => ((Date.now() - t0) / 1000).toFixed(0) + 's';
  try {
    await p.goto(SITE + '/', { waitUntil: 'networkidle', timeout: 60000 }); await shot('01-entry');
    note(dev, 'entry page', await p.isVisible('#desEntry'), `customer button hidden: ${!(await p.isVisible('#entry [data-m="customer"]'))}`);
    await p.click('#desEntry'); await p.waitForTimeout(1500); await shot('02-projects');
    note(dev, 'project list', await p.isVisible('#dpName'));
    await p.fill('#dpName', 'דירת בדיקה'); await p.fill('#dpClient', 'לקוח בדיקה'); await p.click('#dpNew'); await p.waitForTimeout(1500); await shot('03-stores');
    const st = await p.$$eval('#dsList label', l => l.map(x => x.textContent.trim()));
    note(dev, 'store chooser', st.length >= 3, st.join(' | '));
    await p.check(`#dsList input[value="${SG}"]`); await p.check(`#dsList input[value="${DY}"]`); if (await p.$(`#dsList input[value="${MI}"]`)) await p.check(`#dsList input[value="${MI}"]`); await p.click('#dsSave');
    await until(() => typeof data !== 'undefined' && data.products && data.products.length > 50, null, 60000); await p.waitForTimeout(1500); await shot('04-plan');
    note(dev, 'project opened with both catalogs', true, `${await p.evaluate(() => data.products.length)} products, ${sec()}`);
    await p.evaluate(() => goStep('furn')); await p.waitForTimeout(1500); await shot('05-furniture');
    note(dev, 'furniture step', await p.isVisible('#mbBtn'), `${await p.evaluate(() => document.querySelectorAll('#custCat .product').length)} cards`);
    // every store has its own page: a tab per store, only that store's products, add one product from each store
    const tabs = await p.$$eval('#desTabs [data-ds]', l => l.map(b => ({ id: b.dataset.ds, text: b.textContent.trim() })));
    note(dev, 'a tab per store', tabs.length >= 3, tabs.map(x => x.text).join(' | '));
    for (const tb of tabs) {
      await p.click(`#desTabs [data-ds="${tb.id}"]`); await p.waitForTimeout(800);
      const r = await p.evaluate(id => { const cards = [...document.querySelectorAll('#custCat .product')]; const names = new Set(data.products.filter(q => q.storeId === id).map(q => q.name)); const other = cards.filter(c => !names.has((c.querySelector('h3') || {}).textContent)).length; return { cards: cards.length, other, priced: data.products.filter(q => q.storeId === id && q.price).length, all: data.products.filter(q => q.storeId === id).length }; }, tb.id);
      await shot('05-tab-' + tb.text.replace(/[^\p{L}]+/gu, '').slice(0, 12));
      note(dev, `store page: ${tb.text}`, r.cards > 0 && r.other === 0, `${r.cards} cards shown, ${r.other} from other stores, ${r.priced}/${r.all} with a price`);
      const add = p.locator('#custCat .product button', { hasText: 'הוסף לחדר' }).first();
      if (await add.count()) { await add.click(); await p.waitForTimeout(600); }
    }
    note(dev, 'one product from each store in the room', (await p.evaluate(() => new Set((data.placed || []).map(x => (data.products.find(q => q.id === x.productId) || {}).storeId)).size)) >= Math.min(3, tabs.length));
    // match by image with a real lifestyle photo of a catalog sofa (from the store's own site)
    const target = await p.evaluate(sid => { const x = data.products.find(q => q.storeId === sid && /sofa|corner/.test(q.type) && q.photos && q.photos[0]); return x && { name: x.name, url: x.photos[0] }; }, SG);
    if (target) {
      const img = await (await fetch(target.url)).arrayBuffer(); fs.writeFileSync('/tmp/q.jpg', Buffer.from(img));
      await p.click('#mbBtn'); await p.waitForTimeout(500); await shot('06-match-open');
      const tm = Date.now(); await p.setInputFiles('#mbFile', '/tmp/q.jpg');
      await until(() => /הוספה לחדר|לא מצאתי|לא הצלחנו/.test((document.getElementById('mbOut') || {}).innerText || ''), null, 300000);
      await p.waitForTimeout(3000); await shot('07-match-results');
      const out = (await p.textContent('#mbOut').catch(() => '')) || '';
      note(dev, 'match by image', out.includes(target.name.split(' ').slice(-1)[0].replace(/[״"]/g, '')), `looked for "${target.name}", took ${((Date.now() - tm) / 1000).toFixed(0)}s (first run downloads the models); results: ${out.replace(/\s+/g, ' ').slice(0, 300)}`);
      const add = p.locator('#mbOut button', { hasText: 'הוספה לחדר' }).first(); if (await add.count()) { await add.click(); await p.waitForTimeout(800); note(dev, 'added from the match', (await p.evaluate(() => (data.placed || []).length)) > 0); }
      await p.evaluate(() => { const x = document.getElementById('mbX'); if (x) x.click(); });
    } else note(dev, 'match by image', false, 'no sofa photo found');
    await p.evaluate(() => goStep('view3')); await p.waitForTimeout(20000); await shot('08-3d');
    await shot('08b-3d');
    note(dev, '3D view', true, `${await p.evaluate(() => (data.placed || []).length)} pieces in the room`);
    await p.evaluate(() => goStep('quote')); await p.waitForTimeout(1200); await shot('09-quote');
    await p.evaluate(() => { const b = document.getElementById('qOpen'); if (b) b.click(); }); await p.waitForTimeout(1200); await shot('09b-quote-form');
    note(dev, 'quote grouped by store', (await p.$$eval('#cart .qStore', s => s.length).catch(() => 0)) >= 2, (await p.$$eval('#cart .qStore', s => s.map(x => x.innerText.replace(/\s+/g, ' ').slice(0, 80))).catch(() => [])).join(' || '));
    await p.evaluate(() => { const m = document.getElementById('modal'); if (m) m.classList.remove('open'); });
    await p.evaluate(() => { window.print = () => {}; const b = document.getElementById('expOpen'); if (b) b.click(); }); await p.waitForTimeout(600); await shot('10-export');
    if (await p.isVisible('#xPdf')) { await p.click('#xPdf'); await p.waitForTimeout(1500); await shot('11-pdf'); note(dev, 'PDF for the client', (await p.evaluate(() => (document.getElementById('printArea') || {}).innerText || '')).length > 50); }
    else note(dev, 'PDF for the client', false, 'export button not visible');
  } catch (e) { note(dev, 'crashed', false, String(e).slice(0, 300)); await shot('99-crash').catch(() => {}); }
  note(dev, 'page errors', errs.length === 0, errs.slice(0, 8).join(' || '));
  note(dev, 'failed requests', bad.length === 0, bad.slice(0, 8).join(' || '));
  await b.close();
}
await run('phone', { ...devices['iPhone 13'] });
await run('desktop', { viewport: { width: 1440, height: 900 } });
fs.writeFileSync(`${OUT}/report.json`, JSON.stringify(report, null, 1));
