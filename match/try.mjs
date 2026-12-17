// End-to-end check of "match by image" as the browser does it: main-object focus, white-square padding, DINOv2 + CLIP, public key + RPC.
// Also a self-test: a shop photo of a catalog product, cropped and shrunk, must find that product.
import { pipeline, RawImage } from '@huggingface/transformers';
import fs from 'fs';
import { both } from './embed.mjs';
const URL = 'https://bnfksfjpofnbgxlsuowz.supabase.co', KEY = 'sb_publishable_XTVAGiBNOUfSIIesOD0Sog_dss7he95', STORE = '97987b5f-7c09-40fe-827b-fb8cf51b6568';
const MAP = { couch: ['sofa', 'corner'], chair: ['chair', 'dchair', 'bar'], bed: ['bed'], 'dining table': ['dining', 'table'], bench: ['sofa', 'chair'] };
const det = await pipeline('object-detection', 'Xenova/yolos-tiny', { dtype: 'q8' });
const prods = await (await fetch(`${URL}/rest/v1/sf_products?store_id=eq.${STORE}&image_url=not.is.null&select=id,name,category,image_url`, { headers: { apikey: KEY } })).json();
const names = Object.fromEntries(prods.map(p => [p.id, p.name]));
const rpc = async (fn, body) => (await fetch(`${URL}/rest/v1/rpc/${fn}`, { method: 'POST', headers: { apikey: KEY, 'Content-Type': 'application/json' }, body: JSON.stringify(body) })).json();
const fuse = (a, b) => { const s = {}; a.forEach((m, i) => s[m.product_id] = (s[m.product_id] || 0) + 1 / (8 + i)); b.forEach((m, i) => s[m.product_id] = (s[m.product_id] || 0) + 1 / (8 + i)); return Object.entries(s).sort((x, y) => y[1] - x[1]).map(x => x[0]); };
const area = b => (b.xmax - b.xmin) * (b.ymax - b.ymin);
const show = r => Array.isArray(r) ? r.map(m => `${names[m.product_id]} ${Number(m.score).toFixed(2)}`).join(' | ') : JSON.stringify(r);
async function run(label, img) {
  let D = (await det(img, { threshold: .55, percentage: true })).filter(d => MAP[d.label]).sort((a, b) => area(b.box) - area(a.box));
  const big = D.length ? area(D[0].box) : 0; D = D.filter(d => area(d.box) >= Math.max(.04, big * .3)).slice(0, 3);
  console.log(`\n== ${label}  main pieces: ${D.map(d => d.label + ' ' + (area(d.box) * 100).toFixed(0) + '%').join(', ') || 'none -> whole picture'}`);
  if (!D.length) D = [{ label: null, box: { xmin: 0, ymin: 0, xmax: 1, ymax: 1 } }];
  const out = [];
  for (const d of D) {
    const b = d.box, e = await both(await img.crop([Math.round(b.xmin * img.width), Math.round(b.ymin * img.height), Math.round(b.xmax * img.width), Math.round(b.ymax * img.height)]));
    const cats = d.label ? MAP[d.label] : null;
    const r2 = await rpc('sf_match_products_v2', { p_stores: [STORE], p_emb: e.emb2, p_cats: cats, p_k: 5 }), r1 = await rpc('sf_match_products', { p_store: STORE, p_emb: e.emb, p_cats: cats, p_k: 5 });
    const r2b = await rpc('sf_match_products_v2', { p_stores: [STORE], p_emb: e.emb2, p_cats: cats, p_k: 20 }), r1b = await rpc('sf_match_products', { p_store: STORE, p_emb: e.emb, p_cats: cats, p_k: 20 });
    console.log(`  ${d.label || 'whole'} DINO: ${show(r2)}\n  ${d.label || 'whole'} CLIP: ${show(r1)}\n  ${d.label || 'whole'} BOTH: ${fuse(r2b, r1b).slice(0, 5).map(i => names[i]).join(' | ')}`); out.push([r2, r1]);
  }
  return out;
}
for (const f of fs.readdirSync('samples')) await run(f, await RawImage.read('samples/' + f));
// self-test on 12 shop photos: product found at rank 1 / top 5 by each model
let n = 0, d1 = 0, d5 = 0, c1 = 0, c5 = 0, h1 = 0, h5 = 0;
const fuse_ = (a, b) => { const s = {}; a.forEach((m, i) => s[m.product_id] = (s[m.product_id] || 0) + 1 / (8 + i)); b.forEach((m, i) => s[m.product_id] = (s[m.product_id] || 0) + 1 / (8 + i)); return Object.entries(s).sort((x, y) => y[1] - x[1]).map(x => x[0]); };
for (const p of prods.filter(p => /^https?:/.test(p.image_url) && ['sofa', 'corner', 'chair', 'dchair', 'table', 'dining', 'bed'].includes(p.category)).filter((_, i) => i % 6 === 0)) {
  let img; try { img = await RawImage.fromURL(p.image_url); } catch (e) { continue; } const w = img.width, h = img.height;
  const q = await (await img.crop([Math.round(w * .08), Math.round(h * .08), Math.round(w * .92), Math.round(h * .92)])).resize(Math.round(w * .5), Math.round(h * .5));
  const e = await both(q);
  const r2 = await rpc('sf_match_products_v2', { p_stores: [STORE], p_emb: e.emb2, p_cats: null, p_k: 20 }), r1 = await rpc('sf_match_products', { p_store: STORE, p_emb: e.emb, p_cats: null, p_k: 20 });
  const hy = fuse(r2, r1), kh = hy.indexOf(p.id); if (kh === 0) h1++; if (kh >= 0 && kh < 5) h5++;
  const k2 = r2.findIndex(m => m.product_id === p.id), k1 = r1.findIndex(m => m.product_id === p.id);
  n++; if (k2 === 0) d1++; if (k2 >= 0 && k2 < 5) d5++; if (k1 === 0) c1++; if (k1 >= 0 && k1 < 5) c5++;
}
console.log(`\nSELFTEST n=${n}  DINO top1=${d1} top5=${d5}   CLIP top1=${c1} top5=${c5}   BOTH top1=${h1} top5=${h5}`);
