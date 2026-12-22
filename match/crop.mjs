// Cuts every photo of the given products to the main piece of furniture (biggest couch/chair/bed/table box, YOLOS-tiny),
// so the 3D robot does not build the rug, the side tables and the plants of a lifestyle photo into the model.
// Writes ../gen3d_in/*.png and ../gen3d_in/map.json (photo url -> cut photo). Photos where the piece already fills the frame stay as they are.
import { pipeline, RawImage } from '@huggingface/transformers';
import fs from 'fs';
const URL = 'https://bnfksfjpofnbgxlsuowz.supabase.co', PUB = 'sb_publishable_XTVAGiBNOUfSIIesOD0Sog_dss7he95';
const IDS = (process.env.PRODUCT_ID || '').split(',').map(s => s.trim()).filter(Boolean), OUT = '../gen3d_in';
const THING = ['couch', 'chair', 'bed', 'dining table', 'bench'];
fs.mkdirSync(OUT, { recursive: true });
const det = await pipeline('object-detection', 'Xenova/yolos-tiny', { dtype: 'q8' });
// no PRODUCT_ID: the next products without a model in the owner's order (AUTO_CATS, store order), like the 3D robot picks them
const CATS = (process.env.AUTO_CATS || 'sofa,corner,chair,table,console,dining,dchair,bar').split(','), SORDER = (process.env.STORE_ORDER || '').split(',').filter(Boolean);
let prods;
if (IDS.length) prods = await (await fetch(`${URL}/rest/v1/sf_products?id=in.(${IDS.join(',')})&select=id,name,image_url,images`, { headers: { apikey: PUB } })).json();
else {
  // the server returns 1000 rows at most per request: ask only for the wanted stores, page by page
  const only = process.env.ONLY_STORES ? `&store_id=in.(${process.env.ONLY_STORES})` : '';
  prods = [];
  for (;;) {
    const part = await (await fetch(`${URL}/rest/v1/sf_products?glb_url=is.null&image_url=not.is.null&draft=eq.false&category=in.(${CATS.join(',')})${only}&select=id,name,store_id,category,image_url,images&order=id&limit=1000&offset=${prods.length}`, { headers: { apikey: PUB } })).json();
    prods.push(...part);
    if (part.length < 1000) break;
  }
  const so = p => { const i = SORDER.indexOf(p.store_id); return i < 0 ? 99 : i; };
  if (process.env.ONLY_STORES) { const only = process.env.ONLY_STORES.split(','); prods = prods.filter(p => only.includes(p.store_id)); }
  const FIRST = (process.env.FIRST_CATS || '').split(',').filter(Boolean), late = p => FIRST.includes(p.category) ? 0 : 1;
  prods.sort((a, b) => late(a) - late(b) || so(a) - so(b) || CATS.indexOf(a.category) - CATS.indexOf(b.category) || ((a.name || '') < (b.name || '') ? -1 : (a.name || '') > (b.name || '') ? 1 : 0)); // same order as gen3d.py
  prods = prods.slice(0, +(process.env.AUTO_N || 80));
}
const map = {}; let cut = 0, kept = 0;
for (const p of prods) {
  const urls = [...new Set([p.image_url, ...(p.images || []).map(x => typeof x === 'string' ? x : x && x.url)].filter(u => /^https?:/.test(u || '')))];
  for (const [k, u] of urls.entries()) {
    try {
      const img = await RawImage.fromURL(u);
      const D = (await det(img, { threshold: .5, percentage: true })).filter(d => THING.includes(d.label));
      if (!D.length) { kept++; continue; }
      const a = b => (b.xmax - b.xmin) * (b.ymax - b.ymin); D.sort((x, y) => a(y.box) - a(x.box)); const b = D[0].box;
      if (a(b) > .85) { kept++; continue; }
      const m = .04, x0 = Math.max(0, b.xmin - m), y0 = Math.max(0, b.ymin - m), x1 = Math.min(1, b.xmax + m), y1 = Math.min(1, b.ymax + m);
      const c = await img.crop([Math.round(x0 * img.width), Math.round(y0 * img.height), Math.round(x1 * img.width) - 1, Math.round(y1 * img.height) - 1]);
      const f = `${OUT}/${p.id}_${k}.png`; await c.save(f); map[u] = f.replace('../', ''); cut++;
      console.log('cut', p.name, k, D[0].label, `${Math.round(a(b) * 100)}% of the photo`);
    } catch (e) { console.log('skip', p.name, k, String(e).slice(0, 80)); }
  }
}
fs.writeFileSync(`${OUT}/map.json`, JSON.stringify(map));
console.log(`CROP cut=${cut} kept=${kept} products=${prods.length}`);
