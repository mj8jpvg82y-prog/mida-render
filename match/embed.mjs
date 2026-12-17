// Visual fingerprints of catalog photos -> sf_product_emb, for "match by image".
//  emb  = CLIP ViT-B/32 (overall look)            emb2 = DINOv2-small (shape, texture, proportions of the object)
// Every picture is padded to a white square first (never cropped), exactly like the browser does.
import { AutoProcessor, AutoModel, CLIPVisionModelWithProjection, RawImage } from '@huggingface/transformers';
import fs from 'fs';
const URL = process.env.SUPABASE_URL, KEY = process.env.SUPABASE_SERVICE_ROLE_KEY || '';
const CLIP = 'Xenova/clip-vit-base-patch32', DINO = 'Xenova/dinov2-small', EXTRA = +(process.env.EXTRA_PHOTOS || 2), ONLY_NEW = process.env.ONLY_NEW === '1';
const H = { apikey: KEY, 'Content-Type': 'application/json', ...(KEY.startsWith('eyJ') ? { Authorization: `Bearer ${KEY}` } : {}) };
const rest = async (path, opt = {}) => { const r = await fetch(`${URL}/rest/v1/${path}`, { ...opt, headers: { ...H, ...(opt.headers || {}) } }); if (!r.ok) throw new Error(`${r.status} ${await r.text()}`); const s = await r.text(); return s ? JSON.parse(s) : null; };
export function square(img) { img = img.rgb(); const s = Math.max(img.width, img.height), d = new Uint8ClampedArray(s * s * 3).fill(255), ox = (s - img.width) >> 1, oy = (s - img.height) >> 1;
  for (let y = 0; y < img.height; y++) d.set(img.data.subarray(y * img.width * 3, (y + 1) * img.width * 3), ((y + oy) * s + ox) * 3);
  return new RawImage(d, s, s, 3); }
const norm = v => { const n = Math.hypot(...v) || 1; return `[${v.map(x => (x / n).toFixed(6)).join(',')}]`; };
const cp = await AutoProcessor.from_pretrained(CLIP), cv = await CLIPVisionModelWithProjection.from_pretrained(CLIP, { dtype: 'fp32' });
const dp = await AutoProcessor.from_pretrained(DINO), dm = await AutoModel.from_pretrained(DINO, { dtype: 'fp32' });
export async function both(img) { const q = square(img);
  const { image_embeds } = await cv(await cp(q));
  const o = await dm(await dp(q)); const h = o.last_hidden_state; const cls = Array.from(h.data.slice(0, h.dims[2]));  // CLS token
  return { emb: norm(Array.from(image_embeds.data)), emb2: norm(cls) }; }
if (process.argv[1] && process.argv[1].endsWith('embed.mjs')) {
  const prods = await rest('sf_products?image_url=not.is.null&select=id,store_id,name,image_url,images&limit=10000');
  const have = new Set((await rest('sf_product_emb?emb2=not.is.null&select=product_id,idx,image_url&limit=50000')).map(e => `${e.product_id}:${e.idx}:${e.image_url}`));
  let done = 0, skip = 0, fail = 0;
  for (const p of prods) {
    const extra = (Array.isArray(p.images) ? p.images : []).map(x => typeof x === 'string' ? x : x && x.url).filter(u => u && u !== p.image_url).slice(0, EXTRA);
    const src = [...[p.image_url, ...extra].map((u, i) => [i, u, () => RawImage.fromURL(u)])];
    const rf = `../renders/${p.id}.jpg`; if (fs.existsSync(rf)) src.push([9, `https://raw.githubusercontent.com/mj8jpvg82y-prog/mida-render/main/renders/${p.id}.jpg`, () => RawImage.read(rf)]);
    for (let k = 1; k <= 4; k++) { const f = `../renders/${p.id}_a${k}.jpg`; if (fs.existsSync(f)) src.push([9 + k, `https://raw.githubusercontent.com/mj8jpvg82y-prog/mida-render/main/renders/${p.id}_a${k}.jpg`, () => RawImage.read(f)]); }  // 4 more angles
    const rows = [];
    for (const [idx, url, load] of src) {
      if (ONLY_NEW && have.has(`${p.id}:${idx}:${url}`)) { skip++; continue; }
      try { rows.push({ product_id: p.id, idx, store_id: p.store_id, model: CLIP, model2: DINO, image_url: url, ...(await both(await load())), updated_at: new Date().toISOString() }); }
      catch (e) { fail++; console.log('FAIL', p.name, idx, String(e).slice(0, 120)); }
    }
    if (rows.length) { await rest('sf_product_emb', { method: 'POST', headers: { Prefer: 'resolution=merge-duplicates' }, body: JSON.stringify(rows) }); done += rows.length; }
  }
  console.log(`EMBED done=${done} skipped=${skip} failed=${fail} products=${prods.length}`);
}
