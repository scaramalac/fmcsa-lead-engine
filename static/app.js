const state = {
  months: 9,
  page: 1,
  pageSize: 50,
  total: 0,
  pages: 1,
  loading: false,
};

const currentUrl = new URL(window.location.href);
if (currentUrl.searchParams.has('access_token')) {
  currentUrl.searchParams.delete('access_token');
  window.history.replaceState({}, '', currentUrl.pathname + currentUrl.search + currentUrl.hash);
}

const $ = (id) => document.getElementById(id);
const els = {
  statsGrid: $('statsGrid'), leadsBody: $('leadsBody'), resultsCount: $('resultsCount'), resultsNote: $('resultsNote'),
  pageInfo: $('pageInfo'), prevPage: $('prevPage'), nextPage: $('nextPage'), searchInput: $('searchInput'),
  stateFilter: $('stateFilter'), countryFilter: $('countryFilter'), fitFilter: $('fitFilter'), contactFilter: $('contactFilter'), authorityFilter: $('authorityFilter'), sourceFilter: $('sourceFilter'),
  freightFilter: $('freightFilter'), sortFilter: $('sortFilter'), fleetMin: $('fleetMin'), fleetMax: $('fleetMax'), pageSize: $('pageSize'),
  exportBtn: $('exportBtn'), refreshBtn: $('refreshBtn'), resetBtn: $('resetBtn'), toast: $('toast'),
  drawerBackdrop: $('drawerBackdrop'), drawerClose: $('drawerClose'), detailContent: $('detailContent'),
};

