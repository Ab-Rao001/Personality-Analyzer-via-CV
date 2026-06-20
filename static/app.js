// static/app.js (complete)

const form = document.getElementById('analyze-form');
const jobSel = document.getElementById('job_id');
const drop = document.getElementById('dropzone');
const input = document.getElementById('file-input');

const progressBox = document.getElementById('progress');
const progressBar = document.querySelector('.progress .bar');
const resultsBox = document.getElementById('results');
const jobTitleEl = document.getElementById('job-title');
const summaryEl = document.getElementById('summary');
const cardsEl = document.getElementById('cards');
const top10Body = document.querySelector('#top10-table tbody');
const btnDownload = document.getElementById('download-csv');
const btnClear = document.getElementById('clear');
const histBtn = document.getElementById('refresh-history');
const histBox = document.getElementById('history');
const errorEl = document.getElementById('error');
const submitBtn = form.querySelector('button[type=submit]');
const fileListEl = document.getElementById('file-list');
// Personality test controls
const ptO = document.getElementById('pt-O');
const ptC = document.getElementById('pt-C');
const ptE = document.getElementById('pt-E');
const ptA = document.getElementById('pt-A');
const ptN = document.getElementById('pt-N');
const ptSummary = document.getElementById('pt-summary');

let lastHistoryId = null;

function show(el){ el.classList.remove('hidden'); }
function hide(el){ el.classList.add('hidden'); }

function startProgress(){
  show(progressBox);
  progressBar.style.animation = 'load 1.8s ease-in-out infinite';
  progressBar.style.width = '70%';
}
function finishProgress(){
  progressBar.style.width = '100%';
  setTimeout(() => {
    hide(progressBox);
    progressBar.style.animation = 'none';
    progressBar.style.width = '0%';
  }, 250);
}

drop.addEventListener('dragover', e => { e.preventDefault(); drop.classList.add('drag'); });
drop.addEventListener('dragleave', () => drop.classList.remove('drag'));
drop.addEventListener('drop', e => { e.preventDefault(); drop.classList.remove('drag'); input.files = e.dataTransfer.files; });

// Show chosen file names
input.addEventListener('change', () => {
  const files = Array.from(input.files || []);
  if (!files.length) {
    fileListEl.textContent = '';
    return;
  }
  fileListEl.textContent = files.map(f => `${f.name} (${Math.round(f.size/1024)} KB)`).join(' • ');
});

function updatePTSummary(){
  const get = el => Number(el.value || 0);
  ptSummary.textContent = `Test (O:${get(ptO)}, C:${get(ptC)}, E:${get(ptE)}, A:${get(ptA)}, N:${get(ptN)})`;
}
[ptO,ptC,ptE,ptA,ptN].forEach(el=>el && el.addEventListener('input', updatePTSummary));
updatePTSummary();

btnClear.addEventListener('click', () => {
  input.value = '';
  hide(resultsBox);
  hide(progressBox);
  cardsEl.innerHTML = '';
  top10Body.innerHTML = '';
  summaryEl.innerHTML = '';
});

form.addEventListener('submit', async (e) => {
  e.preventDefault();
  if (!input.files || input.files.length === 0) return;
  hide(resultsBox);
  hide(errorEl);
  startProgress();
  submitBtn.disabled = true;

  const fd = new FormData();
  fd.append('job_id', jobSel.value);
  for (const f of input.files) fd.append('files', f);
  // Attach personality test if expanded/modified
  try{
    const pt = {
      O: (Number(ptO.value||50)/100),
      C: (Number(ptC.value||50)/100),
      E: (Number(ptE.value||50)/100),
      A: (Number(ptA.value||50)/100),
      N: (Number(ptN.value||50)/100),
    };
    fd.append('personality_test', JSON.stringify(pt));
  }catch(e){/* ignore if PT not present */}

  const controller = new AbortController();
  const kill = setTimeout(() => controller.abort(), 180000); // 3 min safety

  try {
    const res = await fetch('/analyze', { method: 'POST', body: fd, signal: controller.signal });
    const text = await res.text(); // robust parse
    let data;
    try { data = JSON.parse(text); } catch { throw new Error((res.ok ? 'Invalid JSON: ' : 'Server error: ') + text.slice(0, 400)); }
    if (!res.ok) throw new Error(data.error || data.details || `Analyze failed (status ${res.status})`);

    lastHistoryId = data.history_id;
    renderResults(data);
    await refreshHistory();
    show(resultsBox);
  } catch (err) {
    console.error(err);
    // show inline error instead of alert
    errorEl.textContent = 'Error: ' + (err.message || String(err));
    errorEl.classList.remove('hidden');
    show(errorEl);
  } finally {
    clearTimeout(kill);
    finishProgress();
    submitBtn.disabled = false;
  }
});

