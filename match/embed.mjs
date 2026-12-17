// Visual fingerprints (CLIP image embeddings) of catalog photos -> sf_product_emb, for "match by image".
// Same library and model as the browser side, so both sides speak the same vector space.
import { AutoProcessor, CLIPVisionModelWithProjection, RawImage, env } from '@huggingface/transformers';
import fs from 'fs';
const URL = process.env.SUPABASE_URL, KEY = process.env.SUPABASE_SERVICE_ROLE_KEY;
const MODEL = 'Xenova/clip-vit-base-patch32', EXTRA = +(process.env.EXTRA_PHOTOS || 2), ONLY_NEW = process.env.ONLY_NEW === '1';
const H = { apikey: KEY, 'Content-Type': 'application/json', ...(KEY.startsWith('eyJ') ? { Authorization: `Bearer ${KEY}` } : {}) };
const rest = async (path, opt = {}) => { const r = await fetch(`${URL}/rest/v1/${path}`, { ...opt, headers: { ...H, ...(opt.headers || {}) } }); if (!r.ok) throw new Error(`${r.status} ${await r.text()}`); const s = await r.text(); return s ? JSON.parse(s) : null; };
const processor = await AutoProcessor.from_pretrained(MODEL);
const vision = await CLIPVisionModelWithProjection.from_pretrained(MODEL, { dtype: 'fp32' });
const prods = await rest('sf_products?image_url=not.is.null&select=id,store_id,name,image_url,images&limit=10000');
const have = new Set((await rest('sf_product_emb?select=product_id,idx,image_url&limit=50000')).map(e => `${e.product_id}:${e.idx}:${e.image_url}`));
let done = 0, skip = 0, fail = 0;
for (const p of prods) {
  const extra = (Array.isArray(p.images) ? p.images : []).map(x => typeof x === 'string' ? x : x && x.url).filter(u => u && u !== p.image_url).slice(0, EXTRA);
  const rows = [];
  for (const [idx, url] of [p.image_url, ...extra].entries()) {
    if (ONLY_NEW && have.has(`${p.id}:${idx}:${url}`)) { skip++; continue; }
    try {
      const img = await RawImage.fromURL(url);
      const { image_embeds } = await vision(await processor(img));
      const v = Array.from(image_embeds.data); const n = Math.hypot(...v);
      rows.push({ product_id: p.id, idx, store_id: p.store_id, model: MODEL, image_url: url, emb: `[${v.map(x => (x / n).toFixed(6)).join(',')}]`, updated_at: new Date().toISOString() });
    } catch (e) { fail++; console.log('FAIL', p.name, idx, String(e).slice(0, 120)); }
  }
  // studio render of the product's 3D model (render repo): a designer's rendering looks like this far more than like a shop photo
  const rf = `../renders/${p.id}.jpg`, ru = `https://raw.githubusercontent.com/mj8jpvg82y-prog/mida-render/main/renders/${p.id}.jpg`;
  if (fs.existsSync(rf) && !(ONLY_NEW && have.has(`${p.id}:9:${ru}`))) {
    try { const { image_embeds } = await vision(await processor(await RawImage.read(rf))); const v = Array.from(image_embeds.data), n = Math.hypot(...v);
      rows.push({ product_id: p.id, idx: 9, store_id: p.store_id, model: MODEL, image_url: ru, emb: `[${v.map(x => (x / n).toFixed(6)).join(',')}]`, updated_at: new Date().toISOString() });
    } catch (e) { fail++; console.log('FAIL render', p.name, String(e).slice(0, 120)); }
  }
  if (rows.length) { await rest('sf_product_emb', { method: 'POST', headers: { Prefer: 'resolution=merge-duplicates' }, body: JSON.stringify(rows) }); done += rows.length; }
}
console.log(`EMBED done=${done} skipped=${skip} failed=${fail} products=${prods.length}`);