function esc(value) {
  return String(value ?? '').replace(/[&<>'"]/g, ch => ({'&':'&amp;','<':'&lt;','>':'&gt;',"'":'&#39;','"':'&quot;'}[ch]));
}
function fmtNum(n) { return Number(n || 0).toLocaleString(); }
function fmtPhone(p) {
  const d = String(p || '').replace(/\D/g, '');
  if (d.length === 10) return `(${d.slice(0,3)}) ${d.slice(3,6)}-${d.slice(6)}`;
  if (d.length === 11 && d[0] === '1') return `+1 (${d.slice(1,4)}) ${d.slice(4,7)}-${d.slice(7)}`;
  return p || '';
}
function ageDays(dateString) {
  if (!dateString) return null;
  const then = new Date(dateString + 'T00:00:00');
  const now = new Date();
  return Math.max(0, Math.floor((now - then) / 86400000));
}
function ageLabel(lead) {
  const days = ageDays(lead.qualifying_date);
  if (days === null) return '<span class="muted">Unknown</span>';
  const months = Math.floor(days / 30.4);
  const label = months >= 1 ? `${months} mo` : `${days} d`;
  return `<div class="stack"><strong>${label}</strong><span class="muted">${esc(lead.qualifying_date)} · ${esc(lead.qualifying_source || '')}</span></div>`;
}
function showToast(msg) {
  els.toast.textContent = msg;
  els.toast.classList.add('show');
  setTimeout(() => els.toast.classList.remove('show'), 2200);
}
function badge(text, cls='') {
  if (!text) return '';
  return `<span class="badge ${cls}">${esc(text)}</span>`;
}
function prettyTag(tag) {
  return String(tag || '').replaceAll('_', ' ').replace('cargo ', '').replace('name ', 'name: ');
}
function fitBadge(fit) {
  const cls = fit === 'high_confidence' ? 'green' : fit === 'qualified' ? 'blue' : fit === 'excluded' ? 'red' : 'amber';
  return badge(prettyTag(fit || 'unclassified'), cls);
}
function authorityBadge(status) {
  const s = String(status || 'missing');
  const cls = !status ? 'dark' : s.toLowerCase() === 'active' ? 'green' : s.toLowerCase() === 'pending' ? 'amber' : 'red';
  return badge(s, cls);
}

function params() {
  const p = new URLSearchParams();
  p.set('months', state.months);
  p.set('fleet_min', els.fleetMin.value || 1);
  p.set('fleet_max', els.fleetMax.value || 5);
  if (els.stateFilter.value) p.set('state', els.stateFilter.value);
  if (els.countryFilter.value) p.set('country', els.countryFilter.value);
  p.set('fit', els.fitFilter.value || 'all');
  p.set('contact', els.contactFilter.value || 'all');
  p.set('authority', els.authorityFilter.value || 'all');
  p.set('source', els.sourceFilter.value || 'all');
  p.set('freight', els.freightFilter.value || 'all');
  p.set('sort', els.sortFilter.value || 'newest');
  p.set('page', state.page);
  p.set('page_size', els.pageSize.value || state.pageSize);
  const q = els.searchInput.value.trim();
  if (q) p.set('q', q);
  return p;
}

async function fetchJson(url, options) {
  const res = await fetch(url, options);
  if (!res.ok) {
    let detail = `${res.status} ${res.statusText}`;
    try { detail = (await res.json()).detail || detail; } catch {}
    throw new Error(detail);
  }
  return res.json();
}

async function loadStats() {
  try {
    const s = await fetchJson('/api/stats');
    const cards = [
      ['Carriers indexed', fmtNum(s.total_leads), `${fmtNum(s.fleet_1_5)} with 1–5 power units`],
      ['Newest 3 months', fmtNum(s.new_3m), 'Cumulative qualifying-date cohort'],
      ['Last 6 months', fmtNum(s.new_6m), 'Cumulative qualifying-date cohort'],
      ['Last 9 months', fmtNum(s.new_9m), 'Cumulative qualifying-date cohort'],
      ['Email + phone', fmtNum(s.email_phone), `${fmtNum(s.email_cell)} also have cell`],
      ['Active authority', fmtNum(s.active_authority), `${fmtNum(s.states)} states represented`],
    ];
    els.statsGrid.innerHTML = cards.map(([label, value, sub]) => `
      <div class="stat-card"><div class="stat-label">${esc(label)}</div><div class="stat-value">${esc(value)}</div><div class="stat-sub">${esc(sub)}</div></div>
    `).join('');
    if (s.last_ingest) {
      els.resultsNote.textContent = `Last ingestion: ${s.last_ingest.finished_at?.slice(0,19).replace('T',' ') || 'unknown'} UTC`;
    }
    updateRefreshUi(s.refresh);
  } catch (e) {
    els.statsGrid.innerHTML = `<div class="stat-card"><div class="stat-label">Data status</div><div class="stat-value">Error</div><div class="stat-sub">${esc(e.message)}</div></div>`;
  }
}

async function loadFilterOptions() {
  try {
    const f = await fetchJson('/api/filters');
    const current = els.stateFilter.value;
    els.stateFilter.innerHTML = '<option value="">All states</option>' + f.states.map(s => `<option value="${esc(s)}">${esc(s)}</option>`).join('');
    els.stateFilter.value = current;
  } catch {}
}

function contactHtml(lead) {
  const lines = [];
  if (lead.email_address) lines.push(`<div class="contact-line">✉ ${esc(lead.email_address)}</div>`);
  if (lead.phone) lines.push(`<div class="contact-line">☎ ${esc(fmtPhone(lead.phone))}</div>`);
  if (lead.cell_phone && lead.cell_phone !== lead.phone) lines.push(`<div class="contact-line">☏ ${esc(fmtPhone(lead.cell_phone))} <span class="muted">cell</span></div>`);
  if (!lines.length) return '<span class="muted">No contact data</span>';
  return `<div class="contact-lines">${lines.join('')}</div>`;
}

function freightHtml(lead) {
  const tags = (lead.freight_tags || []).slice(0, 3).map(t => badge(prettyTag(t), t.includes('reefer') ? 'blue' : t.includes('flatbed') ? 'green' : 'dark')).join('');
  const excl = (lead.exclusion_tags || []).slice(0, 2).map(t => badge(prettyTag(t), 'red')).join('');
  return `<div class="badge-row">${fitBadge(lead.fit_category)}${tags}${excl}</div>`;
}

function rowHtml(lead) {
  const company = lead.legal_name || 'Unknown carrier';
  const sub = [lead.dba_name && lead.dba_name !== lead.legal_name ? lead.dba_name : '', lead.company_officer || ''].filter(Boolean).join(' · ');
  return `<tr data-dot="${esc(lead.dot_number)}">
    <td class="company-cell"><div class="company-name">${esc(company)}</div><div class="company-sub">${esc(sub || '—')}</div></td>
    <td class="mono"><div class="stack"><span>DOT ${esc(lead.dot_number)}</span><span class="muted">${esc(lead.docket_number || 'No MC')}</span></div></td>
    <td>${ageLabel(lead)}</td>
    <td class="nowrap"><strong>${esc(lead.power_units ?? '—')}</strong> PU<br><span class="muted">${esc(lead.total_drivers ?? '—')} drivers</span></td>
    <td>${contactHtml(lead)}</td>
    <td class="nowrap"><strong>${esc(lead.phy_state || '—')}</strong><br><span class="muted">${esc(lead.phy_city || '')}${lead.phy_country && lead.phy_country !== 'US' ? ' · ' + esc(lead.phy_country) : ''}</span></td>
    <td>${freightHtml(lead)}</td>
    <td>${authorityBadge(lead.authority_status)}<div class="muted" style="margin-top:5px;font-size:11px">${esc(lead.authority_grant_date || '')}</div></td>
  </tr>`;
}

async function loadLeads() {
  if (state.loading) return;
  state.loading = true;
  els.leadsBody.innerHTML = '<tr><td colspan="8" class="empty">Loading leads…</td></tr>';
  try {
    const data = await fetchJson('/api/leads?' + params().toString());
    state.total = data.total;
    state.pages = data.pages;
    state.page = data.page;
    els.resultsCount.textContent = `${fmtNum(data.total)} matching leads`;
    if (!data.rows.length) {
      els.leadsBody.innerHTML = '<tr><td colspan="8" class="empty">No leads match these filters.</td></tr>';
    } else {
      els.leadsBody.innerHTML = data.rows.map(rowHtml).join('');
    }
    els.pageInfo.textContent = `Page ${data.page} of ${fmtNum(data.pages)}`;
    els.prevPage.disabled = data.page <= 1;
    els.nextPage.disabled = data.page >= data.pages;
    document.querySelectorAll('#leadsBody tr[data-dot]').forEach(tr => {
      tr.addEventListener('click', () => openDetail(tr.dataset.dot));
    });
  } catch (e) {
    els.leadsBody.innerHTML = `<tr><td colspan="8" class="empty">${esc(e.message)}</td></tr>`;
    els.resultsCount.textContent = 'Could not load leads';
  } finally {
    state.loading = false;
  }
}

function kv(k, v, copy=false) {
  const val = v ?? '';
  return `<div class="kv"><div class="k">${esc(k)}</div><div class="v">${esc(val || '—')}${copy && val ? `<button class="copy-btn" data-copy="${esc(val)}">copy</button>` : ''}</div></div>`;
}
function listBadges(items, cls='dark') {
  if (!items || !items.length) return '<span class="muted">None</span>';
  return `<div class="badge-row">${items.map(x => badge(prettyTag(x), cls)).join('')}</div>`;
}

async function openDetail(dot) {
  document.body.classList.add('drawer-open');
  els.detailContent.innerHTML = '<div class="empty">Loading lead detail…</div>';
  try {
    const lead = await fetchJson('/api/leads/' + encodeURIComponent(dot));
    const title = lead.legal_name || 'Unknown carrier';
    els.detailContent.innerHTML = `
      <h2 class="detail-title">${esc(title)}</h2>
      <div class="detail-sub">${esc(lead.dba_name && lead.dba_name !== title ? lead.dba_name : '')}</div>
      <div class="badge-row">${fitBadge(lead.fit_category)}${authorityBadge(lead.authority_status)}</div>

      <div class="detail-section"><h3>Contact</h3>
        ${kv('Email', lead.email_address, true)}
        ${kv('Phone', fmtPhone(lead.phone), true)}
        ${kv('Cell', fmtPhone(lead.cell_phone), true)}
        ${kv('Officer', lead.company_officer)}
      </div>

      <div class="detail-section"><h3>Identity and authority</h3>
        ${kv('USDOT', lead.dot_number, true)}
        ${kv('Docket / MC', lead.docket_number, true)}
        ${kv('Authority status', lead.authority_status)}
        ${kv('Authority type', lead.authority_type)}
        ${kv('First grant date', lead.authority_grant_date)}
        ${kv('Latest event', `${lead.authority_last_event_date || '—'} ${lead.authority_reason ? '· ' + lead.authority_reason : ''}`)}
        ${kv('DOT add date', lead.add_date)}
        ${kv('Qualifying date', `${lead.qualifying_date || '—'} · ${lead.qualifying_source || ''}`)}
      </div>

      <div class="detail-section"><h3>Fleet and location</h3>
        ${kv('Power units', lead.power_units)}
        ${kv('Truck units', lead.truck_units)}
        ${kv('Total drivers', lead.total_drivers)}
        ${kv('Class', lead.classdef)}
        ${kv('Address', [lead.phy_street, lead.phy_city, lead.phy_state, lead.phy_zip].filter(Boolean).join(', '))}
      </div>

      <div class="detail-section"><h3>Freight classification</h3>
        <div style="margin-bottom:10px"><strong>Signals</strong><br>${listBadges(lead.freight_tags, 'blue')}</div>
        <div style="margin-bottom:10px"><strong>Exclusions</strong><br>${listBadges(lead.exclusion_tags, 'red')}</div>
        <div><strong>Cargo</strong><br>${listBadges(lead.cargo_types, 'dark')}</div>
      </div>
    `;
    document.querySelectorAll('[data-copy]').forEach(btn => btn.addEventListener('click', async (ev) => {
      ev.stopPropagation();
      await navigator.clipboard.writeText(btn.dataset.copy);
      showToast('Copied');
    }));
  } catch (e) {
    els.detailContent.innerHTML = `<div class="empty">${esc(e.message)}</div>`;
  }
}

function resetPageAndLoad() {
  state.page = 1;
  loadLeads();
}
function debounce(fn, ms=350) {
  let t;
  return (...args) => { clearTimeout(t); t = setTimeout(() => fn(...args), ms); };
}

function wireEvents() {
  document.querySelectorAll('#monthsSegment button').forEach(btn => {
    btn.addEventListener('click', () => {
      document.querySelectorAll('#monthsSegment button').forEach(b => b.classList.remove('active'));
      btn.classList.add('active');
      state.months = Number(btn.dataset.months);
      resetPageAndLoad();
    });
  });
  [els.stateFilter, els.countryFilter, els.fitFilter, els.contactFilter, els.authorityFilter, els.sourceFilter, els.freightFilter, els.sortFilter, els.fleetMin, els.fleetMax].forEach(el => {
    el.addEventListener('change', resetPageAndLoad);
  });
  els.searchInput.addEventListener('input', debounce(resetPageAndLoad, 400));
  els.pageSize.addEventListener('change', () => { state.pageSize = Number(els.pageSize.value); resetPageAndLoad(); });
  els.prevPage.addEventListener('click', () => { if (state.page > 1) { state.page--; loadLeads(); } });
  els.nextPage.addEventListener('click', () => { if (state.page < state.pages) { state.page++; loadLeads(); } });
  els.exportBtn.addEventListener('click', () => {
    const p = params();
    p.delete('page'); p.delete('page_size');
    window.location.href = '/api/export.csv?' + p.toString();
  });
  els.resetBtn.addEventListener('click', () => {
    state.months = 9; state.page = 1;
    document.querySelectorAll('#monthsSegment button').forEach(b => b.classList.toggle('active', b.dataset.months === '9'));
    els.fleetMin.value = 1; els.fleetMax.value = 5; els.stateFilter.value = ''; els.countryFilter.value = 'US'; els.fitFilter.value = 'target';
    els.contactFilter.value = 'email_phone'; els.authorityFilter.value = 'active'; els.sourceFilter.value = 'all'; els.freightFilter.value = 'all';
    els.sortFilter.value = 'newest'; els.searchInput.value = ''; els.pageSize.value = '50';
    loadLeads();
  });
  els.refreshBtn.addEventListener('click', startRefresh);
  els.drawerClose.addEventListener('click', closeDrawer);
  els.drawerBackdrop.addEventListener('click', closeDrawer);
  document.addEventListener('keydown', (e) => { if (e.key === 'Escape') closeDrawer(); });
}
function closeDrawer() { document.body.classList.remove('drawer-open'); }

function updateRefreshUi(r) {
  if (!r) return;
  if (r.running) {
    els.refreshBtn.disabled = true;
    els.refreshBtn.textContent = 'Refreshing…';
  } else {
    els.refreshBtn.disabled = false;
    els.refreshBtn.textContent = 'Refresh FMCSA data';
  }
}
async function startRefresh() {
  try {
    await fetchJson('/api/refresh', {method: 'POST'});
    showToast('FMCSA refresh started');
    pollRefresh();
  } catch (e) { showToast(e.message); }
}
async function pollRefresh() {
  const tick = async () => {
    try {
      const r = await fetchJson('/api/refresh');
      updateRefreshUi(r);
      if (r.running) setTimeout(tick, 2500);
      else {
        showToast(r.returncode === 0 ? 'FMCSA data refreshed' : 'Refresh finished with errors');
        await loadStats(); await loadLeads();
      }
    } catch { setTimeout(tick, 5000); }
  };
  tick();
}

wireEvents();
loadStats();
loadFilterOptions();
loadLeads();
