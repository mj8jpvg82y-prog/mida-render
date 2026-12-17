// Benchmark step 2: one vision model, every preparation. For each query picture, rank the catalog products
// (same kind of furniture), the query picture itself left out. Writes ranks for the report step.
import { AutoProcessor, AutoModel, CLIPVisionModelWithProjection, SiglipVisionModel, RawImage } from '@huggingface/transformers';
import fs from 'fs';
const M = process.env.MODEL, IN = 'in', items = fs.readdirSync(IN).filter(f => /^items_\d+\.json$/.test(f)).flatMap(f => JSON.parse(fs.readFileSync(`${IN}/${f}`)));
const GROUP = { sofa: 'S', corner: 'S', chair: 'C', dchair: 'C', bar: 'C', dining: 'T', table: 'T', bed: 'B', console: 'D', dresser: 'D' };
const MODELS = {
  'clip-b32': async () => { const p = await AutoProcessor.from_pretrained('Xenova/clip-vit-base-patch32'), m = await CLIPVisionModelWithProjection.from_pretrained('Xenova/clip-vit-base-patch32', { dtype: 'fp32' });
    return async img => ({ g: Array.from((await m(await p(img))).image_embeds.data) }); },
  'siglip-b': async () => { const p = await AutoProcessor.from_pretrained('Xenova/siglip-base-patch16-224'), m = await SiglipVisionModel.from_pretrained('Xenova/siglip-base-patch16-224', { dtype: 'fp32' });
    return async img => ({ g: Array.from((await m(await p(img))).pooler_output.data) }); },
  'dino-s': async () => dino('Xenova/dinov2-small'), 'dino-b': async () => dino('Xenova/dinov2-base'),
};
async function dino(id) { const p = await AutoProcessor.from_pretrained(id), m = await AutoModel.from_pretrained(id, { dtype: 'fp32' });
  return async img => { const h = (await m(await p(img))).last_hidden_state, [_, T, D] = h.dims, a = h.data, cls = Array.from(a.slice(0, D)), mean = new Array(D).fill(0);
    for (let t = 1; t < T; t++) for (let d = 0; d < D; d++) mean[d] += a[t * D + d] / (T - 1);
    return { g: cls, m: mean, cm: cls.map((x, i) => x + mean[i]) }; }; }
const norm = v => { const n = Math.hypot(...v) || 1; return v.map(x => x / n); };
const dot = (a, b) => { let s = 0; for (let i = 0; i < a.length; i++) s += a[i] * b[i]; return s; };
const embed = await MODELS[M]();
const E = {}; let n = 0;
for (const it of items) for (const v of ['whole', 'box', 'mask']) {
  const f = `${IN}/${it.id}__${v}.jpg`; if (!fs.existsSync(f)) continue;
  const o = await embed(await RawImage.read(f)); for (const k in o) E[`${it.id}|${v}|${k}`] = norm(o[k]);
  if (++n % 300 === 0) console.log(M, 'embedded', n);
}
const heads = [...new Set(Object.keys(E).map(k => k.split('|')[2]))];
const vec = (it, v, h) => E[`${it.id}|${v}|${h}`] || E[`${it.id}|whole|${h}`];
const pids = {}; for (const it of items) if (it.kind !== 'real' && !it.err) (pids[it.pid] = pids[it.pid] || []).push(it);
const queries = items.filter(it => !it.err && GROUP[it.cat] && (it.kind === 'real' || (it.kind === 'photo' && it.k < 2 && (pids[it.pid] || []).filter(x => x.kind === 'photo').length >= 2)));
const out = {};
for (const h of heads) for (const v of ['whole', 'box', 'mask']) for (const gv of ['same', 'whole']) {
  if (gv === 'whole' && v === 'whole') continue;
  const key = `${M}/${h}/${v}->${gv === 'same' ? v : 'whole'}`, R = [];
  for (const q of queries) {
    const qv = vec(q, v, h); if (!qv) continue; const sc = [];
    for (const pid in pids) { const L = pids[pid]; if (GROUP[L[0].cat] !== GROUP[q.cat]) continue; let best = -9;
      for (const g of L) { if (g.id === q.id) continue; const gvv = vec(g, gv === 'same' ? v : 'whole', h); if (gvv) best = Math.max(best, dot(qv, gvv)); }
      if (best > -9) sc.push([pid, best]); }
    sc.sort((a, b) => b[1] - a[1]); R.push({ q: q.id, kind: q.kind, grp: GROUP[q.cat], pid: q.pid, top: sc.slice(0, 20) });
  }
  out[key] = R;
}
fs.writeFileSync(`rank_${M}.json`, JSON.stringify(out));
for (const k in out) { const R = out[k], r1 = R.filter(r => r.top[0] && r.top[0][0] === r.pid).length, r4 = R.filter(r => r.top.slice(0, 4).some(x => x[0] === r.pid)).length; console.log(`RESULT ${k} n=${R.length} top1=${(100 * r1 / R.length).toFixed(1)}% top4=${(100 * r4 / R.length).toFixed(1)}%`); }
