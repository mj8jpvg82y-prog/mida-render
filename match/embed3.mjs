// SigLIP-base fingerprints (emb3, 768-d) for "match by image" — the winner of the bench (see bench/):
// the main piece is cut out by its box (YOLOS-tiny) and padded to a white square, exactly like the browser does.
// Same model + same dtype as the browser (q8 by default) so the numbers are comparable.
import { AutoProcessor, SiglipVisionModel, RawImage, pipeline } from '@huggingface/transformers';
import fs from 'fs';
const URL = process.env.SUPABASE_URL, KEY = process.env.SUPABASE_SERVICE_ROLE_KEY || '';
export const SIG = 'Xenova/siglip-base-patch16-224', DT = process.env.SIG_DTYPE || 'q8';
const ONLY_NEW = process.env.ONLY_NEW === '1', EXTRA = 2;
const THING = ['couch', 'chair', 'bed', 'dining table', 'bench'];
const H = { apikey: KEY, 'Content-Type': 'application/json', ...(KEY.startsWith('eyJ') ? { Authorization: `Bearer ${KEY}` } : {}) };
const rest = async (path, opt = {}) => { const r = await fetch(`${URL}/rest/v1/${path}`, { ...opt, headers: { ...H, ...(opt.headers || {}) } }); if (!r.ok) throw new Error(`${r.status} ${await r.text()}`); const s = await r.text(); return s ? JSON.parse(s) : null; };
export function square(img) { img = img.rgb(); const s = Math.max(img.width, img.height), d = new Uint8ClampedArray(s * s * 3).fill(255), ox = (s - img.width) >> 1, oy = (s - img.height) >> 1;
  for (let y = 0; y < img.height; y++) d.set(img.data.subarray(y * img.width * 3, (y + 1) * img.width * 3), ((y + oy) * s + ox) * 3);
  return new RawImage(d, s, s, 3); }
const norm = v => { const n = Math.hypot(...v) || 1; return `[${v.map(x => (x / n).toFixed(6)).join(',')}]`; };
const det = await pipeline('object-detection', 'Xenova/yolos-tiny', { dtype: 'q8' });
const sp = await AutoProcessor.from_pretrained(SIG), sm = await SiglipVisionModel.from_pretrained(SIG, { dtype: DT });
export async function mainPiece(img) {
  const k = 800 / Math.max(img.width, img.height); if (k < 1) img = await img.resize(Math.round(img.width * k), Math.round(img.height * k));
  const D = (await det(img, { threshold: .5, percentage: true })).filter(d => THING.includes(d.label));
  if (!D.length) return img;
  const a = b => (b.xmax - b.xmin) * (b.ymax - b.ymin); D.sort((x, y) => a(y.box) - a(x.box)); const b = D[0].box;
  return img.crop([Math.round(b.xmin * img.width), Math.round(b.ymin * img.height), Math.round(b.xmax * img.width) - 1, Math.round(b.ymax * img.height) - 1]); }
export async function emb3(img) { const q = square(await mainPiece(img)); return norm(Array.from((await sm(await sp(q))).pooler_output.data)); }
if (process.argv[1] && process.argv[1].endsWith('embed3.mjs')) {
  const prods = await rest('sf_products?image_url=not.is.null&select=id,store_id,name,image_url,images&limit=10000');
  const have = new Set((await rest('sf_product_emb?emb3=not.is.null&select=product_id,idx,image_url&limit=50000')).map(e => `${e.product_id}:${e.idx}:${e.image_url}`));
  const SH = +(process.env.SHARD || 0), NS = +(process.env.NSHARDS || 1);
  let done = 0, skip = 0, fail = 0;
  for (const [pi, p] of prods.entries()) {
    if (pi % NS !== SH) continue;
    const extra = (Array.isArray(p.images) ? p.images : []).map(x => typeof x === 'string' ? x : x && x.url).filter(u => u && u !== p.image_url).slice(0, EXTRA);
    const src = [p.image_url, ...extra].map((u, i) => [i, u, () => RawImage.fromURL(u)]);
    const raw = 'https://raw.githubusercontent.com/mj8jpvg82y-prog/mida-render/main/renders/';
    if (fs.existsSync(`../renders/${p.id}.jpg`)) src.push([9, `${raw}${p.id}.jpg`, () => RawImage.read(`../renders/${p.id}.jpg`)]);
    for (let k = 1; k <= 4; k++) { const f = `../renders/${p.id}_a${k}.jpg`; if (fs.existsSync(f)) src.push([9 + k, `${raw}${p.id}_a${k}.jpg`, () => RawImage.read(f)]); }
    const rows = [];
    for (const [idx, url, load] of src) {
      if (ONLY_NEW && have.has(`${p.id}:${idx}:${url}`)) { skip++; continue; }
      try { rows.push({ product_id: p.id, idx, store_id: p.store_id, image_url: url, emb3: await emb3(await load()), model3: `${SIG}:${DT}:box`, updated_at: new Date().toISOString() }); }
      catch (e) { fail++; console.log('FAIL', p.name, idx, String(e).slice(0, 120)); }
    }
    // merge-duplicates only sets the columns sent, so emb/emb2 already in the row stay
    if (rows.length) { await rest('sf_product_emb?on_conflict=product_id,idx', { method: 'POST', headers: { Prefer: 'resolution=merge-duplicates' }, body: JSON.stringify(rows) }); done += rows.length; }
    if ((pi / NS | 0) % 50 === 0) console.log('progress', pi, '/', prods.length, 'done', done);
  }
  console.log(`EMBED3 done=${done} skipped=${skip} failed=${fail} products=${prods.length}`);
}
