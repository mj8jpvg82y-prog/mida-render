// Benchmark step 1: list every Sofa Gallery picture (shop photos + studio renders) and prepare 3 versions of each:
//   whole = the picture padded to a white square
//   box   = the main piece of furniture cut out by its box (YOLOS-tiny), padded
//   mask  = only the main piece itself (DETR panoptic mask), on white, cut to it and padded  -> no rug, no tables, no walls
// Real showroom photos with a known product come from sf_eval_images (private table) when present.
import { pipeline, RawImage } from '@huggingface/transformers';
import fs from 'fs';
const URL = 'https://bnfksfjpofnbgxlsuowz.supabase.co', KEY = process.env.SUPABASE_SERVICE_ROLE_KEY || '', STORE = '97987b5f-7c09-40fe-827b-fb8cf51b6568';
const H = { apikey: KEY, ...(KEY.startsWith('eyJ') ? { Authorization: `Bearer ${KEY}` } : {}) };
const OUT = process.env.OUT || 'out'; fs.mkdirSync(OUT, { recursive: true });
const S = 336;
const THING = ['couch', 'chair', 'bed', 'dining table', 'bench'], STUFF = ['table-merged', 'cabinet-merged', 'shelf'];
const det = await pipeline('object-detection', 'Xenova/yolos-tiny', { dtype: 'q8' });
const seg = await pipeline('image-segmentation', 'Xenova/detr-resnet-50-panoptic', { dtype: 'fp32' });
function square(img, s = S) { img = img.rgb(); const k = Math.max(img.width, img.height), d = new Uint8ClampedArray(k * k * 3).fill(255), ox = (k - img.width) >> 1, oy = (k - img.height) >> 1;
  for (let y = 0; y < img.height; y++) d.set(img.data.subarray(y * img.width * 3, (y + 1) * img.width * 3), ((y + oy) * k + ox) * 3);
  return new RawImage(d, k, k, 3).resize(s, s); }
async function box(img) { const D = (await det(img, { threshold: .5, percentage: true })).filter(d => THING.includes(d.label));
  if (!D.length) return null; const a = b => (b.xmax - b.xmin) * (b.ymax - b.ymin); D.sort((x, y) => a(y.box) - a(x.box)); const b = D[0].box;
  return img.crop([Math.round(b.xmin * img.width), Math.round(b.ymin * img.height), Math.round(b.xmax * img.width) - 1, Math.round(b.ymax * img.height) - 1]); }
async function mask(img) { const R = await seg(img); const area = m => { let n = 0; for (const v of m.data) if (v > 127) n++; return n; };
  let pick = R.filter(r => THING.includes(r.label)); if (!pick.length) pick = R.filter(r => STUFF.includes(r.label)); if (!pick.length) return null;
  pick = pick.map(r => ({ r, n: area(r.mask) })).sort((a, b) => b.n - a.n)[0]; if (pick.n < img.width * img.height * .02) return null;
  const m = pick.r.mask, rgb = img.rgb(), w = rgb.width, h = rgb.height, d = new Uint8ClampedArray(w * h * 3).fill(255); let x0 = w, y0 = h, x1 = 0, y1 = 0;
  for (let y = 0; y < h; y++) for (let x = 0; x < w; x++) { const i = y * w + x; if (m.data[i] > 127) { d[i * 3] = rgb.data[i * 3]; d[i * 3 + 1] = rgb.data[i * 3 + 1]; d[i * 3 + 2] = rgb.data[i * 3 + 2]; if (x < x0) x0 = x; if (y < y0) y0 = y; if (x > x1) x1 = x; if (y > y1) y1 = y; } }
  return { img: await new RawImage(d, w, h, 3).crop([x0, y0, x1, y1]), label: pick.r.label }; }
const prods = await (await fetch(`${URL}/rest/v1/sf_products?store_id=eq.${STORE}&image_url=not.is.null&select=id,name,category,image_url,images`, { headers: { apikey: 'sb_publishable_XTVAGiBNOUfSIIesOD0Sog_dss7he95' } })).json();
const items = [];
for (const p of prods) {
  const ph = [...new Set([p.image_url, ...(Array.isArray(p.images) ? p.images : [])])].filter(u => /^https?:/.test(u || '')).slice(0, 3);
  ph.forEach((u, k) => items.push({ pid: p.id, cat: p.category, kind: 'photo', k, src: u }));
  for (const s of ['', '_a1', '_a2', '_a3', '_a4']) if (fs.existsSync(`../renders/${p.id}${s}.jpg`)) items.push({ pid: p.id, cat: p.category, kind: 'render', k: s, src: `../renders/${p.id}${s}.jpg` });
}
// real showroom photos (private table): only if the table exists and a key is given
if (KEY) { try { const r = await fetch(`${URL}/rest/v1/sf_eval_images?select=id,product_id,img_b64`, { headers: H }); if (r.ok) for (const e of await r.json()) { const f = `/tmp/real_${e.id}.jpg`; fs.writeFileSync(f, Buffer.from(e.img_b64, 'base64')); const p = prods.find(x => x.id === e.product_id); items.push({ pid: e.product_id, cat: p ? p.category : null, kind: 'real', k: e.id, src: f }); } } catch (e) { console.log('no real photos', String(e).slice(0, 80)); } }
if (process.env.ONLY_REAL) { const r = items.filter(x => x.kind === 'real'); items.length = 0; items.push(...r); }  // real photos only (catalog prep reused from an earlier run)
console.log('items', items.length, 'products', prods.length);
const SH = +(process.env.SHARD || 0), NS = +(process.env.NSHARDS || 1), SUB = +(process.env.SUB || 0), NSUB = +(process.env.NSUB || 1);
const mine = (j) => j % NS === SH && Math.floor(j / NS) % NSUB === SUB;  // each sub-chunk runs in a fresh process (ONNX memory)
let i = 0, nb = 0, nm = 0;
for (const [j, it] of items.entries()) {
  if (!mine(j)) continue;
  const id = `${it.kind}_${it.pid}_${it.k}`.replace(/[^a-zA-Z0-9_-]/g, ''); it.id = id;
  try {
    let img = /^https?:/.test(it.src) ? await RawImage.fromURL(it.src) : await RawImage.read(it.src);
    const k = 640 / Math.max(img.width, img.height); if (k < 1) img = await img.resize(Math.round(img.width * k), Math.round(img.height * k));  // memory: big phone photos
    await (await square(img)).save(`${OUT}/${id}__whole.jpg`);
    const b = await box(img); if (b) { await (await square(b)).save(`${OUT}/${id}__box.jpg`); nb++; }
    const m = await mask(img); if (m) { await (await square(m.img)).save(`${OUT}/${id}__mask.jpg`); it.mlabel = m.label; nm++; }
  } catch (e) { it.err = String(e).slice(0, 100); }
  if (++i % 100 === 0) console.log('prep', i, '/', items.length, 'box', nb, 'mask', nm);
}
fs.writeFileSync(`${OUT}/items_${process.env.ONLY_REAL ? 9999 : SH * 100 + SUB}.json`, JSON.stringify(items.filter((_, j) => mine(j))));
console.log('PREP done', items.length, 'box', nb, 'mask', nm, 'errors', items.filter(x => x.err).length);
