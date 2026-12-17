// End-to-end check of "match by image" exactly as the browser does it (q8 models, public key, RPC): prints the top products per piece.
import { pipeline, AutoProcessor, CLIPVisionModelWithProjection, RawImage } from '@huggingface/transformers';
import fs from 'fs';
const URL = 'https://bnfksfjpofnbgxlsuowz.supabase.co', KEY = 'sb_publishable_XTVAGiBNOUfSIIesOD0Sog_dss7he95', STORE = '97987b5f-7c09-40fe-827b-fb8cf51b6568';
const MAP = { couch: ['sofa', 'corner'], chair: ['chair', 'dchair', 'bar'], bed: ['bed'], 'dining table': ['dining', 'table'], bench: ['sofa', 'chair'] };
const det = await pipeline('object-detection', 'Xenova/yolos-tiny', { dtype: 'q8' });
const proc = await AutoProcessor.from_pretrained('Xenova/clip-vit-base-patch32');
const vis = await CLIPVisionModelWithProjection.from_pretrained('Xenova/clip-vit-base-patch32', { dtype: 'q8' });
const names = Object.fromEntries((await (await fetch(`${URL}/rest/v1/sf_products?store_id=eq.${STORE}&select=id,name`, { headers: { apikey: KEY } })).json()).map(p => [p.id, p.name]));
for (const f of fs.readdirSync('samples')) {
  const img = await RawImage.read('samples/' + f);
  const D = (await det(img, { threshold: .55, percentage: true })).filter(d => MAP[d.label]).sort((a, b) => b.score - a.score);
  console.log(`\n== ${f}  found: ${D.map(d => d.label + ' ' + d.score.toFixed(2)).join(', ') || 'nothing'}`);
  for (const d of D.slice(0, 6)) {
    const b = d.box, x = Math.round(b.xmin * img.width), y = Math.round(b.ymin * img.height), w = Math.round((b.xmax - b.xmin) * img.width), h = Math.round((b.ymax - b.ymin) * img.height);
    const crop = await img.crop([x, y, x + w, y + h]);
    const { image_embeds } = await vis(await proc(crop)); const v = Array.from(image_embeds.data), n = Math.hypot(...v);
    const r = await fetch(`${URL}/rest/v1/rpc/sf_match_products`, { method: 'POST', headers: { apikey: KEY, 'Content-Type': 'application/json' }, body: JSON.stringify({ p_store: STORE, p_emb: '[' + v.map(x => (x / n).toFixed(6)).join(',') + ']', p_cats: MAP[d.label], p_k: 4 }) });
    const res = await r.json();
    console.log(`  ${d.label}: ` + (Array.isArray(res) ? res.map(m => `${names[m.product_id]} (${Number(m.score).toFixed(3)})`).join(' | ') : JSON.stringify(res)));
  }
}
