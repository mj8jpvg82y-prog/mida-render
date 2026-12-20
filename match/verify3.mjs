// End-to-end check of the shipped "match by image" on the private showroom photos (sf_eval_images):
// same crop + same SigLIP q8 as the browser, real search function sf_match_products_v3 with the public key.
// The photos stay on the runner; only hit/miss numbers are printed.
import { RawImage } from '@huggingface/transformers';
import { emb3 } from './embed3.mjs';
import fs from 'fs';
const URL = 'https://bnfksfjpofnbgxlsuowz.supabase.co', KEY = process.env.SUPABASE_SERVICE_ROLE_KEY, PUB = 'sb_publishable_XTVAGiBNOUfSIIesOD0Sog_dss7he95';
const H = { apikey: KEY, ...(KEY.startsWith('eyJ') ? { Authorization: `Bearer ${KEY}` } : {}) };
const ev = await (await fetch(`${URL}/rest/v1/sf_eval_images?select=id,product_id,img_b64`, { headers: H })).json();
const prods = await (await fetch(`${URL}/rest/v1/sf_products?select=id,store_id,category`, { headers: { apikey: PUB } })).json();
let n = 0, t1 = 0, t4 = 0;
for (const e of ev) {
  const f = `/tmp/v_${e.id}.jpg`; fs.writeFileSync(f, Buffer.from(e.img_b64, 'base64'));
  const p = prods.find(x => x.id === e.product_id); if (!p) continue;
  const v = await emb3(await RawImage.read(f)); fs.unlinkSync(f);
  const G = { sofa: ['sofa', 'corner'], corner: ['sofa', 'corner'], chair: ['chair', 'dchair', 'bar'], dchair: ['chair', 'dchair', 'bar'], dining: ['dining', 'table'], table: ['dining', 'table'] }[p.category] || [p.category];
  const r = await (await fetch(`${URL}/rest/v1/rpc/sf_match_products_v3`, { method: 'POST', headers: { apikey: PUB, 'Content-Type': 'application/json' }, body: JSON.stringify({ p_stores: [p.store_id], p_emb: v, p_cats: G, p_k: 6 }) })).json();
  const k = r.findIndex(x => x.product_id === e.product_id); n++; if (k === 0) t1++; if (k >= 0 && k < 4) t4++;
  console.log('photo', e.id, 'rank', k < 0 ? '>6' : k + 1, 'top score', r[0] && r[0].score.toFixed(3));
}
console.log(`VERIFY n=${n} top1=${t1} top4=${t4}`);
