// Benchmark step 3: all models side by side, by kind of furniture, plus fusion of the best pairs (reciprocal rank).
import fs from 'fs';
const all = {}; for (const f of fs.readdirSync('.').filter(f => /^rank_.*\.json$/.test(f))) Object.assign(all, JSON.parse(fs.readFileSync(f)));
const acc = (R, f = () => true) => { const L = R.filter(f); if (!L.length) return '  -  '; const a = L.filter(r => r.top[0] && r.top[0][0] === r.pid).length, b = L.filter(r => r.top.slice(0, 4).some(x => x[0] === r.pid)).length; return `${(100 * a / L.length).toFixed(0).padStart(3)}/${(100 * b / L.length).toFixed(0).padStart(3)}`; };
const rows = Object.entries(all).map(([k, R]) => [k, R]);
const fuse = (A, B) => A.map((r, i) => { const s = {}; r.top.forEach((x, j) => s[x[0]] = (s[x[0]] || 0) + 1 / (10 + j)); (B[i] ? B[i].top : []).forEach((x, j) => s[x[0]] = (s[x[0]] || 0) + 1 / (10 + j)); return { ...r, top: Object.entries(s).sort((a, b) => b[1] - a[1]) }; });
const score = R => R.filter(r => r.top[0] && r.top[0][0] === r.pid).length + .5 * R.filter(r => r.top.slice(0, 4).some(x => x[0] === r.pid)).length;
rows.sort((a, b) => score(b[1]) - score(a[1]));
const best = rows.slice(0, 6);
for (let i = 0; i < best.length; i++) for (let j = i + 1; j < best.length; j++) { const [ka, A] = best[i], [kb, B] = best[j]; if (A.length === B.length && A.every((r, x) => r.q === B[x].q)) rows.push([`FUSE ${ka} + ${kb}`, fuse(A, B)]); }
rows.sort((a, b) => score(b[1]) - score(a[1]));
console.log('top1/top4 %   all   sofas  chairs tables  beds  cabinets  real-showroom   n');
for (const [k, R] of rows.slice(0, 40)) console.log(`TABLE ${k.padEnd(60)} ${acc(R)}  ${acc(R, r => r.grp === 'S')}  ${acc(R, r => r.grp === 'C')}  ${acc(R, r => r.grp === 'T')}  ${acc(R, r => r.grp === 'B')}  ${acc(R, r => r.grp === 'D')}  ${acc(R, r => r.kind === 'real')}  ${R.length}`);