btnDownload.addEventListener('click', () => {
  if (!lastHistoryId) return;
  window.location.href = `/download/${encodeURIComponent(lastHistoryId)}.csv`;
});

// Enable download only when available
function updateDownloadState(){
  btnDownload.disabled = !lastHistoryId;
}

histBtn.addEventListener('click', refreshHistory);

async function refreshHistory(){
  const res = await fetch('/history');
  const data = await res.json().catch(() => ({ history: [] }));
  const items = data.history || [];
  histBox.innerHTML = items.slice(0, 12).map(it => `
    <div class="card">
      <div class="name">${escapeHtml(it.job_title)}</div>
      <div class="contact">UTC ${escapeHtml(it.timestamp_utc)} — ${escapeHtml(String(it.total_candidates))} candidates</div>
      <a class="pill" href="/download/${encodeURIComponent(it.history_id)}.csv">Download CSV</a>
    </div>
  `).join('');
}

// kick initial UI state
updateDownloadState();

function renderResults(data){
  jobTitleEl.textContent = `${data.job_title} — ${data.total_candidates} candidates`;
  summaryEl.innerHTML = `
    <div class="pill">History: ${escapeHtml(data.history_id)}</div>
    <div class="pill">Top 10 shown below</div>
  `;
  cardsEl.innerHTML = data.top10.map((c, i) => cardTpl(c, i)).join('');
  top10Body.innerHTML = data.top10.map((c, i) => `
    <tr>
      <td>${i+1}</td>
      <td>${escapeHtml(nameOrFallback(c.name, i))}</td>
      <td>${escapeHtml([c.email, c.phone].filter(Boolean).join(' • '))}</td>
      <td>${fmt(c.final_score)}</td>
      <td>${escapeHtml((c.skills_matched||[]).slice(0,6).join(', '))}</td>
      <td>${escapeHtml((c.soft_skills_matched||[]).slice(0,4).join(', '))}</td>
      <td>${fmt(c.experience_years)}</td>
      <td>${escapeHtml(String(c.certifications_found))}</td>
      <td>${escapeHtml(formatBig5(c.big5))} (Total: ${fmt(c.total_personality)}%)</td>
    </tr>
  `).join('');
}

function cardTpl(c, i){
  const name = nameOrFallback(c.name, i);
  return `
    <div class="card">
      <div class="pill">Rank #${i+1}</div>
      <div class="name">${escapeHtml(name)}</div>
      <div class="contact">${escapeHtml([c.email, c.phone].filter(Boolean).join(' • '))}</div>
      <div class="pill">Final: ${fmt(c.final_score)}</div>
      <div class="pill">Skills: ${fmt(c.skill_score)}</div>
      <div class="pill">Soft: ${fmt(c.soft_skills_score)}</div>
      <div class="pill">Exp: ${fmt(c.experience_years)} yrs</div>
      <div class="pill">Certs: ${escapeHtml(String(c.certifications_found))}</div>
      <div class="pill">Pers Match: ${fmt(c.personality_score)}</div>
      <div class="pill">Total Personality: ${fmt(c.total_personality)}/100</div>
      ${(c.overview ? `<div style="margin-top:6px">${escapeHtml(c.overview)}</div>` : ``)}
      ${(c.personality_text ? `<div style="margin-top:6px;color:#475569;font-size:12px">${escapeHtml(c.personality_text)}</div>` : ``)}
      ${(c.skills_matched||[]).slice(0,6).map(s => `<span class="pill">${escapeHtml(s)}</span>`).join('')}
      ${(c.soft_skills_matched||[]).slice(0,4).map(s => `<span class="pill">${escapeHtml(s)}</span>`).join('')}
      ${(c.interests||[]).slice(0,4).map(s => `<span class="pill">${escapeHtml(s)}</span>`).join('')}
    </div>
  `;
}

function nameOrFallback(name, idx){
  if (!name) return `Candidate #${idx+1}`;
  const low = String(name).trim().toLowerCase();
  if (!low || low === 'unknown' || low === 'skill details') return `Candidate #${idx+1}`;
  return name;
}

function fmt(x){ return typeof x === 'number' ? (Math.round(x*1000)/1000).toString() : (x ?? '0'); }
function formatBig5(b){ const k=['O','C','E','A','N']; return k.map(x => b && b[x]!=null ? `${x}:${Math.round(b[x]*100)}` : `${x}:-`).join(' '); }
function escapeHtml(s){ return String(s).replace(/[&<>"']/g, m => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[m])); }

refreshHistory();
