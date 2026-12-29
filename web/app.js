{
const $ = s => document.querySelector(s);
const esc = s => String(s ?? '').replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const OFF = !!window.__MPLAN__;
let JOB = null, R = null, FEAT = {}, TOOL = {}, SETUP = {}, DYN = {}, DYNF = {}, MESH = null;
let tab = 'ops', sel = null, pinned = null, sim = null;
let CAMLOAD = null, camColor = 'type', stockMesh = null, stockSid = null;
let ASM = null, ASMJOB = null, EXPL = 0, ORIG = null, explAnim = null;   // assembly: block, assembly job id, explode 0..1
const ASM_COL = ['#c9ced4', '#4f9de0', '#f39200', '#5cb85c', '#d9534f', '#9c6ade', '#26c6da', '#ffca28', '#8d6e63', '#ec407a', '#7cb342', '#78909c'];

/* ---------------- upload ---------------- */
async function loadMaterials() {
  if (OFF) return;
  const m = await (await fetch('/api/materials')).json();
  const opts = m.grades.map(g => `<option value="${esc(g.subgroup)}">${esc(g.designation)} → ${esc(g.subgroup)}</option>`).join('') +
    m.subgroups.map(s => `<option value="${esc(s.id)}">${esc(s.id)} ${esc(s.name)}</option>`).join('');
  $('#fMat').insertAdjacentHTML('beforeend', opts);
  $('#mSel').innerHTML = opts;
}
$('#form').addEventListener('submit', async e => {
  e.preventDefault();
  const fd = new FormData();
  const model = $('#fModel').files[0];
  if (!model) return;
  fd.append('model', model);
  if ($('#fDrw').files[0]) fd.append('drawing', $('#fDrw').files[0]);
  fd.append('subgroup', $('#fMat').value);
  fd.append('hardness_lo', $('#fHlo').value); fd.append('hardness_hi', $('#fHhi').value);
  fd.append('machine', $('#fMach').value);
  $('#prog').hidden = false; $('#progTxt').textContent = 'Uploading…'; $('#progTxt').className = 'meta';
  const r = await fetch('/api/analyze', {method: 'POST', body: fd});
  const j = await r.json();
  if (!r.ok) { $('#progTxt').textContent = j.detail || 'Upload failed'; $('#progTxt').className = 'err'; return; }
  follow(j.job_id);
});
function follow(id) {
  const es = new EventSource(`/api/jobs/${id}/events`);
  es.onmessage = ev => {
    const s = JSON.parse(ev.data);
    $('#progBar').style.width = s.pct + '%'; $('#progTxt').textContent = s.stage;
    if (s.status === 'error') { es.close(); $('#progTxt').textContent = s.error; $('#progTxt').className = 'err'; }
    if (s.status === 'done') { es.close(); openJob(id); }
  };
  es.onerror = () => { es.close(); openJob(id); };
}
async function openJob(id) {
  const j = await (await fetch(`/api/jobs/${id}`)).json();
  if (j.status !== 'done') { if (j.status === 'error') { $('#progTxt').textContent = j.error; return; } return setTimeout(() => openJob(id), 500); }
  const buf = await (await fetch(`/api/jobs/${id}/mesh.bin`)).arrayBuffer();
  JOB = id; history.replaceState(null, '', `?job=${id}`);
  show(j.result, buf);
}

/* ---------------- data ---------------- */
function decode(buf) {
  const dv = new DataView(buf);
  const nv = dv.getUint32(4, true), nt = dv.getUint32(8, true), nf = dv.getUint32(12, true), ne = dv.getUint32(16, true);
  let o = 20;
  const pos = new Float32Array(buf, o, nv * 3); o += nv * 12;
  const idx = new Uint32Array(buf, o, nt * 3); o += nt * 12;
  const starts = new Uint32Array(buf, o, nf + 1); o += (nf + 1) * 4;
  const edges = new Float32Array(buf, o, ne * 6);
  return {pos, idx, starts, edges};
}
function index(result) {
  R = result; FEAT = {}; TOOL = {}; SETUP = {};
  R.features.forEach(f => FEAT[f.id] = f);
  R.plan.tools.forEach(t => TOOL[t.id] = t);
  R.setups.forEach(s => SETUP[s.id] = s);
  DYN = {}; DYNF = {};
  (R.dynamic || []).forEach(o => { DYN[o.id] = o; o.feature_ids.forEach(f => (DYNF[f] = DYNF[f] || []).push(o.id)); });
  const dt = document.querySelector('.tabs button[data-tab=dyn]');
  if (dt) dt.textContent = `Dynamic (${(R.dynamic || []).length})`;
}
function show(result, buf) {
  index(result); JS = null; jsJob = null; jsPick = null; jsSid = null; jsPart = 'stock'; jsGroup.clear(); CAM = null; CAMP = null; CAMLOAD = null; if (stockMesh) hideStock(); drawPaths([]);
  sel = null; pinned = null; $('#card').hidden = true;
  $('#upload').hidden = true; $('#app').classList.add('on');
  const isAsm = !!R.assembly, ofAsm = !!R.assembly_of;
  ASM = isAsm ? R.assembly : (ofAsm ? ASM : null); ASMJOB = isAsm ? JOB : (ofAsm ? R.assembly_of.job : null);
  $('#tabAsm').hidden = !(isAsm || ofAsm); $('#asmBar').hidden = !(isAsm || ofAsm);
  document.querySelectorAll('.tabs button:not(#tabAsm)').forEach(b => b.hidden = isAsm);
  $('#asmCtl').hidden = $('#bAsmTog').hidden = !isAsm; $('#bAsmBack').hidden = !ofAsm || OFF;
  $('#partMeta').textContent = isAsm
    ? `${R.file} · assembly · ${R.assembly.instances.length} parts (${R.assembly.components.length} different) · ${R.size.map(v => v.toFixed(1)).join(' × ')} mm · ${R.seconds}s`
    : `${ofAsm ? R.assembly_of.name + ' (' + R.assembly_of.qty + ' off) · ' : ''}${R.file} · ${R.size.map(v => v.toFixed(2)).join(' × ')} mm · ${R.features.length} features · ${R.seconds}s`;
  badge();
  if (!OFF) { $('#bXls').hidden = $('#bOff').hidden = $('#bNew').hidden = false; }
  if (isAsm && tab !== 'asm') setTab('asm');
  if (!isAsm && !ofAsm && tab === 'asm') setTab('ops');
  if (ofAsm && !OFF) fetch(`/api/jobs/${ASMJOB}/assembly`).then(r => r.ok ? r.json() : null).then(a => { if (a) { ASM = a; if (tab === 'asm') renderList(); } }).catch(() => {});
  buildScene(decode(buf));
  renderList();
  if (isAsm) { EXPL = 0; $('#explode').value = 0; animateExplode(1); }
}
function setTab(t) { tab = t; document.querySelectorAll('.tabs button').forEach(x => x.setAttribute('aria-selected', x.dataset.tab === t)); }
const SEV_ICON = {critical: '⛔', major: '⚠', minor: 'ℹ'};
function asBadge() {
  const a = R.assessment, b = $('#asBadge');
  if (!a || R.assembly) { b.hidden = true; return; }
  b.hidden = false;
  b.className = 'badge ' + (a.status === 'Blocked' ? 'bad' : a.status === 'Ready' ? 'good' : 'warn');
  const n = a.issues.filter(i => !i.accepted && i.severity !== 'minor').length;
  b.textContent = (a.status === 'Blocked' ? '⛔ ' : a.status === 'Ready' ? '✓ ' : '⚠ ') + a.status + (n ? ` · ${n}` : '');
}
function issueOf(code) { return R.assessment ? R.assessment.issues.find(i => i.code === code) : null; }
function assessCard(code) {
  const a = R.assessment;
  const one = i => `<div class="issue"><div><span class="sev ${i.severity}">${SEV_ICON[i.severity]} ${i.severity}</span><b>${esc(i.title)}</b></div>
    <div class="note">${esc(i.detail)}</div><div style="margin-top:4px">→ ${esc(i.fix)}</div>
    ${i.feature_ids.length ? `<div class="chips" style="margin-top:4px">${i.feature_ids.slice(0, 16).map(f => chip('f:' + f, f)).join('')}</div>` : ''}
    ${i.face_ids.length && code !== i.code ? `<button class="lnk" data-key="i:${esc(i.code)}" style="border:0;background:none;color:var(--red);padding:0;margin-top:4px">Show ${i.face_ids.length} face(s) in 3D</button>` : ''}
    ${i.accepted ? `<div class="note">Accepted: ${esc(i.accepted.reason)}${i.accepted.by ? ' – ' + esc(i.accepted.by) : ''}</div>`
      : (i.severity === 'major' && !OFF ? `<button class="hbtn" data-accept="${esc(i.code)}" style="margin-top:6px">Accept with reason…</button>` : '')}</div>`;
  const list = code && code !== 'all' ? a.issues.filter(i => i.code === code) : a.issues;
  $('#card').innerHTML = `<button class="x" aria-label="Close">×</button><h2><span class="k">${esc(a.status)}</span>assessment</h2>
    <div class="sub">${a.machine ? 'Checked for ' + esc((CAMM && CAMM.machines.find(m => m.id === a.machine) || {}).name || a.machine) : 'Machine-specific checks (travel, axes) run when you pick a machine in the CAM tab.'}</div>
    ${list.map(one).join('') || '<p>No issues found: the part can be programmed with the planned tools.</p>'}
    ${code && code !== 'all' ? '<button class="lnk" data-key="i:all" style="border:0;background:none;color:var(--red);padding:0">All issues</button>' : ''}`;
  $('#card').hidden = false;
}
async function acceptIssue(code) {
  const reason = prompt('Why is this acceptable? (e.g. angle fixture available, EDM subcontracted)');
  if (!reason || !reason.trim()) return;
  const body = {code, reason, machine: R.assessment.machine || null};
  const r = await fetch(`/api/jobs/${JOB}/assessment/accept`, {method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify(body)});
  const j = await r.json(); if (!r.ok) { toast(j.detail || 'Not accepted.', true); return; }
  R.assessment = j; asBadge(); assessCard(sel && sel.startsWith('i:') ? sel.slice(2) : 'all');
}
async function refreshAssessment(machine) {
  if (OFF || !JOB) return;
  const r = await fetch(`/api/jobs/${JOB}/assessment${machine ? '?machine=' + encodeURIComponent(machine) : ''}`);
  if (r.ok) { R.assessment = await r.json(); asBadge(); }
}
function badge() {
  asBadge();
  const m = R.material, b = $('#matBadge');
  b.hidden = false;
  if (m.status !== 'resolved') { b.className = 'badge bad'; b.textContent = 'Material not identified – tooling withheld'; $('#bPick').hidden = OFF; }
  else { b.className = 'badge'; b.textContent = `${m.designation.split(' (')[0]} · ${m.subgroup}${m.hardness_hrc ? ` · ${m.hardness_hrc[0]}–${m.hardness_hrc[1]} HRC` : ''}`; $('#bPick').hidden = OFF; $('#bPick').textContent = 'Change material'; }
}

/* ---------------- lists ---------------- */
const KIND_ORDER = ['hole','taper','slot','floor','inclined_floor','undercut','concave_radius','convex_radius','chamfer','angled_face','freeform','marking','face','wall'];
const KIND_COL = {hole:'#ff3b3b',taper:'#00bfa5',slot:'#1e88e5',floor:'#f39200',inclined_floor:'#fdd835',undercut:'#e040fb',concave_radius:'#26c6da',convex_radius:'#8d6e63',chamfer:'#f5f5f5',angled_face:'#c6a6e8',freeform:'#80cbc4',marking:'#ff7043',face:'#9aa7b4',wall:'#b8c0c8'};
function stepsOf(fid) { return R.plan.steps.filter(s => s.feature_id === fid); }
function renderList() {
  const q = $('#q').value.trim().toLowerCase(); let h = '';
  const row = (key, id, t, s, sw) => (!q || (id + t + s).toLowerCase().includes(q)) ?
    `<button class="item${sel === key ? ' on' : ''}" data-key="${esc(key)}"><span class="id">${esc(id)}</span><span class="t">${sw ? `<span style="display:inline-block;width:10px;height:10px;border-radius:2px;margin-right:6px;background:${sw}"></span>` : ''}${esc(t)}</span><span class="s">${esc(s)}</span></button>` : '';
  if (tab === 'ops') {
    if (!R.plan.steps.length) h += `<p class="note" style="padding:10px">${esc(R.plan.warnings.join(' '))}</p>`;
    R.setups.forEach(st => {
      h += row('o:' + st.id, st.id, st.name, `${st.feature_ids.length} features${st.tilt_deg > 0.5 ? ' · 3+2 tilt ' + st.tilt_deg + '°' : ''}`);
      st.feature_ids.forEach(fid => stepsOf(fid).forEach(s => {
        h += row('f:' + fid, '  ' + fid, `${s.action} – ${FEAT[fid] ? FEAT[fid].label : ''}`, `${s.tool.id} ${s.tool.type}${s.tool.dia ? ' Ø' + s.tool.dia : ''} · ${s.tool.family}`);
      }));
    });
  } else if (tab === 'cam') {
    if (R.assembly) { $('#list').innerHTML = '<p class="note" style="padding:10px">CAM is programmed per part. Pick a part in the Assembly tab and open it.</p>'; return; }
    $('#list').innerHTML = camPanel(); camBind(); return;
  } else if (tab === 'asm') {
    $('#list').innerHTML = asmPanel(q); return;
  } else if (tab === 'dyn') {
    const ds = R.dynamic || [];
    if (!ds.length) h += `<p class="note" style="padding:10px">${R.material.status !== 'resolved' ? 'Pick the material first: dynamic milling options need it.' : 'No slot, cavity or shoulder here is deep enough (≥ 1×D) for dynamic milling to pay off. Conventional roughing is the better choice.'}</p>`;
    else h += `<p class="note" style="padding:8px 10px">Trochoidal / dynamic roughing as an alternative to the conventional step. Click an area to compare.</p>`;
    ds.forEach(o => h += row('d:' + o.id, o.id, o.label, `${o.tool.family.split(' (')[0]} Ø${o.tool.dia} · ${o.tool.cutting_length.split(' ')[0]} · ae ${o.strategy.ae_pct}%`, '#7c4dff'));
  } else if (tab === 'tools') {
    R.plan.tools.forEach(t => h += row('t:' + t.id, t.id, `${t.type}${t.dia ? ' Ø' + t.dia : ''}${t.status === 'special' ? ' · SPECIAL' : ''}`, `${t.article ? t.article.art + ' · ' : ''}${t.status === 'special' && t.special_text ? t.special_text : t.family + ' · ' + t.reach}${t.cutting ? ' · Vc ' + t.cutting.vc : ''}`));
  } else {
    KIND_ORDER.forEach(k => {
      const fs = R.features.filter(f => f.kind === k); if (!fs.length) return;
      h += `<div class="grp">${esc(k.replace('_', ' '))} (${fs.length})</div>`;
      fs.forEach(f => h += row('f:' + f.id, f.id, f.label, f.qty > 1 ? `${f.qty} places` : '', KIND_COL[k]));
    });
  }
  $('#list').innerHTML = h || '<p class="note" style="padding:10px">No match.</p>';
}
document.querySelectorAll('.tabs button').forEach(b => b.addEventListener('click', () => { setTab(b.dataset.tab); renderList(); }));
$('#q').addEventListener('input', renderList);
$('#list').addEventListener('click', e => {
  const m = e.target.closest('[data-mv]'); if (m) return moveComp(m.dataset.cid, +m.dataset.mv);
  const o = e.target.closest('[data-open]'); if (o) return openComp(o.dataset.open);
  const ac = e.target.closest('[data-accept]'); if (ac) return acceptIssue(ac.dataset.accept);
  const b = e.target.closest('.item'); if (b) select(b.dataset.key, true);
});

/* ---------------- assembly ---------------- */
const compById = cid => ASM ? ASM.components.find(c => c.cid === cid) : null;
const compCol = cid => ASM_COL[(ASM ? ASM.components.findIndex(c => c.cid === cid) : 0) % ASM_COL.length];
function asmPanel(q) {
  if (!ASM) return '<p class="note" style="padding:10px">Loading the assembly…</p>';
  const cb = ASM.combined, sm = cb.summary, here = R.assembly_of ? R.assembly_of.cid : null;
  let h = `<div class="asmsum"><div><b>${sm.components}</b> different parts · <b>${sm.parts_total}</b> pieces · ${sm.planned} planned · ${sm.purchased} purchased</div>
    <div>${sm.distinct_tools} distinct tools across the assembly${sm.specials ? ` · <b style="color:var(--red)">${sm.specials} special</b>` : ''} · ${sm.operations} operations (× qty)</div>
    ${cb.warnings.length ? `<div class="note">${cb.warnings.map(esc).join('<br>')}</div>` : ''}
    <div class="note">Machining sequence: move parts up or down; the Excel export follows this order. Click a part to see it; open it to plan its operations and tooling.</div></div>`;
  h += '<div class="grp">Sequence</div>';
  cb.sequence.forEach((s, k) => {
    if (q && !(s.name + s.cid).toLowerCase().includes(q)) return;
    const c = compById(s.cid) || {};
    const st = s.status === 'planned' ? `${s.setups} setup(s) · ${s.ops} operations · ${s.tools.length} tools${s.specials ? ` · ${s.specials} special` : ''}${s.material ? ' · ' + s.material : ''}`
      : s.status === 'purchased' ? 'Purchased standard part – not machined' : 'Not planned yet';
    h += `<div class="asmrow"><button class="item${sel === 'a:' + s.cid || here === s.cid ? ' on' : ''}" data-key="a:${esc(s.cid)}"><span class="id">${s.seq}</span><span class="t"><span class="sw" style="background:${compCol(s.cid)}"></span>${esc(s.name)}${s.qty > 1 ? ` × ${s.qty}` : ''}${here === s.cid ? ' <span class="tag">open</span>' : ''}</span><span class="s">${esc(st)}</span></button>
      <span class="mv"><button data-mv="-1" data-cid="${esc(s.cid)}" aria-label="Earlier" ${k === 0 ? 'disabled' : ''}>▲</button><button data-mv="1" data-cid="${esc(s.cid)}" aria-label="Later" ${k === cb.sequence.length - 1 ? 'disabled' : ''}>▼</button></span></div>`;
  });
  h += `<div class="grp">Consolidated tools (${cb.tools.length})</div>`;
  cb.tools.forEach(t => {
    const txt = `${t.type}${t.dia ? ' Ø' + t.dia : ''}`;
    if (q && !(txt + (t.article ? t.article.art : '') + t.family).toLowerCase().includes(q)) return;
    h += `<button class="item${sel === 'at:' + t.id ? ' on' : ''}" data-key="at:${esc(t.id)}"><span class="id">${esc(t.id)}</span><span class="t">${esc(txt)}${t.status === 'special' ? '<span class="tag sp">Special</span>' : ''}</span><span class="s">${t.article ? esc(t.article.art) + ' · ' : ''}${esc(t.family || '')} · ${t.used_by.map(u => esc(u.name)).join(', ')}</span></button>`;
  });
  return h;
}
async function moveComp(cid, d) {
  const o = ASM.combined.order.slice(), i = o.indexOf(cid), j = i + d; if (i < 0 || j < 0 || j >= o.length) return;
  [o[i], o[j]] = [o[j], o[i]];
  if (OFF) return;
  const r = await fetch(`/api/jobs/${ASMJOB}/assembly/order`, {method: 'PUT', headers: {'Content-Type': 'application/json'}, body: JSON.stringify({order: o})});
  if (r.ok) { ASM = await r.json(); if (R.assembly) R.assembly = ASM; renderList(); } else toast('Could not change the order.', true);
}
async function openComp(cid) {
  if (OFF) return toast('Open the online planner to plan individual parts.', true);
  const c = compById(cid); if (!c) return;
  let jid = c.job;
  if (!jid) {
    toast(`Planning ${c.name}…`);
    const r = await fetch(`/api/jobs/${ASMJOB}/components/${cid}/plan`, {method: 'POST'});
    if (!r.ok) return toast('Could not plan this part.', true);
    const j = await r.json(); ASM = j.assembly; jid = j.job_id;
  }
  setTab('ops'); await openJob(jid);
}
function asmCard(cid) {
  const c = compById(cid), s = ASM.combined.sequence.find(x => x.cid === cid);
  if (!c) return '';
  const here = R.assembly_of && R.assembly_of.cid === cid;
  const act = here ? '<div class="note">This part is open: its operations and tools are in the other tabs.</div>'
    : `<button class="hbtn primary" data-open="${esc(cid)}" style="margin-top:8px">${c.job ? 'Open this part – operations & tooling' : (c.status === 'purchased' ? 'Plan it anyway (machined in-house)' : 'Plan this part')}</button>`;
  return `<h2><span class="k">${esc(cid)}</span>${esc(c.name)}</h2><div class="sub">${c.qty} off · ${esc(c.status)}${s ? ' · sequence ' + s.seq : ''}</div>
    <dl><dt>Size</dt><dd>${c.size.map(v => (+v).toFixed(2)).join(' × ')} mm</dd><dt>Volume</dt><dd>${c.volume_cm3} cm³</dd>
    ${c.reason ? `<dt>Why</dt><dd>${esc(c.reason)}</dd>` : ''}
    ${s && s.status === 'planned' ? `<dt>Plan</dt><dd>${s.features} features · ${s.setups} setup(s) · ${s.ops} operations · ${s.tools.length} tools${s.specials ? ` · <b style="color:var(--red)">${s.specials} special</b>` : ''}</dd>` : ''}</dl>${act}`;
}
function atCard(id) {
  const t = ASM.combined.tools.find(x => x.id === id); if (!t) return '';
  return `<h2><span class="k">${esc(id)}</span>${esc(t.type)}${t.dia ? ' Ø' + esc(t.dia) : ''}${t.status === 'special' ? '<span class="tag sp">Special</span>' : t.status === 'standard' ? '<span class="tag std">Standard</span>' : ''}</h2><div class="sub">${esc(t.family || '')}</div>
    <dl>${artBlock(t.article, '', null)}${t.requirement_text ? `<dt>Sized for</dt><dd>${esc(t.requirement_text)}</dd>` : ''}${t.special_text ? `<dt>Special spec</dt><dd><b>${esc(t.special_text)}</b></dd>` : ''}
    <dt>Used by</dt><dd class="chips">${t.used_by.map(u => chip('a:' + u.cid, `${u.name} (${u.tool_id})`)).join('')}</dd></dl>`;
}
function instOf(cid) { return ASM && R.assembly ? R.assembly.instances.filter(i => i.cid === cid) : []; }
function applyExplode(t) {
  if (!R.assembly || !G) return;
  EXPL = t; const p = G.attributes.position.array, e = edges.geometry.attributes.position.array;
  R.assembly.instances.forEach(i => {
    const [ox, oy, oz] = i.offset.map(v => v * t);
    for (let v = i.verts[0]; v < i.verts[1]; v++) { p[v * 3] = ORIG.p[v * 3] + ox; p[v * 3 + 1] = ORIG.p[v * 3 + 1] + oy; p[v * 3 + 2] = ORIG.p[v * 3 + 2] + oz; }
    for (let k = i.edges[0] * 2; k < i.edges[1] * 2; k++) { e[k * 3] = ORIG.e[k * 3] + ox; e[k * 3 + 1] = ORIG.e[k * 3 + 1] + oy; e[k * 3 + 2] = ORIG.e[k * 3 + 2] + oz; }
  });
  G.attributes.position.needsUpdate = true; edges.geometry.attributes.position.needsUpdate = true;
  G.computeBoundingSphere(); G.computeBoundingBox(); [hl, hov].forEach(m => m.geometry.computeBoundingSphere()); edges.geometry.computeBoundingSphere();
  BOX = G.boundingBox.clone(); BOX.getCenter(CEN);
  $('#explode').value = Math.round(t * 100); $('#bAsmTog').textContent = t > 0.5 ? 'Show assembled' : 'Show exploded';
}
function animateExplode(to) { explAnim = {from: EXPL, to, t: performance.now()}; }
function explStep(now) {
  if (!explAnim) return;
  const u = Math.min(1, (now - explAnim.t) / 900), e = u < .5 ? 2 * u * u : 1 - ((-2 * u + 2) ** 2) / 2;
  applyExplode(explAnim.from + (explAnim.to - explAnim.from) * e);
  if (u >= 1) { explAnim = null; view(null, selFaces()); }
}
$('#explode').addEventListener('input', e => { explAnim = null; applyExplode(+e.target.value / 100); });
$('#bAsmTog').addEventListener('click', () => animateExplode((explAnim ? explAnim.to : EXPL) > 0.5 ? 0 : 1));
$('#bAsmBack').addEventListener('click', () => { if (ASMJOB) { setTab('asm'); openJob(ASMJOB); } });

/* ---------------- card ---------------- */
function artBlock(a, note, alts) {
  if (!a) return note ? `<dt>Article</dt><dd>${esc(note)}</dd>` : '';
  const url = 'https://cuttingtools.ceratizit.com/in/en/products/' + encodeURIComponent(a.art) + '.html';
  return `<dt>Article</dt><dd><a href="${url}" target="_blank" rel="noopener"><b>${esc(a.art)}</b></a> ${esc(a.desc || '')}<br>
    <span class="note">Ø${a.dc}${a.apmx ? ' · ap max ' + a.apmx : ''}${a.lu ? ' · usable ' + a.lu : ''}${a.oal ? ' · OAL ' + a.oal : ''}${a.z ? ' · Z' + a.z : ''}${a.coolant ? ' · internal coolant' : ''}</span>
    ${note ? `<br><span class="note">${esc(note)}</span>` : ''}${alts && alts.length ? `<br><span class="note">Also: ${alts.map(x => esc(x.art)).join(', ')}</span>` : ''}</dd>`;
}
function cutBlock(c) {
  if (!c) return '';
  return `<dt>Cutting data</dt><dd>Vc <b>${c.vc}</b> m/min${c.vc_range && c.vc_range[0] ? ` (${c.vc_range[0]}–${c.vc_range[1]})` : ''} · fz <b>${c.fz ?? '–'}</b> mm (ae ${Math.round(c.band * 100)} % band) · n ${c.n} rpm${c.vf ? ' · vf ' + c.vf + ' mm/min' : ''}<br><span class="note">${esc(c.source)}</span></dd>`;
}
function evBlock(e) {
  if (!e || !e.n) return '';
  return `<dt>Field evidence</dt><dd>${e.n} CERATIZIT record(s) in this subgroup: ${e.wins} win, ${e.critical} critical-learning, ${e.losses} loss${e.validated ? `<br>Validated for ${esc(e.regime)}: ${e.validated.map(esc).join(', ')}` : ''}${e.reports.length ? `<br><span class="note">Reports: ${e.reports.slice(0, 8).map(esc).join(', ')}</span>` : ''}</dd>`;
}

const chip = (k, l) => `<button data-key="${esc(k)}">${esc(l)}</button>`;
function dimsTable(d) {
  return Object.entries(d).filter(([k, v]) => !['bbox','facing','faces','normal','entry_plane','mill_mode','steps','area'].includes(k) && v !== null && v !== false && !(Array.isArray(v) && !v.length) && !(typeof v === 'object' && !Array.isArray(v)))
    .map(([k, v]) => `<dt>${esc(k.replace(/_/g, ' '))}</dt><dd>${esc(typeof v === 'number' ? +v.toFixed(3) : Array.isArray(v) ? v.join(', ') : v)}</dd>`).join('');
}
const MILL_MODE = {face: 'face-milled flat, tool normal to the face (3+2)', wall: 'side-milled as a wall (tool axis lies in the face)',
  chamfer: 'small bevel: chamfer mill / ball nose from this setup'};
function planeRows(f, st) {
  const v = a => a.map(x => (+x).toFixed(3)).join(', ');
  let h = '';
  if (st) h += `<dt>Tool axis</dt><dd>${v(st.approach)}${st.tilt_deg > 0.5 ? ` · ${(+st.tilt_deg).toFixed(1)}° tilt (3+2)` : ''}</dd>`;
  const d = f.dims;
  if (d.normal) h += `<dt>Face normal</dt><dd>${v(d.normal)}${d.mill_mode ? '<br>' + esc(MILL_MODE[d.mill_mode] || d.mill_mode) : ''}</dd>`;
  if (d.entry_plane) h += `<dt>Entry face</dt><dd>${(+d.entry_plane.angle_deg).toFixed(1)}° off square to the hole axis${d.entry_plane.angle_deg > 5 ? ' – inclined entry' : ''}</dd>`;
  if (d.spot_face_open) h += `<dt>Spot face</dt><dd>open to the side – milled first, cutter exits through the open side</dd>`;
  const pos = st && st.positions ? st.positions.find(p => p.feature_id === f.id) : null;
  if (pos && pos.points.length) {
    const cs = CAM && CAM.setups && CAM.setups.find(s => s.id === st.id), T = cs && cs.datum && cs.datum.to_program;
    const conv = p => { if (!T) return p; const q = [p.x, p.y, p.z], c = j => q[0] * T.m[j] + q[1] * T.m[3 + j] + q[2] * T.m[6 + j] + T.t[j]; return {x: c(0), y: c(1), z: c(2), depth: p.depth}; };
    const pts = pos.points.slice(0, 6).map(conv).map(p => `X ${p.x.toFixed(3)} · Y ${p.y.toFixed(3)} · Z ${p.z.toFixed(3)}${p.depth != null ? ` · ↓${(+p.depth).toFixed(2)}` : ''}`);
    h += `<dt>Position (${cs && cs.datum ? esc(cs.datum.code + (cs.datum.direct ? '' : ' G68.2 plane')) : esc(st.id) + ' WCS'})</dt><dd style="font-variant-numeric:tabular-nums">${pts.map(esc).join('<br>')}${pos.points.length > 6 ? `<br>+${pos.points.length - 6} more` : ''}</dd>`;
  }
  return h;
}
function showCard(key) {
  const [ty, id] = key.split(':'); let h = '';
  if (ty === 'c') return camCard(id);
  if (ty === 'i') return assessCard(id);
  if (ty === 'a' || ty === 'at') {
    $('#card').innerHTML = `<button class="x" aria-label="Close">×</button>${ty === 'a' ? asmCard(id) : atCard(id)}`;
    $('#card').hidden = false; return;
  }
  if (ty === 'f') {
    const f = FEAT[id], st = R.setups.find(s => s.feature_ids.includes(id));
    const steps = stepsOf(id);
    const pin = pinned ? `<div style="margin:6px 0;padding:8px 10px;border-radius:7px;background:light-dark(#fff6e0,#2b2412);border-left:3px solid var(--amber)"><b>Picked surface: ${esc(pinned.big)}</b>${pinned.lines.map(l => `<div style="font-size:13px">${esc(l)}</div>`).join('')}${pinned.call ? `<div style="font-size:13px;color:var(--red)">${esc(pinned.call)}</div>` : ''}</div>` : '';
    h = `<h2><span class="k">${esc(id)}</span>${esc(f.label)}</h2><div class="sub">${esc(f.kind.replace('_', ' '))}${f.qty > 1 ? ' · ' + f.qty + ' places' : ''}</div>${pin}
      <dl>${dimsTable(f.dims)}<dt>Setup</dt><dd class="chips">${st ? chip('o:' + st.id, st.id + ' ' + st.name) : '–'}</dd>${planeRows(f, st)}
      ${DYNF[id] ? `<dt>Dynamic</dt><dd class="chips">${DYNF[id].map(d => chip('d:' + d, d + ' trochoidal option')).join('')}</dd>` : ''}
      <dt>Steps</dt><dd>${steps.map(s => `<div>${esc(s.action)} → <button class="lnk" data-key="t:${esc(s.tool.id)}" style="border:0;background:none;color:var(--red);padding:0">${esc(s.tool.id)}</button> ${esc(s.tool.family)}</div>`).join('') || '–'}</dd>
      ${TP_FEAT.includes(f.kind) && !OFF && !R.assembly ? `<dt>Tool-pass</dt><dd id="tpBox" data-tp="${esc(id)}"></dd>` : ''}</dl>
      ${OFF ? '' : `<form class="fix" id="fix"><select id="fixField"><option value="label">Name</option><option value="kind">Feature type</option><option value="tool">Tool</option><option value="note">Note</option></select><input id="fixVal" placeholder="Correction"><button class="hbtn">Save</button></form>`}`;
  } else if (ty === 't') {
    const t = TOOL[id];
    h = `<h2><span class="k">${esc(id)}</span>${esc(t.type)}${t.dia ? ' Ø' + esc(t.dia) : ''}${t.status === 'special' ? '<span class="tag sp">Special</span>' : t.status === 'standard' ? '<span class="tag std">Standard</span>' : ''}</h2><div class="sub">${esc(t.family)}</div>
      <dl>${artBlock(t.article, t.note, t.alternatives)}${t.requirement_text ? `<dt>Sized for</dt><dd>${esc(t.requirement_text)}</dd>` : ''}${t.special_text ? `<dt>Special spec</dt><dd><b>${esc(t.special_text)}</b><br><span class="note">Not in the standard catalogue: request a special with these dimensions.</span></dd>` : ''}${cutBlock(t.cutting)}${evBlock(t.evidence)}
      <dt>Reach</dt><dd>${esc(t.reach)}</dd><dt>Why</dt><dd>${esc(t.reason)}</dd><dt>Alternative</dt><dd>${esc(t.alternative)}</dd>
      <dt>Confidence</dt><dd>${esc(t.confidence)}</dd><dt>Cuts</dt><dd class="chips">${t.features.map(f => chip('f:' + f, f + ' ' + (FEAT[f] ? FEAT[f].label : ''))).join('')}</dd></dl>`;
  } else if (ty === 'd') {
    const o = DYN[id], t = o.tool, st = o.strategy, g = o.geometry;
    h = `<h2><span class="k">${esc(id)}</span>Dynamic milling – ${esc(o.area)}</h2><div class="sub">${esc(o.label)}</div>
      <table class="cmp"><tr><th></th><th>Conventional</th><th>Dynamic (trochoidal)</th></tr>
      <tr><td>Tool</td><td>${esc(o.conventional)}</td><td><b>${esc(t.family)}</b> Ø${t.dia}${t.flutes ? ', Z' + t.flutes : ''}, ${esc(t.cutting_length)}, ${esc(t.corner)}</td></tr>
      <tr><td>Axial</td><td>≤ 1×D per level</td><td>ap ${st.ap} mm × ${st.axial_levels} level(s) – full flute</td></tr>
      <tr><td>Radial</td><td>high engagement</td><td>ae ${st.ae} mm (${st.ae_pct} % of D; band ${st.ae_band_pct[0]}–${st.ae_band_pct[1]} %)</td></tr>
      <tr><td>Feed</td><td>catalogue fz</td><td>catalogue fz × <b>${st.chip_thinning_k}</b> (chip thinning)</td></tr></table>
      <dl>${artBlock(t.article, t.article_note)}${cutBlock(t.cutting)}<dt>Entry</dt><dd>${esc(st.entry)}</dd><dt>Path</dt><dd>${esc(st.path)}</dd><dt>Chips</dt><dd>${esc(st.chips)}</dd>
      <dt>Alternative</dt><dd>${esc(t.alternative)}</dd><dt>Why</dt><dd>${o.why.map(w => `<div>• ${esc(w)}</div>`).join('')}</dd>
      <dt>Areas</dt><dd class="chips">${o.feature_ids.map(f => chip('f:' + f, f + ' ' + (FEAT[f] ? FEAT[f].label : ''))).join('')}</dd>
      <dt>Confidence</dt><dd>${esc(o.confidence)}</dd>
      <dt>Reference</dt><dd>${o.references.map(r => `<div><b>${esc(r.source)}</b> (${esc(r.material)}, ${esc(r.tool)}): ${esc(r.conventional)} → ${esc(r.dynamic)}; ${esc(r.result)}.</div>`).join('')}</dd></dl>`;
  } else {
    const s = SETUP[id];
    const tools = [...new Set(R.plan.steps.filter(x => s.feature_ids.includes(x.feature_id)).map(x => x.tool.id))];
    h = `<h2><span class="k">${esc(id)}</span>${esc(s.name)}</h2><div class="sub">Approach ${s.approach.map(v => v.toFixed(2)).join(', ')}${s.tilt_deg > 0.5 ? ' · 3+2 tilt ' + s.tilt_deg + '°' : ''}</div>
      <dl><dt>Features</dt><dd class="chips">${s.feature_ids.map(f => chip('f:' + f, f + ' ' + (FEAT[f] ? FEAT[f].label : ''))).join('')}</dd>
      <dt>Tools</dt><dd class="chips">${tools.map(t => chip('t:' + t, t + ' ' + TOOL[t].type)).join('')}</dd></dl>`;
  }
  $('#card').innerHTML = `<button class="x" aria-label="Close">×</button>${h}<div class="note">${esc(R.plan.family_basis || '')}</div>`;
  $('#card').hidden = false;
  tpBox();
  const fix = $('#fix');
  if (fix) fix.addEventListener('submit', async e => {
    e.preventDefault();
    const v = $('#fixVal').value.trim(); if (!v) return;
    const r = await fetch(`/api/jobs/${JOB}/corrections`, {method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify({feature_id: id, field: $('#fixField').value, value: v})});
    $('#fixVal').value = r.ok ? '' : v; $('#fixVal').placeholder = r.ok ? 'Saved – thank you' : 'Could not save';
  });
}
$('#card').addEventListener('click', e => {
  if (e.target.closest('.x')) return clearSel();
  const o = e.target.closest('[data-open]'); if (o) return openComp(o.dataset.open);
  const ac = e.target.closest('[data-accept]'); if (ac) return acceptIssue(ac.dataset.accept);
  const b = e.target.closest('[data-key]'); if (b && !b.closest('.item')) select(b.dataset.key, true);
});

/* ---------------- 3D ---------------- */
const stage = $('#stage'), cv = $('#cv'), tip = $('#tip'), dimChip = $('#dimChip');
const Rn = new THREE.WebGLRenderer({canvas: cv, antialias: true});
Rn.setPixelRatio(Math.min(devicePixelRatio, 2)); Rn.localClippingEnabled = true;
const scene = new THREE.Scene(); scene.background = new THREE.Color('#1f2327');
const cam = new THREE.PerspectiveCamera(35, 1, 0.1, 5000);
const ctl = new THREE.OrbitControls(cam, cv); ctl.enableDamping = true; ctl.dampingFactor = 0.09; ctl.autoRotateSpeed = 2.2;
scene.add(new THREE.HemisphereLight(0xf2f4f8, 0x40464d, 0.75));
const d1 = new THREE.DirectionalLight(0xffffff, 0.75); d1.position.set(60, 90, 70); scene.add(d1);
const d2 = new THREE.DirectionalLight(0xffffff, 0.35); d2.position.set(-70, -40, -60); scene.add(d2);
const root = new THREE.Group(); scene.add(root);
let G = null, base, cap, hl, hov, edges, dimLine = null, faceVerts = null, BOX = null, CEN = new THREE.Vector3();
const steel = new THREE.Color('#aeb6bf');
let ghost = true, colourMap = false, secOn = false, flip = false;
const planes = {x: new THREE.Plane(), y: new THREE.Plane(), z: new THREE.Plane()}; let active = [];

function buildScene(M) {
  MESH = M;
  root.clear();
  G = new THREE.BufferGeometry();
  G.setAttribute('position', new THREE.BufferAttribute(M.pos, 3));
  G.setIndex(new THREE.BufferAttribute(M.idx, 1));
  G.computeVertexNormals();
  G.setAttribute('color', new THREE.BufferAttribute(new Float32Array(M.pos.length), 3));
  faceVerts = [];
  const nf = M.starts.length - 1;
  for (let f = 0; f < nf; f++) {
    let lo = Infinity, hi = -1;
    for (let t = M.starts[f] * 3; t < M.starts[f + 1] * 3; t++) { const v = M.idx[t]; if (v < lo) lo = v; if (v > hi) hi = v; }
    faceVerts.push([lo, hi]);
  }
  base = new THREE.Mesh(G, new THREE.MeshStandardMaterial({vertexColors: true, metalness: .35, roughness: .5}));
  cap = new THREE.Mesh(G, new THREE.MeshBasicMaterial({color: 0xf2b134, side: THREE.BackSide, polygonOffset: true, polygonOffsetFactor: 2, polygonOffsetUnits: 2}));
  cap.visible = false;
  const sub = () => { const g = new THREE.BufferGeometry(); g.setAttribute('position', G.attributes.position); g.setAttribute('normal', G.attributes.normal); return g; };
  hl = new THREE.Mesh(sub(), new THREE.MeshStandardMaterial({color: 0xe2001a, emissive: 0x5a0008, metalness: .2, roughness: .5, polygonOffset: true, polygonOffsetFactor: -1, polygonOffsetUnits: -1}));
  hov = new THREE.Mesh(sub(), new THREE.MeshBasicMaterial({color: 0xffb300, transparent: true, opacity: .85, polygonOffset: true, polygonOffsetFactor: -2, polygonOffsetUnits: -2}));
  hl.visible = hov.visible = false;
  const eg = new THREE.BufferGeometry(); eg.setAttribute('position', new THREE.BufferAttribute(M.edges, 3));
  edges = new THREE.LineSegments(eg, new THREE.LineBasicMaterial({color: 0x0b0d0f, transparent: true, opacity: .55}));
  root.add(cap, base, hl, hov, edges);
  ORIG = R.assembly ? {p: Float32Array.from(M.pos), e: Float32Array.from(M.edges)} : null;
  if (R.assembly) { G.attributes.position.setUsage(THREE.DynamicDrawUsage); eg.attributes.position.setUsage(THREE.DynamicDrawUsage); }
  G.computeBoundingBox(); BOX = G.boundingBox.clone(); BOX.getCenter(CEN);
  const sz = BOX.getSize(new THREE.Vector3());
  const grid = new THREE.GridHelper(Math.max(sz.x, sz.z) * 2.2, 24, 0x3b4248, 0x2d3338); grid.position.set(CEN.x, BOX.min.y - .05, CEN.z); root.add(grid);
  ['x', 'y', 'z'].forEach(a => { const r = document.querySelector(`#secp input[type=range][data-ax=${a}]`); r.min = BOX.min[a].toFixed(2); r.max = BOX.max[a].toFixed(2); r.step = 0.05; r.value = CEN[a].toFixed(2); document.querySelector(`#secp output[data-ax=${a}]`).textContent = (+r.value).toFixed(2); });
  paint(); resize(); view('iso', null, true); applyClip();
}
function featureOfFace(fi) { const i = R.faces[fi]; return i && i.k ? FEAT[i.k] : null; }
function paint() {
  const col = G.attributes.color.array, selF = selFaces();
  for (let f = 0; f < faceVerts.length; f++) {
    const [lo, hi] = faceVerts[f]; if (hi < 0) continue;
    const fe = featureOfFace(f), ci = R.faces[f] && R.faces[f].c;
    const c = ci ? new THREE.Color(compCol(ci)) : colourMap && fe ? new THREE.Color(KIND_COL[fe.kind] || '#aeb6bf') : steel;
    for (let v = lo; v <= hi; v++) { col[v * 3] = c.r; col[v * 3 + 1] = c.g; col[v * 3 + 2] = c.b; }
  }
  G.attributes.color.needsUpdate = true;
  const any = selF.size > 0;
  base.material.transparent = any && ghost; base.material.opacity = any && ghost ? .13 : 1; base.material.depthWrite = !(any && ghost); base.material.needsUpdate = true;
  cap.visible = secOn && !(any && ghost);
  edges.material.opacity = any && ghost ? .22 : .55;
  if (any) { hl.geometry.setIndex(new THREE.BufferAttribute(trisOf(selF), 1)); hl.visible = true; } else hl.visible = false;
}
function trisOf(faceSet) {
  let n = 0; faceSet.forEach(f => n += (MESH.starts[f + 1] - MESH.starts[f]) * 3);
  const out = new Uint32Array(n); let o = 0;
  faceSet.forEach(f => { out.set(MESH.idx.subarray(MESH.starts[f] * 3, MESH.starts[f + 1] * 3), o); o += (MESH.starts[f + 1] - MESH.starts[f]) * 3; });
  return out;
}
function selFeatures() {
  if (!sel) return [];
  const [ty, id] = sel.split(':');
  if (ty === 'f') return [id];
  if (ty === 't') return TOOL[id] ? TOOL[id].features : [];
  if (ty === 'd') return DYN[id] ? DYN[id].feature_ids : [];
  if (ty === 'c') { const o = camOp(id); return o ? o.feature_ids : []; }
  if (ty === 'a' || ty === 'at') return [];
  if (ty === 'i') { const i = issueOf(id); return i ? i.feature_ids : []; }
  return SETUP[id] ? SETUP[id].feature_ids : [];
}
function selFaces() {
  const s = new Set();
  if (sel && sel.startsWith('a:')) { instOf(sel.slice(2)).forEach(i => { for (let f = i.faces[0]; f < i.faces[1]; f++) s.add(f); }); return s; }
  if (sel && sel.startsWith('at:') && ASM) { const t = ASM.combined.tools.find(x => x.id === sel.slice(3)); if (t) t.used_by.forEach(u => instOf(u.cid).forEach(i => { for (let f = i.faces[0]; f < i.faces[1]; f++) s.add(f); })); return s; }
  if (sel && sel.startsWith('i:')) { const i = issueOf(sel.slice(2)); if (i) i.face_ids.forEach(f => s.add(f)); }
  selFeatures().forEach(id => (FEAT[id] ? FEAT[id].face_ids : []).forEach(f => s.add(f))); return s;
}

/* camera */
let fly = null;
const VIEWS = {iso: [1, .9, 1.15], top: [.0001, 1, .0001], bottom: [.0001, -1, .0002], front: [.0001, .2, 1], back: [.0001, .2, -1], side: [1, .2, .0001]};
function boxOfFaces(fs) {
  const b = new THREE.Box3(), p = MESH.pos, v = new THREE.Vector3();
  fs.forEach(f => { const [lo, hi] = faceVerts[f]; for (let i = lo; i <= hi && hi >= 0; i++) { v.set(p[i * 3], p[i * 3 + 1], p[i * 3 + 2]); b.expandByPoint(v); } });
  return b;
}
function view(name, faces, instant) {
  const b = faces && faces.size ? boxOfFaces(faces) : BOX;
  const c = b.getCenter(new THREE.Vector3()), sz = b.getSize(new THREE.Vector3()).length();
  const all = BOX.getSize(new THREE.Vector3()).length();
  const dir = name ? new THREE.Vector3(...VIEWS[name]).normalize() : cam.position.clone().sub(ctl.target).normalize();
  const dist = Math.max(sz, all * .35) * .62 / Math.tan(cam.fov * Math.PI / 360) + 2;
  const p1 = c.clone().add(dir.multiplyScalar(dist));
  if (instant) { cam.position.copy(p1); ctl.target.copy(c); return; }
  fly = {p0: cam.position.clone(), t0: ctl.target.clone(), p1, t1: c, t: performance.now()};
}
document.querySelectorAll('[data-view]').forEach(b => b.addEventListener('click', () => view(b.dataset.view, selFaces())));
$('#bFit').addEventListener('click', () => view(null, selFaces()));
$('#bRot').addEventListener('click', e => { ctl.autoRotate = !ctl.autoRotate; e.currentTarget.classList.toggle('on', ctl.autoRotate); });
$('#bGhost').addEventListener('click', e => { ghost = !ghost; e.currentTarget.classList.toggle('on', ghost); paint(); });
$('#bCol').addEventListener('click', e => { colourMap = !colourMap; e.currentTarget.classList.toggle('on', colourMap); paint(); });
$('#bClr').addEventListener('click', clearSel);
$('#bSec').addEventListener('click', e => {
  secOn = !secOn; e.currentTarget.classList.toggle('on', secOn); $('#secp').hidden = !secOn;
  if (secOn && ![...document.querySelectorAll('#secp input[type=checkbox]')].some(c => c.checked)) document.querySelector('#secp input[type=checkbox][data-ax=z]').checked = true;
  applyClip(); paint();
});
document.querySelectorAll('#secp input').forEach(i => i.addEventListener('input', () => {
  if (i.type === 'range') { document.querySelector(`#secp output[data-ax=${i.dataset.ax}]`).textContent = (+i.value).toFixed(2); document.querySelector(`#secp input[type=checkbox][data-ax=${i.dataset.ax}]`).checked = true; }
  applyClip();
}));
$('#bFlip').addEventListener('click', () => { flip = !flip; applyClip(); });
function applyClip() {
  active = [];
  document.querySelectorAll('#secp input[type=checkbox]').forEach(c => {
    const a = c.dataset.ax, v = +document.querySelector(`#secp input[type=range][data-ax=${a}]`).value, s = flip ? 1 : -1;
    const n = {x: [1, 0, 0], y: [0, 1, 0], z: [0, 0, 1]}[a];
    planes[a].normal.set(n[0] * s, n[1] * s, n[2] * s); planes[a].constant = -s * v;
    if (c.checked && secOn) active.push(planes[a]);
  });
  [base, cap, hl, hov].forEach(m => m && (m.material.clippingPlanes = active)); if (edges) edges.material.clippingPlanes = active;
}

function select(key, frame) {
  sel = key; if (!key.startsWith('f:')) pinned = null;
  renderList(); showCard(key); paint();
  if (key.startsWith('c:')) drawPaths(camShowAll ? Object.keys(CAMP || {}) : [key.slice(2)]);
  if (frame) view(null, selFaces());
}
function clearSel() { stopSim(); if (!camShowAll) drawPaths([]); sel = null; pinned = null; $('#card').hidden = true; setHover(null); renderList(); paint(); view('iso'); }

/* hover */
const ray = new THREE.Raycaster(), mp = new THREE.Vector2(); let down = null, hovFace = -1;
function faceOfTri(t) { const s = MESH.starts; let lo = 0, hi = s.length - 2; while (lo < hi) { const m = (lo + hi + 1) >> 1; if (s[m] <= t) lo = m; else hi = m - 1; } return lo; }
let lastHit = null;
function pick(ev) {
  const r = cv.getBoundingClientRect(); mp.set((ev.clientX - r.left) / r.width * 2 - 1, -(ev.clientY - r.top) / r.height * 2 + 1);
  ray.setFromCamera(mp, cam);
  const targets = base.material.transparent ? [hl] : [base];
  const hits = ray.intersectObjects(targets, false).filter(h => active.every(p => p.distanceToPoint(h.point) >= -1e-6));
  if (!hits.length) return -1;
  const h = hits[0]; lastHit = h.point;
  if (h.object === hl) { const tri = h.faceIndex; const arr = hl.geometry.index.array; const v = arr[tri * 3];
    for (let f = 0; f < faceVerts.length; f++) if (v >= faceVerts[f][0] && v <= faceVerts[f][1]) return f; return -1; }
  return faceOfTri(h.faceIndex);
}
function setHover(f) {
  if (dimLine) { root.remove(dimLine); dimLine.geometry.dispose(); dimLine = null; }
  hovFace = f ?? -1;
  if (f == null || f < 0) { hov.visible = false; dimChip.style.display = 'none'; return null; }
  hov.geometry.setIndex(new THREE.BufferAttribute(MESH.idx.subarray(MESH.starts[f] * 3, MESH.starts[f + 1] * 3), 1)); hov.visible = true;
  const info = R.faces[f];
  if (info.dl) {
    const g = new THREE.BufferGeometry().setFromPoints(info.dl.map(p => new THREE.Vector3(...p)));
    dimLine = new THREE.Line(g, new THREE.LineBasicMaterial({color: 0xffb300, depthTest: false})); dimLine.renderOrder = 10; root.add(dimLine);
    dimLine.userData.mid = new THREE.Vector3(...info.dl[0]).add(new THREE.Vector3(...info.dl[1])).multiplyScalar(.5);
    dimChip.textContent = info.big; dimChip.style.display = 'block';
  } else dimChip.style.display = 'none';
  return info;
}
function placeChip() { if (!dimLine || dimChip.style.display === 'none') return; const w = dimLine.userData.mid.clone().project(cam); const r = cv.getBoundingClientRect(); dimChip.style.left = ((w.x + 1) / 2 * r.width) + 'px'; dimChip.style.top = ((1 - w.y) / 2 * r.height) + 'px'; }
cv.addEventListener('pointermove', ev => {
  if (ev.buttons || !MESH) { tip.style.display = 'none'; return; }
  const f = pick(ev), r = stage.getBoundingClientRect();
  if (f >= 0) {
    const info = f === hovFace ? R.faces[f] : setHover(f);
    tip.innerHTML = `<b>${esc(info.big)}</b>${info.lines.map(l => `<span style="display:block">${esc(l)}</span>`).join('')}${info.call ? `<u>${esc(info.call)}</u>` : ''}`;
    tip.style.display = 'block'; tip.style.left = Math.min(ev.clientX - r.left + 16, r.width - 340) + 'px'; tip.style.top = Math.min(ev.clientY - r.top + 16, r.height - 140) + 'px'; cv.style.cursor = 'pointer';
  } else { if (hovFace >= 0) setHover(null); tip.style.display = 'none'; cv.style.cursor = 'grab'; }
});
cv.addEventListener('pointerleave', () => { tip.style.display = 'none'; if (!pinned) setHover(null); });
cv.addEventListener('pointerdown', ev => down = [ev.clientX, ev.clientY]);
cv.addEventListener('dblclick', ev => { if (!R || !R.assembly) return; const f = pick(ev); const i = f >= 0 ? R.faces[f] : null; if (i && i.c) openComp(i.c); });
cv.addEventListener('pointerup', ev => {
  if (!down) return; const moved = Math.hypot(ev.clientX - down[0], ev.clientY - down[1]); down = null; if (moved > 5) return;
  const f = pick(ev); if (f < 0) return;
  if (jsPick && tab === 'cam') { jsPicked(f, lastHit.clone()); return; }
  const info = setHover(f); pinned = info;
  if (info.c) { pinned = null; if (tab !== 'asm') setTab('asm'); select('a:' + info.c, false); return; }
  if (info.k) { tab = 'feat'; document.querySelectorAll('.tabs button').forEach(x => x.setAttribute('aria-selected', x.dataset.tab === 'feat')); select('f:' + info.k, false); }
});

function resize() { const w = stage.clientWidth, h = stage.clientHeight; if (!w || !h) return; Rn.setSize(w, h, false); cam.aspect = w / h; cam.updateProjectionMatrix(); }
let JS = null, jsSid = null, jsPick = null, jsErr = '', jsShow = true, jsOpen = null, jsTimer = null, jsBusy = false, jsJob = null, jsPart = 'stock';
const jsGroup = new THREE.Group(); scene.add(jsGroup);
const ro = new ResizeObserver(resize); ro.observe(stage);
(function loop(now) {
  if (fly) { const u = Math.min(1, (now - fly.t) / 650), e = u < .5 ? 2 * u * u : 1 - ((-2 * u + 2) ** 2) / 2; cam.position.lerpVectors(fly.p0, fly.p1, e); ctl.target.lerpVectors(fly.t0, fly.t1, e); if (u >= 1) fly = null; }
  ctl.update(); placeChip(); simStep(now); explStep(now); jsGroup.visible = jsShow && tab === 'cam' && !stockSid && jsJob === JOB; Rn.render(scene, cam); requestAnimationFrame(loop);
})(performance.now());


/* ---------------- job setup: raw stock, WCS and MCS per setup ---------------- */
const WDEF = {orientation: 'auto', z: null, x: null, y: null, flip_z: false, flip_x: false, origin: 'auto', box_point: [-1, -1, 1], point: null, point_face: null, offset: [0, 0, 0], code: null, base: null, mcs: null};
const jsW = () => (JS.config.wcs[jsSid] = JS.config.wcs[jsSid] || JSON.parse(JSON.stringify(WDEF)));
const jsGet = path => path.split('.').reduce((o, k) => o == null ? o : o[k], jsRootOf(path));
function jsRootOf(path) { return path.startsWith('w.') ? {w: JS.config.wcs[jsSid] || WDEF} : JS.config; }
function jsSet(path, v) {
  const ks = path.split('.'), last = ks.pop();
  let o = path.startsWith('w.') ? (ks.shift(), jsW()) : JS.config;
  ks.forEach(k => { o = o[k]; }); o[last] = v;
}
async function jsLoad(machine) {
  if (OFF || !JOB || jsBusy) return;
  jsBusy = true; const job = JOB;
  try {
    const r = await fetch(`/api/jobs/${job}/setup?machine=${encodeURIComponent(machine)}`), j = await r.json();
    if (job !== JOB) return;
    jsJob = job;
    if (r.ok) { JS = j; jsErr = ''; } else jsErr = j.detail || 'The job setup could not be loaded.';
  } finally { jsBusy = false; }
  if (JS && !JS.setups.some(s => s.id === jsSid)) jsSid = JS.setups[0] ? JS.setups[0].id : null;
  jsDraw(); if (tab === 'cam') renderList();
}
function jsChanged(now) { clearTimeout(jsTimer); jsTimer = setTimeout(jsPut, now ? 0 : 250); }
async function jsPut() {
  const job = JOB, sent = JSON.stringify(JS.config);
  const r = await fetch(`/api/jobs/${job}/setup?machine=${encodeURIComponent(tpMachine())}`, {method: 'PUT', headers: {'Content-Type': 'application/json'}, body: sent});
  const j = await r.json(); if (job !== JOB) return;
  if (JSON.stringify(JS.config) !== sent) return;                     // edited again meanwhile: a newer save is on its way
  if (r.ok) { JS = j; jsErr = ''; jsDraw(); }
  else jsErr = typeof j.detail === 'string' ? j.detail : (j.detail || []).map(d => `${(d.loc || []).slice(1).join(' ')}: ${d.msg}`).join('; ') || 'Not saved.';
  if (tab === 'cam') renderList();
}
const jsNum = (path, lab, ph) => `<label>${lab}<input type="number" step="any" data-js="${path}" value="${jsGet(path) ?? ''}"${ph ? ` placeholder="${ph}"` : ''}></label>`;
const jsSel = (path, lab, opts) => `<label>${lab}<select data-js="${path}">${opts.map(([v, t]) => `<option value="${esc(v)}"${String(jsGet(path) ?? '') === String(v) ? ' selected' : ''}>${esc(t)}</option>`).join('')}</select></label>`;
const jsChk = (path, lab) => `<label class="chk"><input type="checkbox" data-js="${path}"${jsGet(path) ? ' checked' : ''}> ${lab}</label>`;
function jsStockForm() {
  const s = JS.config.stock, m = s.mode, box = m.endsWith('_box'), cyl = m.includes('cylinder') || m.includes('tube'), rel = m.startsWith('relative');
  let h = jsSel('stock.mode', 'Stock model', Object.entries(JS.modes));
  if (m === 'relative_box') {
    h += jsSel('stock.offset_mode', 'Stock offset', [['none', 'No additional stock'], ['simple', 'Add stock to sides and top / bottom'], ['all', 'Add stock to all sides']]);
    if (s.offset_mode === 'simple') h += `<div class="grid3">${jsNum('stock.sides', 'Sides mm')}${jsNum('stock.top', 'Top mm')}${jsNum('stock.bottom', 'Bottom mm')}</div>`;
    if (s.offset_mode === 'all') h += `<div class="grid3">${jsNum('stock.xn', 'X−')}${jsNum('stock.yn', 'Y−')}${jsNum('stock.bottom', 'Z−')}${jsNum('stock.xp', 'X+')}${jsNum('stock.yp', 'Y+')}${jsNum('stock.top', 'Z+')}</div>`;
    h += jsNum('stock.round_up', 'Round size up to the nearest (mm, 0 = off)');
  }
  const pos = (k, a) => jsSel('stock.pos_' + k, `Part position in ${a}`, [['min', `Offset from ${a}− side`], ['center', 'Centre'], ['max', `Offset from ${a}+ side`]]);
  if (m === 'fixed_box') h += `<div class="grid3">${jsNum('stock.width', 'Width X')}${jsNum('stock.depth', 'Depth Y')}${jsNum('stock.height', 'Height Z')}</div>
    ${pos('x', 'X')}${pos('y', 'Y')}${pos('z', 'Z')}<div class="grid3">${jsNum('stock.off_x', 'Offset X')}${jsNum('stock.off_y', 'Offset Y')}${jsNum('stock.off_z', 'Offset Z')}</div>`;
  if (cyl) {
    h += jsSel('stock.axis', 'Axis', [['X', 'X'], ['Y', 'Y'], ['Z', 'Z']]);
    h += rel ? `<div class="grid3">${jsNum('stock.sides', 'Radial mm')}${jsNum('stock.top', 'End + mm')}${jsNum('stock.bottom', 'End − mm')}</div>${jsNum('stock.round_up', 'Round Ø up to the nearest (mm, 0 = off)')}`
      : `<div class="grid3">${jsNum('stock.diameter', 'Ø mm')}${m === 'fixed_tube' ? jsNum('stock.inner_diameter', 'Bore Ø') : ''}${jsNum('stock.length', 'Length')}</div>${pos('z', 'length')}${jsNum('stock.off_z', 'Offset along the axis')}`;
  }
  if (m === 'contour') h += `<div class="grid3">${jsNum('stock.sides', 'Around contour')}${jsNum('stock.top', 'Top mm')}${jsNum('stock.bottom', 'Bottom mm')}</div>
    ${jsNum('stock.smooth', 'Bridge notches up to R (mm)')}${jsChk('stock.fill_holes', 'Windows and through openings are solid in the casting')}`;
  if (m === 'solid') h += `<label>Casting / forging model (STEP or IGES)<input type="file" id="jsFile" accept=".step,.stp,.iges,.igs"></label>${JS.solid ? `<div class="note">Loaded: ${esc(JS.solid)}</div>` : ''}
    ${jsSel('stock.align', 'Alignment', [['as_modelled', 'As modelled (same origin as the part)'], ['center', 'Centre on the part']])}<div class="grid3">${jsNum('stock.off_x', 'Shift X')}${jsNum('stock.off_y', 'Shift Y')}${jsNum('stock.off_z', 'Shift Z')}</div>`;
  if (box || m === 'contour') {
    h += jsChk('stock.dovetail.on', 'Dovetail clamping base under the stock');
    if (s.dovetail.on) h += `<div class="grid3">${jsNum('stock.dovetail.width', 'Width mm')}${jsNum('stock.dovetail.height', 'Height mm')}${jsNum('stock.dovetail.angle', 'Angle °')}</div>
      ${jsSel('stock.dovetail.along', 'Runs along', [['X', 'X'], ['Y', 'Y']])}<div class="grid3">${jsNum('stock.dovetail.length', 'Length', 'full')}${jsNum('stock.dovetail.offset', 'Offset', 'auto')}</div>`;
  }
  const S = JS.stock;
  h += `<div class="note"><b>${esc(S.label)}</b><br>${S.volume_cm3} cm³ stock · ${S.part_cm3} cm³ part · ${S.utilisation_pct}% used</div>${S.warnings.map(w => `<div class="note err">⚠ ${esc(w)}</div>`).join('')}`;
  return h + jsChk('carry_over', 'Later setups start from what the earlier ones left') + (S.plain ? '' : jsChk('stock_ops', 'Add facing and contour roughing for the allowance'));
}
const jsPt = v => v.map(x => (+x).toFixed(2)).join(', ');
function jsAxis(k) {
  const w = JS.config.wcs[jsSid] || WDEF, p = w[k], on = jsPick && jsPick.k === k;
  return `<div class="axrow"><span class="ax ax-${k}">${k.toUpperCase()}</span><select data-axis="${k}"><option value="">Pick…</option>${['+X', '-X', '+Y', '-Y', '+Z', '-Z'].map(a => `<option${p && p.type === 'axis' && p.value === a ? ' selected' : ''} value="${a}">model ${a.replace('-', '−')}</option>`).join('')}${p && p.type === 'face' ? `<option selected value="face">face ${esc(p.value)}</option>` : ''}</select><button class="hbtn${on ? ' primary' : ''}" type="button" data-pick="${k}">${on ? 'Click a face…' : 'Face in 3D'}</button></div>`;
}
function jsWcsForm() {
  if (!JS.setups.length) return '<p class="note">This part has no milling setups.</p>';
  const st = JS.setups.find(s => s.id === jsSid), w = JS.config.wcs[jsSid] || WDEF, i = JS.setups.indexOf(st);
  let h = `<div class="chips">${JS.setups.map(s => `<button type="button" data-jsid="${esc(s.id)}" class="${s.id === jsSid ? 'on' : ''}">${esc(s.id)}${s.checks.some(c => c.sev === 'error') ? ' ⛔' : s.checks.length ? ' ⚠' : ''}</button>`).join('')}</div>
    <div class="note"><b>${esc(st.id)} · ${esc(st.name)}</b> · tool axis ${jsPt(st.approach)}</div>`;
  const earlier = JS.setups.slice(0, i).filter(s => s.base === s.id);
  if (i) h += jsSel('w.base', 'Clamping', [['', `Automatic (${st.base === st.id ? 'own clamping' : 'clamping of ' + st.base})`], ['own', 'Own clamping and work offset'], ...earlier.map(s => [s.id, `Same clamping as ${s.id}`])]);
  if (st.base !== st.id) {
    h += `<div class="note">Stays in the clamping of <b>${esc(st.base)}</b> (${esc(st.code)}). The table tilts ${st.tool_angle.toFixed(1)}° and the program uses a G68.2 plane${st.plane ? ` at X ${st.plane.origin[0].toFixed(3)} Y ${st.plane.origin[1].toFixed(3)} Z ${st.plane.origin[2].toFixed(3)}` : ''}.</div>`;
  } else {
    h += jsSel('w.orientation', 'Orientation', [['auto', 'Automatic (Z along the tool)'], ['model', 'Model orientation'], ['zx', 'Select Z axis & X axis'], ['zy', 'Select Z axis & Y axis'], ['xy', 'Select X axis & Y axis']]);
    if (['zx', 'zy', 'xy'].includes(w.orientation)) h += w.orientation.split('').map(jsAxis).join('');
    h += `<div class="row2">${jsChk('w.flip_z', 'Flip Z')}${jsChk('w.flip_x', 'Flip X')}</div>`;
    h += jsSel('w.origin', 'Origin', [['auto', i ? 'Automatic (part box point)' : 'Automatic (stock box point)'], ['stock_box', 'Stock box point'], ['model_box', 'Model box point'], ['model_origin', 'Model origin'], ['point', 'Selected point / bore centre']]);
    if (['auto', 'stock_box', 'model_box'].includes(w.origin)) {
      const b = w.box_point, nm = ['bottom', 'centre', 'top'];
      h += `<div class="bp">${[1, 0, -1].map(z => `<div><div class="note">${nm[z + 1]}</div>${[1, 0, -1].map(y => `<div>${[-1, 0, 1].map(x => `<button type="button" data-bp="${x},${y},${z}" class="${b[0] === x && b[1] === y && b[2] === z ? 'on' : ''}" aria-label="X ${x} Y ${y} Z ${z}"></button>`).join('')}</div>`).join('')}</div>`).join('')}</div>`;
    }
    if (w.origin === 'point') h += `<button class="hbtn${jsPick && jsPick.k === 'point' ? ' primary' : ''}" type="button" data-pick="point">${jsPick && jsPick.k === 'point' ? 'Click a corner or a bore…' : 'Pick in 3D'}</button><div class="note">${w.point ? 'Model ' + jsPt(w.point) : 'A corner snaps to the vertex; a bore gives its centre.'}</div>`;
    h += `<div class="grid3">${['X', 'Y', 'Z'].map((a, k) => jsNum('w.offset.' + k, `Shift ${a}`)).join('')}</div>`;
    h += jsSel('w.code', 'Work offset', [['', `Automatic (${st.code})`], ...JS.codes.map(c => [c, c])]);
  }
  h += `<div class="note">Origin: ${esc(st.origin_text)} · model ${jsPt(st.origin)}</div>`;
  return h + jsChecks(st);
}
const jsChecks = st => st.checks.map(c => `<div class="note ${c.sev === 'error' ? 'err' : ''}">${c.sev === 'error' ? '⛔' : '⚠'} ${esc(c.msg)}</div>`).join('');
function jsMcsForm() {
  if (!JS.setups.length) return '<p class="note">This part has no milling setups.</p>';
  const own = JS.setups.filter(s => s.base === s.id), T = JS.machine.travel;
  const st = own.find(s => s.id === jsSid) || own.find(s => s.id === (JS.setups.find(x => x.id === jsSid) || {}).base) || own[0];
  jsSid = st.id; const w = JS.config.wcs[jsSid] || WDEF;
  return `<div class="note">Machine zero is the home position: axes run from 0 to −${T[0]} / −${T[1]} / −${T[2]} mm. The register is where the WCS origin sits in machine coordinates.</div>
    <table class="cmp"><tr><th>Setup</th><th>Offset</th><th>X</th><th>Y</th><th>Z</th></tr>${own.map(s => `<tr><td><button type="button" class="lnk" data-jsid="${esc(s.id)}">${esc(s.id)}</button></td><td>${esc(s.code)}</td>${s.register.map(v => `<td>${v.toFixed(3)}</td>`).join('')}</tr>`).join('')}</table>
    ${`<label class="chk"><input type="checkbox" id="jsMcs"${w.mcs ? ' checked' : ''}> Enter the register of ${esc(jsSid)} (off = stock centred on the table)</label>`}
    ${w.mcs ? `<div class="grid3">${['X', 'Y', 'Z'].map((a, k) => jsNum('w.mcs.' + k, a)).join('')}</div>` : ''}
    <div class="grid3">${jsNum('table.fixture_height', 'Fixture height')}${jsNum('table.nose_gap', 'Nose to table')}${jsNum('table.holder_gauge', 'Holder gauge')}</div>
    <div class="note">Nose to table = gap at the lowest Z. These assumed values only feed the travel check; set the real offsets by probing.</div>${jsChecks(st)}`;
}
function jobSetup() {
  if (OFF || !R || !R.setups.length) return '';
  const m = tpMachine();
  if (jsJob !== JOB || (JS && JS.machine && JS.machine.id !== m)) { if (jsJob !== JOB) { JS = null; jsErr = ''; } if (!jsBusy) setTimeout(() => jsLoad(m), 0); }
  if (jsOpen === null) jsOpen = true;
  let body = '<p class="note">Loading…</p>';
  if (JS) body = `<div class="seg" role="tablist">${[['stock', '1 Stock'], ['wcs', '2 WCS'], ['mcs', '3 MCS']].map(([k, t]) => `<button type="button" role="tab" data-jspart="${k}" aria-selected="${jsPart === k}">${t}</button>`).join('')}</div>
    ${jsErr ? `<div class="err" id="jsErr">${esc(jsErr)}</div>` : ''}${jsPart === 'stock' ? jsStockForm() : jsPart === 'wcs' ? jsWcsForm() : jsMcsForm()}
    <div class="row2"><label class="chk"><input type="checkbox" id="jsShow"${jsShow ? ' checked' : ''}> Show stock and axes in 3D</label><button type="button" class="hbtn" id="jsReset">Reset setup</button></div>`;
  else if (jsErr) body = `<div class="err" id="jsErr">${esc(jsErr)}</div><button type="button" class="hbtn" id="jsReset">Reset setup</button>`;
  const sum = JS ? ` <span class="note">${esc(JS.stock.label.split(':')[0])} · ${new Set(JS.setups.map(s => s.base)).size} clamping(s)</span>` : '';
  return `<details class="camform jobsetup" id="jobSetup"${jsOpen ? ' open' : ''}><summary><b>Job setup</b>${sum}</summary>${body}</details>`;
}
function jsBind() {
  const d = $('#jobSetup'); if (!d) return;
  d.ontoggle = () => { jsOpen = d.open; };
  d.querySelectorAll('[data-jspart]').forEach(b => b.onclick = () => { jsPart = b.dataset.jspart; jsPick = null; renderList(); });
  d.querySelectorAll('[data-jsid]').forEach(b => b.onclick = () => { jsSid = b.dataset.jsid; jsPick = null; jsDraw(); renderList(); });
  d.querySelectorAll('[data-js]').forEach(i => i.onchange = () => {
    const path = i.dataset.js, opt = /\.(code|base|length|offset|width|depth|height|diameter|inner_diameter)$/;
    let v = i.type === 'checkbox' ? i.checked : i.type === 'number' ? (i.value === '' ? null : +i.value) : i.value;
    if (v === '' || v === null) v = opt.test(path) ? null : 0;
    jsSet(path, v); jsChanged();
    if (path === 'stock.mode' || path === 'w.orientation' || path === 'w.origin') {
      if (path === 'stock.mode' && v === 'contour' && !JS.config.stock.sides) Object.assign(JS.config.stock, {sides: 3, top: 2, bottom: 3});
      const w = path === 'w.orientation' ? jsW() : null, st = JS.setups.find(s => s.id === jsSid);
      if (w && ['zx', 'zy', 'xy'].includes(v)) v.split('').forEach(k => { if (!w[k]) w[k] = {type: 'axis', value: jsNear(st[k])}; });
      if (path === 'w.origin' && v === 'point' && !jsW().point) { clearTimeout(jsTimer); jsPick = {k: 'point'}; }
      if (path === 'stock.mode' && v === 'solid' && !JS.solid) { clearTimeout(jsTimer); jsErr = ''; }
      renderList();
    }
  });
  d.querySelectorAll('[data-axis]').forEach(i => i.onchange = () => { if (i.value && i.value !== 'face') { jsW()[i.dataset.axis] = {type: 'axis', value: i.value}; jsChanged(); } });
  d.querySelectorAll('[data-pick]').forEach(b => b.onclick = () => { jsPick = jsPick && jsPick.k === b.dataset.pick ? null : {k: b.dataset.pick}; renderList(); });
  d.querySelectorAll('[data-bp]').forEach(b => b.onclick = () => { jsW().box_point = b.dataset.bp.split(',').map(Number); jsChanged(true); });
  const mc = $('#jsMcs'); if (mc) mc.onchange = () => { jsW().mcs = mc.checked ? JS.setups.find(s => s.id === jsSid).register.slice() : null; jsChanged(true); };
  const sh = $('#jsShow'); if (sh) sh.onchange = () => { jsShow = sh.checked; };
  const rs = $('#jsReset'); if (rs) rs.onclick = async () => {
    const r = await fetch(`/api/jobs/${JOB}/setup?machine=${encodeURIComponent(tpMachine())}`, {method: 'DELETE'});
    if (r.ok) { JS = await r.json(); jsErr = ''; jsPick = null; jsDraw(); renderList(); }
  };
  const fl = $('#jsFile'); if (fl) fl.onchange = async () => {
    if (!fl.files[0]) return; const fd = new FormData(); fd.append('model', fl.files[0]); toast('Reading the stock model…');
    const r = await fetch(`/api/jobs/${JOB}/stock`, {method: 'POST', body: fd}), j = await r.json();
    if (!r.ok) { toast(j.detail || 'Not loaded.', true); return; }
    JS.solid = j.solid; jsChanged(true);
  };
}
function jsNear(v) { let b = '+Z', m = -1; [['X', 0], ['Y', 1], ['Z', 2]].forEach(([a, i]) => { if (Math.abs(v[i]) > m + 1e-6) { m = Math.abs(v[i]); b = (v[i] < 0 ? '-' : '+') + a; } }); return b; }
function jsPicked(f, hit) {
  if (jsPick.k === 'point') {
    // nearest model vertex when the click is close to one
    const E = MESH.edges; let best = null, d = 0.03 * BOX.getSize(new THREE.Vector3()).length();
    for (let i = 0; i < E.length; i += 3) { const q = Math.hypot(E[i] - hit.x, E[i + 1] - hit.y, E[i + 2] - hit.z); if (q < d) { d = q; best = [E[i], E[i + 1], E[i + 2]]; } }
    Object.assign(jsW(), {origin: 'point', point: best || [hit.x, hit.y, hit.z], point_face: f});
  } else jsW()[jsPick.k] = {type: 'face', value: String(f)};
  jsPick = null; jsChanged(true); renderList();
}
function jsDraw() {
  jsGroup.traverse(o => { if (o.geometry) o.geometry.dispose(); }); jsGroup.clear();
  if (!JS || !BOX) return;
  const g = new THREE.BufferGeometry(); g.setAttribute('position', new THREE.Float32BufferAttribute(JS.stock.pts, 3)); g.setIndex(JS.stock.tris);
  const flat = g.toNonIndexed(); flat.computeVertexNormals();
  const m = new THREE.Mesh(flat, new THREE.MeshStandardMaterial({color: 0xf0b429, transparent: true, opacity: .16, depthWrite: false, side: THREE.DoubleSide})); m.renderOrder = 5;
  jsGroup.add(m, new THREE.LineSegments(new THREE.EdgesGeometry(flat, 25), new THREE.LineBasicMaterial({color: 0xf0b429})));
  g.dispose();
  const L = BOX.getSize(new THREE.Vector3()).length() * .22;
  JS.setups.filter(s => s.base === s.id || s.id === jsSid).forEach(s => {
    const cur = s.id === jsSid || (JS.setups.find(x => x.id === jsSid) || {}).base === s.id, k = cur ? 1 : .4, o = new THREE.Vector3(...s.origin);
    if (s.base !== s.id) return;
    [['x', 0xe53935], ['y', 0x43a047], ['z', 0x1e88e5]].forEach(([a, c]) => {
      const h = new THREE.ArrowHelper(new THREE.Vector3(...s[a]).normalize(), o, L * k, c, L * k * .22, L * k * .1);
      h.line.material.depthTest = h.cone.material.depthTest = false; h.line.renderOrder = h.cone.renderOrder = 30; jsGroup.add(h);
    });
    const b = new THREE.Mesh(new THREE.SphereGeometry(L * k * .06, 16, 12), new THREE.MeshBasicMaterial({color: cur ? 0xffffff : 0x9aa4ab, depthTest: false})); b.position.copy(o); b.renderOrder = 31; jsGroup.add(b);
  });
}

/* ---------------- CAM ---------------- */
let CAM = null, CAMP = null, CAMM = null, camPoll = null, camShowAll = false;
const camGroup = new THREE.Group(); scene.add(camGroup);
const KIND_ICON = {needs: '◌', ok: '●', none: '–'};
function camOp(id) { return CAM && CAM.ops ? CAM.ops.find(o => o.id === id) : null; }
function opState(o) { return o.needs_data ? 'needs' : (o.has_path && !['special', 'external', 'engrave'].includes(o.kind) ? 'ok' : 'none'); }
function camPanel() {
  if (OFF) return '<p class="note" style="padding:10px">CAM programs are generated by the online app. Open the part there to generate toolpaths.</p>';
  if (!CAMM) { loadMachines(); return '<p class="note" style="padding:10px">Loading machines…</p>'; }
  const mcur = tpMachine();
  const form = `<div class="camform"><label>Machine<select id="camMach">${CAMM.machines.map(m => `<option value="${esc(m.id)}"${mcur === m.id ? ' selected' : ''}>${esc(m.name)}${m.power_kw ? ` – ${m.power_kw} kW / ${m.torque_nm} Nm${m.generic ? ' (generic)' : ''}` : ''}</option>`).join('')}</select></label></div>${jobSetup()}<div class="camform">
    <label class="chk"><input type="checkbox" id="camDyn" ${!CAM || !CAM.opts || CAM.opts.dynamic ? 'checked' : ''}> Dynamic (trochoidal) roughing where it pays off</label>
    <label class="chk"><input type="checkbox" id="camAi" ${CAMM.ai_available ? '' : 'disabled'} ${CAM && CAM.opts && CAM.opts.ai ? 'checked' : ''}> Claude strategy pass + program review${CAMM.ai_available ? '' : ' <span class="note">(set ANTHROPIC_API_KEY on the server)</span>'}</label>
    <textarea id="camNote" rows="2" placeholder="Note for Claude (optional): e.g. long batch, weak fixture, prefer fewer tools"></textarea>
    <button class="hbtn primary" id="camGo">${CAM ? 'Regenerate' : 'Generate CAM program'}</button></div>`;
  if (!CAM) return form + '<p class="note" style="padding:6px 10px">Builds a standard machining plan, collision-aware 2.5D toolpaths, Fanuc-style NC programs per setup and checks them against the machine limits.</p>';
  if (CAM.status === 'running') return form + `<p style="padding:10px"><b>${esc(CAM.stage)}…</b></p>`;
  if (CAM.status === 'error') return form + `<p class="err" style="padding:10px">${esc(CAM.error)}</p>`;
  const t = CAM.totals;
  let h = form + `<div class="camsum"><div><b>${t.programmed}</b> of ${t.ops} operations programmed · <b>${t.needs_data}</b> need cutting data${t.blocked ? ` · <span class="err">${t.blocked} not reachable</span>` : ''}</div>
    <div>Cycle ≈ <b>${t.time_min}</b> min with the machine's acceleration and tool changes <span class="note">(${t.time_min_programmed} min at programmed feed)</span> · ${t.removed_cm3 ?? 0} cm³ removed</div>
    <div>${t.errors ? `<span class="err">${t.errors} error(s)${t.sim_errors ? ` – ${t.sim_errors} from the stock simulation` : ''}</span>` : '<span class="ok">Programs pass the machine checks and the stock simulation</span>'}${t.warnings ? ` · ${t.warnings} warning(s)` : ''} · strategy: ${esc(CAM.source)}</div>
    ${CAM.stock ? `<div class="note">Stock: ${esc(CAM.stock.label)}${CAM.stock.warnings.map(w => `<br>⚠ ${esc(w)}`).join('')}</div>` : ''}
    <div class="row2"><button class="hbtn" id="camAll">${camShowAll ? 'Hide' : 'Show'} all toolpaths</button><button class="hbtn" id="camColor">Colour: ${camColor === 'load' ? 'chip load' : 'move type'}</button><button class="hbtn" id="camZip">NC programs (.zip)</button><button class="hbtn" id="camFusion">Fusion script</button></div>
    ${(CAM.access || []).length ? `<div class="access"><b class="err">Access review: ${CAM.access.length} hole operation(s) cannot be reached</b>${CAM.access.map(a => `<div>${chip('c:' + a.op, a.op)} ${esc(a.reason)} – Ø${a.dia} · ${a.positions_blocked} position(s)</div>`).join('')}<details><summary>Options</summary><ul>${CAM.access[0].options.map(x => `<li>${esc(x)}</li>`).join('')}</ul></details></div>` : ''}
    ${camColor === 'load' ? `<div class="legend"><i style="background:#90a4ae"></i>air <i style="background:#2979ff"></i>light <i style="background:#2e7d32"></i>as planned <i style="background:#ffab00"></i>heavy <i style="background:#d50000"></i>overload (vs planned ae/D)</div>` : ''}</div>`;
  if (CAM.ai) {
    const a = CAM.ai;
    h += `<div class="camai"><b>Claude strategy</b>${a.error ? `<div class="note">${esc(a.error)}</div>` : `<div>${esc(a.summary || '')}</div>
      <div class="note">${a.applied.length} change(s) applied · ${a.rejected.length} rejected by the checks${a.rejected.length ? ': ' + a.rejected.slice(0, 3).map(r => esc(r.op_id + ' – ' + r.rejected)).join('; ') : ''}</div>
      ${(a.risks || []).length ? `<div class="note">Risks: ${a.risks.map(esc).join('; ')}</div>` : ''}`}</div>`;
  }
  if (CAM.review && CAM.review.findings) h += `<div class="camai"><b>Program review</b>${CAM.review.findings.slice(0, 6).map(f => `<div class="note">[${esc(f.severity)}] ${f.op_id ? esc(f.op_id) + ': ' : ''}${esc(f.message)}</div>`).join('')}</div>`;
  if (CAM.warnings && CAM.warnings.length) h += `<div class="note" style="padding:4px 10px">${CAM.warnings.slice(0, 4).map(esc).join('<br>')}</div>`;
  CAM.setups.forEach(st => {
    const r = st.report;
    const sm = st.sim, bad = sm && (sm.gouges.count || sm.rapid_hits.length);
    h += `<div class="grp">${esc(st.id)} · ${esc(st.name)} · ${esc(st.wcs)} — ${r.ok ? 'OK' : r.errors + ' error(s)'} · ≈ ${r.cycle ? r.cycle.total_min : r.stats.time_min} min <a href="#" data-prog="${esc(st.id)}">program</a>${sm ? ` · <a href="#" data-stock="${esc(st.id)}" class="${bad ? 'err' : ''}">${stockSid === st.id ? 'hide stock' : 'stock'}${bad ? ' ⚠' : ''}</a>` : ''}</div>`;
    st.ops.forEach(oid => {
      const o = camOp(oid), s = opState(o);
      h += `<button class="item${sel === 'c:' + oid ? ' on' : ''}" data-key="c:${esc(oid)}"><span class="id">${esc(oid.split('-')[1] || oid)}</span><span class="t"><span class="st-${s}">${KIND_ICON[s]}</span> ${esc(o.kind.replace(/_/g, ' '))} · T${o.tool.t} Ø${o.tool.dia}</span><span class="s">${o.tool.article ? esc(o.tool.article) + ' · ' : ''}${o.params.vc ? 'Vc ' + o.params.vc + ' · vf ' + (o.params.vf ?? '–') : 'needs cutting data'}</span></button>`;
    });
  });
  return h;
}
function camBind() {
  jsBind();
  const mm = $('#camMach'); if (mm) mm.onchange = () => { camMachine = mm.value; renderList(); };
  const go = $('#camGo'); if (go) go.onclick = startCam;
  const all = $('#camAll'); if (all) all.onclick = () => { camShowAll = !camShowAll; drawPaths(camShowAll ? Object.keys(CAMP || {}) : (sel && sel.startsWith('c:') ? [sel.slice(2)] : [])); renderList(); };
  const zip = $('#camZip'); if (zip) zip.onclick = e => download(`/api/jobs/${JOB}/cam/gcode.zip`, stem() + '_NC.zip', e.currentTarget);
  const fus = $('#camFusion'); if (fus) fus.onclick = e => download(`/api/jobs/${JOB}/cam/fusion.py`, stem() + '_fusion_setup.py', e.currentTarget);
  const col = $('#camColor'); if (col) col.onclick = () => { camColor = camColor === 'load' ? 'type' : 'load'; redrawPaths(); renderList(); };
  document.querySelectorAll('[data-stock]').forEach(a => a.onclick = e => { e.preventDefault(); stockSid === a.dataset.stock ? hideStock() : showStock(a.dataset.stock); });
  document.querySelectorAll('[data-prog]').forEach(a => a.onclick = async e => { e.preventDefault(); showProgram(a.dataset.prog); });
}
async function loadMachines() { CAMM = await (await fetch('/api/machines')).json(); if (tab === 'cam') renderList(); }
async function startCam() {
  const body = {machine: $('#camMach').value, dynamic: $('#camDyn').checked, ai: $('#camAi').checked, note: $('#camNote').value};
  const r = await fetch(`/api/jobs/${JOB}/cam`, {method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify(body)});
  const j = await r.json(); refreshAssessment(body.machine);
  if (!r.ok) { toast(j.detail || 'Could not start.', true); return; }
  CAM = j; CAMP = null; CAMLOAD = null; hideStock(); drawPaths([]); renderList(); pollCam();
}
function pollCam() {
  clearInterval(camPoll);
  camPoll = setInterval(async () => {
    const r = await fetch(`/api/jobs/${JOB}/cam`); if (!r.ok) return;
    CAM = await r.json();
    if (CAM.status !== 'running') { clearInterval(camPoll); if (CAM.status === 'done') await loadPaths(); }
    if (tab === 'cam') renderList();
  }, 800);
}
async function loadPaths() {
  const j = await (await fetch(`/api/jobs/${JOB}/cam/paths`)).json();
  CAMP = j.paths; CAMLOAD = j.load || {};
  if (camShowAll) drawPaths(Object.keys(CAMP));
  if (stockSid) showStock(stockSid);
}
function redrawPaths() { drawPaths(camShowAll ? Object.keys(CAMP || {}) : (sel && sel.startsWith('c:') ? [sel.slice(2)] : [])); }
function loadColour(e, plan) {
  if (e < 0.02) return [0.565, 0.643, 0.682];
  const r = e / Math.max(plan || 0.35, 0.02);
  if (r < 0.6) return [0.161, 0.475, 1];
  if (r <= 1.3) return [0.18, 0.49, 0.196];
  if (r <= 1.8) return [1, 0.671, 0];
  return [0.835, 0, 0];
}
function showStock(sid) {
  fetch(`/api/jobs/${JOB}/cam/stock/${sid}`).then(r => r.ok ? r.json() : null).then(S => {
    if (!S) { toast('No simulated stock for this setup.', true); return; }
    if (stockMesh) { scene.remove(stockMesh); stockMesh.geometry.dispose(); }
    const {nx, ny, x0, y0, cell, R, origin} = S, pos = new Float32Array(nx * ny * 3), col = new Float32Array(nx * ny * 3);
    const lo = S.z_bottom * 100;
    for (let j = 0; j < ny; j++) for (let i = 0; i < nx; i++) {
      const k = j * nx + i, x = x0 + (i + .5) * cell, y = y0 + (j + .5) * cell, z = S.h[k] / 100;
      pos[3 * k] = x * R[0] + y * R[3] + z * R[6] + origin[0];
      pos[3 * k + 1] = x * R[1] + y * R[4] + z * R[7] + origin[1];
      pos[3 * k + 2] = x * R[2] + y * R[5] + z * R[8] + origin[2];
      const f = S.flag[k], sh = .55 + .4 * (S.h[k] - lo) / Math.max(-lo, 1);
      const c = f === 2 ? [0.9, 0.05, 0.1] : f === 1 ? [0.96, 0.7, 0.2] : [sh * .78, sh * .82, sh * .86];
      col.set(c, 3 * k);
    }
    const idx = [];
    for (let j = 0; j + 1 < ny; j++) for (let i = 0; i + 1 < nx; i++) {
      const a = j * nx + i, b = a + 1, c = a + nx, d = c + 1;
      idx.push(a, b, d, a, d, c);
    }
    const g = new THREE.BufferGeometry();
    g.setAttribute('position', new THREE.BufferAttribute(pos, 3)); g.setAttribute('color', new THREE.BufferAttribute(col, 3));
    g.setIndex(idx); g.computeVertexNormals();
    stockMesh = new THREE.Mesh(g, new THREE.MeshStandardMaterial({vertexColors: true, metalness: .25, roughness: .6, side: THREE.DoubleSide}));
    scene.add(stockMesh); stockSid = sid;
    [base, hl, hov, cap].forEach(m => { if (m) { m.userData.wasVisible = m.visible; m.visible = false; } });
    stockCard(sid, S.report); renderList();
  });
}
function hideStock() {
  if (stockMesh) { scene.remove(stockMesh); stockMesh.geometry.dispose(); stockMesh = null; }
  stockSid = null;
  [base, hl, hov, cap].forEach(m => { if (m && m.userData.wasVisible !== undefined) { m.visible = m.userData.wasVisible; delete m.userData.wasVisible; } });
  if (base) base.visible = true;
  renderList();
}
function stockCard(sid, r) {
  if (!r) return;
  const g = r.gouges, e = r.edge_breaks || {count: 0};
  $('#card').innerHTML = `<button class="x" aria-label="Close">×</button><h2><span class="k">${esc(sid)}</span>simulated stock</h2>
    <div class="sub">Height-map simulation of every move in this setup, starting from ${esc(r.start || 'the full block')} (red = cut below the part, amber = more than 0.5 mm left).</div>
    <dl><dt>Removed</dt><dd>${r.removed_cm3} cm³</dd>
    <dt>Left on the part</dt><dd>max ${r.rest.max_mm} mm · ${r.rest.over_0_5_pct}% of the area has more than 0.5 mm · ${r.rest.volume_cm3} cm³</dd>
    <dt>Gouges</dt><dd>${g.count ? `<span class="err">${g.area_mm2} mm², up to ${g.max_depth} mm deep</span>` + g.worst.map(w => `<div class="note">${chip('c:' + w.op, w.op)} ${w.depth} mm at X${w.x} Y${w.y}</div>`).join('') : '<span class="ok">none</span>'}</dd>
    <dt>Rapids into material</dt><dd>${r.rapid_hits.length ? r.rapid_hits.slice(0, 6).map(h => `<div class="note err">${chip('c:' + h.op, h.op)} ${h.depth} mm deep</div>`).join('') : '<span class="ok">none</span>'}</dd>
    ${e.count ? `<dt>Edge breaks</dt><dd class="note">${e.area_mm2} mm² by spot drills / chamfer tools (intended)</dd>` : ''}
    <dt>Limits</dt><dd class="note">${esc(r.limits)}</dd></dl>`;
  $('#card').hidden = false;
}
const PCOL = {feed: 0x00b8d4, plunge: 0xff9100, rapid: 0xd7c24a};
function drawPaths(ids) {
  camGroup.children.slice().forEach(c => { camGroup.remove(c); c.geometry.dispose(); });
  if (!CAMP) return;
  const buf = {feed: [], plunge: [], rapid: []}, lp = [], lc = [];
  ids.forEach(id => {
    const L = camColor === 'load' && CAMLOAD && CAMLOAD[id];
    (CAMP[id] || []).forEach(sg => {
      if (L && sg.k === 'feed') return;
      const p = sg.p, a = buf[sg.k] || buf.feed;
      for (let i = 0; i + 5 < p.length; i += 3) a.push(p[i], p[i + 1], p[i + 2], p[i + 3], p[i + 4], p[i + 5]);
    });
    if (L) {
      const o = camOp(id), plan = o && o.load ? o.load.ae_d_plan : 0.35;
      L.forEach(sg => {
        const p = sg.p, e = sg.e;
        for (let i = 0; i + 1 < e.length; i++) {
          lp.push(p[3 * i], p[3 * i + 1], p[3 * i + 2], p[3 * i + 3], p[3 * i + 4], p[3 * i + 5]);
          const c = loadColour(e[i + 1], plan); lc.push(...c, ...c);
        }
      });
    }
  });
  if (lp.length) {
    const g = new THREE.BufferGeometry(); g.setAttribute('position', new THREE.Float32BufferAttribute(lp, 3));
    g.setAttribute('color', new THREE.Float32BufferAttribute(lc, 3));
    const l = new THREE.LineSegments(g, new THREE.LineBasicMaterial({vertexColors: true, depthTest: false}));
    l.renderOrder = 21; camGroup.add(l);
  }
  Object.entries(buf).forEach(([k, a]) => {
    if (!a.length) return;
    const g = new THREE.BufferGeometry(); g.setAttribute('position', new THREE.Float32BufferAttribute(a, 3));
    const l = new THREE.LineSegments(g, new THREE.LineBasicMaterial({color: PCOL[k], transparent: true, opacity: k === 'rapid' ? .55 : .95, depthTest: false}));
    l.renderOrder = 20; camGroup.add(l);
  });
}
// ---- tool-pass simulation (toolpass-simulation skill): verified Fanuc program, loads, FE stress and a 3D page
const TP_KINDS = ['pocket_rough', 'pocket_trochoidal', 'slot', 'slot_trochoidal', 'helical_bore'];
const TP_FEAT = ['slot', 'hole', 'floor', 'wall', 'pocket'];
const TPRUN = {}, TPKEY = {};
let tpPoll = null;
let camMachine = null;
function tpMachine() { return camMachine || (CAM && CAM.opts && CAM.opts.machine) || 'vmc_bt40_3ax'; }
function tpBox() {
  const box = $('#tpBox'); if (!box) return;
  const key = box.dataset.tp, s = TPRUN[TPKEY[key] || key];
  const base = s ? `/api/jobs/${JOB}/toolpass/${encodeURIComponent(s.key)}` : '';
  if (!s) {
    box.innerHTML = `<div class="note">3D simulation of this pocket, slot or bore from a pre-drilled hole: a verified Fanuc program, cutting load, finite-element tool stress and the fastest setting inside the limits (catalogue fz is never exceeded). About 1–2 minutes.</div>
      <button class="hbtn" type="button" id="tpGo" style="margin-top:6px">Simulate tool-pass</button>`;
    $('#tpGo').onclick = () => tpStart(key);
    return;
  }
  if (s.status === 'queued' || s.status === 'running') {
    box.innerHTML = `<div class="note">${esc(s.stage)} · ${s.pct}%</div><div style="height:6px;background:var(--line);border-radius:3px;margin-top:4px"><div style="height:6px;width:${s.pct}%;background:var(--red);border-radius:3px"></div></div>`;
    return;
  }
  if (s.status === 'error') {
    box.innerHTML = `<div class="note">${esc(s.error)}</div><button class="hbtn" type="button" id="tpGo" style="margin-top:6px">Try again</button>`;
    $('#tpGo').onclick = () => { delete TPRUN[s.key]; delete TPKEY[key]; tpStart(key); };
    return;
  }
  const rec = s.cases[s.recommended], plan = s.cases['P_T'], r = rec.res, L = s.limits;
  const ok = s.within_limits, nchk = Object.values(s.cases).reduce((a, c) => a + c.checks.length, 0);
  box.innerHTML = `<div><b>${esc(rec.label)}</b>: ${r.t.toFixed(1)} s${plan && s.recommended !== 'P_T' ? ` (planner data ${plan.res.t.toFixed(1)} s, ${plan.res.vm.toFixed(0)} MPa${plan.res.vm > L.stress ? ' – above the limit' : ''})` : ''}</div>
    <div>Peak ${r.Fpk.toFixed(0)} N · ${r.vm.toFixed(0)} MPa (limit ${L.stress}) · wall deflection ${r.wall.toFixed(0)} µm (limit ${L.wall_um})${ok ? '' : ' · <b style="color:var(--red)">outside the limits</b>'}</div>
    <div class="note">${s.fails ? `<b style="color:var(--red)">${s.fails} program check(s) failed: do not use these programs</b>` : `All ${Object.keys(s.cases).length} programs verified by an independent reader (${nchk} checks).`} Start hole Ø${s.hole_d} at the profile centre${s.instances > 1 ? ` · one of ${s.instances} identical profiles` : ''}.</div>
    ${s.assumed.concat(s.warnings).map(a => `<div class="note">• ${esc(a)}</div>`).join('')}
    <div class="row2" style="margin-top:6px"><a class="hbtn primary" href="${base}/page" target="_blank" rel="noopener">Open 3D simulation</a><a class="hbtn" href="${base}/nc.zip">Programs (.zip)</a><a class="hbtn" href="${base}/offline">Offline page</a></div>
    <div class="note">Verified in simulation only: dry run with G54 Z raised 50 mm, then single block at low override. X0 Y0 at the start-hole centre, Z0 on the top face, tool-centre path (no D offset). Confidence: Chart-fallback.</div>`;
}
async function tpStart(key) {
  const r = await fetch(`/api/jobs/${JOB}/toolpass`, {method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify({op: key, machine: tpMachine()})});
  const s = await r.json(); if (!r.ok) { toast(s.detail || 'Could not start.', true); return; }
  TPKEY[key] = s.key; TPRUN[s.key] = s; tpBox(); tpWatch(s.key, key);
}
function tpWatch(op, key) {
  clearTimeout(tpPoll);
  tpPoll = setTimeout(async () => {
    const r = await fetch(`/api/jobs/${JOB}/toolpass/${encodeURIComponent(op)}`); if (!r.ok) return;
    const s = await r.json(); TPRUN[op] = s; tpBox();
    if (s.status === 'queued' || s.status === 'running') tpWatch(op, key);
    else if (s.status === 'done') toast(`Tool-pass simulation ready: ${s.cases[s.recommended].label}`);
  }, 1500);
}
function camCard(id) {
  const o = camOp(id); if (!o) return;
  const p = o.params, t = o.tool, drill = ['spot', 'drill', 'peck_drill', 'ream'].includes(o.kind);
  const fld = (k, lab, v, step) => `<label>${lab}<input data-p="${k}" type="number" step="${step}" value="${v ?? ''}"></label>`;
  $('#card').innerHTML = `<button class="x" aria-label="Close">×</button><h2><span class="k">${esc(o.id)}</span>${esc(o.kind.replace(/_/g, ' '))}</h2>
    <div class="sub">${esc(o.strategy)}</div>
    <dl><dt>Tool</dt><dd>T${t.t} Ø${t.dia} ${esc(t.type)}${t.article ? ` · <b>${esc(t.article)}</b>` : ''}${t.flutes ? ' · Z' + t.flutes : ''}</dd>
    <dt>Cutting</dt><dd>Vc ${p.vc ?? '–'} · n ${p.n ?? '–'} · ${drill ? 'f ' + (p.f_rev ?? '–') + ' mm/rev' : 'fz ' + (p.fz ?? '–')} · vf ${p.vf ?? '–'} mm/min<br><span class="note">${esc(p.source || 'no catalogue data')}</span></dd>
    <dt>Engagement</dt><dd>${p.ap != null ? 'ap ' + p.ap + ' · ' : ''}${p.ae != null ? 'ae ' + p.ae + ' · ' : ''}stock ${p.stock_xy}/${p.stock_z} · ${esc(p.coolant)}${p.peck ? ' · peck ' + p.peck : ''}${p.depth ? ' · depth ' + p.depth : ''}</dd>
    ${p.entry ? `<dt>Entry</dt><dd>${esc(p.entry)}</dd>` : ''}
    ${o.physics ? `<dt>Machine load</dt><dd>${physRow(o.physics)}</dd>` : ''}
    ${o.time_s != null ? `<dt>Simulation</dt><dd>≈ ${o.time_s < 90 ? o.time_s + ' s' : o.time_min + ' min'}${o.removed_cm3 != null ? ' · ' + o.removed_cm3 + ' cm³ removed' : ''}${o.load ? `<br>engagement ae/D median ${o.load.ae_d_p50} (planned ${o.load.ae_d_plan}), max ${o.load.ae_d_max} · air ${o.load.air_pct}% · overload ${o.load.overload_pct}%${o.load.hm_plan_um ? `<br>chip thickness ${o.load.hm_p10_um}–${o.load.hm_p90_um} µm (planned ${o.load.hm_plan_um} µm)` : ''}` : ''}</dd>` : ''}
    <dt>Features</dt><dd class="chips">${o.feature_ids.map(f => chip('f:' + f, f)).join('')}</dd>
    ${TP_KINDS.includes(o.kind) && !OFF ? `<dt>Tool-pass</dt><dd id="tpBox" data-tp="${esc(o.id)}"></dd>` : ''}
    ${(o.notes || []).concat(o.warnings || []).length ? `<dt>Notes</dt><dd>${(o.notes || []).concat(o.warnings || []).map(n => `<div class="note">${esc(n)}</div>`).join('')}</dd>` : ''}</dl>
    <form class="opform" id="opform"><div class="note">${o.needs_data ? '<b>Enter cutting data to program this operation</b> (from the CERATIZIT catalogue).' : 'Adjust and save: the toolpath and program are regenerated and re-checked.'}</div>
      <div class="grid4">${fld('vc', 'Vc m/min', p.vc, 1)}${drill ? fld('f_rev', 'f mm/rev', p.f_rev, 0.001) : fld('fz', 'fz mm', p.fz, 0.001)}${drill ? (o.kind === 'peck_drill' ? fld('peck', 'Peck mm', p.peck, 0.1) : '') : fld('ap', 'ap mm', p.ap, 0.1) + fld('ae', 'ae mm', p.ae, 0.05)}</div>
      <div class="row2"><button class="hbtn primary">Save</button>${o.has_path ? '<button class="hbtn" type="button" id="simBtn">Simulate</button>' : ''}</div></form>`;
  $('#card').hidden = false;
  $('#opform').addEventListener('submit', async e => {
    e.preventDefault(); const body = {};
    document.querySelectorAll('#opform [data-p]').forEach(i => { if (i.value !== '') body[i.dataset.p] = +i.value; });
    const r = await fetch(`/api/jobs/${JOB}/cam/ops/${id}`, {method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify(body)});
    const j = await r.json(); if (!r.ok) { toast(j.detail || 'Not saved.', true); return; }
    CAM = j; await loadPaths(); renderList(); camCard(id); drawPaths(camShowAll ? Object.keys(CAMP) : [id]); toast('Saved: program regenerated and checked.');
  });
  const sb = $('#simBtn'); if (sb) sb.onclick = () => simulate(id);
  tpBox();
}
function physRow(ph) {
  const bar = (pct, lim) => `<span style="display:inline-block;width:70px;height:6px;background:var(--line);border-radius:3px;vertical-align:middle;margin:0 4px"><span style="display:block;height:6px;border-radius:3px;width:${Math.min(100, pct / lim * 100)}%;background:${pct > lim ? '#d50000' : '#257de0'}"></span></span>`;
  const dp = ph.deflection_limit_mm ? 100 * ph.deflection_mm / ph.deflection_limit_mm : null;
  return `${ph.power_pct != null ? `spindle ${bar(ph.power_pct, 70)} ${ph.power_pct}% of ${ph.power_avail_kw} kW · torque ${ph.torque_pct}% ` : `spindle ${ph.spindle_kw} kW · `}
    <br>Pc ${ph.pc_kw} kW at the edge · ${ph.torque_nm} Nm · Fc ${ph.fc_n} N · hm ${ph.hm_um} µm${ph.q_cm3_min != null ? ' · Q ' + ph.q_cm3_min + ' cm³/min' : ''}${ph.thrust_n != null ? ' · thrust ' + ph.thrust_n + ' N' : ''}
    ${dp != null ? `<br>deflection ${bar(dp, 100)} ${ph.deflection_mm} mm (limit ${ph.deflection_limit_mm}, stick-out ${ph.stickout} mm)` : ''}
    ${ph.status === 'derated' ? '<br><b>Cut lighter</b> to stay within the limits' : ''}${ph.machine_generic ? '<br><span class="note">Generic machine class – enter the nameplate power and torque on the admin page for exact limits.</span>' : ''}`;
}
async function showProgram(sid) {
  const txt = await (await fetch(`/api/jobs/${JOB}/cam/program/${sid}`)).text();
  const st = CAM.setups.find(s => s.id === sid), r = st.report;
  $('#card').innerHTML = `<button class="x" aria-label="Close">×</button><h2><span class="k">${esc(sid)}</span>NC program</h2>
    <div class="sub">${r.ok ? 'Passes the machine checks' : r.errors + ' error(s)'} · ${r.stats.lines} lines · ≈ ${r.stats.time_min} min · ${r.stats.tool_changes} tool change(s)</div>
    ${r.items.length ? `<div>${r.items.slice(0, 12).map(i => `<div class="note">[${esc(i.sev)}] line ${i.line}: ${esc(i.msg)}</div>`).join('')}</div>` : ''}
    <pre class="nc">${esc(txt.slice(0, 60000))}${txt.length > 60000 ? '\n… (download the zip for the full program)' : ''}</pre>`;
  $('#card').hidden = false;
}
function stopSim() { if (sim) { scene.remove(sim.mesh); sim.mesh.geometry.dispose(); sim = null; } }
function simulate(id) {
  stopSim();
  const o = camOp(id), segs = (CAMP || {})[id]; if (!segs) return;
  const st = CAM.setups.find(s => s.id === o.setup_id), ax = new THREE.Vector3(...st.approach).normalize();
  const pts = []; segs.forEach(sg => { for (let i = 0; i + 2 < sg.p.length; i += 3) pts.push(new THREE.Vector3(sg.p[i], sg.p[i + 1], sg.p[i + 2])); });
  if (pts.length < 2) return;
  const L = [0]; for (let i = 1; i < pts.length; i++) L.push(L[i - 1] + pts[i].distanceTo(pts[i - 1]));
  const len = Math.max(o.tool.dia * 4, 10), g = new THREE.CylinderGeometry(o.tool.dia / 2, o.tool.dia / 2, len, 24);
  g.translate(0, len / 2, 0);
  const mesh = new THREE.Mesh(g, new THREE.MeshStandardMaterial({color: 0x37474f, metalness: .6, roughness: .3}));
  mesh.quaternion.setFromUnitVectors(new THREE.Vector3(0, 1, 0), ax); scene.add(mesh);
  const dur = Math.min(Math.max(L[L.length - 1] / 120, 4), 25) * 1000;
  sim = {mesh, pts, L, t0: performance.now(), dur};
  drawPaths(camShowAll ? Object.keys(CAMP) : [id]);
}
function simStep(now) {
  if (!sim) return;
  const u = ((now - sim.t0) % sim.dur) / sim.dur, d = u * sim.L[sim.L.length - 1];
  let i = 1; while (i < sim.L.length - 1 && sim.L[i] < d) i++;
  const a = sim.pts[i - 1], b = sim.pts[i], k = (d - sim.L[i - 1]) / Math.max(sim.L[i] - sim.L[i - 1], 1e-9);
  sim.mesh.position.copy(a).lerp(b, Math.min(Math.max(k, 0), 1));
}

/* header actions */
function toast(msg, bad) {
  const t = $('#toast'); t.textContent = msg; t.className = 'toast' + (bad ? ' bad' : ''); t.hidden = false;
  clearTimeout(toast.h); toast.h = setTimeout(() => t.hidden = true, bad ? 12000 : 4000);
}
async function download(path, fallback, btn) {
  // fetch + blob keeps the planner on screen; a failed request never replaces the page
  btn.disabled = true; const old = btn.textContent; btn.textContent = 'Preparing…';
  try {
    const r = await fetch(path);
    if (!r.ok) throw new Error(r.status === 404 ? 'This analysis has expired. Run it again.' : `Export failed (HTTP ${r.status}).`);
    const blob = await r.blob();
    const cd = r.headers.get('Content-Disposition') || '';
    const m5987 = /filename\*=UTF-8''([^;]+)/i.exec(cd), m = /filename="?([^";]+)"?/i.exec(cd);
    const a = document.createElement('a');
    a.href = URL.createObjectURL(blob);
    a.download = m5987 ? decodeURIComponent(m5987[1]) : m ? m[1] : fallback;
    document.body.appendChild(a); a.click(); a.remove();
    setTimeout(() => URL.revokeObjectURL(a.href), 60000);
    toast(`Saved ${a.download} to your Downloads folder.`);
  } catch (e) {
    toast(e instanceof TypeError ? 'The planner engine is not running. Close this window and open Machining Planner again.' : e.message, true);
  } finally { btn.disabled = false; btn.textContent = old; }
}
const stem = () => (R ? R.file.replace(/\.[^.]+$/, '') : 'part');
$('#bXls').addEventListener('click', e => download(`/api/jobs/${JOB}/excel`, stem() + '_machining_plan.xlsx', e.currentTarget));
$('#bOff').addEventListener('click', e => download(`/api/jobs/${JOB}/offline`, stem() + '_planner.html', e.currentTarget));
$('#bNew').addEventListener('click', () => { location.href = '/'; });
$('#bPick').addEventListener('click', () => { $('#modal').hidden = false; });
$('#asBadge').addEventListener('click', () => select('i:all', false));
$('#mCancel').addEventListener('click', () => { $('#modal').hidden = true; });
$('#mOk').addEventListener('click', async () => {
  const body = {subgroup: $('#mSel').value, hardness_lo: +$('#mLo').value || null, hardness_hi: +$('#mHi').value || null};
  const r = await fetch(`/api/jobs/${JOB}/material`, {method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify(body)});
  if (r.ok) { const j = await r.json(); index(j.result); if (j.result.assembly) ASM = j.result.assembly; badge(); sel = null; $('#card').hidden = true; renderList(); paint(); }
  $('#modal').hidden = true;
});

/* start */
if (OFF) {
  const b64 = window.__MPLAN__.mesh, bin = atob(b64), u8 = new Uint8Array(bin.length);
  for (let i = 0; i < bin.length; i++) u8[i] = bin.charCodeAt(i);
  show(window.__MPLAN__.result, u8.buffer);
} else {
  // licence session: show who is signed in; any expired/revoked session goes back to sign-in
  const _fetch = window.fetch.bind(window);
  window.fetch = async (...a) => {
    const r = await _fetch(...a);
    if (r.status === 401 && !String(a[0]).startsWith('/api/me')) location.href = '/login';
    return r;
  };
  fetch('/api/me').then(r => r.json().then(j => ({ok: r.ok, j}))).then(({ok, j}) => {
    if (!j.licensing) return;
    if (!ok) { location.href = '/login'; return; }
    $('#userChip').textContent = j.admin ? 'Owner' : `Licensed to ${j.name}${j.expires ? ' · until ' + j.expires : ''}`;
    $('#userChip').hidden = false; $('#bOut').hidden = false;
    $('#bOut').onclick = () => fetch('/api/logout', {method: 'POST'}).then(() => location.href = '/login');
  }).catch(() => {});
  const beat = () => fetch('/api/heartbeat', {method: 'POST'}).catch(() => {});
  beat(); setInterval(beat, 15000);
  loadMaterials();
  const q = new URLSearchParams(location.search).get('job');
  if (q) openJob(q).catch(() => {});
}
}
