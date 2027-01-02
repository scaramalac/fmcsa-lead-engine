const state = {
  days: 90,
  page: 1,
  pageSize: 50,
  total: 0,
  pages: 1,
  loading: false,
  selectedDots: new Set(),
};
let crmMeta = { statuses: [], templates: [], sequences: [], counts: {} };
let crmMetaPromise = null;

const $ = (id) => document.getElementById(id);
const els = {
  statsGrid: $('statsGrid'), leadsBody: $('leadsBody'), resultsCount: $('resultsCount'), resultsNote: $('resultsNote'),
  pageInfo: $('pageInfo'), prevPage: $('prevPage'), nextPage: $('nextPage'), searchInput: $('searchInput'),
  stateFilter: $('stateFilter'), countryFilter: $('countryFilter'), fitFilter: $('fitFilter'), contactFilter: $('contactFilter'), authorityFilter: $('authorityFilter'), sourceFilter: $('sourceFilter'), pipelineFilter: $('pipelineFilter'),
  freightFilter: $('freightFilter'), sortFilter: $('sortFilter'), fleetMin: $('fleetMin'), fleetMax: $('fleetMax'), dateFrom: $('dateFrom'), dateTo: $('dateTo'), pageSize: $('pageSize'),
  exportBtn: $('exportBtn'), exportScope: $('exportScope'), refreshBtn: $('refreshBtn'), resetBtn: $('resetBtn'), toast: $('toast'),
  drawerBackdrop: $('drawerBackdrop'), drawerClose: $('drawerClose'), detailContent: $('detailContent'),
  outreachBody: $('outreachBody'), queueStatus: $('queueStatus'), queueSort: $('queueSort'), queueSearch: $('queueSearch'), exportQueueBtn: $('exportQueueBtn'), queueCount: $('queueCount'),
  inboundBody: $('inboundBody'), inboundStatusFilter: $('inboundStatusFilter'), inboundCount: $('inboundCount'), warmLeadsBox: $('warmLeadsBox'), warmLeadsBody: $('warmLeadsBody'),
  templateList: $('templateList'), templateId: $('templateId'), templateChannel: $('templateChannel'), templateName: $('templateName'), templateSubject: $('templateSubject'), templateBody: $('templateBody'), saveTemplateBtn: $('saveTemplateBtn'), newTemplateBtn: $('newTemplateBtn'), testSpintaxBtn: $('testSpintaxBtn'), spintaxPreview: $('spintaxPreview'), deleteTemplateBtn: $('deleteTemplateBtn'), deleteSequenceBtn: $('deleteSequenceBtn'),
  sequenceList: $('sequenceList'), sequenceId: $('sequenceId'), sequenceName: $('sequenceName'), sequenceDescription: $('sequenceDescription'), sequenceSteps: $('sequenceSteps'), saveSequenceBtn: $('saveSequenceBtn'), newSequenceBtn: $('newSequenceBtn'), seqPositiveBranch: $('seqPositiveBranch'), seqNegativeBranch: $('seqNegativeBranch'), stepRows: $('stepRows'), addStepBtn: $('addStepBtn'),
  bulkBar: $('bulkBar'), selectedCount: $('selectedCount'), bulkCampaign: $('bulkCampaign'), bulkSequence: $('bulkSequence'), bulkTemplate: $('bulkTemplate'), queueSelectedBtn: $('queueSelectedBtn'), sendSelectedBtn: $('sendSelectedBtn'), selectPage: $('selectPage'),
  sesStatusCards: $('sesStatusCards'), sesProvider: $('sesProvider'), sesRegion: $('sesRegion'), sesDailyLimit: $('sesDailyLimit'), sesSenderName: $('sesSenderName'), sesSenderEmail: $('sesSenderEmail'), sesSmtpUsername: $('sesSmtpUsername'), sesReplyTo: $('sesReplyTo'), sesTestRecipient: $('sesTestRecipient'), sesPostalAddress: $('sesPostalAddress'),
  saveSesBtn: $('saveSesBtn'), sendSesTestBtn: $('sendSesTestBtn'), checkSesBtn: $('checkSesBtn'), dryRunSesBtn: $('dryRunSesBtn'), runSesBtn: $('runSesBtn'), pollSesBtn: $('pollSesBtn'), sesRunLimit: $('sesRunLimit'), sesRunOutput: $('sesRunOutput'), sesMessages: $('sesMessages'),
  sesWindowStart: $('sesWindowStart'), sesWindowEnd: $('sesWindowEnd'), sesWeekdaysOnly: $('sesWeekdaysOnly'),
  senderAccountsList: $('senderAccountsList'), saLabel: $('saLabel'), saEmail: $('saEmail'), saName: $('saName'), saPassword: $('saPassword'), saDailyLimit: $('saDailyLimit'), saWarmup: $('saWarmup'), saProvider: $('saProvider'), sesDomainInput: $('sesDomainInput'), addSesDomainBtn: $('addSesDomainBtn'), sesDomainsList: $('sesDomainsList'), saSmtpHost: $('saSmtpHost'), saSmtpPort: $('saSmtpPort'), saImapHost: $('saImapHost'), saImapPort: $('saImapPort'), addSenderAccountBtn: $('addSenderAccountBtn'), pollInboxBtn: $('pollInboxBtn'), sesPaused: $('sesPaused'), sesHoldFirst: $('sesHoldFirst'), sesHoldFup: $('sesHoldFup'), sesSpintax: $('sesSpintax'), sesAutoQueue: $('sesAutoQueue'), sesAutoQueueDaily: $('sesAutoQueueDaily'), sesWebhookUrl: $('sesWebhookUrl'), sesAnalytics: $('sesAnalytics'), sesReplies: $('sesReplies'), blocklistInput: $('blocklistInput'), addBlocklistBtn: $('addBlocklistBtn'), blocklistStatus: $('blocklistStatus'),
};

function esc(value) {
  return String(value ?? '').replace(/[&<>'"]/g, ch => ({'&':'&amp;','<':'&lt;','>':'&gt;',"'":'&#39;','"':'&quot;'}[ch]));
}

function fmtCT(iso, withDate) {
  if (!iso) return '—';
  try {
    const d = new Date(iso.includes('T') ? iso : iso.replace(' ', 'T') + (iso.endsWith('Z') ? '' : 'Z'));
    if (isNaN(d)) return iso;
    const opts = withDate
      ? {timeZone: 'America/Chicago', month: 'short', day: 'numeric', hour: 'numeric', minute: '2-digit', hour12: true}
      : {timeZone: 'America/Chicago', hour: 'numeric', minute: '2-digit', hour12: true};
    return d.toLocaleString('en-US', opts).replace(',', '');
  } catch (e) { return iso; }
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
function showToast(msg, isErr=false) {
  els.toast.textContent = msg;
  els.toast.classList.toggle('toast-error', !!isErr);
  els.toast.classList.add('show');
  clearTimeout(els.toast._t);
  els.toast._t = setTimeout(() => { els.toast.classList.remove('show'); els.toast.classList.remove('toast-error'); }, isErr ? 5200 : 2200);
}
function showError(msg) { showToast('⚠ ' + (msg || 'Save failed — nothing was changed'), true); }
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
  const sl = s.toLowerCase();
  const cls = !status ? 'dark'
    : sl === 'active' ? 'green'
    : sl === 'pending' ? 'amber'
    : sl === 'revoked' || sl === 'suspended' ? 'red'
    : sl === 'inactive' || sl === 'withdrawn' || sl === 'discontinued' || sl === 'cancelled' ? 'dark'
    : 'blue';
  return badge(s, cls);
}
function usdotBadge(status) {
  if (!status) return '';
  const sl = String(status).toLowerCase();
  const cls = sl === 'active' ? 'green' : sl === 'pending' ? 'amber' : 'dark';
  return badge('USDOT ' + status, cls);
}
function outreachBadge(status) {
  if (!status) return '<span class="muted" style="font-size:11px">not in outreach</span>';
  const cls = status === 'positive' ? 'green' : status === 'do_not_contact' || status === 'not_interested' ? 'red' : status === 'queued' ? 'blue' : 'amber';
  return badge(prettyTag(status), cls);
}

function params() {
  const p = new URLSearchParams();
  if (!els.dateFrom.value && !els.dateTo.value) p.set('days', state.days);
  if (els.dateFrom.value) p.set('date_from', els.dateFrom.value);
  if (els.dateTo.value) p.set('date_to', els.dateTo.value);
  p.set('fleet_min', els.fleetMin.value || 1);
  p.set('fleet_max', els.fleetMax.value || 5);
  if (els.stateFilter.value) p.set('state', els.stateFilter.value);
  if (els.countryFilter.value) p.set('country', els.countryFilter.value);
  p.set('fit', els.fitFilter.value || 'all');
  p.set('contact', els.contactFilter.value || 'all');
  p.set('authority', els.authorityFilter.value || 'all');
  const usdotSel = $('usdotStatusFilter');
  if (usdotSel) { const v = Array.from(usdotSel.selectedOptions).map(o => o.value).join(','); if (v) p.set('usdot_status', v); }
  const authSel = $('authStatusFilter');
  if (authSel) { const v = Array.from(authSel.selectedOptions).map(o => o.value).join(','); if (v) p.set('auth_status', v); }
  const scd = $('statusChangedDays');
  if (scd && scd.value && parseInt(scd.value) > 0) p.set('status_changed_days', scd.value);
  p.set('source', els.sourceFilter.value || 'all');
  p.set('pipeline', els.pipelineFilter.value || 'all');
  p.set('freight', els.freightFilter.value || 'all');
  p.set('sort', els.sortFilter.value || 'newest');
  p.set('page', state.page);
  p.set('page_size', els.pageSize.value || state.pageSize);
  const q = els.searchInput.value.trim();
  if (q) p.set('q', q);
  return p;
}

function currentWorkspaceId() {
  try {
    var el = document.getElementById('wsSelect');
    var v = (el && el.value) ? String(el.value) : '';
    if (!v) {
      try { v = localStorage.getItem('wsContext') || ''; } catch (e2) {}
    }
    var m = String(v).match(/^w(\d+)/);
    if (m) return m[1];
  } catch (e) {}
  return '';
}

function currentCampaignId() {
  try {
    var el = document.getElementById('wsSelect');
    var v = (el && el.value) ? String(el.value) : '';
    if (!v) {
      try { v = localStorage.getItem('wsContext') || ''; } catch (e2) {}
    }
    var m = String(v).match(/:c(\d+)/);
    if (m) return m[1];
  } catch (e) {}
  return '';
}

async function fetchJson(url, options) {
  try {
    var wid = currentWorkspaceId();
    var method = (options && options.method) ? String(options.method).toUpperCase() : 'GET';
    if (wid && method === 'GET' && url.charAt(0) === '/' && url.indexOf('/api/') === 0 && url.indexOf('workspace=') === -1) {
      url += (url.indexOf('?') >= 0 ? '&' : '?') + 'workspace=' + wid;
    }
    var cid = (typeof currentCampaignId === 'function') ? currentCampaignId() : '';
    if (cid && method === 'GET' && url.charAt(0) === '/' && url.indexOf('/api/') === 0 && url.indexOf('campaign=') === -1) {
      url += (url.indexOf('?') >= 0 ? '&' : '?') + 'campaign=' + cid;
    }
  } catch (e) {}
  const res = await fetch(url, options);
  if (!res.ok) {
    let detail = `${res.status} ${res.statusText}`;
    try {
      var errBody = (await res.json()).detail;
      if (errBody) detail = typeof errBody === 'string' ? errBody
        : (errBody.detail || errBody.reason || '') + (errBody.gate && errBody.gate.blockers ? ': ' + errBody.gate.blockers.map(function(b) { return b.reason; }).join(', ') : '') || JSON.stringify(errBody);
    } catch {}
    throw new Error(detail);
  }
  return res.json();
}

async function loadStats() {
  try {
    const s = await fetchJson('/api/stats');
    const widNow = (typeof currentWorkspaceId === 'function') ? currentWorkspaceId() : '';
    const bigFleet = widNow && widNow !== '1';
    const cards = bigFleet ? [
      ['Large fleets indexed', fmtNum(s.fleet_15plus || 0), `15+ truck carriers · ${fmtNum(s.total_leads)} total in registry`],
      ['15+ truck fleets', fmtNum(s.fleet_15plus || 0), 'Cybersecurity target audience'],
      ['15+ with email', fmtNum(s.fleet_15plus_email || 0), 'Reachable by email today'],
      ['15+ with email', fmtNum(s.fleet_15plus_email || 0), 'Expanded audience'],
      ['Email + phone', fmtNum(s.email_phone), `${fmtNum(s.email_cell)} also have cell`],
      ['Active authority', fmtNum(s.active_authority), `${fmtNum(s.states)} states represented`],
    ] : [
      ['Carriers indexed', fmtNum(s.fleet_1_5), `single-truck carriers · ${fmtNum(s.total_leads)} total in registry`],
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
    <td class="row-select"><input class="lead-select" type="checkbox" data-dot="${esc(lead.dot_number)}" ${state.selectedDots.has(String(lead.dot_number)) ? 'checked' : ''} aria-label="Select lead" /></td>
    <td class="company-cell"><div class="company-name">${esc(company)}</div><div class="company-sub">${esc(sub || '—')}</div></td>
    <td class="mono"><div class="stack"><span>DOT ${esc(lead.dot_number)}</span><span class="muted">${esc(lead.docket_number || 'No MC')}</span></div></td>
    <td>${ageLabel(lead)}</td>
    <td class="nowrap"><strong>${esc(lead.power_units ?? '—')}</strong> PU<br><span class="muted">${esc(lead.total_drivers ?? '—')} drivers</span></td>
    <td>${contactHtml(lead)}</td>
    <td class="nowrap"><strong>${esc(lead.phy_state || '—')}</strong><br><span class="muted">${esc(lead.phy_city || '')}${lead.phy_country && lead.phy_country !== 'US' ? ' · ' + esc(lead.phy_country) : ''}</span></td>
    <td>${freightHtml(lead)}</td>
    <td>${authorityBadge(lead.authority_status)}${usdotBadge(lead.usdot_status)}<div class="muted" style="margin:5px 0;font-size:11px">${esc(lead.authority_grant_date || '')}</div>${outreachBadge(lead.outreach_status)}</td>
  </tr>`;
}

async function loadLeads() {
  if (state.loading) return;
  state.loading = true;
  els.leadsBody.innerHTML = '<tr><td colspan="9" class="empty">Loading leads…</td></tr>';
  try {
    const data = await fetchJson('/api/leads?' + params().toString());
    state.total = data.total;
    state.pages = data.pages;
    state.page = data.page;
    els.resultsCount.textContent = `${fmtNum(data.total)} matching leads`;
    if (!data.rows.length) {
      els.leadsBody.innerHTML = '<tr><td colspan="9" class="empty">No leads match these filters.</td></tr>';
    } else {
      els.leadsBody.innerHTML = data.rows.map(rowHtml).join('');
    }
    els.pageInfo.textContent = `Page ${data.page} of ${fmtNum(data.pages)}`;
    els.prevPage.disabled = data.page <= 1;
    els.nextPage.disabled = data.page >= data.pages;
    document.querySelectorAll('#leadsBody tr[data-dot]').forEach(tr => {
      tr.addEventListener('click', () => openDetail(tr.dataset.dot));
    });
    document.querySelectorAll('.lead-select').forEach(box => {
      box.addEventListener('click', ev => ev.stopPropagation());
      box.addEventListener('change', () => {
        if (box.checked) state.selectedDots.add(String(box.dataset.dot));
        else state.selectedDots.delete(String(box.dataset.dot));
        updateBulkBar();
      });
    });
    updateBulkBar();
  } catch (e) {
    els.leadsBody.innerHTML = `<tr><td colspan="9" class="empty">${esc(e.message)}</td></tr>`;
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
  loadOnboarding(dot);
  document.body.classList.add('drawer-open');
  const _bd = $('drawerBackdrop'); if (_bd) _bd.style.pointerEvents = '';
  els.detailContent.innerHTML = '<div class="empty">Loading lead detail…</div>';
  try {
    const lead = await fetchJson('/api/leads/' + encodeURIComponent(dot));
    const title = lead.legal_name || 'Unknown carrier';
    els.detailContent.innerHTML = `
      <h2 class="detail-title">${esc(title)}</h2>
      <div class="detail-sub">${esc(lead.dba_name && lead.dba_name !== title ? lead.dba_name : '')}</div>
      <div class="badge-row">${fitBadge(lead.fit_category)}${authorityBadge(lead.authority_status)}${usdotBadge(lead.usdot_status)}</div>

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
        ${kv('USDOT status', lead.usdot_status || '—')}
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

      ${(lead.status_history && lead.status_history.length) ? `<div class="detail-section"><h3>Status history</h3>
        ${lead.status_history.map(h => `<div class="activity-row"><span class="activity-time">${esc((h.changed_at || '').slice(0,10))}</span><span class="activity-notes">${esc(h.field === 'usdot_status' ? 'USDOT' : 'Authority')}: ${esc(h.old_value || '(blank)')} → <strong>${esc(h.new_value || '(blank)')}</strong></span></div>`).join('')}
      </div>` : ''}

      <div class="detail-section"><h3>Outreach</h3>
        <div class="outreach-form">
          <div><label class="filter-label">Stage</label><select id="detailStatus">${['queued','contacted','follow_up','interested','negotiating','positive','signed','active','not_interested','nurture','do_not_contact','closed'].map(s => `<option value="${s}" ${lead.outreach_status === s ? 'selected' : ''}>${esc(prettyTag(s))}</option>`).join('')}</select></div>
          <div><label class="filter-label">Campaign</label><input id="detailCampaign" value="${esc(lead.assigned_campaign || 'default')}" /></div>
          <div><label class="filter-label">Next follow-up</label><input id="detailFollowUp" type="date" value="${esc((lead.next_follow_up || '').slice(0,10))}" /></div>
          <div><label class="filter-label">Funnel</label><select id="detailSequence"><option value="">No funnel</option>${(crmMeta.sequences || []).map(s => `<option value="${s.id}" ${Number(lead.sequence_id) === Number(s.id) ? 'selected' : ''}>${esc(s.name)}</option>`).join('')}</select></div>
          <div class="wide"><label class="filter-label">Notes</label><textarea id="detailNotes" rows="4">${esc(lead.outreach_notes || '')}</textarea></div>
        </div>
        <div class="outreach-actions">
          <button id="saveOutreachBtn" class="button primary">Save outreach</button>
          <button id="queueLeadBtn" class="button secondary">Queue lead</button>
          <button id="logContactBtn" class="button secondary">Log contact</button>
          <button id="removeOutreachBtn" class="button ghost">Remove</button>
        </div>
        <div class="status-note">Current stage: ${lead.outreach_status ? esc(prettyTag(lead.outreach_status)) : 'not in outreach'}${lead.last_contacted_at ? ' · last contacted ' + esc(lead.last_contacted_at.slice(0,10)) : ''}</div>
      </div>

      <div class="detail-section"><h3>Message preview</h3>
        <label class="filter-label">Template</label>
        <select id="previewTemplate">${(crmMeta.templates || []).filter(t => t.active).map(t => `<option value="${t.id}">${esc(t.channel)} · ${esc(t.name)}</option>`).join('')}</select>
        <div id="templatePreview" class="template-preview">Choose a template to preview it with this lead.</div>
        <div class="form-actions"><button id="sendNowBtn" class="button primary">Send email now</button></div>
      </div>

      <div class="detail-section"><h3>Tags</h3>
        <div class="task-add"><input id="leadTagsInput" placeholder="vip, flatbed-only, call-back — comma separated" value="${esc((lead.tags || '').split(',').filter(Boolean).join(', '))}" /><button id="saveTagsBtn" class="button secondary">Save</button></div>
        <div class="ana-note">Tags let you segment the queue — filter by tag in the outreach queue.</div>
      </div>

      <div class="detail-section"><h3>Tasks &amp; reminders</h3>
        <div class="task-add"><input id="taskNote" placeholder="e.g. Call about flatbed availability" /><input id="taskDue" type="date" /><button id="drawerAddTaskBtn" class="button secondary">Add</button></div>
        <div id="leadTasks" class="task-list">Loading…</div>
      </div>

      <div class="detail-section"><h3>Timeline — every email, open, reply, event</h3><div id="outreachEvents" class="status-note">Loading…</div></div>
    `;
    document.querySelectorAll('[data-copy]').forEach(btn => btn.addEventListener('click', async (ev) => {
      ev.stopPropagation();
      await navigator.clipboard.writeText(btn.dataset.copy);
      showToast('Copied');
    }));
    wireDetailCrm(lead);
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
      state.days = Number(btn.dataset.days);
      els.dateFrom.value = '';
      els.dateTo.value = '';
      resetPageAndLoad();
    });
  });
  [els.stateFilter, els.countryFilter, els.fitFilter, els.contactFilter, els.authorityFilter, els.sourceFilter, els.pipelineFilter, els.freightFilter, els.sortFilter, els.fleetMin, els.fleetMax, els.dateFrom, els.dateTo, $('usdotStatusFilter'), $('authStatusFilter'), $('statusChangedDays')].filter(Boolean).forEach(el => {
    el.addEventListener('change', resetPageAndLoad);
  });
  els.searchInput.addEventListener('input', debounce(resetPageAndLoad, 400));
  els.pageSize.addEventListener('change', () => { state.pageSize = Number(els.pageSize.value); resetPageAndLoad(); });
  els.prevPage.addEventListener('click', () => { if (state.page > 1) { state.page--; loadLeads(); } });
  els.nextPage.addEventListener('click', () => { if (state.page < state.pages) { state.page++; loadLeads(); } });
  els.exportBtn.addEventListener('click', () => {
    const scope = els.exportScope.value || 'filtered';
    if (scope === 'selected' && !state.selectedDots.size) {
      showToast('Select at least one lead first');
      return;
    }
    const p = params();
    p.set('scope', scope);
    if (scope === 'page') {
      p.set('page', state.page);
      p.set('page_size', els.pageSize.value || state.pageSize);
    } else {
      p.delete('page'); p.delete('page_size');
    }
    if (scope === 'selected') p.set('dots', Array.from(state.selectedDots).join(','));
    window.location.href = '/api/export.csv?' + p.toString();
  });
  els.resetBtn.addEventListener('click', () => {
    state.days = 90; state.page = 1;
    document.querySelectorAll('#monthsSegment button').forEach(b => b.classList.toggle('active', b.dataset.days === '90'));
    els.dateFrom.value = ''; els.dateTo.value = '';
    els.fleetMin.value = 1; els.fleetMax.value = 5; els.stateFilter.value = ''; els.countryFilter.value = 'US'; els.fitFilter.value = 'target';
    els.contactFilter.value = 'email_phone'; els.authorityFilter.value = 'active'; els.sourceFilter.value = 'all'; els.pipelineFilter.value = 'all'; els.freightFilter.value = 'all';
    els.sortFilter.value = 'newest'; els.searchInput.value = ''; els.pageSize.value = '50';
    loadLeads();
  });
  els.refreshBtn.addEventListener('click', startRefresh);
  els.selectPage.addEventListener('click', ev => ev.stopPropagation());
  els.selectPage.addEventListener('change', () => {
    document.querySelectorAll('.lead-select').forEach(box => {
      box.checked = els.selectPage.checked;
      if (box.checked) state.selectedDots.add(String(box.dataset.dot));
      else state.selectedDots.delete(String(box.dataset.dot));
    });
    updateBulkBar();
  });
  els.queueSelectedBtn.addEventListener('click', queueSelectedLeads);
  els.sendSelectedBtn.addEventListener('click', sendSelectedNow);
  els.drawerClose.addEventListener('click', closeDrawer);
  els.drawerBackdrop.addEventListener('click', closeDrawer);
  document.addEventListener('keydown', (e) => { if (e.key === 'Escape') closeDrawer(); });
}
function closeDrawer() {
  document.body.classList.remove('drawer-open');
  const bd = $('drawerBackdrop');
  if (bd) { bd.style.pointerEvents = 'none'; bd.style.opacity = ''; }
}
window.addEventListener('hashchange', () => closeDrawer());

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
  } catch (e) { showError(e.message); }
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

async function postJson(url, payload) {
  return fetchJson(url, {
    method: 'POST',
    headers: {'Content-Type': 'application/json'},
    body: JSON.stringify(payload),
  });
}

async function ensureCrmMeta(force=false) {
  if (force) crmMetaPromise = null;
  if (!crmMetaPromise) {
    crmMetaPromise = fetchJson('/api/outreach/meta').then(meta => {
      meta.templates = (meta.templates || []).filter(t => t.active);
      meta.sequences = (meta.sequences || []).filter(s => s.active);
      crmMeta = meta;
      updateQueueCount();
      return meta;
    }).catch(e => {
      crmMetaPromise = null;
      throw e;
    });
  }
  return crmMetaPromise;
}
function updateQueueCount() {
  const total = Object.values(crmMeta.counts || {}).reduce((a,b) => a + Number(b || 0), 0);
  setTabCount('outreachView', total || 0);
  const current = els.bulkSequence.value;
  const activeSequences = (crmMeta.sequences || []).filter(s => s.active);
  els.bulkSequence.innerHTML = '<option value="">No funnel</option>' + activeSequences.map(s => `<option value="${s.id}">${esc(s.name)}</option>`).join('');
  els.bulkSequence.value = current || activeSequences[0]?.id || '';
  const currentTemplate = els.bulkTemplate.value;
  const emailTemplates = (crmMeta.templates || []).filter(t => t.active && t.channel === 'email');
  els.bulkTemplate.innerHTML = emailTemplates.map(t => `<option value="${t.id}">${esc(t.name)}</option>`).join('');
  els.bulkTemplate.value = currentTemplate || emailTemplates[0]?.id || '';
}

function updateBulkBar() {
  const count = state.selectedDots.size;
  els.selectedCount.textContent = `${fmtNum(count)} selected`;
  els.bulkBar.classList.toggle('hidden', count === 0);
  if (els.selectPage) {
    const boxes = Array.from(document.querySelectorAll('.lead-select'));
    els.selectPage.checked = boxes.length > 0 && boxes.every(box => box.checked);
  }
}

async function sendSelectedNow() {
  const dots = Array.from(state.selectedDots);
  if (!dots.length) return;
  if (!els.bulkTemplate.value) {
    showToast('Choose an email template first');
    return;
  }
  if (!window.confirm(`Queue ${dots.length} selected lead(s) for staggered sending every 1–5 minutes?`)) return;
  els.sendSelectedBtn.disabled = true;
  try {
    const result = await postJson('/api/ses/send-now', {
      dot_numbers: dots,
      template_id: Number(els.bulkTemplate.value),
      dry_run: false,
      stagger: true,
    });
    showToast(`${result.queued || 0} queued for staggered sending, ${result.skipped || 0} skipped`);
    state.selectedDots.clear();
    await Promise.all([ensureCrmMeta(true), loadLeads(), loadOutreachQueue()]);
  } catch (e) {
    showToast(e.message);
  } finally {
    els.sendSelectedBtn.disabled = false;
    updateBulkBar();
  }
}

async function queueSelectedLeads() {
  const dots = Array.from(state.selectedDots);
  if (!dots.length) return;
  els.queueSelectedBtn.disabled = true;
  try {
    await postJson('/api/outreach/bulk', {
      dot_numbers: dots,
      status: 'queued',
      assigned_campaign: els.bulkCampaign.value || 'default',
      sequence_id: els.bulkSequence.value ? Number(els.bulkSequence.value) : null,
      event_type: 'bulk_queued',
    });
    showToast(`${fmtNum(dots.length)} leads queued`);
    state.selectedDots.clear();
    await ensureCrmMeta(true);
    await Promise.all([loadLeads(), loadOutreachQueue()]);
  } catch (e) {
    showToast(e.message);
  } finally {
    els.queueSelectedBtn.disabled = false;
  }
}

function detailPayload(existing={}) {
  return {
    status: $('detailStatus')?.value || 'queued',
    assigned_campaign: $('detailCampaign')?.value || 'default',
    next_follow_up: $('detailFollowUp')?.value || null,
    sequence_id: $('detailSequence')?.value ? Number($('detailSequence').value) : null,
    notes: $('detailNotes')?.value || '',
    ...existing,
  };
}

async function loadTemplatePreview(dot, templateId) {
  const box = $('templatePreview');
  if (!box || !templateId) return;
  box.textContent = 'Loading preview…';
  try {
    const p = await fetchJson(`/api/outreach/preview?template_id=${encodeURIComponent(templateId)}&dot_number=${encodeURIComponent(dot)}`);
    box.textContent = (p.subject ? `Subject: ${p.subject}\n\n` : '') + p.body;
  } catch (e) {
    box.textContent = e.message;
  }
}

async function loadOutreachEvents(dot) {
  const box = $('outreachEvents');
  if (!box) return;
  try {
    const data = await fetchJson('/api/outreach/timeline/' + encodeURIComponent(dot));
    if (!data.rows.length) {
      box.textContent = 'No activity yet.';
      return;
    }
    box.innerHTML = data.rows.map(ev => {
      let icon = '&#128203;', extra = '';
      if (ev.kind === 'email_sent') {
        icon = '&#9993;';
        if (ev.replied) extra = ' <span class="tl-good">replied</span>';
        else if (ev.opened) extra = ` <span class="tl-open">${esc(ev.detail)}</span>`;
        else if (ev.bounced) extra = ' <span class="tl-bad">bounced</span>';
      } else if (ev.kind === 'reply') {
        icon = '&#128172;';
        if (ev.classification === 'positive') extra = ' <span class="tl-good">positive</span>';
        else if (ev.classification) extra = ` <span class="tl-bad">${esc(ev.classification)}</span>`;
      }
      const expandable = ev.kind === 'email_sent' && ev.message_id;
      return `<div class="tl-row${expandable ? ' tl-expandable' : ''}"${expandable ? ` data-mid="${ev.message_id}"` : ''}><span class="tl-icon">${icon}</span><div><strong>${esc(ev.title)}</strong>${extra}${expandable ? ' <span class="tl-view">view email</span>' : ''}<br><span class="muted">${esc(fmtCT(ev.ts, true) + ' CT')}${ev.detail && ev.kind !== 'email_sent' ? ' · ' + esc(ev.detail) : ''}</span><div class="tl-body hidden"></div></div></div>`;
    }).join('');
    box.querySelectorAll('.tl-expandable').forEach(row => row.addEventListener('click', async () => {
      const body = row.querySelector('.tl-body');
      if (!body) return;
      if (!body.classList.contains('hidden')) { body.classList.add('hidden'); return; }
      if (!body.dataset.loaded) {
        body.textContent = 'Loading…';
        try {
          const msg = await fetchJson('/api/ses/messages/' + row.dataset.mid + '/body');
          body.textContent = msg.body_text || '(no body stored)';
          body.dataset.loaded = '1';
        } catch (e) { body.textContent = 'Could not load email.'; }
      }
      body.classList.remove('hidden');
    }));
  } catch {
    box.textContent = 'No activity yet.';
  }
}

async function loadLeadTasks(dot) {
  const box = $('leadTasks');
  if (!box) return;
  try {
    const data = await fetchJson('/api/outreach/tasks?dot_number=' + encodeURIComponent(dot) + '&open_only=false');
    const rows = data.rows || [];
    if (!rows.length) {
      box.innerHTML = '<span class="muted">No tasks yet — add one above.</span>';
      return;
    }
    const today = new Date().toISOString().slice(0, 10);
    box.innerHTML = rows.map(t => {
      const overdue = !t.done && t.due_date && t.due_date <= today;
      return `<div class="task-row${t.done ? ' task-done' : ''}">
        ${t.done ? '<span class="muted">&#10003;</span>' : `<button class="task-check" data-id="${t.id}" title="Mark done">&#9744;</button>`}
        <span class="task-note">${esc(t.note)}</span>
        <span class="task-due${overdue ? ' task-overdue' : ''}">${esc(t.due_date || 'no date')}${overdue ? ' — due!' : ''}</span>
      </div>`;
    }).join('');
    box.querySelectorAll('.task-check').forEach(btn => btn.addEventListener('click', async () => {
      try {
        await postJson('/api/outreach/tasks/' + btn.dataset.id + '/done', {});
        loadLeadTasks(dot);
      } catch (e) { showError(e.message); }
    }));
  } catch {
    box.textContent = '';
  }
}


async function captureSignedDetails(dot, lead) {
  const trucks = prompt('How many trucks is ' + (lead.legal_name || 'this carrier') + ' signing with?', '1');
  if (trucks === null) return;
  const gross = prompt('Expected weekly gross per truck (USD, optional — enter to skip)?', '');
  const start = new Date().toISOString().slice(0, 10);
  try {
    await postJson('/api/outreach/signed-carriers', {
      dot_number: dot,
      company_name: lead.legal_name || '',
      trucks: parseInt(trucks) || 1,
      weekly_gross: (parseFloat(gross) || 0) * (parseInt(trucks) || 1),
      start_date: start,
    });
    showToast('Signed carrier recorded — congrats!');
  } catch (e) { showError(e.message); }
}


function rewireClick(id, fn) {
  const el = $(id);
  if (el) el.onclick = fn;
}
function rewireChange(id, fn) {
  const el = $(id);
  if (el) el.onchange = fn;
}

function wireDetailCrm(lead) {
  const dot = lead.dot_number;
  rewireClick('saveTagsBtn', async () => {
    const raw = ($('leadTagsInput')?.value || '').split(',').map(t => t.trim()).filter(Boolean);
    try {
      await postJson('/api/outreach/leads/' + dot + '/tags', {tags: raw});
      lead.tags = raw.join(',');
      showToast('Tags saved');
    } catch (e) { showError(e.message); }
  });
  const save = async (extra={}, message='Outreach saved') => {
    try {
      await postJson('/api/outreach/leads/' + encodeURIComponent(dot), detailPayload(extra));
      showToast(message);
      if ((extra.status || '') === 'signed') captureSignedDetails(dot, lead);
      await Promise.all([ensureCrmMeta(true), loadOutreachEvents(dot)]);
      loadOutreachQueue();
      loadLeads();
    } catch (e) { showError(e.message); }
  };
  rewireClick('saveOutreachBtn', () => save());
  rewireClick('queueLeadBtn', () => save({status: 'queued', event_type: 'queued'}, 'Lead queued'));
  rewireClick('logContactBtn', () => save({status: 'contacted', last_contacted_at: new Date().toISOString(), event_type: 'contact_logged', channel: 'email'}, 'Contact logged'));
  rewireClick('sendNowBtn', async () => {
    const templateId = $('previewTemplate')?.value;
    if (!templateId) return showToast('Choose a template first');
    if (!window.confirm('Send this email now through the selected provider?')) return;
    $('sendNowBtn').disabled = true;
    try {
      const result = await postJson('/api/ses/send-now', {dot_numbers: [dot], template_id: Number(templateId), dry_run: false});
      const item = (result.items || [])[0] || {};
      showToast(item.status === 'sent' ? 'Email sent' : (item.reason || item.error || item.status || 'Not sent'));
      await Promise.all([ensureCrmMeta(true), loadOutreachEvents(dot)]);
      loadOutreachQueue();
      loadLeads();
    } catch (e) { showError(e.message); }
    finally { $('sendNowBtn').disabled = false; }
  });
  rewireClick('removeOutreachBtn', async () => {
    if (!window.confirm('Remove this lead from outreach? Notes and status will be deleted.')) return;
    try {
      await fetchJson('/api/outreach/leads/' + encodeURIComponent(dot), {method: 'DELETE'});
      showToast('Removed from outreach');
      closeDrawer();
      await ensureCrmMeta(true);
      loadOutreachQueue();
      loadLeads();
    } catch (e) { showError(e.message); }
  });
  const templateSelect = $('previewTemplate');
  rewireChange('previewTemplate', () => loadTemplatePreview(dot, templateSelect.value));
  if (templateSelect?.value) loadTemplatePreview(dot, templateSelect.value);
  rewireClick('drawerAddTaskBtn', async (ev) => {
    const note = ($('taskNote')?.value || '').trim();
    if (!note) return showToast('Write the task first');
    const btn = $('drawerAddTaskBtn');
    if (btn._busy) return;
    btn._busy = true;
    try {
      await postJson('/api/outreach/tasks', {dot_number: dot, note, due_date: $('taskDue')?.value || '', workspace_id: currentWorkspaceId() ? Number(currentWorkspaceId()) : 1});
      $('taskNote').value = '';
      showToast('Task added');
      loadLeadTasks(dot);
    } catch (e) { showError(e.message); }
    finally { btn._busy = false; }
  });
  loadOutreachEvents(dot);
  loadLeadTasks(dot);
}

function outreachRowHtml(row) {
  const company = row.legal_name || `DOT ${row.dot_number}`;
  const sc = Number(row.score || 0) || Number(row.engagement_score || 0);
  const scorePill = sc >= 60 ? `<span class="score-pill score-hot" title="Hot — high engagement">● ${sc}</span>` : sc >= 25 ? `<span class="score-pill score-warm" title="Warm — some engagement">● ${sc}</span>` : sc > 0 ? `<span class="score-pill score-cold" title="Low engagement so far">● ${sc}</span>` : '<span class="muted">—</span>';
  const engSub = (row.eng_opens || row.eng_replies) ? `<div class="company-sub">${row.eng_opens || 0} opens · ${row.eng_replies || 0} replies</div>` : '';
  return `<tr data-dot="${esc(row.dot_number)}">
    <td class="bulk-check-cell"><input type="checkbox" class="bulk-check" data-dot="${esc(row.dot_number)}"></td>
    <td class="company-cell"><div class="company-name">${esc(company)}</div><div class="company-sub">${esc(row.company_officer || row.dot_number || '')}</div></td>
    <td>${outreachBadge(row.status)}</td>
    <td>${scorePill}${engSub}</td>
    <td>${contactHtml(row)}</td>
    <td class="nowrap"><strong>${esc((row.next_follow_up || '').slice(0,10) || '—')}</strong><br><span class="muted">${esc((row.last_contacted_at || '').slice(0,10) || '')}</span></td>
    <td>${esc(row.assigned_campaign || 'default')}</td>
    <td><span class="muted">${esc((row.notes || '').slice(0,140))}</span></td>
  </tr>`;
}


function updateQueueBulkBar() {
  const checked = [...document.querySelectorAll('#outreachBody .bulk-check:checked')];
  const bar = $('queueBulkBar');
  if (!bar) return;
  if (!checked.length) { bar.classList.add('hidden'); return; }
  bar.classList.remove('hidden');
  const cnt = $('queueBulkCount');
  if (cnt) cnt.textContent = checked.length + ' selected';
}
async function bulkApply(action) {
  const dots = [...document.querySelectorAll('#outreachBody .bulk-check:checked')].map(c => c.dataset.dot);
  if (!dots.length) return;
  const labels = {contacted: 'contacted', not_interested: 'not interested', do_not_contact: 'do not contact', nurture: 'nurture'};
  if (!confirm(`Mark ${dots.length} leads as ${labels[action] || action}?`)) return;
  try {
    await postJson('/api/outreach/bulk-status', {dot_numbers: dots, status: action});
    showToast('Updated ' + dots.length + ' leads');
    loadOutreachQueue().catch(() => {});
  } catch (e) { showError(e.message); }
}

async function loadOutreachQueue() {
  if (!els.outreachBody) return;
  els.outreachBody.innerHTML = '<tr><td colspan="8" class="empty">Loading outreach queue…</td></tr>';
  try {
    const p = new URLSearchParams({status: els.queueStatus.value || 'all', page_size: '500'});
    if ($('queueSort') && $('queueSort').value) p.set('sort', $('queueSort').value);
    if ($('tagFilter') && $('tagFilter').value) p.set('tag', $('tagFilter').value);
    if (els.queueSearch.value.trim()) p.set('q', els.queueSearch.value.trim());
    const data = await fetchJson('/api/outreach/leads?' + p.toString());
    els.outreachBody.innerHTML = data.rows.length ? data.rows.map(outreachRowHtml).join('') : '<tr><td colspan="8" class="empty">No leads in this outreach stage.</td></tr>';
    document.querySelectorAll('#outreachBody tr[data-dot]').forEach(tr => tr.addEventListener('click', ev => {
      if (ev.target.classList && ev.target.classList.contains('bulk-check')) return;
      openDetail(tr.dataset.dot);
    }));
    document.querySelectorAll('#outreachBody .bulk-check').forEach(cb => cb.addEventListener('change', updateQueueBulkBar));
  } catch (e) {
    els.outreachBody.innerHTML = `<tr><td colspan="8" class="empty">${esc(e.message)}</td></tr>`;
  }
}

let templateStatsCache = {};
async function refreshTemplateStats() {
  try {
    const ap = ($('anaPeriod') && $('anaPeriod').value) || 'all';
    const data = await fetchJson('/api/ses/analytics?period=' + encodeURIComponent(ap));
    templateStatsCache = {};
    (data.per_template || []).forEach(r => { if (r.template_id) templateStatsCache[r.template_id] = r; });
  } catch (e) { /* non-fatal */ }
}
function renderTemplateList(selectedId=null) {
  const templates = crmMeta.templates || [];
  els.templateList.innerHTML = templates.map(t => {
    const st = templateStatsCache[t.id];
    const statLine = st && st.sent >= 5 ? `<div class="item-stats">${st.sent} sent · ${st.open_rate ?? 0}% opens · ${st.reply_rate ?? 0}% replies</div>` : '';
    return `<div class="item-row ${Number(selectedId) === Number(t.id) ? 'active' : ''}" data-template-id="${t.id}"><div class="item-title">${esc(t.name)}</div><div class="item-sub">${esc(t.channel)} · ${esc(t.subject || 'no subject')}</div>${statLine}</div>`;
  }).join('') || '<div class="empty">No templates yet.</div>';
  document.querySelectorAll('[data-template-id]').forEach(row => row.addEventListener('click', () => {
    const t = templates.find(x => Number(x.id) === Number(row.dataset.templateId));
    if (t) _guardedTemplateAction(() => selectTemplate(t));
  }));
  if (!selectedId && templates.length && !els.templateId.value) selectTemplate(templates[0]);
  wireAbCompare();
}
// ── A/B head-to-head comparison (P24 surface — consumes /api/ses/ab-test) ──
async function renderAbCompare() {
  const panel = $('abComparePanel');
  if (!panel) return;
  const templates = (crmMeta.templates || []).filter(t => t.channel === 'email');
  if (templates.length < 2) {
    panel.innerHTML = '<div class="empty">Need at least two email templates to compare.</div>';
    return;
  }
  const opts = templates.map(t => `<option value="${t.id}">${esc(t.name)}</option>`).join('');
  panel.innerHTML = `<div style="display:flex;gap:8px;flex-wrap:wrap;align-items:center">
    <select id="abSelA" aria-label="Variant A">${opts}</select>
    <span class="muted">vs</span>
    <select id="abSelB" aria-label="Variant B">${opts}</select>
    <button id="abRunBtn" class="button secondary" type="button">Compare</button>
    <span id="abStatus" class="muted" style="font-size:12px"></span></div>
    <div id="abResult" style="margin-top:8px"></div>`;
  if (templates[1]) $('abSelB').value = String(templates[1].id);
  $('abRunBtn').onclick = async () => {
    const a = Number($('abSelA').value), b = Number($('abSelB').value);
    if (a === b) { $('abStatus').textContent = 'pick two different templates'; return; }
    $('abStatus').textContent = 'comparing…';
    try {
      const r = await fetchJson(`/api/ses/ab-test?a=${a}&b=${b}`);
      const name = (id) => esc((templates.find(t => Number(t.id) === id) || {}).name || id);
      const VERDICTS = { a_wins: ['A wins', '#34d399'], b_wins: ['B wins', '#34d399'], inconclusive: ['inconclusive — keep gathering data', '#fbbf24'], insufficient_data: ['insufficient data (need 10+ sends each)', '#94a3b8'] };
      const [vt, vc] = VERDICTS[r.verdict] || [r.verdict, '#94a3b8'];
      const prob = r.prob_b_beats_a != null ? ` · P(B beats A) = ${(r.prob_b_beats_a * 100).toFixed(1)}%` : '';
      const row = (label, val, color) => `<div style="display:flex;justify-content:space-between;gap:12px;padding:3px 0;font-size:13px;flex-wrap:wrap"><span class="muted">${label}</span><strong${color ? ` style="color:${color}"` : ''}>${val}</strong></div>`;
      $('abResult').innerHTML = `<div style="margin-top:6px">
        ${row('A — ' + name(r.a.template_id), `${r.a.sent} sent · ${r.a.replies} replies · ${r.a.rate}%`)}
        ${row('B — ' + name(r.b.template_id), `${r.b.sent} sent · ${r.b.replies} replies · ${r.b.rate}%`)}
        ${row('verdict', vt + prob, vc)}</div>`;
      $('abStatus').textContent = '';
    } catch (e) { $('abStatus').textContent = 'compare failed: ' + (e && e.message ? e.message : e); }
  };
}
function wireAbCompare() {
  const btn = $('abCompareBtn');
  if (!btn || btn._wired) return;
  btn._wired = true;
  btn.onclick = () => {
    const panel = $('abComparePanel');
    if (!panel) return;
    const open = panel.style.display !== 'none';
    panel.style.display = open ? 'none' : 'block';
    if (!open) renderAbCompare();
  };
}

let _templateGuard = null;
let _templateCleanSnapshot = '';
function _templateEditorSnapshot() {
  return [els.templateId.value, els.templateChannel.value, els.templateName.value, els.templateSubject.value, els.templateBody.value].join('');
}
function _markTemplateClean() { _templateCleanSnapshot = _templateEditorSnapshot(); }
function _templateEditorDirty() {
  if (!$('templatesView') || $('templatesView').classList.contains('hidden')) return false;
  return _templateEditorSnapshot() !== _templateCleanSnapshot;
}
function _getTemplateGuard() {
  if (_templateGuard || typeof createUnsavedGuard !== 'function') return _templateGuard;
  _templateGuard = createUnsavedGuard({
    isDirty: _templateEditorDirty,
    beforeUnloadEnabled: true,
    message: 'You have unsaved template changes. Leave anyway?',
  });
  return _templateGuard;
}
function _guardedTemplateAction(action) {
  const g = _getTemplateGuard();
  if (g && _templateEditorDirty()) {
    g.requestNavigation(() => { _markTemplateClean(); action(); });
    return;
  }
  action();
}

function selectTemplate(t) {
  setTimeout(runSpamCheck, 50);
  els.templateId.value = t.id;
  els.templateChannel.value = t.channel;
  els.templateName.value = t.name;
  els.templateSubject.value = t.subject || '';
  els.templateBody.value = t.body || '';
  renderTemplateList(t.id);
  renderDesignBlocks();
  loadVersionHistory(t.id);
  _markTemplateClean();
}
async function loadVersionHistory(templateId) {
  const mount = document.getElementById('versionHistory');
  const preview = document.getElementById('versionPreview');
  if (!mount || typeof renderVersionHistory !== 'function') return;
  if (preview) { preview.style.display = 'none'; preview.textContent = ''; }
  if (!templateId) { mount.textContent = ''; return; }
  try {
    const data = await fetchJson('/api/templates/' + templateId + '/versions');
    const list = (data && data.versions) || [];
    const detailed = await Promise.all(list.map(async v => {
      try {
        const full = await fetchJson('/api/templates/' + templateId + '/versions/' + v.version);
        const row = full && (full.version_row || full);
        return Object.assign({}, v, { body: (row && row.body) != null ? row.body : null });
      } catch (e) { return v; }
    }));
    // backend snapshots copy the template's own active flag into every version row,
    // which makes superseded versions badge as "Active" (testing-agent finding). Currency
    // is a positional fact: only the highest version may show the badge, relabeled honestly.
    const maxV = detailed.reduce((m, v) => Math.max(m, Number(v.version) || 0), 0);
    detailed.forEach(v => {
      v.active = (Number(v.version) === maxV) && !!v.active;
    });
    renderVersionHistory(mount, {
      versions: detailed,
      on_preview: (item) => {
        if (!preview) return;
        preview.style.display = 'block';
        preview.textContent = 'Version ' + item.version + ' (read-only preview)' + String.fromCharCode(10) + (item.body != null ? item.body : '(body unavailable)');
      },
    });
  } catch (e) { mount.textContent = ''; }
}
function newTemplate() {
  els.templateId.value = '';
  els.templateChannel.value = 'email';
  els.templateName.value = '';
  els.templateSubject.value = '';
  els.templateBody.value = '';
  renderTemplateList(-1);
  renderDesignBlocks();
  loadVersionHistory('');
  _markTemplateClean();
}
async function deleteTemplate() {
  const id = els.templateId.value;
  if (!id) { alert('Select a template first'); return; }
  if (!confirm('Delete this template? It disappears from all dropdowns; past send history is kept.')) return;
  await fetchJson('/api/templates/' + id, {method: 'DELETE'});
  els.templateId.value = '';
  await ensureCrmMeta(true);
  renderTemplateList();
  _markTemplateClean();
}
async function deleteSequence() {
  const id = els.sequenceId.value;
  if (!id) { alert('Select a funnel first'); return; }
  if (!confirm('Delete this funnel? Leads already in it stop advancing; past history is kept.')) return;
  await fetchJson('/api/sequences/' + id, {method: 'DELETE'});
  els.sequenceId.value = '';
  await ensureCrmMeta(true);
  renderSequenceList();
}
const SPAM_PHRASES = ['free','guarantee','no obligation','act now','limited time','click here','risk-free','100%','urgent','offer expires','cash bonus','winner','congratulations','no cost','buy now','cheapest','best price','money back','sign up free','amazing deal','once in a lifetime','not spam','this is not spam','no catch','winner','cheap','bargain','discount now'];
function spamLint(subject, body) {
  const text = ((subject || '') + '\n' + (body || '')).toLowerCase();
  const flags = [];
  let score = 100;
  const hits = SPAM_PHRASES.filter(p => text.includes(p));
  if (hits.length) { score -= hits.length * 8; flags.push('spam-trigger phrases: ' + hits.slice(0, 5).join(', ')); }
  const caps = ((subject || '') + ' ' + (body || '')).match(/\b[A-Z]{4,}\b/g) || [];
  const capsReal = caps.filter(w => !['USDOT','FMCSA','MC','IFTA','ELD','USA','CDL'].includes(w));
  if (capsReal.length > 1) { score -= 10; flags.push('ALL-CAPS words (' + capsReal.slice(0, 3).join(', ') + ') — filters read this as shouting'); }
  const excl = (text.match(/!/g) || []).length;
  if (excl > 2) { score -= 8; flags.push(excl + ' exclamation marks — keep at most 1-2'); }
  if ((subject || '').includes('!')) { score -= 6; flags.push('exclamation in subject line'); }
  const links = (body || '').match(/https?:\/\//g) || [];
  if (links.length > 2) { score -= 10; flags.push(links.length + ' links — more than 2 hurts placement'); }
  const emoji = ((body || '').match(/[\u{1F300}-\u{1FAFF}\u{2600}-\u{27BF}]/gu) || []).length;
  if (emoji > 2) { score -= 6; flags.push(emoji + ' emojis — consumer-style formatting triggers bulk filters'); }
  if ((subject || '').length > 65) { score -= 4; flags.push('subject over 65 chars gets truncated on mobile'); }
  const words = (body || '').split(/\s+/).filter(Boolean).length;
  if (words > 250) { score -= 5; flags.push(words + ' words — cold emails over ~150 words underperform'); }
  if (/\bdear\b/i.test(body || '')) { score -= 4; flags.push('"Dear" openings pattern-match formal spam'); }
  return { score: Math.max(0, score), flags };
}
function renderSpamLint() {
  const host = $('spamLintPanel');
  if (!host || !els.templateBody) return;
  const r = spamLint(els.templateSubject ? els.templateSubject.value : '', els.templateBody.value || '');
  const cls = r.score >= 85 ? 'lint-good' : r.score >= 65 ? 'lint-mid' : 'lint-bad';
  host.innerHTML = '<div class="lint-score ' + cls + '">' + r.score + '/100</div>' +
    (r.flags.length ? '<ul class="lint-flags">' + r.flags.map(f => '<li>' + esc(f) + '</li>').join('') + '</ul>' : '<div class="lint-clean">no spam-risk patterns detected</div>');
  host.style.display = '';
}

async function saveTemplate() {
  try {
    const saved = await postJson('/api/templates', {
      id: els.templateId.value ? Number(els.templateId.value) : undefined,
      channel: els.templateChannel.value,
      name: els.templateName.value,
      subject: els.templateSubject.value,
      body: els.templateBody.value,
      active: 1,
      workspace_id: currentWorkspaceId() ? Number(currentWorkspaceId()) : undefined,
    });
    await ensureCrmMeta(true);
    if (!els.templateId.value && saved && saved.id) {
      els.templateId.value = String(saved.id);
    }
    renderTemplateList(els.templateId.value || null);
    renderSequenceList();
    _markTemplateClean();
    showToast('Template saved');
  } catch (e) { showError(e.message); }
}

function renderSequenceList(selectedId=null) {
  const sequences = crmMeta.sequences || [];
  els.sequenceList.innerHTML = sequences.map(s => {
    const enr = s.enrolled ? ` · <strong>${s.enrolled} active</strong>` : '';
    const perStep = (s.steps || []).map(st => { const c = (s.step_counts || {})[String(st.step_order)] || 0; return c ? `st${st.step_order}:${c}` : null; }).filter(Boolean).join(' ');
    return `<div class="item-row ${Number(selectedId) === Number(s.id) ? 'active' : ''}" data-sequence-id="${s.id}"><div class="item-title">${esc(s.name)}${s.active ? '' : ' <span class="muted">(off)</span>'}</div><div class="item-sub">${(s.steps || []).length} steps${enr} · ${esc((s.description || '').slice(0,60))}${perStep ? `<br><span class="badge blue" style="margin-top:3px">${perStep}</span>` : ''}</div></div>`;
  }).join('') || '<div class="empty">No funnels yet.</div>';
  document.querySelectorAll('[data-sequence-id]').forEach(row => row.addEventListener('click', () => {
    const s = sequences.find(x => Number(x.id) === Number(row.dataset.sequenceId));
    if (s) selectSequence(s);
  }));
  if (!selectedId && sequences.length && !els.sequenceId.value) selectSequence(sequences[0]);
}
function fillBranchSelects(currentId, positiveId, negativeId) {
  const sequences = crmMeta.sequences || [];
  const options = (selected) => '<option value="">— stop, no sub-funnel —</option>' + sequences
    .filter(sq => Number(sq.id) !== Number(currentId))
    .map(sq => `<option value="${sq.id}" ${Number(selected) === Number(sq.id) ? 'selected' : ''}>${esc(sq.name)}</option>`).join('');
  if (els.seqPositiveBranch) els.seqPositiveBranch.innerHTML = options(positiveId);
  if (els.seqNegativeBranch) els.seqNegativeBranch.innerHTML = options(negativeId);
}

function emailTemplateOptions(selectedId, blankLabel) {
  const templates = (crmMeta.templates || []).filter(t => t.active);
  const blank = blankLabel ? `<option value="">${esc(blankLabel)}</option>` : '';
  return blank + templates.map(t => `<option value="${t.id}" ${Number(selectedId) === Number(t.id) ? 'selected' : ''}>${esc(t.name)}${t.channel !== 'email' ? ' (' + esc(t.channel) + ')' : ''}</option>`).join('');
}
function readStepsJson() {
  try { const parsed = JSON.parse(els.sequenceSteps.value || '[]'); return Array.isArray(parsed) ? parsed : []; }
  catch { return []; }
}
if (!window.__sqcToggleWired) {
  window.__sqcToggleWired = true;
  document.addEventListener('click', (ev) => {
    const btn = ev.target.closest && ev.target.closest('#canvasToggleBtn');
    if (!btn) return;
    const mount = $('sequenceCanvasMount');
    if (!mount) return;
    const open = mount.style.display !== 'none';
    mount.style.display = open ? 'none' : '';
    btn.setAttribute('aria-expanded', open ? 'false' : 'true');
    btn.textContent = open ? 'Show funnel canvas' : 'Hide funnel canvas';
    if (!open) renderSequenceCanvasPanel();
  });
  document.addEventListener('change', (ev) => {
    if (ev.target && (ev.target.id === 'seqPositiveBranch' || ev.target.id === 'seqNegativeBranch')) {
      const mount = $('sequenceCanvasMount');
      if (mount && mount.style.display !== 'none') renderSequenceCanvasPanel();
    }
  });
}
function renderStepRows() {
  if (!els.stepRows) return;
  const steps = readStepsJson();
  els.stepRows.innerHTML = steps.map((step, i) => `
    <div class="step-row" data-step-index="${i}">
      <span class="step-num">${i + 1}</span>
      <span class="step-wait">wait</span>
      <input type="number" class="step-delay" min="0" max="60" value="${Number(step.delay_days) || 0}" />
      <span class="step-wait">day${Number(step.delay_days) === 1 ? '' : 's'}, then send</span>
      <select class="step-template">${emailTemplateOptions(step.template_id)}</select>
      <select class="step-template-b" title="Optional B variant for A/B testing">${emailTemplateOptions(step.template_b_id, '— no B variant —')}</select>
      <button type="button" class="step-up" title="Move step up" aria-label="Move step ${i + 1} up" ${i === 0 ? 'disabled' : ''}>↑</button>
      <button type="button" class="step-down" title="Move step down" aria-label="Move step ${i + 1} down" ${i === steps.length - 1 ? 'disabled' : ''}>↓</button>
      <button type="button" class="step-remove" title="Remove step" aria-label="Remove step ${i + 1}">×</button>
    </div>`).join('') || '<div class="empty">No steps yet — click "+ Add step".</div>';
  els.stepRows.querySelectorAll('.step-row').forEach(row => {
    row.querySelectorAll('input,select').forEach(input => input.addEventListener('change', syncStepsFromRows));
    const moveStep = (delta) => {
      syncStepsFromRows();
      const steps = readStepsJson();
      const from = Number(row.dataset.stepIndex);
      const to = from + delta;
      if (to < 0 || to >= steps.length) return;
      const [moved] = steps.splice(from, 1);
      steps.splice(to, 0, moved);
      els.sequenceSteps.value = JSON.stringify(steps, null, 2);
      renderStepRows();
    };
    row.querySelector('.step-up').addEventListener('click', () => moveStep(-1));
    row.querySelector('.step-down').addEventListener('click', () => moveStep(1));
    row.querySelector('.step-remove').addEventListener('click', () => {
      const steps = readStepsJson();
      steps.splice(Number(row.dataset.stepIndex), 1);
      els.sequenceSteps.value = JSON.stringify(steps, null, 2);
      renderStepRows();
    });
  });
  renderStepPreviewPanel();
  renderSequenceCanvasPanel();
}
function renderSequenceCanvasPanel() {
  const mount = $('sequenceCanvasMount');
  if (!mount || typeof renderSequenceCanvas !== 'function') return;
  const steps = readStepsJson();
  const seqs = crmMeta.sequences || [];
  const posId = els.seqPositiveBranch && els.seqPositiveBranch.value ? Number(els.seqPositiveBranch.value) : null;
  const negId = els.seqNegativeBranch && els.seqNegativeBranch.value ? Number(els.seqNegativeBranch.value) : null;
  const seqName = (id) => { const s = seqs.find(x => Number(x.id) === Number(id)); return s ? s.name : null; };
  renderSequenceCanvas(mount, {
    steps,
    templates: crmMeta.templates || [],
    positiveName: posId ? seqName(posId) : null,
    negativeName: negId ? seqName(negId) : null,
    onSelectStep: (idx) => {
      if (!els.stepRows) return;
      els.stepRows.querySelectorAll('.step-row').forEach(r => r.classList.remove('sqc-step-highlight'));
      const row = els.stepRows.querySelector('.step-row[data-step-index="' + idx + '"]');
      if (row) {
        row.classList.add('sqc-step-highlight');
        row.scrollIntoView({ block: 'nearest', behavior: 'smooth' });
      }
    },
  });
}
const STEP_PREVIEW_SAMPLE = {
  company_name: 'North Star Freight Logistics LLC',
  officer_first_name: 'Dana',
  state: 'TX',
  sender_name: 'Alex',
  sender_postal_address: '123 Example Ave, Austin TX 78701',
  unsubscribe_url: 'https://preview.invalid/unsubscribe/sample',
};
function renderStepPreviewPanel() {
  const mount = $('stepPreviewMount');
  if (!mount || typeof renderStepPreview !== 'function') return;
  const steps = readStepsJson().map((step, i) => {
    const t = (crmMeta.templates || []).find(x => Number(x.id) === Number(step.template_id));
    return {
      name: (t && t.name) || ('Step ' + (i + 1)),
      delay_days: Number(step.delay_days) || 0,
      subject: (t && t.subject) || '',
      body: (t && t.body) || '',
    };
  });
  renderStepPreview(mount, { steps, sample_lead: STEP_PREVIEW_SAMPLE });
}
function syncStepsFromRows() {
  const existing = readStepsJson();
  const steps = [];
  els.stepRows.querySelectorAll('.step-row').forEach((row, i) => {
    const templateId = Number(row.querySelector('.step-template').value) || null;
    if (!templateId) return;
    const bVal = row.querySelector('.step-template-b').value;
    const template = (crmMeta.templates || []).find(t => Number(t.id) === templateId);
    const step = {
      delay_days: Number(row.querySelector('.step-delay').value) || 0,
      channel: (template && template.channel) || 'email',
      template_id: templateId,
      instructions: (existing[i] && existing[i].instructions) || '',
    };
    if (bVal) step.template_b_id = Number(bVal);
    steps.push(step);
  });
  els.sequenceSteps.value = JSON.stringify(steps, null, 2);
  renderStepPreviewPanel();
  renderSequenceCanvasPanel();
}
function addStepRow() {
  const steps = readStepsJson();
  const firstTemplate = ((crmMeta.templates || []).filter(t => t.active && t.channel === 'email')[0] || {}).id || null;
  steps.push({delay_days: steps.length ? 3 : 0, channel: 'email', template_id: firstTemplate, instructions: ''});
  els.sequenceSteps.value = JSON.stringify(steps, null, 2);
  renderStepRows();
}
function selectSequence(s) {
  els.sequenceId.value = s.id;
  els.sequenceName.value = s.name;
  els.sequenceDescription.value = s.description || '';
  els.sequenceSteps.value = JSON.stringify((s.steps || []).map(step => ({delay_days: step.delay_days, channel: step.channel, template_id: step.template_id, template_b_id: step.template_b_id || undefined, instructions: step.instructions || ''})), null, 2);
  renderStepRows();
  fillBranchSelects(s.id, s.positive_sequence_id, s.negative_sequence_id);
  renderSequenceList(s.id);
}
function newSequence() {
  const firstTemplate = (crmMeta.templates || [])[0]?.id || null;
  els.sequenceId.value = '';
  els.sequenceName.value = '';
  els.sequenceDescription.value = '';
  els.sequenceSteps.value = JSON.stringify([{delay_days: 0, channel: 'email', template_id: firstTemplate, instructions: ''}], null, 2);
  renderStepRows();
  fillBranchSelects(null, null, null);
  renderSequenceList(-1);
}
async function saveSequence() {
  try {
    let steps;
    try { steps = JSON.parse(els.sequenceSteps.value || '[]'); } catch { throw new Error('Steps JSON is invalid'); }
    if (!Array.isArray(steps)) throw new Error('Steps JSON must be an array');
    await postJson('/api/sequences', {
      id: els.sequenceId.value ? Number(els.sequenceId.value) : undefined,
      name: els.sequenceName.value,
      description: els.sequenceDescription.value,
      steps,
      active: 1,
      positive_sequence_id: els.seqPositiveBranch && els.seqPositiveBranch.value ? Number(els.seqPositiveBranch.value) : null,
      negative_sequence_id: els.seqNegativeBranch && els.seqNegativeBranch.value ? Number(els.seqNegativeBranch.value) : null,
    });
    await ensureCrmMeta(true);
    renderSequenceList();
    showToast('Funnel saved');
  } catch (e) { showError(e.message); }
}

let sesSettingsLoaded = false;

function fillSesSettings(settings) {
  if (sesSettingsLoaded) return;
  els.sesProvider.value = settings.provider || 'ses';
  els.sesRegion.value = settings.region || 'us-east-1';
  els.sesDailyLimit.value = settings.daily_limit || '20';
  els.sesSenderName.value = settings.sender_name || 'Stan';
  els.sesSenderEmail.value = settings.sender_email || '';
  els.sesSmtpUsername.value = settings.smtp_username || '';
  els.sesReplyTo.value = settings.reply_to || '';
  els.sesTestRecipient.value = settings.test_recipient || '';
  els.sesPostalAddress.value = settings.postal_address || '';
  els.sesWindowStart.value = settings.send_window_start || '08:00';
  els.sesWindowEnd.value = settings.send_window_end || '18:00';
  els.sesWeekdaysOnly.value = settings.send_weekdays_only || '1';
  if (els.sesPaused) els.sesPaused.value = settings.sending_paused || '0';
  if (els.sesHoldFirst) els.sesHoldFirst.value = settings.hold_first_touches || '0';
  if (els.sesHoldFup) els.sesHoldFup.value = settings.hold_followups || '0';
  if (els.sesSpintax) els.sesSpintax.value = settings.spintax_enabled || '1';
  if (els.sesAutoQueue) els.sesAutoQueue.value = settings.auto_queue_enabled || '0';
  if (els.sesAutoQueueDaily) els.sesAutoQueueDaily.value = settings.auto_queue_daily || '50';
  if (els.sesWebhookUrl) els.sesWebhookUrl.value = settings.webhook_url || '';
  sesSettingsLoaded = true;
}

function renderSesStatus(data) {
  const s = data.settings || {};
  const cards = [
    ['Provider', data.provider === 'google_workspace' ? 'Google Workspace SMTP' : 'AWS SES'],
    [data.provider === 'google_workspace' ? 'Google app password' : 'AWS credentials', (data.provider === 'google_workspace' ? s.google_credentials_configured : s.aws_credentials_configured) ? 'Configured' : 'Missing'],
    ['Ready to send', data.ready ? 'Yes' : 'Not yet'],
    ['Production access', data.checked ? (data.production_access ? 'Enabled' : 'Sandbox / missing') : 'Not checked'],
    ['Sender identity', data.checked ? (data.sender_identity_status || 'missing') : 'Not checked'],
    ['Event queue', s.sqs_queue_url ? 'Configured' : 'Missing'],
    ['Configuration set', s.configuration_set || 'Missing'],
  ];
  if (data.aws_error) cards.push(['AWS error', data.aws_error]);
  els.sesStatusCards.innerHTML = cards.map(([label, value]) => `<div class="ses-status-card"><strong>${esc(label)}</strong><span>${esc(value)}</span></div>`).join('');
}

async function loadSesStatus(check=false) {
  try {
    const data = await fetchJson('/api/ses/status' + (check ? '?check=1' : ''));
    fillSesSettings(data.settings || {});
    renderSesStatus(data);
    return data;
  } catch (e) {
    els.sesStatusCards.innerHTML = `<div class="ses-status-card"><strong>SES status</strong><span>${esc(e.message)}</span></div>`;
    throw e;
  }
}

function sesPayload() {
  return {
    provider: els.sesProvider.value || 'ses',
    region: els.sesRegion.value.trim() || 'us-east-1',
    daily_limit: els.sesDailyLimit.value || '20',
    sender_name: els.sesSenderName.value.trim(),
    sender_email: els.sesSenderEmail.value.trim(),
    smtp_username: els.sesSmtpUsername.value.trim(),
    reply_to: els.sesReplyTo.value.trim(),
    test_recipient: els.sesTestRecipient.value.trim(),
    postal_address: els.sesPostalAddress.value.trim(),
    send_window_start: els.sesWindowStart.value || '08:00',
    send_window_end: els.sesWindowEnd.value || '18:00',
    send_weekdays_only: els.sesWeekdaysOnly.value || '1',
    sending_paused: els.sesPaused ? els.sesPaused.value : '0',
    hold_first_touches: els.sesHoldFirst ? els.sesHoldFirst.value : '0',
    hold_followups: els.sesHoldFup ? els.sesHoldFup.value : '0',
    spintax_enabled: els.sesSpintax ? els.sesSpintax.value : '1',
    auto_queue_enabled: els.sesAutoQueue ? els.sesAutoQueue.value : '0',
    auto_queue_daily: els.sesAutoQueueDaily ? els.sesAutoQueueDaily.value : '50',
    webhook_url: els.sesWebhookUrl ? els.sesWebhookUrl.value.trim() : '',
  };
}

async function saveSesSettings() {
  const data = await postJson('/api/ses/settings', sesPayload());
  sesSettingsLoaded = false;
  fillSesSettings(data);
  showToast('SES settings saved');
}

async function sendSesTest() {
  els.sendSesTestBtn.disabled = true;
  try {
    await saveSesSettings();
    const result = await postJson('/api/ses/test', {recipient: els.sesTestRecipient.value.trim()});
    showToast(`Test sent to ${result.recipient}`);
    await loadSesMessages();
  } catch (e) { showError(e.message); }
  finally { els.sendSesTestBtn.disabled = false; }
}

async function runSesBatch(dryRun) {
  if (!dryRun && !window.confirm('Send real emails through the selected provider to due funnel leads?')) return;
  const btn = dryRun ? els.dryRunSesBtn : els.runSesBtn;
  btn.disabled = true;
  els.sesRunOutput.textContent = dryRun ? 'Previewing due sends…' : 'Sending due emails…';
  try {
    const result = await postJson('/api/ses/run', {dry_run: dryRun, limit: Number(els.sesRunLimit.value || 10)});
    const lines = [
      `${dryRun ? 'Preview' : 'Run'} complete: ${result.sent || 0} sent, ${result.failed || 0} failed, ${result.skipped || 0} skipped`,
      `Daily limit: ${result.daily_limit || '—'} · already sent today: ${result.already_sent_today || 0}`,
      '',
      ...(result.items || []).map(item => {
        if (item.status === 'would_send' || item.status === 'sent') {
          const dueTxt = item.due_date ? `due ${item.due_date}` : 'due today';
          const stepTxt = item.step_order != null ? `step ${item.step_order}/${item.total_steps || '?'}${item.sequence_name ? ' · ' + item.sequence_name : ''}` : '';
          return `${item.status} · ${item.company || 'DOT ' + item.dot_number} · ${item.recipient || ''} · ${dueTxt} · ${stepTxt}${item.template_name ? ' · ' + item.template_name : ''}`;
        }
        return `${item.status || ''} · DOT ${item.dot_number || ''} · ${item.recipient || item.reason || ''}${item.error ? ' · ' + item.error : ''}`;
      }),
    ];
    els.sesRunOutput.textContent = lines.join('\n');
    await Promise.all([ensureCrmMeta(true), loadOutreachQueue(), loadSesMessages()]);
  } catch (e) {
    els.sesRunOutput.textContent = e.message;
  } finally {
    btn.disabled = false;
  }
}

async function pollSesEvents() {
  els.pollSesBtn.disabled = true;
  try {
    const result = await postJson('/api/ses/poll-events', {max_batches: 3});
    els.sesRunOutput.textContent = `Bounce/complaint poll complete: ${result.processed || 0} events processed, ${result.suppressed || 0} leads suppressed${result.errors?.length ? '\nErrors: ' + result.errors.join('\n') : ''}`;
    await Promise.all([ensureCrmMeta(true), loadOutreachQueue()]);
  } catch (e) {
    els.sesRunOutput.textContent = e.message;
  } finally {
    els.pollSesBtn.disabled = false;
  }
}

function messageStatus(m) {
  if (m.status !== 'sent') return m.status;
  if (m.bounced_at) return 'bounced';
  if (m.replied_at) return 'replied';
  const sentAt = new Date(m.created_at);
  if ((Date.now() - sentAt.getTime()) > 24 * 3600 * 1000) return 'delivered';
  return 'sent';
}

async function loadSesMessages() {
  try {
    const data = await fetchJson('/api/ses/messages?limit=25');
    els.sesMessages.textContent = data.rows.length
      ? data.rows.map(m => `${fmtCT(m.created_at, true)} CT · ${messageStatus(m)} · DOT ${m.dot_number} · ${m.recipient}${m.sender_email ? ' · via ' + m.sender_email : ''} · ${m.open_count ? `opened ${m.open_count}x` : 'not opened'}${m.replied_at ? ' · REPLIED' : ''}${m.error ? ' · ' + m.error : ''}`).join('\n')
      : 'No sent messages yet.';
  } catch (e) {
    els.sesMessages.textContent = e.message;
  }
}

async function loadSenderAccounts() {
  try {
    const data = await fetchJson('/api/ses/sender-accounts');
    if (!data.accounts.length) {
      els.senderAccountsList.textContent = 'No sender accounts yet.';
      return;
    }
    els.senderAccountsList.innerHTML = data.accounts.map(a =>
      `<div class="sender-account-row">${esc(a.sender_email)} · ${esc(a.sender_name || '')} · ${(a.provider || 'smtp') === 'ses' ? 'SES' : 'SMTP'} · ${a.sent_today}/${a.effective_cap ?? a.daily_limit} today${a.warmup_enabled ? ' · warmup' : ''} · ${a.enabled ? 'active' : 'disabled'}${a.id > 1 ? ` <a href="#" class="sa-delete" data-id="${a.id}">remove</a>` : ''}</div>`
    ).join('\n');
    els.senderAccountsList.querySelectorAll('.sa-delete').forEach(link => link.addEventListener('click', async (ev) => {
      ev.preventDefault();
      if (!window.confirm('Remove this sender account?')) return;
      await fetch('/api/ses/sender-accounts/' + link.dataset.id, {method: 'DELETE'});
      await loadSenderAccounts();
    }));
  } catch (e) {
    els.senderAccountsList.textContent = e.message;
  }
}

async function addSenderAccount() {
  const isSes = els.saProvider && els.saProvider.value === 'ses';
  if (!els.saEmail.value.trim() || (!isSes && !els.saPassword.value.trim())) {
    showToast(isSes ? 'Sender email is required' : 'Sender email and app password are required');
    return;
  }
  els.addSenderAccountBtn.disabled = true;
  try {
    await postJson('/api/ses/sender-accounts', {
      label: els.saLabel.value.trim(),
      sender_email: els.saEmail.value.trim(),
      sender_name: els.saName.value.trim(),
      app_password: els.saPassword.value.trim(),
      daily_limit: Number(els.saDailyLimit.value || 40),
      warmup_enabled: els.saWarmup ? els.saWarmup.value === '1' : true,
      provider: els.saProvider ? els.saProvider.value : 'smtp',
      smtp_host: els.saSmtpHost ? els.saSmtpHost.value.trim() : '',
      smtp_port: els.saSmtpPort ? Number(els.saSmtpPort.value || 0) : 0,
      imap_host: els.saImapHost ? els.saImapHost.value.trim() : '',
      imap_port: els.saImapPort ? Number(els.saImapPort.value || 0) : 0,
    });
    els.saLabel.value = els.saEmail.value = els.saName.value = els.saPassword.value = '';
    if (els.saSmtpHost) els.saSmtpHost.value = els.saSmtpPort.value = els.saImapHost.value = els.saImapPort.value = '';
    showToast('Sender account added — rotation is active');
    await loadSenderAccounts();
  } catch (e) { showError(e.message); }
  finally { els.addSenderAccountBtn.disabled = false; }
}

async function loadProbeHistory(page) {
  const host = $('probeHistory');
  if (!host) return;
  const d = await fetchJson('/api/ses/placement-probes?page=' + page + '&page_size=25');
  const badge = r => r.result === 'inbox' ? '<span style="color:#059669;font-weight:600">inbox</span>'
    : r.result === 'spam' ? '<strong style="color:#dc2626">🚨 SPAM</strong>'
    : '<span class="muted">pending</span>';
  let t = '<table class="ana-table"><thead><tr><th>Day</th><th>Time</th><th>Sender</th><th>Placement</th><th>Folder</th></tr></thead><tbody>';
  (d.rows || []).forEach(r => {
    t += `<tr><td>${esc(r.day || '')}</td><td class="muted">${esc(r.time || '')}</td><td>${esc(r.sender_email || '')}</td><td>${badge(r)}</td><td class="muted">${esc(r.folder || '—')}</td></tr>`;
  });
  t += '</tbody></table>';
  if ((d.pages || 1) > 1) {
    t += '<div class="probe-pager">';
    if (d.page > 1) t += `<button class="button secondary probe-pg" data-pg="${d.page - 1}">← newer</button>`;
    t += `<span class="muted" style="font-size:12px">page ${d.page} of ${d.pages} · ${d.total.toLocaleString()} probes</span>`;
    if (d.page < d.pages) t += `<button class="button secondary probe-pg" data-pg="${d.page + 1}">older →</button>`;
    t += '</div>';
  }
  host.innerHTML = t;
  host.querySelectorAll('.probe-pg').forEach(b => b.addEventListener('click', () => loadProbeHistory(parseInt(b.dataset.pg, 10)).catch(() => {})));
}

async function loadSesAnalytics() {
  if (!els.sesAnalytics) return;
  try {
    const ap = ($('anaPeriod') && $('anaPeriod').value) || 'all';
    const data = await fetchJson('/api/ses/analytics?period=' + encodeURIComponent(ap));
    const t = data.totals || {};
    const q = data.queue || {};
    const f = data.funnel || {};
    const pct = (a, b) => b ? (100 * a / b).toFixed(1) : '0.0';
    const bar = (rate, color) => `<div class="ana-bar"><div class="ana-fill" style="width:${Math.min(rate, 100)}%;background:${color}"></div></div>`;
    let h = '';

    h += '<div class="ana-sec"><h4>Outreach funnel</h4><div class="ana-strip">';
    const stages = [
      ['Step-1 emails sent', f.step1_sent || 0, ''],
      ['Replies received', f.replies || 0, pct(f.replies || 0, f.step1_sent || 0) + '% of sent'],
      ['Positive', f.positive || 0, pct(f.positive || 0, f.replies || 0) + '% of replies'],
      ['Negative', f.negative || 0, ''],
      ['Not interested', f.not_interested || 0, ''],
      ['Opted out / DNC', f.do_not_contact || 0, ''],
      ['Negotiating', f.negotiating || 0, ''],
      ['Signed / active', f.signed || 0, (f.weekly_gross ? '$' + Math.round(f.weekly_gross).toLocaleString() + '/wk gross' : '')],
      ['Needs classifying', f.unclassified || 0, 'action needed' ],
    ];
    stages.forEach(([lbl, n, note]) => {
      h += `<div class="ana-stat${note === 'action needed' && n ? ' ana-warn' : ''}"><div class="ana-num">${n}</div><div class="ana-lbl">${lbl}</div>${note && note !== 'action needed' ? `<div class="ana-note">${note}</div>` : ''}</div>`;
    });
    h += '</div>';
    if ((f.inbound_total || 0) > 0 || (f.visits_30d || 0) > 0) {
      const conv = (f.visits_30d || 0) > 0 ? (100 * (f.inbound_30d || 0) / f.visits_30d).toFixed(1) : null;
      h += `<div class="ana-inbound">Landing page: <strong>${f.inbound_new}</strong> new / ${f.inbound_total} total applications (${f.inbound_30d || 0} in 30d)${conv !== null ? ` — <strong>${conv}%</strong> visitor→application conversion (30d, ${f.visits_30d} visits)` : ''} — see Inbound leads tab</div>`;
    }
    h += '</div>';

    const pl = data.placement || {};
    const plc = pl.counts || {};
    const plTotal = (plc.inbox || 0) + (plc.spam || 0);
    if (plTotal > 0 || (plc.pending || 0) > 0) {
      const rate = plTotal ? Math.round(100 * (plc.inbox || 0) / plTotal) : 0;
      h += '<div class="ana-sec"><h4>Inbox placement probes — ground truth deliverability</h4>';
      h += `<div class="ana-strip"><div class="ana-stat${rate >= 80 ? '' : ' ana-warn'}"><div class="ana-num">${rate}%</div><div class="ana-lbl">inbox placement</div><div class="ana-note">${plc.inbox || 0} inbox / ${plc.spam || 0} spam / ${plc.pending || 0} pending</div></div></div>`;
      h += '<div id="probeHistory"></div>';
            if (pl.by_domain && pl.by_domain.length) {
        h += '<table class="ana-table"><thead><tr><th>Sending domain</th><th>Inbox</th><th>Spam</th><th>Placement</th></tr></thead><tbody>' +
          pl.by_domain.map(d => {
            const tot = (d.inbox_n || 0) + (d.spam_n || 0);
            const pct = tot ? Math.round(100 * d.inbox_n / tot) + '%' : '—';
            return `<tr><td>${esc(d.domain)}</td><td>${d.inbox_n || 0}</td><td>${d.spam_n || 0}</td><td>${tot ? pct : 'pending'}</td></tr>`;
          }).join('') + '</tbody></table>';
      }
      h += '<div class="ana-note">Probes: each sending identity mails your own Gmail in rotation (4/day); placement is read back over IMAP. Caveat: the probe inbox is inside your own workspace, so truck-provider.com senders read slightly optimistic (same-org mail is trusted) — treat it as a relative early-warning gauge, not absolute truth. Postmaster Tools is the authoritative source.</div></div>';
    }

    h += '<div class="ana-sec"><h4>Per-template performance — A/B readout</h4>';
    h += '<table class="ana-table"><thead><tr><th>Template</th><th>Sent</th><th>Open rate</th><th>Click rate</th><th>Reply rate</th><th>Positive</th><th>Converting</th><th>Bounce</th><th></th></tr></thead><tbody>';
    const pts = (data.per_template || []).slice().sort((a, b) => (b.reply_rate - a.reply_rate) || (b.sent - a.sent));
    const maxSent = Math.max(1, ...pts.map(r => r.sent || 0));
    pts.forEach((r, i) => {
      const reliable = (r.sent || 0) >= 100;
      const crown = i === 0 && reliable && pts.length > 1 ? ' <span class="ana-best">best reply rate</span>' : '';
      const sig = r.significant_winner ? ' <span class="ana-best">proven winner (95%)</span>' : (r.significantly_worse ? ' <span class="ana-note">significantly worse</span>' : '');
      h += `<tr><td>${esc(r.template_name)}${crown}${sig}</td><td>${r.sent}</td><td>${r.open_rate}%${bar(r.open_rate, '#60a5fa')}</td><td>${r.click_rate || 0}%</td><td>${r.reply_rate}%${bar(Math.min((r.reply_rate || 0) * 10, 100), '#34d399')}</td><td>${r.positives || 0}</td><td>${r.conversions ? '<strong>' + r.conversions + '</strong>' : (r.conversions || 0)}</td><td>${r.bounce_rate}%</td><td class="ana-note">${reliable ? '' : 'needs 100+ sends'}</td></tr>`;
    });
    h += '</tbody></table><div class="ana-note">A/B test readout: reply rate is the metric that matters — opens are inflated by mail scanners. Only trust differences once each variant has 100+ sends.</div></div>';

    if ((data.per_subject || []).length > 1) {
      h += '<div class="ana-sec"><h4>By subject line — spintax A/B readout</h4><table class="ana-table"><thead><tr><th>Subject (as rendered)</th><th>Sent</th><th>Human open rate</th><th>Reply rate</th></tr></thead><tbody>';
      data.per_subject.slice(0, 12).forEach(s => {
        const reliable = (s.sent || 0) >= 100;
        h += `<tr><td>${esc((s.subject || '').slice(0, 70))}</td><td>${s.sent}</td><td>${s.open_rate}%${bar(s.open_rate, '#60a5fa')}</td><td><strong>${s.reply_rate}%</strong></td></tr>`;
      });
      h += '</tbody></table><div class="ana-note">Write multiple subject variants as spintax — e.g. <code>{Quick question|Question for you|Flatbed capacity?}</code> — and this table shows which one humans actually open. Needs 100+ sends per variant before differences mean anything.</div></div>';
    }

    if ((data.per_variant || []).length) {
      h += '<div class="ana-sec"><h4>A/B variant performance — which angle wins</h4><table class="ana-table"><thead><tr><th>Template</th><th>Variant (body opening)</th><th>Sent</th><th>Human opens</th><th>Reply rate</th></tr></thead><tbody>';
      const vnames = {};
      data.per_variant.forEach(v => {
        const key = 'tpl' + v.template_id;
        vnames[key] = (vnames[key] || 0) + 1;
        const label = String.fromCharCode(64 + vnames[key]);
        const reliable = (v.sent || 0) >= 100;
        h += `<tr><td>template ${v.template_id}</td><td><strong>${label}</strong> — <span class="muted">${esc((v.sample || '').replace(/\n/g, ' ').slice(0, 60))}…</span></td><td>${v.sent}</td><td>${v.open_rate}%</td><td><strong>${v.reply_rate}%</strong>${reliable ? '' : ' <span class="ana-note">early</span>'}</td></tr>`;
      });
      h += '</tbody></table><div class="ana-note">Each letter is a distinct rendered version of the same template (angle + spintax combination). Reply rate is the truth metric — trust differences only at 100+ sends per variant.</div></div>';
    }

    if ((data.per_identity || []).length) {
      h += '<div class="ana-sec"><h4>Sender identity health — per inbox</h4><table class="ana-table"><thead><tr><th>Sender</th><th>7d sent</th><th>Bounce</th><th>Human opens</th><th>Replies</th><th>Health</th></tr></thead><tbody>';
      data.per_identity.forEach(s => {
        const color = s.health === 'good' ? '#059669' : s.health === 'watch' ? '#d97706' : '#dc2626';
        h += `<tr><td>${esc(s.sender_email)}</td><td>${s.sent || 0}</td><td>${s.bounce_rate}%</td><td>${s.open_rate}%</td><td>${s.replied || 0}</td><td><span style="color:${color};font-weight:800">${s.health_score} ${s.health}</span></td></tr>`;
      });
      h += '</tbody></table><div class="ana-note">Health drops on bounce spikes and dead open rates. Any identity stuck in "risk" gets paused manually in sender settings — rotation covers the gap automatically.</div></div>';
    }

    if ((data.per_domain_type || []).length) {
      h += '<div class="ana-sec"><h4>By recipient mailbox type — deliverability x-ray</h4><table class="ana-table"><thead><tr><th>Mailbox type</th><th>Sent</th><th>Human open rate</th><th>Reply rate</th></tr></thead><tbody>';
      data.per_domain_type.forEach(s => {
        h += `<tr><td>${esc(s.domtype)}</td><td>${s.sent}</td><td>${s.open_rate}%</td><td><strong>${s.reply_rate}%</strong></td></tr>`;
      });
      h += '</tbody></table><div class="ana-note">If corporate domains open far less than gmail, gateway filters are eating you. If outlook is zero, remember outlook desktop blocks tracking pixels — opens there are undercounted, watch reply rate instead.</div></div>';
    }

    if ((data.per_step || []).length) {
      h += '<div class="ana-sec"><h4>By funnel step — where replies actually come from</h4><table class="ana-table"><thead><tr><th>Step</th><th>Sent</th><th>Open rate</th><th>Reply rate</th><th>Bounced</th></tr></thead><tbody>';
      data.per_step.forEach(s => {
        h += `<tr><td>${esc(s.label)}</td><td>${s.sent}</td><td>${s.open_rate}%</td><td><strong>${s.reply_rate}%</strong></td><td>${s.bounced}</td></tr>`;
      });
      h += '</tbody></table><div class="ana-note">If step 2 or 3 out-replies step 1, your follow-ups are doing the work — the funnel is earning its keep.</div></div>';
    }

    if ((data.per_week || []).length) {
      const maxSent = Math.max(...data.per_week.map(w => w.sent || 0), 1);
      h += '<div class="ana-sec"><h4>Weekly trend</h4><div class="ana-chart">';
      data.per_week.forEach(w => {
        const ht = Math.max(4, Math.round((w.sent / maxSent) * 82));
        h += `<div class="ana-chart-bar" style="height:${ht}px"><span class="ana-tip">${esc(w.week)}: ${w.sent} sent · ${w.reply_rate}% replies</span></div>`;
      });
      h += '</div><div class="ana-chart-x">';
      data.per_week.forEach(w => { h += `<span>${esc((w.week || '').slice(5))}</span>`; });
      h += '</div><table class="ana-table" style="margin-top:14px"><thead><tr><th>Week</th><th>Sent</th><th>Open rate</th><th>Reply rate</th><th>Bounced</th></tr></thead><tbody>';
      data.per_week.forEach(w => {
        h += `<tr><td>${esc(w.week)}</td><td>${w.sent}</td><td>${w.open_rate}%${bar(w.open_rate, '#60a5fa')}</td><td>${w.reply_rate}%</td><td>${w.bounced}</td></tr>`;
      });
      h += '</tbody></table></div>';
    }

    if ((data.per_hour || []).length && data.per_hour.some(hh => hh.sent >= 5)) {
      const maxH = Math.max(...data.per_hour.map(hh => hh.sent), 1);
      h += '<div class="ana-sec"><h4>Open rate by send hour (UTC) — where to aim the window</h4><div class="ana-chart">';
      data.per_hour.forEach(hh => {
        const ht = Math.max(4, Math.round((hh.sent / maxH) * 82));
        h += `<div class="ana-chart-bar" style="height:${ht}px"><span class="ana-tip">${hh.hour}:00 — ${hh.sent} sent · ${hh.open_rate}% opens · ${hh.reply_rate}% replies</span></div>`;
      });
      h += '</div><div class="ana-chart-x">';
      data.per_hour.forEach(hh => { h += `<span>${hh.hour}</span>`; });
      h += '</div><div class="ana-note">Benchmarks say 7:30–9:30am recipient-local peaks for logistics — watch your own data as volume grows and shift the window toward whatever hours actually produce opens.</div></div>';
    }

    if ((data.per_state || []).length) {
      h += '<div class="ana-sec"><h4>By state — where carriers respond</h4><table class="ana-table"><thead><tr><th>State</th><th>Sent</th><th>Open rate</th><th>Reply rate</th><th>Bounced</th></tr></thead><tbody>';
      data.per_state.forEach(s => {
        h += `<tr><td>${esc(s.state)}</td><td>${s.sent}</td><td>${s.open_rate}%</td><td>${s.reply_rate}%${bar(Math.min((s.reply_rate || 0) * 10, 100), '#34d399')}</td><td>${s.bounced}</td></tr>`;
      });
      h += '</tbody></table><div class="ana-note">States with high reply rates deserve more volume; high bounce means bad data in that segment.</div></div>';
    }

    if ((data.per_domain || []).length) {
      h += '<div class="ana-sec"><h4>Domain health — last 3 days, auto-pauses over 3% bounce</h4><table class="ana-table"><thead><tr><th>Domain</th><th>Sent</th><th>Bounce</th><th>Open</th><th>Identities</th><th>Status</th></tr></thead><tbody>';
      data.per_domain.forEach(d => {
        const bad = d.status !== 'active';
        const bl = (d.blacklisted_on || []).length ? `<br><span class="ana-bad">BLACKLISTED: ${esc(d.blacklisted_on.join(', '))}</span>` : '';
        h += `<tr><td>${esc(d.domain)}${bl}</td><td>${d.sent}</td><td>${d.bounce_rate}%</td><td>${d.open_rate}%</td><td>${d.identities}</td><td class="${bad ? 'ana-bad' : 'ana-good'}">${bad ? 'PAUSED — needs attention' : 'ACTIVE'}</td></tr>`;
      });
      h += '</tbody></table></div>';
    }

    h += `<div class="ana-sec ana-foot">Totals: ${t.sent || 0} sent · ${t.opened || 0} opened · ${t.total_opens || 0} total opens · ${t.clicked || 0} clicked · ${t.replied || 0} replied · ${t.bounced || 0} bounced &nbsp;·&nbsp; Queue: ${q.pending || 0} pending · ${q.sent || 0} sent · ${q.cancelled || 0} cancelled · ${q.failed || 0} failed</div>`;

    els.sesAnalytics.innerHTML = h;
    renderDomainHealthSection().catch(() => {});
    if ($('probeHistory')) loadProbeHistory(1).catch(() => {});
    loadOpenHeatmap().catch(() => {});
  } catch (e) {
    els.sesAnalytics.textContent = e.message;
  }
}

// spec phase 8: per-domain deliverability health dashboard section — auth (SPF/DKIM/
// DMARC vs real SES selectors), bounce/complaint/unsub rates from real send events,
// probe placement, confidence, concrete remediation. read-only diagnostics.
async function renderDomainHealthSection() {
  try {
    if (!els.sesAnalytics) return;
    const d = await fetchJson('/api/ses/domain-health');
    const doms = (d && d.domains) || [];
    if (!doms.length) return;
    const ok = v => v === 'pass' ? '<span style="color:var(--success,#2e7d32)">✓</span>' : v ? '<span style="color:var(--danger,#c62828)" title="' + esc(String(v)) + '">✗</span>' : '<span class="muted">—</span>';
    const rate = (v, thresh) => v == null ? '<span class="muted">—</span>' : `<span style="${v >= thresh ? 'color:var(--danger,#c62828);font-weight:600' : ''}">${v}%</span>`;
    let rows = '';
    doms.forEach(x => {
      const probes = x.probe_total ? `${x.probe_inbox}/${x.probe_total} inbox` : '<span class="muted">—</span>';
      const rem = (x.remediation || []).length ? `<div class="ana-note" style="text-align:left">⚠ ${esc(x.remediation.join(' · '))}</div>` : '';
      rows += `<tr><td style="text-align:left">${esc(x.domain)}${rem}</td><td>${ok(x.spf)}</td><td>${ok(x.dkim)}</td><td>${ok(x.dmarc)}</td>`
        + `<td>${x.sent_30d || 0}</td><td>${rate(x.bounce_rate, 3)}</td><td>${rate(x.complaint_rate, 0.1)}</td><td>${x.unsub_rate != null ? x.unsub_rate + '%' : '—'}</td>`
        + `<td>${probes}</td><td class="ana-note">${x.monitoring_confidence || 'low'}</td></tr>`;
    });
    const existing = document.getElementById('domainHealthSec');
    if (existing) existing.remove();
    const sec = document.createElement('div');
    sec.className = 'ana-sec';
    sec.id = 'domainHealthSec';
    sec.innerHTML = '<h4>Domain health — deliverability diagnostics</h4>'
      + '<table class="ana-table"><thead><tr><th style="text-align:left">Domain</th><th>SPF</th><th>DKIM</th><th>DMARC</th><th>Sent 30d</th><th>Bounce</th><th>Complaint</th><th>Unsub</th><th>Probes</th><th>Confidence</th></tr></thead><tbody>'
      + rows + '</tbody></table>'
      + '<div class="ana-note">Auth statuses come from the daily check against the domains\' real SES DKIM selectors. Rates are computed from actual send events, trailing 30 days. Complaint threshold 0.1% (AWS "under review" level), bounce 3%. This is technical diagnostics — never marketing data.</div>';
    // insert right after the probes section if present, else append
    const probeSec = els.sesAnalytics.querySelector('#probeHistory');
    if (probeSec && probeSec.closest('.ana-sec')) {
      probeSec.closest('.ana-sec').after(sec);
    } else {
      els.sesAnalytics.appendChild(sec);
    }
  } catch (e) { /* additive */ }
}

async function loadSesDomains() {
  if (!els.sesDomainsList) return;
  try {
    const data = await fetchJson('/api/ses/domains');
    if (!data.identities.length) {
      els.sesDomainsList.textContent = 'No domains verified yet — add one above.';
      return;
    }
    els.sesDomainsList.textContent = data.identities.map(d => {
      const lines = [`${d.domain} · ${d.status}${d.verified_for_sending ? ' · READY TO SEND' : ' · waiting for DNS records'}`];
      if (!d.verified_for_sending && d.records?.length) {
        lines.push('  DNS records to create:');
        d.records.forEach(r => lines.push(`  ${r.type} · ${r.name} -> ${r.value}`));
      }
      return lines.join('\n');
    }).join('\n\n');
  } catch (e) {
    els.sesDomainsList.textContent = e.message;
  }
}

async function addSesDomain() {
  if (!els.sesDomainInput.value.trim()) { showToast('Enter a domain first'); return; }
  els.addSesDomainBtn.disabled = true;
  try {
    await postJson('/api/ses/domains', {domain: els.sesDomainInput.value.trim()});
    els.sesDomainInput.value = '';
    showToast('Domain submitted — create the DNS records shown');
    await loadSesDomains();
  } catch (e) { showError(e.message); }
  finally { els.addSesDomainBtn.disabled = false; }
}

let lastReplyRows = [];
function replyMatchesFilter(r, f) {
  if (!f) return true;
  if (f === 'needs') return !r.classification || r.classification === '';
  if (f === 'positive') return ['positive', 'positive-auto'].includes(r.classification);
  if (f === 'negative') return ['negative', 'negative-auto'].includes(r.classification);
  return r.classification === f;
}
async function loadSesReplies() {
  if (!els.sesReplies) return;
  try {
    const data = await fetchJson('/api/ses/replies?limit=100');
    lastReplyRows = data.rows || [];
    const filter = $('replyFilter') ? $('replyFilter').value : '';
    const rows = lastReplyRows.filter(r => replyMatchesFilter(r, filter));
    if (!rows.length) {
      els.sesReplies.textContent = filter ? 'No replies in this category.' : 'No replies detected yet.';
      return;
    }
    els.sesReplies.innerHTML = rows.map(r => `
      <div class="reply-row${r.positive_unworked ? ' reply-row-unworked' : ''}" data-reply-id="${r.id}" data-classification="${esc(r.classification || "")}">
        ${r.positive_unworked ? '<div class="unworked-tag">⚠ positive — waiting for your response</div>' : ''}
        <div class="reply-meta">${esc(fmtCT(r.created_at, true) + ' CT')} · ${esc(r.sender)}${r.company_name ? ' · ' + esc(r.company_name) : ''}${r.classification ? ' · <strong>' + esc(r.classification) + '</strong>' : ''}</div>
        <div class="reply-context">${[r.lead_phone ? esc(fmtPhone(r.lead_phone)) : '', r.lead_cell ? 'cell ' + esc(fmtPhone(r.lead_cell)) : '', r.lead_trucks ? r.lead_trucks + ' truck' + (r.lead_trucks > 1 ? 's' : '') : '', r.lead_state || '', r.opens ? r.opens + ' open' + (r.opens > 1 ? 's' : '') + ' of ' + r.sends + ' sent' : r.sends ? r.sends + ' sent, no opens' : ''].filter(Boolean).join(' · ')}</div>
        <div class="reply-body">${esc(r.subject || '(no subject)')} — ${esc(r.snippet || '')}</div>
        ${r.body ? `<button class="reply-expand" type="button">Read full reply ▾</button><pre class="reply-full hidden">${esc(r.body)}</pre>` : ''}
        <div class="reply-actions">
          <button class="button secondary reply-classify${['positive'].includes(r.classification) ? ' cls-active-positive' : ''}" data-id="${r.id}" data-cls="positive">Positive${['positive'].includes(r.classification) ? ' ✓' : ''}</button>
          <button class="button secondary reply-classify${['negative','negative-auto'].includes(r.classification) ? ' cls-active-negative' : ''}" data-id="${r.id}" data-cls="negative">Negative${['negative','negative-auto'].includes(r.classification) ? ' ✓' : ''}</button>
          <button class="button secondary reply-classify${r.classification === 'not_interested' ? ' cls-active-notinterested' : ''}" data-id="${r.id}" data-cls="not_interested">Not interested${r.classification === 'not_interested' ? ' ✓' : ''}</button>
          ${['positive'].includes(r.classification) ? `<button class="button secondary reply-convert-opp" data-id="${r.id}" data-dot="${esc(String(r.dot_number || ''))}" title="Convert this positive reply into a pipeline deal">→ Deal</button>` : ''}
          <button class="button secondary reply-compose" data-id="${r.id}">Reply ✎</button>
          <button class="button secondary reply-ai-draft" data-id="${r.id}">AI draft</button>
        </div>
        <div class="reply-compose-box${r.positive_unworked && r.drafted_reply ? '' : ' hidden'}" data-id="${r.id}">
          ${r.positive_unworked && r.drafted_reply ? '<div class="muted" style="font-size:12px;margin-bottom:4px">AI draft ready — review, edit if needed, send:</div>' : ''}
          <textarea rows="4" placeholder="Write your reply — it threads into the same email conversation, sent from the same address they know…">${r.positive_unworked && r.drafted_reply ? esc(r.drafted_reply) : ''}</textarea>
          <div class="form-actions"><button class="button primary reply-send" data-id="${r.id}">Send reply</button><button class="button secondary reply-redraft" data-id="${r.id}" type="button">Regenerate ⟳</button><span class="reply-send-status muted"></span></div>
        </div>
      </div>`).join('');
    els.sesReplies.querySelectorAll('.reply-convert-opp').forEach(btn => {
      btn.addEventListener('click', async () => {
        btn.disabled = true;
        try {
          await postJson('/api/opportunities', {
            workspace_id: currentWorkspaceId() ? Number(currentWorkspaceId()) : 1,
            dot_number: btn.dataset.dot,
            reply_id: Number(btn.dataset.id),
          });
          btn.textContent = 'Deal created ✓';
          showToast('Deal created — see Pipeline board');
        } catch (e) {
          btn.disabled = false;
          showToast((e && e.message) || 'Could not create deal (one may already exist)');
        }
      });
    });
    els.sesReplies.querySelectorAll('.reply-expand').forEach(btn => {
      btn.addEventListener('click', () => {
        const full = btn.nextElementSibling;
        if (full && full.classList.contains('reply-full')) {
          full.classList.toggle('hidden');
          btn.textContent = full.classList.contains('hidden') ? 'Read full reply ▾' : 'Hide reply ▴';
        }
      });
    });
    els.sesReplies.querySelectorAll('.reply-compose').forEach(btn => btn.addEventListener('click', () => {
      const box = els.sesReplies.querySelector(`.reply-compose-box[data-id="${btn.dataset.id}"]`);
      if (box) box.classList.toggle('hidden');
    }));
    els.sesReplies.querySelectorAll('.reply-ai-draft').forEach(btn => btn.addEventListener('click', async () => {
      const row = lastReplyRows.find(x => String(x.id) === String(btn.dataset.id));
      const box = els.sesReplies.querySelector(`.reply-compose-box[data-id="${btn.dataset.id}"]`);
      const ta = box?.querySelector('textarea');
      if (!box || !ta) return;
      if (row && row.drafted_reply) {
        ta.value = row.drafted_reply;
        box.classList.remove('hidden');
        return;
      }
      btn.disabled = true;
      btn.textContent = 'Drafting…';
      try {
        const result = await postJson(`/api/ses/replies/${btn.dataset.id}/draft`, {});
        if (row) row.drafted_reply = result.draft;
        ta.value = result.draft;
        box.classList.remove('hidden');
        showToast('AI draft ready — review and edit before sending');
      } catch (e) { showError(e.message); }
      finally { btn.disabled = false; btn.textContent = 'AI draft'; }
    }));
    els.sesReplies.querySelectorAll('.reply-redraft').forEach(btn => btn.addEventListener('click', async () => {
      const row = lastReplyRows.find(x => String(x.id) === String(btn.dataset.id));
      const box = els.sesReplies.querySelector(`.reply-compose-box[data-id="${btn.dataset.id}"]`);
      const ta = box?.querySelector('textarea');
      if (!box || !ta) return;
      btn.disabled = true;
      btn.textContent = 'Regenerating…';
      try {
        const result = await postJson(`/api/ses/replies/${btn.dataset.id}/draft`, { regenerate: true });
        if (row) row.drafted_reply = result.draft;
        ta.value = result.draft;
        box.classList.remove('hidden');
        showToast('New variation ready');
      } catch (e) { showError(e.message); }
      finally { btn.disabled = false; btn.textContent = 'Regenerate ⟳'; }
    }));
    els.sesReplies.querySelectorAll('.reply-send').forEach(btn => btn.addEventListener('click', async () => {
      const box = els.sesReplies.querySelector(`.reply-compose-box[data-id="${btn.dataset.id}"]`);
      const ta = box?.querySelector('textarea');
      const status = box?.querySelector('.reply-send-status');
      const body = (ta?.value || '').trim();
      if (!body) return showToast('Write the reply first');
      btn.disabled = true;
      try {
        const result = await postJson('/api/ses/reply', {reply_id: Number(btn.dataset.id), body});
        if (status) status.textContent = ` sent from ${result.from}${result.threaded ? ' · threaded' : ''}`;
        ta.value = '';
        showToast('Reply sent');
        loadOutreachQueue();
      } catch (e) {
        showToast(e.message);
        btn.disabled = false;
      }
    }));
    els.sesReplies.querySelectorAll('.reply-classify').forEach(btn => btn.addEventListener('click', async () => {
      btn.disabled = true;
      try {
        const result = await postJson('/api/ses/replies/classify', {reply_id: Number(btn.dataset.id), classification: btn.dataset.cls});
        showToast(result.enrolled_sequence_name ? `Classified — enrolled in "${result.enrolled_sequence_name}"` : 'Reply classified');
        await Promise.all([loadSesReplies(), ensureCrmMeta(true), loadOutreachQueue()]);
      } catch (e) { showError(e.message); btn.disabled = false; }
    }));
  } catch (e) {
    els.sesReplies.textContent = e.message;
  }
}

async function pollInboxNow() {
  els.pollInboxBtn.disabled = true;
  try {
    const result = await postJson('/api/ses/poll-inbox', {});
    showToast(`Inbox check: ${result.replies || 0} replies, ${result.bounces || 0} bounces across ${result.accounts || 0} account(s)${result.errors?.length ? ' · errors: ' + result.errors[0] : ''}`);
    await Promise.all([loadSesMessages(), ensureCrmMeta(true), loadOutreachQueue()]);
  } catch (e) { showError(e.message); }
  finally { els.pollInboxBtn.disabled = false; }
}

async function loadDueTasksStrip() {
  const strip = $('dueTasksStrip');
  if (!strip) return;
  try {
    const data = await fetchJson('/api/outreach/tasks?open_only=true');
    const today = new Date().toISOString().slice(0, 10);
    const due = (data.rows || []).filter(t => t.due_date && t.due_date <= today);
    if (!due.length) {
      strip.style.display = 'none';
      return;
    }
    strip.style.display = '';
    strip.innerHTML = `<strong>${due.length} task${due.length > 1 ? 's' : ''} due:</strong> ` + due.map(t =>
      `<span class="due-task-item" data-dot="${esc(t.dot_number)}">${esc(t.legal_name || t.dot_number || '?')} — ${esc(t.note)}${t.due_date < today ? ' (overdue)' : ''}</span>`
    ).join('');
    strip.querySelectorAll('.due-task-item').forEach(el => el.addEventListener('click', () => {
      if (el.dataset.dot) openDetail(el.dataset.dot);
    }));
  } catch { strip.style.display = 'none'; }
}

function resolveSpintax(text) {
  let out = text;
  let guard = 0;
  while (guard++ < 200) {
    const m = out.match(/\{([^{}]*)\|([^{}]*)\}/);
    if (!m) break;
    const inner = m[0].slice(1, -1);
    const parts = inner.split('|');
    const pick = parts[Math.floor(Math.random() * parts.length)];
    out = out.slice(0, m.index) + pick + out.slice(m.index + m[0].length);
  }
  return out;
}

function renderMobilePreview() {
  // P18 mobile preview — synthetic worst-case rendering through OC-6's standalone component.
  // every personalization field except company_name is treated as missing so the operator
  // sees exactly what a lead with incomplete data would receive; unsubscribe is inert.
  const mount = document.getElementById('mobilePreview');
  if (!mount || typeof renderTemplateMobilePreview !== 'function') return;
  const subject = els.templateSubject ? els.templateSubject.value || '' : '';
  const body = els.templateBody ? els.templateBody.value || '' : '';
  if (!subject.trim() && !body.trim()) { mount.innerHTML = ''; return; }
  const missing = [];
  const seen = {};
  const re = /\{\{\s*([A-Za-z0-9_.-]+)\s*\}\}/g;
  let m;
  const scan = (t) => { while ((m = re.exec(t)) !== null) { const f = m[1]; if (f !== 'company_name' && f !== 'unsubscribe_url' && !seen[f]) { seen[f] = 1; missing.push(f); } } };
  scan(subject); scan(body);
  renderTemplateMobilePreview(mount, {
    subject, body,
    company_name: 'North Star Regional Intermodal & Specialized Freight Logistics Cooperative LLC',
    missing_fields: missing,
    unsubscribe_url: 'https://preview.invalid/unsubscribe/sample-token',
    width: 390,
  });
}

function renderDesignBlocks() {
  // P18 design blocks — OC-6's standalone palette inserts building-block markup
  // into the template body at the cursor. Re-rendered lazily once per editor open.
  const mount = document.getElementById('designBlocks');
  if (!mount || typeof renderDesignBlocksPalette !== 'function') return;
  if (mount.dataset.mounted === '1') return;
  mount.dataset.mounted = '1';
  renderDesignBlocksPalette(mount, { target_id: 'templateBody' });
}

async function testSpintax() {
  if (!els.spintaxPreview) return;
  const subject = els.templateSubject.value || '';
  const body = els.templateBody.value || '';
  if (!body.trim() && !subject.trim()) return showToast('Nothing to test yet');
  els.spintaxPreview.innerHTML = '<div class="muted">Rendering with a real sample lead…</div>';
  els.spintaxPreview.style.display = '';
  try {
    const samples = [];
    for (let i = 0; i < 2; i++) {
      const r = await postJson('/api/outreach/preview-raw', {subject, body});
      samples.push(`<div class="spintax-sample"><div class="spintax-h">Variant ${i + 1} — as ${esc(r.sample_lead?.company_name || 'a real lead')} (${esc(r.sample_lead?.state || '')}) sees it${r.unresolved_spintax ? ' · <strong style="color:#dc2626">WARNING: unresolved spintax braces</strong>' : ''}</div><strong>${esc(r.subject)}</strong><br><br>${esc(r.body)}</div>`);
    }
    els.spintaxPreview.innerHTML = samples.join('');
  } catch (e) {
    els.spintaxPreview.innerHTML = `<div class="muted">Preview error: ${esc(e.message)}</div>`;
  }
  // independent surface: the synthetic mobile preview needs no sample lead —
  // it renders even when the registry-backed spintax preview errors
  renderMobilePreview();
  renderDesignBlocks();
}

async function loadWarmLeads() {
  if (!els.warmLeadsBox) return;
  try {
    const data = await fetchJson('/api/ses/warm-leads?limit=50');
    if (!(data.rows || []).length) {
      els.warmLeadsBox.style.display = 'none';
      return;
    }
    els.warmLeadsBox.style.display = '';
    els.warmLeadsBody.innerHTML = data.rows.map(r => `<tr class="warm-row" data-dot="${esc(r.dot_number)}" style="cursor:pointer">
      <td class="company-cell"><div class="company-name">${esc(r.company || r.dot_number)}</div><div class="company-sub">${esc(r.officer || '')}</div></td>
      <td>${r.phone ? `<a href="tel:${esc(r.phone)}" onclick="event.stopPropagation()">${esc(r.phone)}</a>` : '—'}${r.cell ? `<br><a href="tel:${esc(r.cell)}" onclick="event.stopPropagation()">${esc(r.cell)}</a> <span class="muted">cell</span>` : ''}</td>
      <td>${esc(r.state || '—')}</td>
      <td><strong>${r.total_opens}</strong></td>
      <td>${r.emails_sent}</td>
      <td class="nowrap">${esc((r.last_open || '').slice(0, 10))}</td>
      <td class="warm-actions"><button class="wa-btn wa-yes" data-act="interested" data-dot="${esc(r.dot_number)}" title="Interested — move to positive">✓</button><button class="wa-btn wa-mid" data-act="no_answer" data-dot="${esc(r.dot_number)}" title="No answer — log and keep in funnel">↻</button><button class="wa-btn wa-no" data-act="not_interested" data-dot="${esc(r.dot_number)}" title="Not interested — stop all contact">✗</button></td>
    </tr>`).join('');
    els.warmLeadsBody.querySelectorAll('.wa-btn').forEach(btn => btn.addEventListener('click', async (e) => {
      e.stopPropagation();
      const act = btn.dataset.act;
      const dot = btn.dataset.dot;
      try {
        if (act === 'interested') {
          await postJson('/api/outreach/leads/' + dot, {status: 'positive', event_type: 'call_outcome', notes: 'called — interested'});
          showToast('Marked positive — details funnel engaged');
        } else if (act === 'not_interested') {
          if (!confirm('Mark as not interested? All future contact stops.')) return;
          await postJson('/api/outreach/leads/' + dot, {status: 'not_interested', event_type: 'call_outcome', notes: 'called — not interested'});
          showToast('Stopped all contact');
        } else {
          await postJson('/api/outreach/leads/' + dot + '/events', {event_type: 'call_no_answer', channel: 'call', notes: 'called — no answer'});
          showToast('No answer logged');
        }
        loadWarmLeads().catch(() => {});
      } catch (err) { showError(err.message); }
    }));
    els.warmLeadsBody.querySelectorAll('.warm-row').forEach(row => row.addEventListener('click', () => openDetail(row.dataset.dot)));
  } catch { els.warmLeadsBox.style.display = 'none'; }
}

async function loadInboundLeads() {
  if (!els.inboundBody) return;
  const data = await fetchJson('/api/inbound-leads');
  const rows = data.rows || [];
  const newCount = rows.filter(r => r.status === 'new').length;
  setTabCount('inboundView', newCount || 0);
  const filter = els.inboundStatusFilter ? els.inboundStatusFilter.value : 'all';
  const visible = filter === 'all' ? rows : rows.filter(r => r.status === filter);
  if (!visible.length) {
    els.inboundBody.innerHTML = '<tr><td colspan="8" class="empty">No inbound leads yet. They appear here when someone applies on truck-provider.com.</td></tr>';
    return;
  }
  const statusLabel = {new:'New', contacted:'Contacted', in_progress:'In progress', signed:'Signed', dead:'Dead'};
  els.inboundBody.innerHTML = visible.map(r => {
    const opts = Object.keys(statusLabel).map(s => `<option value="${s}" ${s === r.status ? 'selected' : ''}>${statusLabel[s]}</option>`).join('');
    return `<tr>
      <td class="company-cell"><div class="company-name">${esc(r.name)}</div></td>
      <td>${r.phone ? `<a href="tel:${esc(r.phone)}">${esc(r.phone)}</a>` : ''}${r.phone && r.email ? '<br>' : ''}${r.email ? `<span class="muted">${esc(r.email)}</span>` : ''}</td>
      <td>${esc(r.equipment || '—')}</td>
      <td>${esc(r.authority || '—')}</td>
      <td><span class="muted">${esc((r.message || '—').slice(0, 140))}</span></td>
      <td class="nowrap">${esc((r.created_at || '').slice(0, 10))}</td>
      <td><select class="inbound-status" data-id="${r.id}">${opts}</select></td>
    </tr>`;
  }).join('');
  els.inboundBody.querySelectorAll('.inbound-status').forEach(sel => {
    sel.addEventListener('change', async () => {
      try {
        await postJson('/api/inbound-leads/' + sel.dataset.id + '/status', {status: sel.value});
        showToast('Inbound lead updated');
        loadInboundLeads().catch(() => {});
      } catch (e) { showError(e.message); }
    });
  });
}


let callListRows = [];
let callListActiveDot = null;


function parseImportCsv(text) {
  const lines = text.split(/\r?\n/).map(l => l.trim()).filter(Boolean);
  if (!lines.length) return [];
  let start = 0;
  let cols = ['email','company','officer','phone','state'];
  const first = lines[0].toLowerCase();
  if (first.includes('email') && first.includes(',')) {
    cols = lines[0].split(',').map(c => c.trim().toLowerCase().replace(/[^a-z]/g, ''));
    start = 1;
  }
  const pick = (parts, names) => { for (const n of names) { const i = cols.indexOf(n); if (i >= 0 && parts[i]) return parts[i].trim(); } return ''; };
  const rows = [];
  for (let i = start; i < lines.length; i++) {
    const parts = lines[i].split(',').map(p => p.trim().replace(/^"|"$/g, ''));
    const email = pick(parts, ['email','emailaddress','mail']) || parts[0] || '';
    rows.push({
      email,
      company: pick(parts, ['company','companyname','name','legalname']),
      officer: pick(parts, ['officer','firstname','contact','owner']),
      phone: pick(parts, ['phone','phonenumber','tel','cell']),
      state: pick(parts, ['state','st']),
    });
  }
  return rows.filter(r => r.email && r.email.includes('@'));
}

async function loadBroadcastPanel() {
  const tplSel = $('bcTemplate');
  if (!tplSel) return;
  try {
    await ensureCrmMeta();
    tplSel.innerHTML = (crmMeta.templates || []).filter(t => t.active && t.channel === 'email').map(t => `<option value="${t.id}">${esc(t.name)}</option>`).join('');
    const campSel = $('bcCampaign');
    if (campSel) {
      const camps = await fetchJson('/api/ses/campaigns').catch(() => null);
      const rows = (camps && (camps.rows || camps.campaigns || camps)) || [];
      if (Array.isArray(rows)) {
        campSel.innerHTML = '<option value="">No campaign</option>' + rows.filter(c => c.active).map(c => `<option value="${c.id}">${esc(c.name || ('campaign ' + c.id))}</option>`).join('');
      }
    }
    const hist = await fetchJson('/api/outreach/broadcasts').catch(() => ({rows: []}));
    const box = $('bcHistory');
    if (box) box.innerHTML = (hist.rows || []).slice(0, 5).map(b => `${esc((b.created_at || '').slice(0, 16).replace('T', ' '))} — ${esc(b.template_name || 'template')} → ${esc(b.audience)} (${b.recipients} recipients)`).join('<br>');
  } catch (e) { /* non-fatal */ }
}

async function loadCallList() {
  const queue = $('callListQueue');
  if (!queue) return;
  try {
    const data = await fetchJson('/api/outreach/call-list');
    callListRows = data.rows || [];
    setTabCount('calllistView', callListRows.length || 0);
    if (!callListRows.length) {
      queue.innerHTML = '<div class="empty">No warm leads right now — they appear here when carriers open your emails.</div>';
      $('callListActive').innerHTML = '<div class="empty">Nothing to dial.</div>';
      return;
    }
    queue.innerHTML = callListRows.map((r, i) => `
      <div class="cl-item${String(r.dot_number) === String(callListActiveDot) ? ' cl-selected' : ''}" data-dot="${esc(r.dot_number)}" data-idx="${i}">
        <div class="cl-name">${esc(r.company_name || r.dot_number)}</div>
        <div class="cl-sub">${r.opens} open${r.opens === 1 ? '' : 's'}${r.last_reply_at ? ' · <strong>replied</strong>' : ''}${r.state ? ' · ' + esc(r.state) : ''}</div>
      </div>`).join('');
    queue.querySelectorAll('.cl-item').forEach(el => el.addEventListener('click', () => {
      callListActiveDot = el.dataset.dot;
      renderCallListActive();
      queue.querySelectorAll('.cl-item').forEach(x => x.classList.toggle('cl-selected', x.dataset.dot === el.dataset.dot));
    }));
    if (!callListActiveDot || !callListRows.find(r => String(r.dot_number) === String(callListActiveDot))) {
      callListActiveDot = callListRows[0].dot_number;
    }
    renderCallListActive();
  } catch (e) {
    queue.innerHTML = `<div class="empty">${esc(e.message)}</div>`;
  }
}

function renderCallListActive() {
  const box = $('callListActive');
  const r = callListRows.find(x => String(x.dot_number) === String(callListActiveDot));
  if (!box || !r) return;
  const phone = (r.cell_phone || r.phone || '').trim();
  const officer = (r.company_officer || '').trim();
  const first = officer ? officer.split(/\s+/)[0] : '';
  box.innerHTML = `
    <div class="cl-card">
      <div class="cl-card-head">
        <div>
          <div class="cl-company">${esc(r.company_name || '')}</div>
          <div class="cl-meta">DOT ${esc(r.dot_number)}${r.state ? ' · ' + esc(r.state) : ''}${r.power_units ? ' · ' + esc(String(r.power_units)) + ' trucks' : ''}${officer ? ' · ' + esc(officer) : ''}</div>
        </div>
        <div class="cl-score">score ${r.score}</div>
      </div>
      <a class="cl-phone" href="tel:${esc(phone)}">${esc(phone || 'no phone on file')}</a>
      ${r.local ? `<div class="cl-stats" style="color:${r.local.callable_now ? 'var(--green,#2a2)' : 'var(--red,#c22)'}">Carrier local time: ${esc(r.local.local_time)} ${esc(r.local.tz)} — ${r.local.callable_now ? 'within calling hours' : 'outside 8am-9pm local'}</div>` : ''}
      <div class="cl-stats">${r.opens} email open${r.opens === 1 ? '' : 's'} · ${r.total_sends} sent${r.last_open ? ' · last open ' + esc(String(r.last_open).slice(0, 16).replace('T', ' ')) : ''}${r.last_reply_at ? ' · <strong>REPLIED ' + esc(String(r.last_reply_at).slice(0, 10)) + '</strong>' : ''}</div>
      ${first ? `<div class="cl-script">Opener: "Hi ${esc(first)}, this is Stan from Truck Provider — you opened a couple of my emails about flatbed dispatch. Got two minutes?"</div>` : ''}
      <textarea id="callNotes" rows="2" placeholder="Notes from the call…"></textarea>
      <div style="display:flex;gap:8px;align-items:center;margin-top:4px"><label class="filter-label" style="margin:0">Next call date</label><input type="date" id="nextCallDate" /></div>
      <div class="cl-outcomes">
        <button class="button secondary cl-outcome" data-outcome="no_answer">No answer</button>
        <button class="button secondary cl-outcome" data-outcome="left_voicemail">Voicemail</button>
        <button class="button secondary cl-outcome" data-outcome="talked_callback">Call back later</button>
        <button class="button secondary cl-outcome" data-outcome="wrong_number">Wrong number</button>
        <button class="button primary cl-outcome" data-outcome="talked_interested">Interested!</button>
        <button class="button danger cl-outcome" data-outcome="talked_not_interested">Not interested</button>
      </div>
      <div class="cl-nav-row"><button class="button secondary" id="clSkip">Skip →</button><span class="muted" id="clStatus"></span></div>
    </div>`;
  box.querySelectorAll('.cl-outcome').forEach(btn => btn.addEventListener('click', async () => {
    btn.disabled = true;
    try {
      const res = await postJson('/api/outreach/call-log', {
        dot_number: r.dot_number,
        outcome: btn.dataset.outcome,
        notes: ($('callNotes')?.value || '').trim(),
        next_call_date: $('nextCallDate')?.value || '',
        phone: phone || '',
      });
      showToast(btn.dataset.outcome === 'talked_interested' ? 'Logged — moved to positive. Follow up fast!' : 'Call logged');
      callListRows = callListRows.filter(x => String(x.dot_number) !== String(r.dot_number));
      callListActiveDot = callListRows.length ? callListRows[0].dot_number : null;
      await loadCallList();
    } catch (e) { showError(e.message); btn.disabled = false; }
  }));
  const skip = $('clSkip');
  if (skip) skip.addEventListener('click', () => {
    const idx = callListRows.findIndex(x => String(x.dot_number) === String(callListActiveDot));
    if (callListRows.length > 1) {
      callListActiveDot = callListRows[(idx + 1) % callListRows.length].dot_number;
      renderCallListActive();
      $('callListQueue')?.querySelectorAll('.cl-item').forEach(x => x.classList.toggle('cl-selected', x.dataset.dot === String(callListActiveDot)));
    }
  });
}

const SECTIONS = {
  inbox: { tabs: [
    { view: 'inboxView', hash: 'replies', label: 'Replies' },
    { view: 'inboundView', hash: 'applications', label: 'Inbound applications' },
  ]},
  todo: { tabs: [
    { view: 'calllistView', hash: 'calls', label: 'Calls' },
    { view: 'tasksView', hash: 'tasks', label: 'Tasks' },
  ]},
  leads: { tabs: [
    { view: 'leadsView', hash: 'search', label: 'Search' },
    { view: 'outreachView', hash: 'queue', label: 'Outreach queue' },
  ]},
  campaigns: { tabs: [
    { view: 'templatesView', hash: 'funnels', label: 'Funnels & templates' },
    { view: 'broadcastsView', hash: 'broadcasts', label: 'Broadcasts' },
  ]},
  settings: { tabs: [
    { view: 'settingsView', hash: 'settings', label: 'Settings' },
    { view: 'activityView', hash: 'activity', label: 'Activity' },
  ]},
};
const VIEW_SECTION = {};
Object.entries(SECTIONS).forEach(([sec, def]) => def.tabs.forEach(t => { VIEW_SECTION[t.view] = sec; }));
const VIEW_HASHES = {dashboardView:'dashboard', inboxView:'inbox/replies', inboundView:'inbox/applications', calllistView:'todo/calls', tasksView:'todo/tasks', pipelineView:'pipeline', leadsView:'leads/search', outreachView:'leads/queue', templatesView:'campaigns/funnels', broadcastsView:'campaigns/broadcasts', analyticsView:'analytics', settingsView:'settings/settings', activityView:'settings/activity'};
const HASH_VIEWS = Object.fromEntries(Object.entries(VIEW_HASHES).map(([k, v]) => [v, k]));
const OLD_HASH_REDIRECTS = {inbox:'inbox/replies', calls:'todo/calls', tasks:'todo/tasks', leads:'leads/search', queue:'leads/queue', inbound:'inbox/applications', templates:'campaigns/funnels', broadcasts:'campaigns/broadcasts', settings:'settings/settings', activity:'settings/activity', calllist:'todo/calls'};
const tabCounts = {};
let tasksDueCount = 0;
function setTabCount(viewId, n) {
  tabCounts[viewId] = n || 0;
  const el = $('tabCount-' + viewId);
  if (el) el.textContent = n ? fmtNum(n) : '';
  updateNavBadges();
}
function refreshTabCountSpans() {
  Object.keys(tabCounts).forEach(v => {
    const el = $('tabCount-' + v);
    if (el) el.textContent = tabCounts[v] ? fmtNum(tabCounts[v]) : '';
  });
}
function updateNavBadges() {
  const ic = $('inboxCount');
  if (ic) ic.textContent = ((tabCounts.inboxView || 0) + (tabCounts.inboundView || 0)) || '';
  const tc = $('todoCount');
  if (tc) tc.textContent = tasksDueCount || '';
}
let cachedMe = null;
async function fetchMe() {
  if (cachedMe) return cachedMe;
  try { cachedMe = await fetchJson('/api/me'); } catch (e) { cachedMe = { email: '', is_admin: false }; }
  window._isAdmin = !!(cachedMe && cachedMe.is_admin);
  return cachedMe;
}
// ---- workspace-aware settings context card ----
// The settings tab must reflect the dropdown selection: when a workspace is selected,
// show ITS brand identity + activation state at the top, and label the rest as global.
async function renderSettingsWorkspaceContext() {
  const view = $('settingsView');
  if (!view) return;
  const old = $('settingsWsCard'); if (old) old.remove();
  const oldLbl = $('settingsGlobalLabel'); if (oldLbl) oldLbl.remove();
  const wid = currentWorkspaceId();
  if (!wid) return;
  let list = window._wsListCache || [];
  if (!list.length) {
    // switcher hasn't populated yet (direct #settings/settings load) — fetch honestly
    try { const r = await fetch('/api/workspaces'); if (r.ok) list = ((await r.json()) || {}).workspaces || []; } catch (e) {}
  }
  let ws = null;
  list.forEach(w => { if (String(w.id) === String(wid)) ws = w; });
  if (!ws) return; // list not loaded yet — the re-render pass will catch it
  window._wsBrandData = window._wsBrandData || {};
  window._wsBrandData[ws.id] = ws;
  const hdr = view.querySelector('.section-header');
  if (!hdr) return;
  const postal = (ws.postal_address || '').trim();
  const sig = (ws.signature_block || '').trim();
  const card = document.createElement('div');
  card.id = 'settingsWsCard';
  card.className = 'crm-card';
  card.style.cssText = 'margin:10px 0;padding:12px 14px;border-left:4px solid ' + esc(ws.visual_color || '#3b82f6');
  card.innerHTML = '<div style="display:flex;justify-content:space-between;align-items:flex-start;gap:10px;flex-wrap:wrap">'
    + '<div><strong>Workspace: ' + esc(ws.name) + '</strong>'
    + ' <span class="muted" style="font-size:11px">' + esc(ws.status || '') + '</span>'
    + '<div style="font-size:12px;margin-top:6px">Postal identity: '
    + (postal ? esc(postal) : '<span style="color:#b45309">not configured — the global fallback applies to this workspace\'s mail</span>')
    + '</div>'
    + '<div style="font-size:12px;margin-top:2px">Signature block: ' + (sig ? 'configured' : '<span class="muted">none</span>') + '</div>'
    + '<div style="font-size:12px;margin-top:8px;border-top:1px solid var(--border,#333);padding-top:8px">'
    + 'Send hours override: <input id="wsWinStart" type="time" style="width:90px;font-size:12px" aria-label="Workspace window start"> &ndash; '
    + '<input id="wsWinEnd" type="time" style="width:90px;font-size:12px" aria-label="Workspace window end"> '
    + '<button class="button secondary" id="wsWinSave" style="padding:1px 8px;font-size:11px">save</button> '
    + '<button class="button secondary" id="wsWinClear" style="padding:1px 8px;font-size:11px">clear override</button>'
    + '<div class="muted" style="font-size:11px;margin-top:2px" id="wsWinNote">loading&hellip;</div>'
    + '</div></div>'
    + '<button class="button secondary" id="settingsWsBrandBtn" style="white-space:nowrap">Edit brand identity</button>'
    + '</div>';
  hdr.insertAdjacentElement('afterend', card);
  const btn = $('settingsWsBrandBtn');
  if (btn) btn.onclick = () => window._wsBrandEdit(ws.id);
  // send-hours override editor — loads effective/override state, writes through the admin-only API
  (async () => {
    const note = $('wsWinNote');
    try {
      const r = await fetch('/api/ses/workspace-settings/' + ws.id);
      if (!r.ok) { if (note) note.textContent = 'override state unavailable (' + r.status + ')'; return; }
      const data = await r.json();
      const ov = data.overrides || {};
      const eff = data.effective || {};
      const gs = $('wsWinStart'), ge = $('wsWinEnd');
      if (gs) gs.value = ov.send_window_start || '';
      if (ge) ge.value = ov.send_window_end || '';
      if (note) note.textContent = (ov.send_window_start || ov.send_window_end)
        ? 'override active: ' + (ov.send_window_start || '?') + ' - ' + (ov.send_window_end || '?') + ' for this workspace only'
        : 'no override — the global window applies (' + (eff.send_window_start || '?') + ' - ' + (eff.send_window_end || '?') + ')';
      const save = $('wsWinSave');
      if (save) save.onclick = async () => {
        const payload = {};
        if (($('wsWinStart') || {}).value) payload.send_window_start = $('wsWinStart').value;
        if (($('wsWinEnd') || {}).value) payload.send_window_end = $('wsWinEnd').value;
        if (!Object.keys(payload).length) { if (note) note.textContent = 'set at least one time — or use clear override'; return; }
        const wr = await fetch('/api/ses/workspace-settings/' + ws.id, {
          method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(payload),
        });
        if (note) note.textContent = wr.ok ? 'saved — takes effect on the next dispatch pass' : 'save rejected (' + wr.status + ') — primary admin only';
        if (wr.ok) renderSettingsWorkspaceContext();
      };
      const clr = $('wsWinClear');
      if (clr) clr.onclick = async () => {
        const wr = await fetch('/api/ses/workspace-settings/' + ws.id, {
          method: 'POST', headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ send_window_start: null, send_window_end: null }),
        });
        if (wr.ok) { renderSettingsWorkspaceContext(); } else if (note) note.textContent = 'clear rejected (' + wr.status + ')';
      };
    } catch (e) { if (note) note.textContent = 'override state unavailable'; }
  })();
  // everything below this point is shared infrastructure — label it honestly
  const grid = view.querySelector('.template-grid');
  if (grid) {
    const lbl = document.createElement('div');
    lbl.id = 'settingsGlobalLabel';
    lbl.className = 'muted';
    lbl.style.cssText = 'font-size:12px;margin:14px 0 6px;font-weight:600';
    lbl.textContent = 'Global settings below — shared across ALL workspaces';
    grid.parentNode.insertBefore(lbl, grid);
  }
}

async function applySettingsRole() {
  renderSettingsWorkspaceContext();
  const me = await fetchMe();
  const view = $('settingsView');
  if (!view) return;
  // admins: strip any previous read-only state
  if (me.is_admin) {
    applySettingsRole._passes = 99;
    view.classList.remove('settings-readonly');
    view.querySelectorAll('[data-ro-disabled]').forEach(el => { el.disabled = false; delete el.dataset.roDisabled; });
    const old = $('settingsRoNotice'); if (old) old.remove();
    return;
  }
  view.classList.add('settings-readonly');
  if (!$('settingsRoNotice')) {
    const notice = document.createElement('div');
    notice.id = 'settingsRoNotice';
    notice.className = 'settings-ro-notice';
    notice.innerHTML = '🔒 View only — only the primary admin (' + esc(me.primary_admin || 'stan@truckprovider.com') + ') can change settings. You are signed in as ' + esc(me.email || '') + '.';
    const hdr = view.querySelector('.section-header');
    if (hdr) hdr.insertAdjacentElement('afterend', notice); else view.prepend(notice);
  }
  // disable every interactive control inside the settings view; values stay visible
  view.querySelectorAll('input, select, textarea, button').forEach(el => {
    if (!el.disabled) { el.disabled = true; el.dataset.roDisabled = '1'; }
  });
  view.querySelectorAll('a').forEach(el => { el.style.pointerEvents = 'none'; el.style.opacity = '.5'; });
  // controls render asynchronously — re-apply the lock as async sections settle (bounded)
  applySettingsRole._passes = (applySettingsRole._passes || 0) + 1;
  if (applySettingsRole._passes < 4) {
    setTimeout(() => {
      if (!$('settingsView')?.classList.contains('hidden')) applySettingsRole().catch(() => {});
      else applySettingsRole._passes = 0;
    }, 1200);
  } else {
    applySettingsRole._passes = 0;
  }
}
function openSection(sec) {
  const def = SECTIONS[sec];
  if (!def) return;
  let view = def.tabs[0].view;
  try {
    const last = localStorage.getItem('lastTab-' + sec);
    if (last && def.tabs.some(t => t.view === last)) view = last;
  } catch (e) {}
  switchView(view);
}
let lastViewActivation = { view: null, at: 0 };
function switchView(viewId, skipHash) {
  if (viewId !== 'templatesView' && _templateEditorDirty()) {
    const g = _getTemplateGuard();
    if (g) { g.requestNavigation(() => { _markTemplateClean(); switchView(viewId, skipHash); }); return; }
  }
  const nowMs = Date.now();
  const alreadyVisible = !document.getElementById(viewId)?.classList.contains('hidden');
  if (alreadyVisible && lastViewActivation.view === viewId && nowMs - lastViewActivation.at < 400) return;
  lastViewActivation = { view: viewId, at: nowMs };
  document.querySelectorAll('.modal').forEach(m => m.classList.add('hidden'));
  document.querySelectorAll('.view-section').forEach(v => v.classList.toggle('hidden', v.id !== viewId));
  const sec = VIEW_SECTION[viewId];
  const strip = $('sectionTabs');
  if (sec && strip) {
    strip.classList.remove('hidden');
    strip.innerHTML = SECTIONS[sec].tabs.map(t => `<button class="section-tab${t.view === viewId ? ' active' : ''}" data-tabview="${t.view}" role="tab" type="button">${esc(t.label)} <span class="stab-count" id="tabCount-${t.view}"></span></button>`).join('');
    strip.querySelectorAll('.section-tab').forEach(b => b.addEventListener('click', () => switchView(b.dataset.tabview)));
    refreshTabCountSpans();
    try { localStorage.setItem('lastTab-' + sec, viewId); } catch (e) {}
  } else if (strip) {
    strip.classList.add('hidden');
    strip.innerHTML = '';
  }
  document.querySelectorAll('.nav-tab').forEach(t => t.classList.toggle('active', t.dataset.view === viewId || (!!sec && t.dataset.section === sec)));
  document.querySelectorAll('.mtab').forEach(t => t.classList.toggle('active', t.dataset.view === viewId || (!!sec && t.dataset.section === sec)));
  if (!skipHash && VIEW_HASHES[viewId] && location.hash !== '#' + VIEW_HASHES[viewId]) {
    history.pushState(null, '', '#' + VIEW_HASHES[viewId]);
  }
  const sg = $('statsGrid');
  if (sg) sg.style.display = '';
  if (viewId === 'cyberView') {
    loadCyberPanel().catch(e => showToast(e.message));
  }
  if (viewId === 'inboundView') {
    loadInboundLeads().catch(e => showToast(e.message));
  }
  if (viewId === 'outreachView') {
    ensureCrmMeta().then(() => { loadOutreachQueue(); renderHotPipeline(); }).catch(e => showToast(e.message));
    loadSesMessages();
    loadDueTasksStrip().catch(() => {});
    loadTodayPreview().catch(() => {});
    fetch('/api/outreach/queue-summary' + (currentWorkspaceId() ? '?workspace=' + currentWorkspaceId() : '')).then(r => r.json()).then(s => {
      const el = $('queueSummary');
      if (!el) return;
      const stepBits = s.by_step.map(x => `<span class="qs-pill">step ${x.step}: <strong>${x.count}</strong></span>`).join('');
      el.innerHTML = `<span class="qs-pill qs-total"><strong>${s.total.toLocaleString()}</strong> total leads</span><span class="qs-pill"><strong>${s.active.toLocaleString()}</strong> active in funnel</span>` + stepBits +
        (s.by_status.positive ? `<span class="qs-pill qs-hot"><strong>${s.by_status.positive}</strong> positive</span>` : '') +
        (s.by_status.replied ? `<span class="qs-pill"><strong>${s.by_status.replied}</strong> replied</span>` : '') +
        `<span class="qs-pill qs-dead" title="Finished all 45 days of funnel steps without replying — no further automatic contact"><strong>${s.by_status.nurture || 0}</strong> cycle complete</span>`;
    }).catch(() => {});
  } else if (viewId === 'templatesView') {
    (window.renderCampaigns || function(){return Promise.resolve();})().catch(() => {});
    ensureCrmMeta().then(() => {
      renderTemplateList(els.templateId.value || null);
      renderSequenceList(els.sequenceId.value || null);
    }).catch(e => showToast(e.message));
    refreshTemplateStats().then(() => renderTemplateList(els.templateId.value || null)).catch(() => {});
  } else if (viewId === 'sendingView' || viewId === 'settingsView') {
    loadSesStatus(false).catch(() => {});
    loadSenderAccounts();
    (window.loadPostmaster || function(){return Promise.resolve();})().catch(() => {});
    loadSesDomains();
    loadAutomationSettings().catch(() => {});
    applySettingsRole().catch(() => {});
  } else if (viewId === 'analyticsView') {
    loadSesAnalytics();
  } else if (viewId === 'inboxView') {
    loadInbox().catch(e => showError(e.message));
    loadSesReplies().catch(() => {});
  } else if (viewId === 'tasksView') {
    loadTasksTab().catch(() => {});
  } else if (viewId === 'broadcastsView') {
    loadBroadcastPanel().catch(() => {});
  } else if (viewId === 'activityView') {
    loadActivity().catch(() => {});
  } else if (viewId === 'dashboardView') {
    loadDashboard().catch(() => {});
    loadWarmupStrip().catch(() => {});
    loadSendHealth().catch(() => {});
  } else if (viewId === 'pipelineView') {
    loadPipeline().catch(() => {}); loadDeals().catch(() => {});
  } else if (viewId === 'calllistView') {
    loadCallList().catch(() => {});
  }
}



const SPAM_WORDS = ['free money','act now','limited time','guarantee','guaranteed','no obligation','risk-free','winner','cash bonus','100% free','click here','buy now','urgent','amazing offer','once in a lifetime','make money','earn extra','no catch','double your','get rich','million dollars','best price','lowest price','save big','discount offer','apply now','congratulations','you have been selected','pre-approved','no fees','zero risk','incredible deal','act immediately','don\'t miss out','exclusive offer'];
function runSpamCheck() {
  const box = $('spamCheck');
  if (!box) return;
  const subj = $('templateSubject')?.value || '';
  const body = $('templateBody')?.value || '';
  const text = (subj + ' ' + body).toLowerCase();
  if (!text.trim()) { box.innerHTML = ''; return; }
  const hits = SPAM_WORDS.filter(w => text.includes(w));
  const flags = [];
  let score = 100;
  if (hits.length) { score -= hits.length * 8; flags.push('trigger phrases: ' + hits.slice(0, 5).join(', ')); }
  const caps = (subj + ' ' + body).match(/\b[A-Z]{4,}\b/g) || [];
  const capsReal = caps.filter(w => !['USDOT','FMCSA','IFTA','ELD','USA','CDL','MC'].includes(w));
  if (capsReal.length > 1) { score -= 10; flags.push('ALL-CAPS words (' + capsReal.slice(0, 3).join(', ') + ') read as shouting to filters'); }
  const excl = (text.match(/!/g) || []).length;
  if (excl > 2) { score -= 8; flags.push(excl + ' exclamation marks — keep to 1-2'); }
  if (subj.includes('!')) { score -= 6; flags.push('exclamation in subject line'); }
  const links = (body.match(/https?:\/\//g) || []).length;
  if (links > 2) { score -= 10; flags.push(links + ' links — more than 2 hurts placement'); }
  const emoji = (body.match(/[\u{1F300}-\u{1FAFF}\u{2600}-\u{27BF}]/gu) || []).length;
  if (emoji > 2) { score -= 6; flags.push(emoji + ' emojis trigger bulk-mail heuristics'); }
  const words = body.split(/\s+/).filter(Boolean).length;
  if (words > 250) { score -= 5; flags.push(words + ' words — cold emails over ~150 underperform'); }
  score = Math.max(0, score);
  const cls = score >= 85 ? 'spam-clean' : 'spam-warn';
  const label = score >= 85 ? '✓ low spam risk' : score >= 65 ? 'moderate spam risk' : 'HIGH spam risk';
  box.innerHTML = `<div class="${cls}"><strong>${label} — ${score}/100</strong>` +
    (flags.length ? '<br>' + flags.map(esc).join('<br>') : ' — no risk patterns detected') + '</div>';
}



let auditPage = 0;
const AUDIT_PAGE_SIZE = 20;
async function loadAudit() {
  const box = $('auditFeed');
  if (!box) return;
  const action = $('auditFilter')?.value || '';
  try {
    const data = await fetchJson('/api/audit-log?limit=' + AUDIT_PAGE_SIZE + '&offset=' + (auditPage * AUDIT_PAGE_SIZE) + (action ? '&action=' + encodeURIComponent(action) : ''));
    const sel = $('auditFilter');
    if (sel && sel.options.length <= 1) {
      (data.actions || []).forEach(a => {
        const o = document.createElement('option');
        o.value = a; o.textContent = a;
        sel.appendChild(o);
      });
      sel.addEventListener('change', () => { auditPage = 0; loadAudit().catch(() => {}); });
    }
    const rowsHtml = (data.rows || []).map(r =>
      `<div class="activity-row"><span class="activity-time">${esc(fmtCT(r.created_at, true) + ' CT')}</span><span class="activity-dot">◈</span><span class="activity-notes"><strong>${esc(r.action)}</strong> — ${esc(r.email || 'unknown')}${r.detail ? ' · ' + esc((r.detail || '').slice(0,150)) : ''}</span></div>`
    ).join('') || '<div class="empty">No audit entries yet.</div>';
    const total = data.total || 0;
    const pages = Math.max(1, Math.ceil(total / AUDIT_PAGE_SIZE));
    const pg = `<div class="activity-pager" style="display:flex;gap:10px;align-items:center;margin-top:8px">
      <button class="button secondary small" id="auditPrev" ${auditPage <= 0 ? 'disabled' : ''}>← Newer</button>
      <span class="muted">page ${auditPage + 1} of ${pages} · ${total.toLocaleString()} entries</span>
      <button class="button secondary small" id="auditNext" ${auditPage >= pages - 1 ? 'disabled' : ''}>Older →</button></div>`;
    box.innerHTML = rowsHtml + pg;
    $('auditPrev')?.addEventListener('click', () => { if (auditPage > 0) { auditPage--; loadAudit().catch(() => {}); } });
    $('auditNext')?.addEventListener('click', () => { auditPage++; loadAudit().catch(() => {}); });
  } catch (e) { box.innerHTML = `<div class="empty">${esc(e.message)}</div>`; }
}


let activityPage = 0;
const ACT_PAGE_SIZE = 20;
async function loadActivity() {
  loadAudit().catch(() => {});
  const box = $('activityFeed');
  if (!box) return;
  box.innerHTML = '<div class="empty">Loading…</div>';
  try {
    const data = await fetchJson('/api/outreach/activity?limit=' + ACT_PAGE_SIZE + '&offset=' + (activityPage * ACT_PAGE_SIZE));
    const iconMap = {sent:'✉', reply_received:'↩', auto_queued:'＋', bulk_status_change:'⇄', email_validation_failed:'⚠'};
    const rowsHtml = (data.rows || []).map(r => {
      const icon = iconMap[r.event_type] || '·';
      return `<div class="activity-row"><span class="activity-time">${esc(fmtCT(r.created_at, true) + ' CT')}</span><span class="activity-dot">${icon}</span><span class="activity-notes"><strong>${esc(r.event_type)}</strong> — ${esc(r.company || r.dot_number || '')}${r.notes ? ' · ' + esc((r.notes || '').slice(0,150)) : ''}</span></div>`;
    }).join('') || '<div class="empty">No activity yet.</div>';
    const total = data.total || 0;
    const pages = Math.max(1, Math.ceil(total / ACT_PAGE_SIZE));
    const pg = `<div class="activity-pager" style="display:flex;gap:10px;align-items:center;margin-top:8px">
      <button class="button secondary small" id="actPrev" ${activityPage <= 0 ? 'disabled' : ''}>← Newer</button>
      <span class="muted">page ${activityPage + 1} of ${pages} · ${total.toLocaleString()} events</span>
      <button class="button secondary small" id="actNext" ${activityPage >= pages - 1 ? 'disabled' : ''}>Older →</button></div>`;
    box.innerHTML = rowsHtml + pg;
    $('actPrev')?.addEventListener('click', () => { if (activityPage > 0) { activityPage--; loadActivity().catch(() => {}); } });
    $('actNext')?.addEventListener('click', () => { activityPage++; loadActivity().catch(() => {}); });
  } catch (e) { box.innerHTML = `<div class="empty">${esc(e.message)}</div>`; }
}


async function loadOpenHeatmap() {
  const host = $('sesAnalytics');
  if (!host) return;
  try {
    const d = await fetchJson('/api/ses/open-heatmap');
    if (!d.total) return;
    const days = ['Mon','Tue','Wed','Thu','Fri','Sat','Sun'];
    const max = Math.max(1, ...d.grid.flat());
    let rowsHtml = '';
    for (let wd = 0; wd < 7; wd++) {
      const cells = [];
      for (let h = 7; h <= 19; h++) {
        const v = d.grid[wd][h];
        const intensity = v / max;
        cells.push(`<div class="hm-cell" style="opacity:${v ? (0.25 + 0.75 * intensity) : 0.08}" title="${days[wd]} ${h}:00 CT — ${v} opens">${v || ''}</div>`);
      }
      rowsHtml += `<div class="hm-row"><span class="hm-day">${days[wd]}</span>${cells.join('')}</div>`;
    }
    const hours = Array.from({length: 13}, (_, i) => `<span class="hm-hr">${i + 7}</span>`).join('');
    const wrap = document.createElement('div');
    wrap.className = 'ana-sec';
    wrap.innerHTML = `<h4>When carriers actually open (Central time, human opens only)</h4>
      <div class="hm-wrap"><div class="hm-row hm-head"><span class="hm-day"></span>${hours}</div>${rowsHtml}</div>
      <div class="ana-note" style="margin-top:6px">${d.total} human opens in 45 days · peak hour ${d.best_hour_ct}:00 CT — send window already covers 7am-7pm; this map shows where concentration builds as data accumulates.</div>`;
    host.appendChild(wrap);
  } catch (e) { /* non-fatal */ }
}

async function loadTodayPreview() {
  const box = $('todayPreview');
  if (!box) return;
  try {
    const data = await fetchJson('/api/outreach/today-preview');
    const ctHour = (h) => { let x = (Number(h) - 6 + 24) % 24; const ap = x >= 12 ? 'pm' : 'am'; x = x % 12 || 12; return x + ap; };
    const upcoming = (data.by_hour || []).map(h => `${h.c} around ${ctHour(h.hour)} CT`).join(' · ');
    box.style.display = 'block';
    box.innerHTML = `<strong>Today:</strong> ${data.sent_today} sent · ${data.total_pending} total pending${upcoming ? ' · next up: ' + upcoming : ''}`;
  } catch (e) { box.style.display = 'none'; }
}



const FILTER_IDS = ['dateFrom','dateTo','fleetMin','fleetMax','countryFilter','stateFilter','fitFilter','freightFilter','contactFilter','pipelineFilter','authorityFilter','sourceFilter','sortFilter','searchInput'];
function collectFilters() {
  const out = {};
  FILTER_IDS.forEach(id => { const el = $(id); if (el) out[id] = el.value; });
  const seg = document.querySelector('#monthsSegment button.active');
  if (seg) out._seg = seg.dataset.days;
  return out;
}
function restoreFilters(f) {
  FILTER_IDS.forEach(id => { const el = $(id); if (el && f[id] !== undefined) el.value = f[id]; });
  if (f._seg !== undefined) {
    document.querySelectorAll('#monthsSegment button').forEach(b => b.classList.toggle('active', b.dataset.days === f._seg));
  }
}
function getSavedFilters() { try { return JSON.parse(localStorage.getItem('fmcsa_saved_filters') || '[]'); } catch { return []; } }
function renderSavedFilters() {
  const sel = $('savedFilterSelect');
  if (!sel) return;
  const saved = getSavedFilters();
  sel.innerHTML = '<option value="">Saved filters…</option>' + saved.map((s, i) => `<option value="${i}">${esc(s.name)}</option>`).join('');
}
function saveCurrentFilter() {
  const name = prompt('Name for this filter set (e.g. "Fresh 30-day flatbeds"):');
  if (!name) return;
  const saved = getSavedFilters();
  saved.push({name, filters: collectFilters()});
  localStorage.setItem('fmcsa_saved_filters', JSON.stringify(saved));
  renderSavedFilters();
  showToast('Filter saved');
}
function applySavedFilter() {
  const sel = $('savedFilterSelect');
  const i = sel.value;
  if (i === '') return;
  const saved = getSavedFilters();
  if (!saved[i]) return;
  restoreFilters(saved[i].filters);
  loadLeads().catch(e => showToast(e.message));
}


function renderHotPipeline() {
  const box = $('hotPipeline');
  if (!box || !crmMeta || !crmMeta.counts) return;
  const stages = [
    ['positive', 'Positive', 'hot'],
    ['interested', 'Interested', 'hot'],
    ['negotiating', 'Negotiating', 'hot'],
    ['replied', 'Replied — needs review', 'warm'],
    ['signed', 'Signed', 'good'],
    ['active', 'Active carriers', 'good'],
  ];
  const chips = stages.filter(([k]) => (crmMeta.counts[k] || 0) > 0).map(([k, label, cls]) =>
    `<span class="hot-chip hot-${cls}" data-stage="${k}">${label} <strong>${crmMeta.counts[k]}</strong></span>`
  );
  if (!chips.length) { box.innerHTML = ''; return; }
  box.innerHTML = '<span class="hot-label">Pipeline:</span>' + chips.join('');
  box.querySelectorAll('.hot-chip').forEach(chip => chip.addEventListener('click', () => {
    if (els.queueStatus) { els.queueStatus.value = chip.dataset.stage === 'replied' ? 'all' : chip.dataset.stage; loadOutreachQueue().catch(() => {}); }
  }));
}



async function loadWarmupStrip() {
  const grid = $('statsGrid');
  if (!grid || $('warmupCard')) return;
  try {
    const data = await fetchJson('/api/ses/sender-accounts');
    const accs = (data.accounts || []).filter(a => a.enabled && a.provider === 'ses');
    if (!accs.length) return;
    const totalCap = accs.reduce((s, a) => s + (a.effective_cap || 0), 0);
    const dates = accs.map(a => a.ramp_start || a.created_at).filter(Boolean).sort();
    const earliest = dates[0] ? new Date(dates[0].replace(' ', 'T')) : new Date();
    const perIdentityNeed = Math.min(200, Math.max(8, 2000 / accs.length));
    const daysNeeded = Math.min(48, Math.max(0, Math.ceil((perIdentityNeed - 8) / 4)));
    const days = Math.max(0, (Date.now() - earliest.getTime()) / 86400000);
    const fullAt = new Date(earliest.getTime() + daysNeeded * 86400000);
    const done = days >= daysNeeded;
    const card = document.createElement('div');
    card.className = 'stat-card';
    card.id = 'warmupCard';
    card.innerHTML = `<div class="stat-value">${fmtNum(totalCap)}/day</div><div class="stat-label">warmup capacity${done ? ' — FULL SPEED' : ` — full ~2,000/day around ${fullAt.toLocaleDateString('en-US', {month: 'short', day: 'numeric'})}`}</div>`;
    grid.appendChild(card);
  } catch (e) { /* non-fatal */ }
}

async function loadDashboard() {
  const greet = $('dashGreeting');
  if (!greet) return;
  const hr = new Date().getHours();
  greet.textContent = hr < 12 ? 'Morning briefing' : hr < 18 ? 'Afternoon briefing' : 'Evening briefing';
  $('dashDateLine').textContent = new Date().toLocaleDateString('en-US', {weekday: 'long', month: 'long', day: 'numeric'});
  try {
    const [meta, today, replies, warm, tasks, inbound] = await Promise.all([
      fetchJson('/api/outreach/meta').catch(() => null),
      fetchJson('/api/outreach/today-preview').catch(() => null),
      fetchJson('/api/ses/replies?limit=100').catch(() => ({rows: []})),
      fetchJson('/api/ses/warm-leads').catch(() => ({rows: []})),
      fetchJson('/api/outreach/tasks').catch(() => ({rows: []})),
      fetchJson('/api/inbound-leads').catch(() => ({rows: []})),
    ]);
    const signed = await fetchJson('/api/outreach/signed-carriers').catch(() => null);
    const inboundAll = await fetchJson('/api/inbound-leads').catch(() => null);
    const inboundNew = inboundAll && inboundAll.rows ? inboundAll.rows.filter(r => r.status === 'new').length : 0;
    const unclassified = (replies.rows || []).filter(r => !r.classification);
    const counts = (meta && meta.counts) || {};
    const hot = (counts.positive || 0) + (counts.interested || 0) + (counts.negotiating || 0);
    const dueTasks = (tasks.rows || []).filter(t => !t.due_date || t.due_date <= new Date().toISOString().slice(0, 10));
    const newInbound = (inbound.rows || []).filter(r => r.status === 'new');
    const period = ($('dashPeriod') && $('dashPeriod').value) || 'today';
    let psUrl = '/api/ses/period-stats?period=' + period;
    if (period === 'custom') {
      const cs = ($('dashCustomStart') && $('dashCustomStart').value) || '';
      const ce = ($('dashCustomEnd') && $('dashCustomEnd').value) || '';
      if (cs && ce) psUrl += '&start=' + cs + '&end=' + ce;
    }
    const ps = await fetchJson(psUrl).catch(() => null);
    loadSendHealth().catch(() => {});
    wirePerfRange();
    loadPerfPanel(); loadTimingPanel().catch(() => {});
    const dv = $('dashboardView');
    if (dv) {
      const old1 = $('unworkedStrip'); if (old1) old1.remove();
      if (ps && ps.positive_unworked > 0) {
        const rowIds = (ps.unworked_positive_rows || []).map(r => r.id).join(',');
        const dismissed = localStorage.getItem('unworkedStripDismissed') || '';
        if (rowIds && rowIds !== dismissed) {
          const strip = document.createElement('div');
          strip.id = 'unworkedStrip';
          strip.className = 'unworked-strip';
          const names = (ps.unworked_positive_rows || []).slice(0, 4).map(r => esc(r.company_name || r.sender)).join(', ');
          strip.innerHTML = `<span class="unworked-body" style="cursor:pointer;flex:1"><strong>⚠ ${ps.positive_unworked} positive ${ps.positive_unworked > 1 ? 'replies' : 'reply'} waiting for YOUR response</strong> — ${names}${ps.positive_unworked > 4 ? '…' : ''} — speed-to-lead closes deals. <u>Go to Reply inbox</u></span><button class="unworked-close" title="Dismiss" style="background:none;border:none;color:inherit;font-size:18px;cursor:pointer;padding:0 4px;line-height:1">×</button>`;
          strip.style.display = 'flex';
          strip.style.alignItems = 'center';
          strip.style.gap = '8px';
          strip.querySelector('.unworked-body').addEventListener('click', () => switchView('inboxView'));
          strip.querySelector('.unworked-close').addEventListener('click', (e) => {
            e.stopPropagation();
            localStorage.setItem('unworkedStripDismissed', rowIds);
            strip.remove();
          });
          dv.insertBefore(strip, dv.firstChild);
        }
      }
    }
    const labels = {today: 'sent today', yesterday: 'sent yesterday', last7: 'sent last 7 days', last30: 'sent last 30 days', week: 'sent this week', month: 'sent this month', all: 'sent all time', custom: 'sent in range'};
    const stats = [
      [unclassified.length, 'replies to classify', unclassified.length ? 'warn' : '', 'inboxView'],
      [ps ? ps.positive : 0, 'positive replies', (ps && ps.positive) ? 'good' : '', 'inboxView'],
      [hot, 'hot pipeline', hot ? 'good' : '', 'pipelineView'],
      [inboundNew, 'inbound applications', inboundNew ? 'good' : '', 'inboundView'],
      [signed ? signed.count : 0, 'signed carriers', (signed && signed.count) ? 'good' : '', 'pipelineView'],
    ];
    $('dashStats').innerHTML = stats.map(([n, l, cls, view]) =>
      `<div class="ana-stat stat-clickable${cls && n ? ' ana-' + cls : ''}" data-goto="${view}" style="cursor:pointer"><div class="ana-num">${n}</div><div class="ana-lbl">${l}</div></div>`
    ).join('');
    $('dashStats').querySelectorAll('.stat-clickable').forEach(el => {
      el.addEventListener('click', () => switchView(el.dataset.goto));
    });

    const oldGross = $('signedFleetNote'); if (oldGross) oldGross.remove();
    if (signed && signed.count) {
      const grossLine = document.createElement('div');
      grossLine.id = 'signedFleetNote';
      grossLine.className = 'ana-note';
      grossLine.style.padding = '0 18px 8px';
      grossLine.innerHTML = 'Signed fleet: <strong>' + signed.count + ' carrier' + (signed.count > 1 ? 's' : '') + '</strong> · combined weekly gross <strong>$' + Math.round(signed.total_weekly_gross).toLocaleString() + '</strong> · your 12% ≈ <strong>$' + Math.round(signed.total_weekly_gross * 0.12).toLocaleString() + '/week</strong>';
      $('dashStats').parentNode.insertBefore(grossLine, $('dashStats').nextSibling);
    }

    $('dashReplies').innerHTML = unclassified.length
      ? unclassified.slice(0, 5).map(r => `<div class="dash-row" data-goto="inboxView"><div><strong>${esc(r.company_name || r.sender)}</strong><div class="muted">${esc((r.snippet || '').slice(0, 90))}</div></div><span class="muted">${esc((r.created_at || '').slice(5, 10))}</span></div>`).join('')
      : '<div class="dash-empty">Inbox zero — nothing waiting.</div>';

    const warmRows = (warm.rows || []).slice(0, 5);
    $('dashWarm').innerHTML = warmRows.length
      ? warmRows.map(w => `<div class="dash-row" data-dot="${esc(w.dot_number)}"><div><strong>${esc(w.company || w.dot_number)}</strong><div class="muted">${w.total_opens} opens · ${esc(w.phone || '')}</div></div><span class="score-pill score-warm">call</span></div>`).join('')
      : '<div class="dash-empty">No warm leads right now — they appear as carriers open emails.</div>';

    $('dashTasks').innerHTML = dueTasks.length
      ? dueTasks.slice(0, 5).map(t => `<div class="dash-row" data-dot="${esc(t.dot_number)}"><div><strong>${esc(t.company || t.legal_name || t.company_officer || t.dot_number)}</strong><div class="muted">${esc(t.note)}</div></div><span class="task-due${t.due_date < new Date().toISOString().slice(0,10) ? ' task-overdue' : ''}">${esc(t.due_date || 'today')}</span></div>`).join('')
      : '<div class="dash-empty">No tasks due. Add them from any lead drawer.</div>';

    $('dashInbound').innerHTML = newInbound.length
      ? newInbound.slice(0, 5).map(l => `<div class="dash-row" data-goto="inboundView"><div><strong>${esc(l.name)}</strong><div class="muted">${esc(l.equipment || '')} · ${esc(l.phone || '')}</div></div><span class="score-pill score-hot">new</span></div>`).join('')
      : '<div class="dash-empty">No new applications — share truck-provider.com.</div>';

    document.querySelectorAll('#dashboardView .dash-row[data-goto]').forEach(row => row.addEventListener('click', () => switchView(row.dataset.goto)));
    document.querySelectorAll('#dashboardView .dash-row[data-dot]').forEach(row => row.addEventListener('click', () => openDetail(row.dataset.dot)));
  } catch (e) {
    $('dashStats').innerHTML = `<div class="ana-note">${esc(e.message)}</div>`;
  }
}


const KANBAN_STAGES = [
  ['contacted', 'Contacted', '#64748b'],
  ['follow_up', 'Follow-up', '#0891b2'],
  ['replied', 'Replied', '#d97706'],
  ['positive', 'Positive', '#dc2626'],
  ['interested', 'Interested', '#ea580c'],
  ['negotiating', 'Negotiating', '#4f46e5'],
  ['signed', 'Signed', '#059669'],
  ['active', 'Active carriers', '#047857'],
];
async function loadDeals() {
  const board = $('dealsBoard');
  if (!board) return;
  try {
    const ws = currentWorkspaceId() ? Number(currentWorkspaceId()) : 1;
    const data = await fetchJson('/api/opportunities?workspace=' + ws);
    const opps = data.opportunities || [];
    const stages = data.stages || ['open', 'qualified', 'proposal', 'won', 'lost'];
    if (!opps.length) {
      board.innerHTML = '<div class="empty">No deals yet — convert a positive reply from the inbox with the → Deal button.</div>';
      return;
    }
    const LABELS = {open: 'Open', qualified: 'Qualified', proposal: 'Proposal', won: 'Won', lost: 'Lost'};
    const COLORS = {open: '#60a5fa', qualified: '#fbbf24', proposal: '#a78bfa', won: '#34d399', lost: '#6b7280'};
    board.innerHTML = stages.map(stage => {
      const rows = opps.filter(o => o.stage === stage);
      return `<div class="kan-col" data-stage="${stage}">
        <div class="kan-head" style="border-top-color:${COLORS[stage] || '#888'}">${LABELS[stage] || stage} <span class="kan-count">${rows.length}</span></div>
        <div class="kan-cards">${rows.map(o => `
          <div class="kan-card" data-opp="${o.id}">
            <div class="kan-name">${esc(o.company_name || ('DOT ' + o.dot_number))}</div>
            <div class="kan-sub muted">${o.company_name ? 'DOT ' + esc(o.dot_number) : ''}${o.state ? ' · ' + esc(o.state) : ''}${o.power_units ? ' · ' + esc(String(o.power_units)) + ' trucks' : ''}</div>
            <div class="kan-sub">${o.value_cents ? '$' + (o.value_cents / 100).toLocaleString() : 'no value set'}${o.notes ? ' · ' + esc(o.notes.slice(0, 60)) : ''}</div>
            ${!['won', 'lost'].includes(stage) ? `<div style="display:flex;gap:4px;margin-top:4px">
              ${stages.filter(s => !['won', 'lost'].includes(s) && stages.indexOf(s) > stages.indexOf(stage)).map(s => `<button class="button secondary opp-move" data-id="${o.id}" data-to="${s}" style="font-size:11px;padding:2px 6px">→ ${LABELS[s]}</button>`).join('')}
              <button class="button secondary opp-move" data-id="${o.id}" data-to="won" style="font-size:11px;padding:2px 6px">Won</button>
              <button class="button secondary opp-move" data-id="${o.id}" data-to="lost" style="font-size:11px;padding:2px 6px;color:#f87171">Lost</button>
            </div>` : `<div class="kan-sub muted">${o.close_reason ? esc(o.close_reason) : ''}</div>`}
          </div>`).join('') || '<div class="kan-empty">empty</div>'}
        </div>
      </div>`;
    }).join('');
    board.querySelectorAll('.opp-move').forEach(btn => {
      btn.addEventListener('click', async () => {
        btn.disabled = true;
        try {
          let reason = null;
          if (['won', 'lost'].includes(btn.dataset.to)) {
            reason = prompt((btn.dataset.to === 'won' ? 'Won' : 'Lost') + ' — close reason (optional):') || null;
            if (reason === null && btn.dataset.to === 'lost') { btn.disabled = false; return; }
          }
          await postJson('/api/opportunities/' + btn.dataset.id + '/transition', {to_stage: btn.dataset.to, close_reason: reason});
          loadDeals().catch(() => {});
        } catch (e) {
          showToast((e && e.message) || 'Transition rejected');
          btn.disabled = false;
        }
      });
    });
    board.querySelectorAll('.kan-card[data-opp]').forEach(card => {
      card.style.cursor = 'pointer';
      card.addEventListener('click', (ev) => {
        if (ev.target.closest('button')) return;
        openDealDrawer(card.dataset.opp).catch(() => {});
      });
    });
  } catch (e) {
    board.innerHTML = '<div class="empty">Deals unavailable — ' + esc((e && e.message) || 'error') + '</div>';
  }
}

async function openDealDrawer(oppId) {
  document.body.classList.add('drawer-open');
  const _bd = $('drawerBackdrop'); if (_bd) _bd.style.pointerEvents = '';
  els.detailContent.innerHTML = '<div class="empty">Loading deal…</div>';
  const LABELS = {open: 'Open', qualified: 'Qualified', proposal: 'Proposal', won: 'Won', lost: 'Lost'};
  try {
    const d = await fetchJson('/api/opportunities/' + oppId);
    const hist = (d.history || []).map(h => {
      const when = (h.created_at || '').slice(0, 16).replace('T', ' ');
      const move = h.from_stage ? (LABELS[h.from_stage] || h.from_stage) + ' → ' + (LABELS[h.to_stage] || h.to_stage) : 'Deal created';
      return `<div class="kv"><div class="k">${esc(when)}</div><div class="v">${esc(move)}${h.actor_email ? ' · ' + esc(h.actor_email) : ''}${h.reason && h.reason !== 'deal created' ? ' — ' + esc(h.reason) : ''}</div></div>`;
    }).join('') || '<div class="muted">No history</div>';
    const isTerminal = ['won', 'lost'].includes(d.stage);
    els.detailContent.innerHTML = `
      <h2 class="detail-title">${esc(d.company_name || ('DOT ' + d.dot_number))}</h2>
      <div class="muted" style="margin-bottom:10px">${esc(LABELS[d.stage] || d.stage)} deal${d.state ? ' · ' + esc(d.state) : ''}${d.power_units ? ' · ' + esc(String(d.power_units)) + ' trucks' : ''}${d.authority_status ? ' · ' + esc(d.authority_status) : ''}</div>
      <div class="kv-grid">
        ${kv('DOT', d.dot_number)}
        ${kv('Email', d.carrier_email, true)}
        ${kv('Phone', d.carrier_phone, true)}
        ${kv('Owner', d.owner_email)}
        ${kv('Opened', (d.opened_at || '').slice(0, 10))}
        ${d.closed_at ? kv('Closed', (d.closed_at || '').slice(0, 10)) : ''}
      </div>
      <div style="margin:14px 0 6px"><strong>Value (USD)</strong></div>
      <input id="dealValueInput" type="number" min="0" step="any" style="width:160px" value="${d.value_cents ? (d.value_cents / 100) : ''}" placeholder="no value set" ${isTerminal ? 'disabled' : ''}>
      <div style="margin:14px 0 6px"><strong>Notes</strong></div>
      <textarea id="dealNotesInput" rows="4" style="width:100%" ${isTerminal ? 'disabled' : ''}>${esc(d.notes || '')}</textarea>
      ${!isTerminal ? '<button class="button" id="dealSaveBtn" style="margin-top:8px">Save deal</button>' : ''}
      <div style="margin:18px 0 6px"><strong>History</strong></div>
      <div class="kv-grid">${hist}</div>
      ${d.reply_id ? `<div style="margin-top:14px"><a href="#inboxView" class="button secondary" onclick="closeDrawer&&closeDrawer()">Open in inbox</a></div>` : ''}
    `;
    const saveBtn = $('dealSaveBtn');
    if (saveBtn) {
      saveBtn.addEventListener('click', async () => {
        saveBtn.disabled = true;
        try {
          const rawVal = $('dealValueInput').value;
          const payload = {notes: $('dealNotesInput').value};
          if (rawVal !== '') payload.value_cents = Math.round(parseFloat(rawVal) * 100);
          await fetchJson('/api/opportunities/' + oppId, {method: 'PATCH', headers: {'Content-Type': 'application/json'}, body: JSON.stringify(payload)});
          showToast('Deal saved');
          loadDeals().catch(() => {});
        } catch (e) {
          showToast((e && e.message) || 'Save failed');
          saveBtn.disabled = false;
        }
      });
    }
  } catch (e) {
    els.detailContent.innerHTML = '<div class="empty">Deal unavailable — ' + esc((e && e.message) || 'error') + '</div>';
  }
}

async function loadPipeline() {
  const board = $('kanbanBoard');
  if (!board) return;
  board.innerHTML = '<div class="empty">Loading pipeline…</div>';
  try {
    const cols = await Promise.all(KANBAN_STAGES.map(async ([stage]) => {
      const data = await fetchJson('/api/outreach/leads?status=' + stage + '&page_size=100&sort=score').catch(() => ({rows: []}));
      return [stage, (data.rows || []).filter(r => /^\d+$/.test(String(r.dot_number || '')))];
    }));
    const CAP = 15;
    board.innerHTML = KANBAN_STAGES.map(([stage, label, color], i) => {
      const rows = cols[i][1];
      const shown = rows.slice(0, CAP);
      const overflow = rows.length - shown.length;
      return `<div class="kan-col" data-stage="${stage}">
        <div class="kan-head" style="border-top-color:${color}">${label} <span class="kan-count">${rows.length}</span></div>
        <div class="kan-cards">${shown.map(r => `
          <div class="kan-card" draggable="true" data-dot="${esc(r.dot_number)}">
            <div class="kan-name">${esc(r.legal_name || r.dot_number)}</div>
            <div class="kan-sub">${esc(r.phy_state || '')}${r.engagement_score ? ' · ●' + r.engagement_score : ''}${r.phone ? ' · ' + esc(r.phone) : ''}</div>
            <button class="kan-move" type="button" data-dot="${esc(r.dot_number)}" data-stage="${stage}" title="Move to another stage">⇄</button>
          </div>`).join('') || '<div class="kan-empty">empty</div>'}
          ${overflow > 0 ? `<button class="kan-more" type="button" data-stage="${stage}">+ ${overflow.toLocaleString()} more — view all in Outreach</button>` : ''}</div>
      </div>`;
    }).join('');
    board.querySelectorAll('.kan-more').forEach(btn => {
      btn.addEventListener('click', () => {
        const statusSel = $('qStatus');
        if (statusSel) statusSel.value = btn.dataset.stage;
        switchView('outreachView');
      });
    });
    board.querySelectorAll('.kan-move').forEach(btn => {
      btn.addEventListener('click', async (e) => {
        e.stopPropagation();
        document.querySelectorAll('.kan-move-menu').forEach(m => m.remove());
        const menu = document.createElement('div');
        menu.className = 'kan-move-menu';
        menu.innerHTML = '<div class="kan-move-title">Move to…</div>' + KANBAN_STAGES.filter(([s]) => s !== btn.dataset.stage).map(([s, label, color]) =>
          `<button class="kan-move-opt" data-stage="${s}" type="button"><span class="kan-move-dot" style="background:${color}"></span>${label}</button>`).join('');
        btn.closest('.kan-card').appendChild(menu);
        menu.querySelectorAll('.kan-move-opt').forEach(opt => opt.addEventListener('click', async (ev) => {
          ev.stopPropagation();
          const stage = opt.dataset.stage;
          menu.remove();
          try {
            await postJson('/api/outreach/leads/' + btn.dataset.dot, {status: stage});
            showToast('Moved to ' + stage.replace('_', ' '));
            loadPipeline().catch(() => {}); loadDeals().catch(() => {});
          } catch (err) { showError(err.message); }
        }));
        const closeMenu = (ev) => { if (!menu.contains(ev.target)) { menu.remove(); document.removeEventListener('click', closeMenu); } };
        setTimeout(() => document.addEventListener('click', closeMenu), 10);
      });
    });
    board.querySelectorAll('.kan-card').forEach(card => {
      card.addEventListener('click', () => openDetail(card.dataset.dot));
      card.addEventListener('dragstart', e => {
        e.dataTransfer.setData('text/plain', card.dataset.dot);
        card.classList.add('kan-dragging');
      });
      card.addEventListener('dragend', () => card.classList.remove('kan-dragging'));
    });
    board.querySelectorAll('.kan-col').forEach(col => {
      col.addEventListener('dragover', e => { e.preventDefault(); col.classList.add('kan-over'); });
      col.addEventListener('dragleave', () => col.classList.remove('kan-over'));
      col.addEventListener('drop', async e => {
        e.preventDefault();
        col.classList.remove('kan-over');
        const dot = e.dataTransfer.getData('text/plain');
        const stage = col.dataset.stage;
        if (!dot) return;
        try {
          await postJson('/api/outreach/leads/' + dot, {status: stage});
          showToast('Moved to ' + stage.replace('_', ' '));
          loadPipeline().catch(() => {}); loadDeals().catch(() => {});
        } catch (err) { showError(err.message); }
      });
    });
  } catch (e) {
    board.innerHTML = `<div class="empty">${esc(e.message)}</div>`;
  }
}


async function populateTagFilter() {
  const sel = $('tagFilter');
  if (!sel) return;
  try {
    const data = await fetchJson('/api/outreach/tags');
    const cur = sel.value;
    sel.innerHTML = '<option value="">All tags</option>' + (data.tags || []).map(t => `<option value="${esc(t.tag)}">${esc(t.tag)} (${t.count})</option>`).join('');
    sel.value = cur;
  } catch {}
}

function wireCrmEvents() {
  document.querySelectorAll('.nav-tab').forEach(btn => btn.addEventListener('click', () => {
    if (btn.dataset.section) openSection(btn.dataset.section);
    else switchView(btn.dataset.view);
  }));

async function loadPostmaster() {
  const box = $('postmasterBox');
  if (!box) return;
  try {
    const d = await fetchJson('/api/ses/postmaster-stats');
    if (!d.linked) {
      const dead = d.link_state === 'invalid';
      box.innerHTML = `<p class="help-text">${dead ? 'The stored Google consent has expired or been revoked — re-link below while logged into the Google account that verified the domains in Postmaster Tools.' : 'Not linked — one-time step: click below while logged into the Google account that verified the domains in Postmaster Tools.'}</p><a class="button primary" href="/auth/postmaster/start">${dead ? 'Re-link Google Postmaster' : 'Link Google Postmaster'}</a>`;
      return;
    }
    if (!d.rows || !d.rows.length) {
      box.innerHTML = '<p class="help-text">Linked — first stats appear after the next daily pull (Postmaster data lags ~2 days).</p>';
      return;
    }
    const byDomain = {};
    d.rows.forEach(r => { if (!byDomain[r.domain]) byDomain[r.domain] = r; });
    box.innerHTML = '<table class="data-table"><thead><tr><th>Domain</th><th>Date</th><th>Spam rate</th><th>Reputation</th><th>SPF</th><th>DKIM</th><th>DMARC</th></tr></thead><tbody>' +
      Object.values(byDomain).map(r => `<tr><td>${esc(r.domain)}</td><td>${esc(r.date)}</td><td>${r.spam_rate != null ? (r.spam_rate * 100).toFixed(2) + '%' : '—'}</td><td>${esc(r.reputation || '—')}</td><td>${r.spf != null ? Math.round(r.spf * 100) + '%' : '—'}</td><td>${r.dkim != null ? Math.round(r.dkim * 100) + '%' : '—'}</td><td>${r.dmarc != null ? Math.round(r.dmarc * 100) + '%' : '—'}</td></tr>`).join('') +
      '</tbody></table>';
  } catch (e) {
    box.innerHTML = '<p class="help-text">Could not load Postmaster stats.</p>';
  }
}
// loadPostmaster is (accidentally) nested inside wireCrmEvents — expose it so the
// settings/sending view loader can reach it without restructuring the wiring block.
window.loadPostmaster = loadPostmaster;

  // outside-click closer for the mobile drawer; must ignore taps on BOTH menu
  // buttons or the drawer opens and closes within the same tap.
  document.addEventListener("click", (e) => {
    const nav = document.querySelector(".app-nav");
    if (!nav || !nav.classList.contains("nav-open")) return;
    if (nav.contains(e.target)) return;
    if (e.target.closest("#navToggle") || e.target.closest("#mtabMore") || e.target.closest(".mtab")) return;
    nav.classList.remove("nav-open");
    document.body.classList.remove("nav-open");
  });
  document.querySelector(".app-nav")?.querySelectorAll(".nav-tab").forEach((t) => t.addEventListener("click", () => {
    document.querySelector(".app-nav")?.classList.remove("nav-open");
    document.body.classList.remove("nav-open");
  }));
  $('reloadCallListBtn')?.addEventListener('click', () => loadCallList().catch(e => showToast(e.message)));
  $('importLeadsBtn')?.addEventListener('click', () => { $('importModal')?.classList.remove('hidden'); });
  // ── Notifications center ──
  const NOTIF_ICONS = { reply_pos: '🟢', reply: '✉️', reply_neg: '🔴', inbound: '📥', hot: '🔥', bounce: '⚠️' };
  let notifItems = [];
  function notifLastSeen() { return localStorage.getItem('notifLastSeen') || ''; }
  function fmtNotifTs(ts) {
    if (!ts) return '';
    const d = new Date(ts.endsWith('Z') ? ts : ts + 'Z');
    const diff = (Date.now() - d.getTime()) / 60000;
    if (diff < 60) return Math.max(1, Math.round(diff)) + 'm ago';
    if (diff < 1440) return Math.round(diff / 60) + 'h ago';
    return Math.round(diff / 1440) + 'd ago';
  }
  function renderNotifs() {
    const panel = $('notifPanel');
    const badge = $('notifBadge');
    if (!panel) return;
    const seen = notifLastSeen();
    const unread = notifItems.filter(n => (n.ts || '') > seen).length;
    if (badge) {
      badge.textContent = unread > 99 ? '99+' : unread;
      badge.classList.toggle('hidden', unread === 0);
    }
    if (!notifItems.length) {
      panel.innerHTML = '<div class="notif-head">Notifications</div><div class="notif-empty">All quiet — nothing new.</div>';
      return;
    }
    panel.innerHTML = '<div class="notif-head">Notifications <button class="notif-markread" id="notifMarkRead">mark all read</button></div>' +
      notifItems.map((n, i) => `<div class="notif-item${(n.ts || '') > seen ? ' unread' : ''}" data-idx="${i}"><span class="notif-ico">${NOTIF_ICONS[n.type] || '•'}</span><span class="notif-text">${esc(n.text)}</span><span class="notif-ts">${fmtNotifTs(n.ts)}</span></div>`).join('');
    panel.querySelectorAll('.notif-item').forEach(el => el.addEventListener('click', () => {
      const n = notifItems[Number(el.dataset.idx)];
      panel.classList.add('hidden');
      if (n && n.view) switchView(n.view);
      if (n && n.reply_id) {
        setTimeout(() => {
          let row = document.querySelector('.reply-row[data-reply-id="' + n.reply_id + '"]');
          if (!row) {
            // reply may be hidden by the active classification filter — switch to All and retry once
            const allBtn = document.querySelector('.inbox-filter[data-filter=""]');
            if (allBtn && !allBtn.classList.contains('active')) {
              allBtn.click();
              setTimeout(() => {
                const r2 = document.querySelector('.reply-row[data-reply-id="' + n.reply_id + '"]');
                if (r2) {
                  r2.scrollIntoView({ behavior: 'smooth', block: 'center' });
                  selectInboxThread(Number(n.reply_id), true);
                  r2.classList.add('reply-flash');
                  setTimeout(() => r2.classList.remove('reply-flash'), 2600);
                }
              }, 500);
              return;
            }
          }
          if (row) {
            row.scrollIntoView({ behavior: 'smooth', block: 'center' });
            selectInboxThread(Number(n.reply_id), true);
            row.classList.add('reply-flash');
            setTimeout(() => row.classList.remove('reply-flash'), 2600);
          } else if (n.dot) {
            openDetail(n.dot);
          }
        }, 500);
      } else if (n && n.dot) {
        openDetail(n.dot);
      }
    }));
    $('notifMarkRead')?.addEventListener('click', (e) => {
      e.stopPropagation();
      localStorage.setItem('notifLastSeen', new Date().toISOString());
      renderNotifs();
    });
  }
  async function pollNotifs() {
    try {
      const data = await fetchJson('/api/outreach/notifications?hours=72');
      notifItems = data.items || [];
      renderNotifs();
    } catch (e) { /* silent */ }
  }
  $('notifBell')?.addEventListener('click', (e) => {
    e.stopPropagation();
    const panel = $('notifPanel');
    if (panel) panel.classList.toggle('hidden');
  });
  document.addEventListener('click', (e) => {
    const panel = $('notifPanel');
    if (panel && !panel.classList.contains('hidden') && !panel.contains(e.target) && e.target !== $('notifBell') && !e.target.closest('.notif-bell')) {
      panel.classList.add('hidden');
    }
  });
  // ── Live send progress + auto-refresh ──
  async function renderSendProgress() {
    try {
      const p = await fetchJson('/api/ses/send-progress');
      let bar = $('sendProgressBar');
      if (!bar) {
        const host = $('dashStats');
        if (!host) return;
        bar = document.createElement('div');
        bar.id = 'sendProgressBar';
        bar.className = 'send-progress';
        host.parentElement.insertBefore(bar, host);
      }
      const pct = p.combined_cap ? Math.min(100, Math.round((p.sent_today / p.combined_cap) * 100)) : 0;
      const state = p.window_open ? 'sending now' : 'window closed (7am–7pm CT)';
      const mix = (p.followup_backlog || p.first_touches_ready) ? ` · ${(p.followup_backlog||0).toLocaleString()} follow-ups waiting · ${(p.first_touches_ready||0).toLocaleString()} first-touches ready` : '';
      const pace = p.projected_today ? ` · pace → ~${p.projected_today.toLocaleString()} by close` + (p.combined_cap && p.projected_today < p.combined_cap * 0.85 ? ' <span style="color:var(--warning,#e65100)">(under-utilizing capacity)</span>' : '') : '';
      bar.innerHTML = `<div class="sp-head"><strong>${p.sent_today} sent today of ${Math.max(p.sent_today, p.combined_cap || 0)} planned</strong><span class="muted">${p.pending_in_queue.toLocaleString()} in queue · ${state}${mix}${pace}</span></div><div class="sp-track"><div class="sp-fill" style="width:${pct}%"></div></div>`;
      // ── Why is sending low? authoritative restriction list (spec phase 7) ──
      try {
        const wl = await fetchJson('/api/ses/why-low');
        let wlBox = $('whyLowBox');
        if (!wlBox) {
          wlBox = document.createElement('div');
          wlBox.id = 'whyLowBox';
          bar.parentElement.insertBefore(wlBox, bar.nextSibling);
        }
        const real = (wl.reasons || []).filter(r => r.kind !== 'schedule');
        const sched = (wl.reasons || []).filter(r => r.kind === 'schedule');
        if (!(wl.reasons || []).length) {
          wlBox.innerHTML = `<div class="wl-ok">✓ no sending restrictions active</div>`;
          wlBox.className = 'why-low';
        } else {
          const row = (r) => {
            const sevCls = r.severity === 'critical' ? 'wl-crit' : r.severity === 'warning' ? 'wl-warn' : 'wl-info';
            const since = r.since ? ` · since ${esc(String(r.since).slice(0, 10))}` : '';
            const det = r.detail ? `<div class="wl-detail">${esc(r.detail)}</div>` : '';
            const clearBtn = (r.status_key && window._isAdmin) ? ` <button class="wl-clear" data-hold="${esc(r.status_key)}">clear hold</button>` : '';
            return `<div class="wl-row ${sevCls}"><div class="wl-title">${esc(r.title)}${since}${clearBtn}</div>${det}<div class="wl-action">→ ${esc(r.action)}</div></div>`;
          };
          wlBox.className = 'why-low';
          wlBox.innerHTML =
            (real.length ? `<div class="wl-headline">⚠ why sending is limited:</div>` + real.map(row).join('') : `<div class="wl-ok">✓ no sending restrictions active</div>`) +
            (sched.length ? `<div class="wl-sched">${sched.map(r => `<div class="wl-row wl-info"><div class="wl-title">${esc(r.title)}</div>${r.detail ? `<div class="wl-detail">${esc(r.detail)}</div>` : ''}</div>`).join('')}</div>` : '');
          wlBox.querySelectorAll('.wl-clear').forEach(btn => {
            btn.onclick = async () => {
              if (!confirm(`Clear the reputation hold on '${btn.dataset.hold}'? Sending to that authority status resumes.`)) return;
              btn.disabled = true;
              try {
                await fetchJson('/api/ses/settings', {method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify({['status_hold_' + btn.dataset.hold]: ''})});
                renderSendProgress();
              } catch (err) { alert('clear failed: ' + (err && err.message ? err.message : err)); btn.disabled = false; }
            };
          });
        }
      } catch (e) { /* why-low is additive — never break the progress bar */ }
      renderOpsWaterfall();
    } catch (e) { /* silent */ }
  }
  renderSendProgress();
  setInterval(renderSendProgress, 60000);
  // reconciliation waterfall (spec phase 7) — funnel stages with consistent counts


  async function renderOutbox(view) {
    let panel = $('outboxPanel');
    if (!panel) {
      panel = document.createElement('div');
      panel.id = 'outboxPanel';
      panel.className = 'crm-card';
      panel.style.marginBottom = '14px';
      const grid = view.querySelector('.template-grid');
      view.insertBefore(panel, grid || view.firstChild);
    }
    const data = await fetchJson('/api/outbox');
    const counts = data.counts || {};
    const upcoming = data.upcoming || [];
    let html = '<div class="card-heading"><h3>Outbox — what is about to go out</h3></div>'
      + '<div style="font-size:12px;margin-bottom:8px">'
      + '<span class="muted">sent today: </span><strong>' + (data.sent_today || 0) + '</strong>'
      + '<span class="muted"> · pending: </span><strong>' + (counts.pending || 0) + '</strong>'
      + '<span class="muted"> · processing: </span><strong>' + (counts.processing || 0) + '</strong>'
      + '<span class="muted"> · sent all-time: </span><strong>' + (counts.sent || 0) + '</strong>'
      + '<span class="muted"> · failed: </span><strong>' + (counts.failed || 0) + '</strong>'
      + '<span class="muted"> · cancelled: </span><strong>' + (counts.cancelled || 0) + '</strong>'
      + '</div>';
    const uncertainRows = data.uncertain || [];
    if (uncertainRows.length) {
      html += '<div style="background:rgba(217,119,6,.1);border:1px solid rgba(217,119,6,.4);border-radius:8px;padding:8px 10px;margin-bottom:10px;font-size:12px">'
        + '<strong>⚠ ' + uncertainRows.length + ' uncertain send' + (uncertainRows.length > 1 ? 's' : '') + ' quarantined</strong>'
        + '<span class="muted"> — the provider connection died mid-handoff, so we cannot know whether these carriers received the email. They are never retried automatically (a double-send is worse than silence). Manual review workflow is in design — contact support to resolve.</span>'
        + '<div style="margin-top:6px">'
        + uncertainRows.map(r => '<div style="padding:2px 0;border-top:1px solid rgba(217,119,6,.2)">' + esc(r.recipient || '') + ' · <span class="muted">' + esc((r.subject || '').slice(0, 50)) + '</span> · <span class="muted">' + esc((r.updated_at || '').slice(0, 10)) + '</span></div>').join('')
        + '</div></div>';
    }
    if (!upcoming.length) {
      html += '<div class="muted" style="font-size:12px">Nothing scheduled — the queue is clear.</div>';
    } else {
      html += '<div style="max-height:260px;overflow-y:auto">'
        + '<table style="width:100%;font-size:12px;border-collapse:collapse">'
        + '<tr style="text-align:left;border-bottom:1px solid var(--border,#333)"><th style="padding:3px 6px">when</th><th style="padding:3px 6px">recipient</th><th style="padding:3px 6px">subject</th><th style="padding:3px 6px">campaign</th><th style="padding:3px 6px">step</th><th style="padding:3px 6px">status</th></tr>';
      upcoming.forEach(r => {
        const when = (r.scheduled_at || '').replace('T', ' ').replace('Z', '').slice(0, 16);
        html += '<tr style="border-bottom:1px solid var(--border,#222)">'
          + '<td style="padding:3px 6px;white-space:nowrap">' + esc(when) + '</td>'
          + '<td style="padding:3px 6px">' + esc(r.recipient || '') + '</td>'
          + '<td style="padding:3px 6px;max-width:260px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap">' + esc((r.subject || '').slice(0, 60)) + '</td>'
          + '<td style="padding:3px 6px">' + esc(r.campaign_name || 'legacy funnel') + '</td>'
          + '<td style="padding:3px 6px">' + (r.step_order != null ? r.step_order : '') + '</td>'
          + '<td style="padding:3px 6px">' + esc(r.status) + '</td>'
          + '</tr>';
      });
      html += '</table></div>';
    }
    panel.innerHTML = html;
  }

  async function renderCampaigns() {
    try {
      await fetchMe();
      const view = $('templatesView');
      if (!view) { setTimeout(renderCampaigns, 1500); return; }
      let panel = $('campaignsPanel');
      if (!panel) {
        panel = document.createElement('div');
        panel.id = 'campaignsPanel';
        panel.className = 'crm-card';
        panel.style.marginBottom = '14px';
        const grid = view.querySelector('.template-grid');
        view.insertBefore(panel, grid || view.firstChild);
      }
      renderOutbox(view).catch(() => {});
      const data = await fetchJson('/api/ses/campaigns');
      const rows = (data.rows || []);
      let html = '<div class="card-heading"><h3>Campaigns</h3>'
        + (window._isAdmin ? '<button class="button secondary" onclick="window._wsNewCampaignMenu()">New campaign</button>' : '')
        + '</div>';
      if (!rows.length) {
        html += '<div class="muted" style="font-size:12px">No campaigns yet — the default all-status intake runs as the implicit universal campaign.</div>';
      } else {
        rows.forEach(c => {
          const conv = c.sent ? Math.round(1000 * (c.replies || 0) / c.sent) / 10 : 0;
          html += '<div class="ws-campaign-row" style="display:flex;gap:12px;align-items:center;padding:7px 0;border-bottom:1px solid var(--border,#333);font-size:13px">'
            + '<span style="font-weight:600;min-width:140px">' + esc(c.name) + '</span>'
            + '<span class="muted" style="flex:1">' + esc((c.objective || '').slice(0, 60)) + '</span>'
            + '<span class="muted">' + esc(c.statuses_include || 'all') + '</span>'
            + '<span>' + (c.members || 0) + ' leads</span>'
            + '<span>' + (c.sent || 0) + ' sent</span>'
            + '<span>' + (c.replies || 0) + ' replies</span>'
            + '<span class="muted">' + conv + '%</span>'
            + '<span class="muted" title="version">v' + (c.version || 1) + '</span>'
            + (c.stop_conditions ? '<span class="muted" title="auto-stop: ' + esc(c.stop_conditions).replace(/"/g, '&quot;') + '" style="cursor:help">⏹</span>' : '')
            + '<button class="button secondary" style="padding:2px 8px;font-size:11px" onclick="window._campaignVersions(' + c.id + ')">history</button>'
            + (window._isAdmin ? '<button class="button secondary" style="padding:2px 8px;font-size:11px" onclick="window._toggleCampaign(' + c.id + ')">' + (c.active ? 'pause' : 'resume') + '</button>' : '')
            + '</div>';
        });
      }
      panel.innerHTML = html;
      renderWorkspaceCampaigns(panel);
    } catch (e) { /* additive */ }
  }
  // round-5 B1: workspace-scoped campaign management — lifecycle badges + server-side actions.
  async function renderWorkspaceCampaigns(anchor) {
    try {
      let host = $('wsCampaignsPanel');
      if (!host) {
        host = document.createElement('div');
        host.id = 'wsCampaignsPanel';
        anchor.parentNode.insertBefore(host, anchor.nextSibling);
      }
      const data = await fetchJson('/api/workspaces');
      let list = (data && data.workspaces) || [];
      if (!list.length) { host.innerHTML = ''; return; }
      const selWs = currentWorkspaceId();
      if (selWs) list = list.filter(w => String(w.id) === String(selWs));
      let html = '<div class="crm-card" style="margin-top:12px"><div class="card-heading"><h3>Workspace campaigns</h3><button class="button secondary" style="padding:2px 10px;font-size:11px" onclick="window._wsCreate()">+ new business</button></div>';
      list.forEach(w => {
        html += '<div style="font-size:12px;font-weight:700;margin:8px 0 3px;color:' + esc(w.visual_color || '#4f46e5') + '">'
          + esc(w.name) + (w.configured ? '' : ' <span class="ws-badge unconfigured">unconfigured</span>')
          + (w.status !== 'active' ? ' <span class="ws-badge paused">' + esc(w.status) + '</span>' : '')
          + (window._isAdmin && w.role === 'owner' ? ' <button class="button secondary" style="padding:1px 7px;font-size:10px" onclick="window._wsBrandEdit(' + w.id + ')">brand</button> <button class="button secondary" style="padding:1px 7px;font-size:10px" onclick="window._wsActivity(' + w.id + ')">activity</button> <button class="button secondary" style="padding:1px 7px;font-size:10px" onclick="window._wsSenders(' + w.id + ')">senders</button>' + (w.status !== 'active' ? ' <button class="button secondary" style="padding:1px 7px;font-size:10px;font-weight:700" title="the terminal onboarding step — flips this business active once senders and postal identity genuinely exist" onclick="window._wsActivateWorkspace(' + w.id + ')">activate</button>' : '') : '') + '</div>';
        html += '<div id="wsReady' + w.id + '" class="muted" style="font-size:11px;margin:0 0 3px"></div>';
        window._wsBrandData = window._wsBrandData || {};
        window._wsBrandData[w.id] = w;
        (w.campaigns || []).forEach(c => {
          html += '<div style="display:flex;gap:10px;align-items:center;padding:5px 0;border-bottom:1px solid var(--border,#333);font-size:12px">'
            + '<span style="font-weight:600;min-width:150px">' + esc(c.name) + '</span>'
            + '<span class="ws-badge ' + esc(c.lifecycle) + '">' + esc(c.lifecycle).toUpperCase() + '</span>'
            + '<button class="button secondary" style="padding:2px 8px;font-size:11px" title="who is actually in this campaign — the pipeline made visible" onclick="window._wsEnrollments(this,' + c.id + ')">' + (c.active_enrollments || 0) + ' enrolled</button>'
            + '<span class="muted" style="flex:1">' + esc((c.purpose || '').slice(0, 50)) + '</span>'
            + (window._isAdmin
               ? '<button class="button secondary" style="padding:2px 8px;font-size:11px" onclick="window._wsDuplicateCampaign(' + c.id + ')">duplicate</button>'
               + '<button class="button secondary" style="padding:2px 8px;font-size:11px" onclick="window._wsFillPipeline(' + c.id + ')">fill pipeline</button>'
               + '<button class="button secondary" style="padding:2px 8px;font-size:11px" title="automatically keep the pipeline topped up from the registry, biggest fleets first, sized to warmup-effective sending capacity" onclick="window._wsAutofillToggle(' + c.id + ',' + (c.audience_autofill ? '0' : '1') + ')">' + (c.audience_autofill ? 'autofill on' : 'autofill off') + '</button>'
               + (c.lifecycle === 'active' ? '<button class="button secondary" style="padding:2px 8px;font-size:11px;font-weight:' + (c.sending_enabled ? '700' : '400') + '" title="the final deliberate switch that starts or stops actual mail flow. enabling re-validates the activation gate fresh" onclick="window._wsSendingToggle(' + c.id + ',' + (c.sending_enabled ? '0' : '1') + ')">' + (c.sending_enabled ? 'sending on' : 'sending off') + '</button>' : '')
               + (c.lifecycle === 'active' ? '<button class="button secondary" style="padding:2px 8px;font-size:11px" onclick="window._wsPauseCampaign(' + c.id + ')">pause</button>' : '')
               + (c.lifecycle === 'paused' || c.lifecycle === 'active' ? '<button class="button secondary" style="padding:2px 8px;font-size:11px" onclick="window._wsArchiveCampaign(' + c.id + ')">archive</button>' : '')
               + (c.lifecycle === 'archived' ? '<button class="button secondary" style="padding:2px 8px;font-size:11px" onclick="window._wsRestoreCampaign(' + c.id + ')">restore to draft</button>' : '')
               : '')
            + '</div>';
        });
      });
      host.innerHTML = html + '</div>';
      host.querySelectorAll('[id^="wsReady"]').forEach(function(el) {
        if (window._wsReadiness) window._wsReadiness(Number(el.id.replace('wsReady', '')));
      });
    } catch (e) { /* workspace api absent on older backends — additive panel stays empty */ }
  }
  window._wsNewCampaignMenu = async function() {
  try {
    const data = await fetchJson('/api/workspaces');
    const list = (data && data.workspaces) || [];
    if (!list.length) { window._newCampaign && window._newCampaign(); return; }
    const opts = list.map((w, i) => (i + 1) + '. ' + w.name).join('\n');
    const pick = prompt('Create campaign in which business?\n' + opts, '1');
    if (pick === null) return;
    const idx = parseInt(pick, 10) - 1;
    if (!(idx >= 0 && idx < list.length)) { showToast('invalid choice'); return; }
    window._wsStartWizard(list[idx].id);
  } catch (e) { window._newCampaign && window._newCampaign(); }
};

window._wsFillPipeline = async function(id) {
  try {
    const r = await fetchJson('/api/campaigns/' + id + '/audience-fill?min_trucks=50', { method: 'POST', headers: {'Content-Type': 'application/json'}, body: '{}' });
    showToast('Pipeline: +' + (r.inserted || 0) + ' enrolled (' + (r.total_enrolled || 0) + ' total, biggest fleets first). Enrollment only — nothing sends while unconfigured.');
    setTimeout(function() { location.reload(); }, 800);
  } catch (e) { showError(e.message); }
};
window._wsDuplicateCampaign = async function(id) {
    try {
      const r = await fetchJson('/api/campaigns/' + id + '/duplicate', { method: 'POST', headers: {'Content-Type': 'application/json'}, body: '{}' });
      showToast('Duplicated as draft — no enrollments or approvals carried');
      renderCampaigns();
    } catch (e) { showToast(e.message); }
  };
  window._wsPauseCampaign = async function(id) {
    if (!confirm('Pause this campaign? In-flight enrollments keep their state; no new sends prepare.')) return;
    try { await fetchJson('/api/campaigns/' + id + '/pause', { method: 'POST', headers: {'Content-Type': 'application/json'}, body: '{}' }); renderCampaigns(); }
    catch (e) { showToast(e.message); }
  };
  window._wsArchiveCampaign = async function(id) {
    if (!confirm('Archive this campaign? History stays attributed; restore returns to draft.')) return;
    try { await fetchJson('/api/campaigns/' + id + '/archive', { method: 'POST', headers: {'Content-Type': 'application/json'}, body: '{}' }); renderCampaigns(); }
    catch (e) { showToast(e.message); }
  };
  window._wsRestoreCampaign = async function(id) {
    try { await fetchJson('/api/campaigns/' + id + '/restore', { method: 'POST', headers: {'Content-Type': 'application/json'}, body: '{}' }); showToast('Restored to draft'); renderCampaigns(); }
    catch (e) { showToast(e.message); }
  };
  window.renderCampaigns = renderCampaigns;
  window._toggleCampaign = async function(id) {
    // spec phase 17: confirmation for consequential changes — pausing a campaign
    // stops its audience from receiving new enrollments immediately.
    if (!confirm('Pause/resume this campaign? New enrollment assignment changes immediately; leads already in flight are unaffected.')) return;
    try { await fetchJson('/api/ses/campaigns/' + id + '/toggle', { method: 'POST', headers: {'Content-Type': 'application/json'}, body: '{}' }); renderCampaigns(); }
    catch (e) { showToast(e.message); }
  };
  window._simWhatif = async function() {
    try {
      const parts = ['active','pending','inactive','other'].map(k => {
        const v = (document.getElementById('sim_' + k) || {}).value;
        return v !== '' && v != null ? 'share_' + k + '=' + encodeURIComponent(v) : null;
      }).filter(Boolean);
      const sim = await fetchJson('/api/ses/allocation-simulator' + (parts.length ? '?' + parts.join('&') : ''));
      // re-render the panel with the what-if result — same renderer path as the original
      const panel = $('allocSim');
      if (!panel || !sim.keys) return;
      const rows = sim.keys.map(k => {
        const note = k.note ? ` <span class="muted" style="font-size:10px">${k.note}</span>` : '';
        return `<div class="tg-row"><span class="tg-name">${esc(k.key)}${note}</span><span class="tg-inv">${k.requested_pct}%</span><span class="tg-inv" style="color:var(--warning,#e65100)">${k.effective_pct}%</span><span class="tg-inv"><strong>${k.projected}</strong></span></div>`;
      }).join('');
      const warns = (sim.warnings || []).map(w => `<div style="color:var(--danger,#c62828);font-size:11px">⚠ ${esc(w)}</div>`).join('');
      panel.innerHTML = `<div style="font-weight:600;font-size:12px;margin:8px 0 3px">What-if allocation — target ~${sim.target} <span style="color:var(--warning,#e65100);font-weight:400;font-size:10px">(simulation only — your saved shares are unchanged)</span></div>`
        + `<div class="tg-row muted" style="font-size:10px"><span class="tg-name">status</span><span class="tg-inv">requested</span><span class="tg-inv">effective</span><span class="tg-inv">projected</span></div>`
        + rows + warns
        + `<div class="muted" style="font-size:10px;margin-top:3px">total projected ${sim.total_projected} · redistributed ${sim.redistributed} · unspent ${sim.unspent}</div>`
        + `<div style="font-size:11px;margin-top:5px"><a href="#" onclick="loadAutomationSettings(); return false;">reset to saved shares</a></div>`;
    } catch (e) { showToast(e.message); }
  };
  window._campaignVersions = async function(id) {
    try {
      const data = await fetchJson('/api/ses/campaigns/' + id + '/versions');
      const rows = (data.rows || []);
      if (!rows.length) { showToast('No version history yet'); return; }
      const lines = rows.slice(0, 8).map(r => 'v' + r.version + ' · ' + (r.created_at || '').slice(0, 16).replace('T', ' ') + ' · ' + (r.changed_by || '') + (r.change_reason ? ' — ' + r.change_reason : ''));
      alert('Version history:\n\n' + lines.join('\n'));
    } catch (e) { showToast(e.message); }
  };
  window._newCampaign = async function() {
    const name = prompt('Campaign name:');
    if (!name) return;
    const objective = prompt('Objective (e.g. recruit active-authority owner-operators):') || '';
    const statuses = prompt('Authority statuses to include, comma-separated (active,pending,inactive,withdrawn,revoked,suspended,none,other) — blank for all:') || '';
    try {
      await fetchJson('/api/ses/campaigns', { method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify({ name, objective, statuses_include: statuses ? statuses.split(',').map(s => s.trim()).filter(Boolean) : [] }) });
      showToast('Campaign created');
      renderCampaigns();
    } catch (e) { showToast(e.message); }
  };

  async function renderEnrollmentRuns() {
    try {
      const anchor = $('opsWaterfall');
      if (!anchor) return;
      let panel = $('enrollRuns');
      if (!panel) {
        panel = document.createElement('div');
        panel.id = 'enrollRuns';
        panel.style.marginTop = '14px';
        anchor.parentNode.insertBefore(panel, anchor.nextSibling);
      }
      let rows = await fetchJson('/api/ses/enrollment-runs');
      rows = (rows && rows.rows) || [];
      if (!rows.length) { panel.innerHTML = ''; return; }
      let html = '<div style="font-weight:600;font-size:13px;margin-bottom:6px">Enrollment runs <span style="font-weight:400;color:var(--text-secondary,#888);font-size:11px">— every intake replenishment, auditable</span></div><div style="font-size:12px">';
      rows.slice(0, 7).forEach(function(r) {
        const st = r.state || r.status || '';
        const color = st === 'SUCCESS' ? 'var(--success,#2e7d32)' : st === 'FAILED' ? 'var(--danger,#c62828)' : 'var(--warning,#e65100)';
        const when = (r.started_at || r.created_at || '').replace('T', ' ').slice(5, 16);
        const n = r.enrolled != null ? r.enrolled : (r.enrolled_count != null ? r.enrolled_count : '?');
        html += '<div style="display:flex;gap:10px;padding:4px 0;border-bottom:1px solid var(--border,#333)">'
          + '<span style="color:var(--text-secondary,#888);min-width:86px">' + when + '</span>'
          + '<span style="color:' + color + ';font-weight:600;min-width:100px">' + st + '</span>'
          + '<span style="min-width:70px">' + n + ' leads</span>'+ (r.skipped ? '<span style="color:var(--text-secondary,#888)">' + r.skipped + ' skipped</span>' : '')
          + '<span style="color:var(--text-secondary,#888)">' + (r.trigger || 'scheduled') + '</span>'
          + (r.error ? '<span style="color:var(--danger,#c62828)">' + String(r.error).slice(0, 60) + '</span>' : '')
          + '</div>';
      });
      panel.innerHTML = html + '</div>';
    } catch (e) { /* non-critical */ }
  }

  async function renderOpsWaterfall() {
    try {
      const ops = await fetchJson('/api/ses/operations');
      let wf = $('opsWaterfall');
      if (!wf) {
        const anchor = $('whyLowBox') || $('sendProgressBar');
        if (!anchor) return;
        wf = document.createElement('div');
        wf.id = 'opsWaterfall';
        anchor.parentElement.insertBefore(wf, anchor.nextSibling);
      }
      const names = {registry_records:'FMCSA registry', single_truck:'single-truck carriers', business_qualified:'business-qualified', with_email:'with email', enrolled_ever:'enrolled', unique_carriers_emailed:'emailed', messages_sent:'messages sent', delivered_no_bounce:'no-bounce', human_opens:'human opens', replies:'replies', positive_replies:'positive', applications:'in pipeline', signed:'signed'};
      const rows = (ops.waterfall || []).map(s => {
        const label = names[s.stage] || s.stage;
        const val = s.count == null ? '—' : Number(s.count).toLocaleString();
        return `<div class="wf-row"><span class="wf-label">${esc(label)}</span><span class="wf-val">${val}</span></div>`;
      }).join('');
      let slaHtml = '';
      const k = ops.kpi || {};
      if (k.positive_unworked != null || k.positive_median_response_hours != null) {
        const uw = k.positive_unworked || 0;
        const wait = k.positive_oldest_wait_hours;
        const med = k.positive_median_response_hours;
        const uwColor = uw > 0 ? 'var(--danger,#c62828)' : 'var(--success,#2e7d32)';
        slaHtml = '<div style="margin-top:10px;padding-top:8px;border-top:1px solid var(--border,#333);font-size:12px">'
          + '<span style="font-weight:600">speed to lead:</span> '
          + '<span style="color:' + uwColor + ';font-weight:600">' + uw + ' positive' + (uw === 1 ? '' : 's') + ' unworked</span>'
          + (uw > 0 && wait != null ? ' <span style="color:var(--text-secondary,#888)">oldest waiting ' + wait + 'h</span>' : '')
          + (med != null ? ' · <span style="color:var(--text-secondary,#888)">median response ' + med + 'h</span>' : '')
          + '</div>';
      }
      if (k.unresolved_replies != null) {
        const ur = k.unresolved_replies || 0;
        const pur = k.positive_unresolved || 0;
        const ouh = k.oldest_unresolved_hours;
        const mrh = k.median_resolution_hours;
        const urColor = pur > 0 ? 'var(--danger,#c62828)' : 'var(--text-secondary,#888)';
        slaHtml += '<div style="font-size:12px;margin-top:4px">'
          + '<span style="font-weight:600">resolution:</span> '
          + '<span style="color:' + urColor + ';font-weight:600">' + ur + ' unresolved</span>'
          + (pur > 0 ? ' <span style="color:var(--danger,#c62828)">(' + pur + ' positive)</span>' : '')
          + (ur > 0 && ouh != null ? ' <span style="color:var(--text-secondary,#888)">oldest open ' + ouh + 'h</span>' : '')
          + (mrh != null ? ' · <span style="color:var(--text-secondary,#888)">median resolution ' + mrh + 'h</span>' : '')
          + '</div>';
      }
      if (k.bounce_reasons_30d && Object.keys(k.bounce_reasons_30d).length) {
        const parts = Object.entries(k.bounce_reasons_30d).sort((a,b) => b[1]-a[1]).map(([r, n]) => r + ' ×' + n);
        slaHtml += '<div style="font-size:12px;margin-top:4px"><span style="font-weight:600">bounce reasons (30d):</span> <span style="color:var(--text-secondary,#888)">' + parts.join(' · ') + '</span></div>';
      }
      if (k.cost_per_positive != null || k.cost_per_send != null) {
        slaHtml += '<div style="font-size:12px;margin-top:4px">'
          + '<span style="font-weight:600">unit economics:</span> '
          + '<span style="color:var(--text-secondary,#888)">$' + (k.cost_total_usd != null ? k.cost_total_usd : '—') + ' total · '
          + (k.cost_per_send != null ? '$' + k.cost_per_send + '/send · ' : '')
          + (k.cost_per_positive != null ? '<span style="color:var(--text)">$' + k.cost_per_positive + '/positive</span> · ' : '')
          + (k.cost_per_signed != null ? '$' + k.cost_per_signed + '/signed' : '<span style="opacity:.7">no signed yet</span>')
          + '</span></div>';
        // spec phase 14 depth: recruiting funnel economics — downstream chain + ROI
        const chain = [];
        if (k.applications_started != null) chain.push(k.applications_started + ' applications');
        if (k.documents_received) chain.push(k.documents_received + ' documented');
        if (k.approved_carriers) chain.push(k.approved_carriers + ' approved');
        if (k.first_loads) chain.push(k.first_loads + ' first loads');
        if (k.revenue_usd != null) chain.push('$' + k.revenue_usd.toLocaleString() + ' revenue');
        if (k.recruiting_roi_pct != null) chain.push('ROI ' + k.recruiting_roi_pct + '%');
        if (k.payback_weeks != null) chain.push('payback ' + k.payback_weeks + 'wk');
        ['retention_30d_pct','retention_60d_pct','retention_90d_pct'].forEach((key, i) => {
          if (k[key] != null) chain.push([30,60,90][i] + 'd retention ' + k[key] + '%');
        });
        if (chain.length) {
          slaHtml += '<div style="font-size:12px;margin-top:2px"><span style="font-weight:600">recruiting funnel:</span> <span style="color:var(--text-secondary,#888)">' + chain.join(' · ') + '</span></div>';
        }
      }
      wf.innerHTML = `<div class="wf-title">reconciliation waterfall</div><div class="wf-grid">${rows}</div>` + slaHtml;
      renderEnrollmentRuns();
    } catch (e) { /* additive */ }
  }
  renderOpsWaterfall();
  setInterval(renderOpsWaterfall, 300000);
  renderEnrollmentRuns();
  setInterval(renderEnrollmentRuns, 300000);
  // auto-refresh briefing numbers every 2 min when on dashboard
  setInterval(() => {
    const dash = $('dashboardView');
    if (dash && !dash.classList.contains('hidden')) {
      loadDashboard().catch(() => {});
    }
  }, 120000);

  // ── Reply inbox keyboard triage ──
  let triageIdx = -1;
  function replyRows() { return [...document.querySelectorAll('#sesReplies .reply-row')]; }
  function triageHighlight() {
    replyRows().forEach((r, i) => r.classList.toggle('triage-focus', i === triageIdx));
    const rows = replyRows();
    if (rows[triageIdx]) rows[triageIdx].scrollIntoView({ block: 'nearest', behavior: 'smooth' });
  }
  function triageClick(sel) {
    const row = replyRows()[triageIdx];
    if (!row) return;
    const btn = row.querySelector(sel);
    if (btn) btn.click();
  }
  document.addEventListener('keydown', (e) => {
    if (e.target.matches('input, textarea, select') || e.target.isContentEditable) return;
    const rows = replyRows();
    if (!rows.length) return;
    const k = e.key.toLowerCase();
    if (k === 'j') { triageIdx = Math.min(triageIdx + 1, rows.length - 1); triageHighlight(); e.preventDefault(); }
    else if (k === 'k') { triageIdx = Math.max(triageIdx - 1, 0); triageHighlight(); e.preventDefault(); }
    else if (triageIdx >= 0 && k === 'p') { triageClick('[data-cls="positive"]'); }
    else if (triageIdx >= 0 && k === 'n') { triageClick('[data-cls="negative"]'); }
    else if (triageIdx >= 0 && k === 'x') { triageClick('[data-cls="not_interested"]'); }
    else if (triageIdx >= 0 && k === 'd') { triageClick('.reply-ai-draft'); }
    else if (triageIdx >= 0 && k === 'r') { triageClick('.reply-compose'); }
    else if (triageIdx >= 0 && k === 'e') { triageClick('.reply-expand'); }
  });

  // badge counts correct regardless of which tabs have been opened
  async function refreshBadgeCounts() {
    try {
      const [tasks, callList, replies, inbound] = await Promise.all([
        fetchJson('/api/outreach/tasks').catch(() => null),
        fetchJson('/api/outreach/call-list').catch(() => null),
        fetchJson('/api/ses/replies?limit=200').catch(() => null),
        fetchJson('/api/inbound-leads').catch(() => null),
      ]);
      const todayStr = new Date().toISOString().slice(0, 10);
      if (tasks) {
        const rows = tasks.rows || [];
        tasksDueCount = rows.filter(t => t.due_date && t.due_date <= todayStr).length;
        tabCounts.tasksView = rows.length;
      }
      if (callList) tabCounts.calllistView = (callList.rows || []).length;
      if (replies) tabCounts.inboxView = (replies.rows || []).filter(r => inboxMatches(r, 'needs')).length;
      if (inbound) tabCounts.inboundView = (inbound.rows || []).filter(r => r.status === 'new').length;
      refreshTabCountSpans();
      updateNavBadges();
    } catch (e) {}
  }
  refreshBadgeCounts();
  setInterval(refreshBadgeCounts, 120000);

  pollNotifs();
  setInterval(pollNotifs, 60000);

  document.querySelectorAll('.modal').forEach(m => {
    m.addEventListener('click', (e) => { if (e.target === m) m.classList.add('hidden'); });
  });
  document.addEventListener('keydown', (e) => {
    if (e.key === 'Escape') document.querySelectorAll('.modal:not(.hidden)').forEach(m => m.classList.add('hidden'));
  });
  document.querySelectorAll('[data-close="importModal"]').forEach(b => b.addEventListener('click', () => $('importModal').classList.add('hidden')));
  $('importFile')?.addEventListener('change', (e) => {
    const f = e.target.files[0];
    if (!f) return;
    const rdr = new FileReader();
    rdr.onload = () => { $('importText').value = rdr.result; };
    rdr.readAsText(f);
  });
  $('importSubmitBtn')?.addEventListener('click', async () => {
    const rows = parseImportCsv($('importText').value || '');
    if (!rows.length) { $('importResult').textContent = 'No valid rows — need at least an email per line.'; return; }
    if (!confirm(`Import ${rows.length} leads into the funnel? They will start receiving the email sequence.`)) return;
    $('importSubmitBtn').disabled = true;
    try {
      const r = await postJson('/api/outreach/import-leads', {rows});
      $('importResult').textContent = `Done: ${r.added} imported · ${r.duplicates} duplicates skipped · ${r.invalid} invalid · ${r.blocked} blocklisted`;
      if (r.added) { loadOutreachQueue().catch(() => {}); }
    } catch (e) { $('importResult').textContent = 'Error: ' + e.message; }
    finally { $('importSubmitBtn').disabled = false; }
  });
  $('bcAudience')?.addEventListener('change', (e) => { const t = $('bcTag'); if (t) t.style.display = e.target.value === 'tag' ? '' : 'none'; });
  $('bcSendBtn')?.addEventListener('click', async () => {
    const audience = $('bcAudience')?.value;
    const template_id = Number($('bcTemplate')?.value || 0);
    const tag = ($('bcTag')?.value || '').trim();
    if (!template_id) return showToast('Pick a template');
    if (audience === 'tag' && !tag) return showToast('Enter the tag');
    if (!confirm(`Send this template to the "${audience}" segment? This queues real emails.`)) return;
    $('bcSendBtn').disabled = true;
    try {
      const campaign_id = Number($('bcCampaign')?.value || 0) || null;
      const r = await postJson('/api/outreach/broadcast', {template_id, audience, tag, campaign_id});
      showToast(`Broadcast queued: ${r.queued} recipients (${r.skipped} skipped)`);
      loadBroadcastPanel().catch(() => {});
    } catch (e) { showError(e.message); }
    finally { $('bcSendBtn').disabled = false; }
  });

  $('queueSort')?.addEventListener('change', () => loadOutreachQueue().catch(e => showToast(e.message)));
  $('reloadActivityBtn')?.addEventListener('click', () => loadActivity().catch(e => showToast(e.message)));
  $('signoutEverywhereBtn')?.addEventListener('click', async () => {
    try {
      const r = await postJson('/auth/signout-everywhere', {});
      showToast(`Signed out ${r.revoked} other session(s)`);
    } catch (e) { showToast(e.message, true); }
  });
  $('templateBody')?.addEventListener('input', () => runSpamCheck());
  $('templateSubject')?.addEventListener('input', () => runSpamCheck());
  $('saveFilterBtn')?.addEventListener('click', saveCurrentFilter);
  $('replyFilter')?.addEventListener('change', () => loadSesReplies().catch(() => {}));
  $('dashPeriod')?.addEventListener('change', () => {
    const cr = $('dashCustomRange');
    if (cr) cr.style.display = ($('dashPeriod').value === 'custom') ? 'inline-flex' : 'none';
    loadDashboard().catch(() => {});
  });
  $('dashCustomStart')?.addEventListener('change', () => loadDashboard().catch(() => {}));
  $('dashCustomEnd')?.addEventListener('change', () => loadDashboard().catch(() => {}));
  $('reloadPipelineBtn')?.addEventListener('click', () => loadPipeline().catch(e => showToast(e.message)));
  $('reloadDealsBtn')?.addEventListener('click', () => loadDeals().catch(e => showToast(e.message)));
  $('tagFilter')?.addEventListener('change', () => loadOutreachQueue().catch(() => {}));
  $('bulkContacted')?.addEventListener('click', () => bulkApply('contacted'));
  $('bulkNotInterested')?.addEventListener('click', () => bulkApply('not_interested'));
  $('bulkDnc')?.addEventListener('click', () => bulkApply('do_not_contact'));
  $('bulkNurture')?.addEventListener('click', () => bulkApply('nurture'));
  $('selectAllChecks')?.addEventListener('change', ev => {
    document.querySelectorAll('#outreachBody .bulk-check').forEach(cb => { cb.checked = ev.target.checked; });
    updateQueueBulkBar();
  });
  populateTagFilter().catch(() => {});
  $('savedFilterSelect')?.addEventListener('change', applySavedFilter);

  els.queueStatus.addEventListener('change', loadOutreachQueue);
  if (els.inboundStatusFilter) els.inboundStatusFilter.addEventListener('change', loadInboundLeads);
  els.queueSearch.addEventListener('input', debounce(loadOutreachQueue, 400));
  els.exportQueueBtn.addEventListener('click', () => {
    const p = new URLSearchParams({status: els.queueStatus.value || 'all'});
    window.location.href = '/api/outreach/export.csv?' + p.toString();
  });
  els.saveTemplateBtn.addEventListener('click', saveTemplate);

  if (els.testSpintaxBtn) els.testSpintaxBtn.addEventListener('click', testSpintax);
  if (els.deleteTemplateBtn) els.deleteTemplateBtn.addEventListener('click', deleteTemplate);
  if (els.deleteSequenceBtn) els.deleteSequenceBtn.addEventListener('click', deleteSequence);
  els.newTemplateBtn.addEventListener('click', () => _guardedTemplateAction(newTemplate));
  els.saveSequenceBtn.addEventListener('click', saveSequence);
  els.newSequenceBtn.addEventListener('click', newSequence);
  if (els.addBlocklistBtn) els.addBlocklistBtn.addEventListener('click', async () => {
    const text = (els.blocklistInput.value || '').trim();
    if (!text) return showToast('Paste emails or domains first');
    els.addBlocklistBtn.disabled = true;
    try {
      const result = await postJson('/api/blocklist', {text});
      els.blocklistInput.value = '';
      if (els.blocklistStatus) els.blocklistStatus.textContent = `${result.added} blocked`;
      showToast(`${result.added} entries blocked`);
    } catch (e) { showError(e.message); }
    finally { els.addBlocklistBtn.disabled = false; }
  });
  if (els.addStepBtn) els.addStepBtn.addEventListener('click', addStepRow);
  els.saveSesBtn.addEventListener('click', () => saveSesSettings().catch(e => showToast(e.message)));
  els.sendSesTestBtn.addEventListener('click', sendSesTest);
  els.checkSesBtn.addEventListener('click', async () => {
    els.checkSesBtn.disabled = true;
    try { await loadSesStatus(true); } catch (e) { showError(e.message); }
    finally { els.checkSesBtn.disabled = false; }
  });
  els.dryRunSesBtn.addEventListener('click', () => runSesBatch(true));
  els.runSesBtn.addEventListener('click', () => runSesBatch(false));
  els.pollSesBtn.addEventListener('click', pollSesEvents);
  els.addSenderAccountBtn.addEventListener('click', addSenderAccount);
  if (els.addSesDomainBtn) els.addSesDomainBtn.addEventListener('click', addSesDomain);
  els.pollInboxBtn.addEventListener('click', pollInboxNow);
}


// ── Inbox tab (mail-client layout) ──
let inboxRows = [];
let inboxSelected = null;
let inboxFilter = 'needs';
let inboxSearch = '';

function inboxMatches(r, f) {
  const cls = (r.classification || '').toLowerCase();
  const isAuto = cls.includes('out_of_office') || cls.includes('ooo');
  if (f === 'sla_overdue') return !!(r.sla && r.sla.state === 'breached');
  if (f === 'needs') return (!cls && !isAuto) || !!r.positive_unworked;
  if (f === 'positive') return cls.includes('positive');
  if (f === 'negative') return cls.includes('negative') || cls === 'not_interested';
  if (f === 'out_of_office') return cls.includes('out_of_office') || cls === 'ooo';
  if (f === 'wrong_person') return cls === 'wrong_person';
  if (f === '') return true;
  return replyMatchesFilter(r, f);
}


if (!window._sendHealthTimer) {
  window._sendHealthTimer = setInterval(() => {
    if (document.visibilityState === 'visible' && $('dashSendHealth')) loadSendHealth().catch(() => {});
  }, 60000);
}
async function loadSendHealth() {
  const el = $('dashSendHealth');
  if (!el) return;
  try {
    const [prog, stats] = await Promise.all([
      fetchJson('/api/ses/send-progress'),
      fetchJson('/api/ses/period-stats?period=today'),
    ]);
    const planned = Math.max(prog.sent_today || 0, prog.combined_cap || 0);
    const pct = planned ? Math.min(100, Math.round(((prog.sent_today || 0) / planned) * 100)) : 0;
    const sent = stats.sent || prog.sent_today || 0;
    const bnc = stats.bounces || 0;
    const cmp = stats.complaints || 0;
    const bncRate = sent ? (bnc / sent * 100) : 0;
    const cmpRate = sent ? (cmp / sent * 100) : 0;
    const bncCls = bncRate >= 3 ? 'health-red' : bncRate >= 2 ? 'health-amber' : 'health-green';
    const cmpCls = cmpRate >= 0.08 ? 'health-red' : cmpRate >= 0.05 ? 'health-amber' : 'health-green';
    const openRate = stats.open_rate != null ? stats.open_rate : (sent && stats.opened != null ? (stats.opened / sent * 100) : 0);
    const clickRate = sent ? ((stats.clicked || 0) / sent * 100) : 0;
    el.innerHTML = `
      <div class="health-row"><span>${prog.sent_today || 0} sent today of ${planned} planned</span><div class="sp-track" style="flex:1"><div class="sp-fill" style="width:${pct}%"></div></div></div>
      <div class="health-row"><span class="health-pill ${bncCls}">Bounces ${bnc} (${bncRate.toFixed(1)}%)${bncRate >= 3 ? ' — near 5% limit, review list quality' : ''}</span><span class="health-pill ${cmpCls}">Complaints ${cmp} (${cmpRate.toFixed(2)}%)${cmpRate >= 0.08 ? ' — at limit' : ''}</span><span class="health-pill health-green">Opens ${stats.opened || 0} (${openRate.toFixed(1)}%)</span><span class="health-pill health-green">Clicks ${stats.clicked || 0} (${clickRate.toFixed(1)}%)</span><span class="muted">${prog.pending_in_queue ? prog.pending_in_queue.toLocaleString() + ' in queue' : ''} · ${prog.window_open ? 'window open' : 'window closed'}</span></div>`;
  } catch (e) {
    el.innerHTML = '<div class="dash-empty">Sending health unavailable.</div>';
  }
}

let inboxPollTimer = null;
function startInboxAutoPoll() {
  if (inboxPollTimer) return;
  inboxPollTimer = setInterval(async () => {
    try {
      // cheap check runs in ANY view: new-reply awareness portal-wide
      const latest = await fetchJson('/api/ses/replies?limit=1');
      const topId = latest.rows && latest.rows.length ? String(latest.rows[0].id) : '';
      const curId = (typeof inboxRows !== 'undefined' && inboxRows && inboxRows.length) ? String(inboxRows[0].id) : '';
      const isNew = topId && curId && topId !== curId;
      const sec = document.getElementById('inboxView');
      const inboxVisible = sec && !sec.classList.contains('hidden');
      if (!inboxVisible) {
        if (isNew) {
          showToast('New reply arrived — check the inbox');
          const nt = document.querySelector('[data-view="inboxView"]');
          if (nt) nt.classList.add('has-new');
        }
        return;
      }
      if (topId && topId === curId) return;
      const list = $('inboxList');
      const scrollPos = list ? list.scrollTop : 0;
      const openItem = document.querySelector('.inbox-item.active');
      const openId = openItem ? openItem.dataset.id : null;
      await loadInbox();
      if (list) list.scrollTop = scrollPos;
      if (openId) {
        const stillThere = document.querySelector(`.inbox-item[data-id="${openId}"]`);
        if (stillThere) {
          stillThere.classList.add('active');
          selectInboxThread(Number(openId), true);
        }
      }
      if (topId && curId && topId !== curId) showToast('New reply arrived');
    } catch (e) { /* silent background poll */ }
  }, 60000);
}

if (document.readyState === 'loading') {
  document.addEventListener('DOMContentLoaded', startInboxAutoPoll);
} else {
  startInboxAutoPoll();
}

async function loadInbox() {
  const data = await fetchJson('/api/ses/replies?limit=200');
  inboxRows = (data.rows || []).filter(r => {
    const cls = (r.classification || '').toLowerCase();
    return true;
  });
  // P22: refresh the assignment map for the 'assigned to me' filter (workspace-scoped; cheap)
  const widForAssign = currentWorkspaceId();
  if (widForAssign) {
    try {
      const ar = await fetchJson('/api/workspaces/' + widForAssign + '/assignments');
      window._inboxAssignMap = ar.assignments || {};
    } catch (e) { window._inboxAssignMap = window._inboxAssignMap || {}; }
  } else {
    window._inboxAssignMap = window._inboxAssignMap || {};
  }
  await renderInboxList();
}

// extracted from loadInbox so sort/filter controls re-render client-side without a refetch.
// (the sort dropdown referenced this function since it shipped but it was never defined —
// a latent defect caught by browser verification: every sort change threw instead of re-sorting)
async function renderInboxList() {
  const list = $('inboxList');
  if (!list) return;
  document.querySelectorAll('.has-new').forEach(el => el.classList.remove('has-new'));
  // counts
  const counts = {needs: 0, positive: 0, out_of_office: 0, wrong_person: 0, negative: 0, all: inboxRows.length};
  inboxRows.forEach(r => {
    if (inboxMatches(r, 'sla_overdue')) counts.sla_overdue = (counts.sla_overdue || 0) + 1;
    if (inboxMatches(r, 'needs')) counts.needs++;
    if (inboxMatches(r, 'positive')) counts.positive++;
    if (inboxMatches(r, 'out_of_office')) counts.out_of_office++;
    if (inboxMatches(r, 'wrong_person')) counts.wrong_person++;
    if (inboxMatches(r, 'negative')) counts.negative++;
  });
  document.querySelectorAll('#inboxFilters .fc').forEach(el => { el.textContent = counts[el.dataset.fc] ? '(' + counts[el.dataset.fc] + ')' : ''; });
  setTabCount('inboxView', counts.needs || 0);

  let rows = inboxRows.filter(r => inboxMatches(r, inboxFilter));
  // P22 completion: 'assigned to me' — filter threads to those assigned to the current operator
  const mineBox = document.getElementById('inboxMine');
  if (mineBox && mineBox.checked) {
    const me = (cachedMe && cachedMe.email) ? cachedMe.email.toLowerCase() : '';
    const amap = window._inboxAssignMap || {};
    rows = rows.filter(r => {
      const a = amap[(r.sender || '').toLowerCase()];
      return a && me && a.assignee_email && a.assignee_email.toLowerCase() === me && a.status !== 'done';
    });
  }
  if (inboxSearch) {
    const q = inboxSearch.toLowerCase();
    rows = rows.filter(r => ((r.sender || '') + (r.subject || '') + (r.snippet || '') + (r.company_name || '')).toLowerCase().includes(q));
  }
  // operator-selectable sort (dec 23 stan): newest-first default everywhere; 'waiting longest'
  // keeps the positive-first-then-oldest triage order for speed-to-lead work.
  const sortMode = (document.getElementById('inboxSort') || {}).value || 'newest';
  if (sortMode === 'waiting') rows.sort((a, b) => ((b.positive_unworked || 0) - (a.positive_unworked || 0)) || (a.created_at || '').localeCompare(b.created_at || ''));
  else if (sortMode === 'oldest') rows.sort((a, b) => (a.created_at || '').localeCompare(b.created_at || ''));
  else if (sortMode === 'company') rows.sort((a, b) => (a.company_name || a.sender || '').localeCompare(b.company_name || b.sender || '') || (b.created_at || '').localeCompare(a.created_at || ''));
  else rows.sort((a, b) => (b.created_at || '').localeCompare(a.created_at || ''));

  if (!rows.length) {
    list.innerHTML = '<div class="empty">Nothing here.</div>';
    $('inboxThread').innerHTML = '<div class="empty">Select a conversation.</div>';
    return;
  }
  const now = Date.now();
  list.innerHTML = rows.map(r => {
    const age = r.created_at ? Math.max(0, now - new Date(r.created_at.replace(' ', 'T')).getTime()) : 0;
    const ageH = Math.floor(age / 3600000);
    const ageTxt = inboxFilter === 'needs' ? `<span class="inbox-wait" title="waiting">${ageH >= 24 ? Math.floor(ageH / 24) + 'd' + (ageH % 24) + 'h' : ageH + 'h'} waiting</span>` : '';
    const clsBadge = r.classification ? `<span class="inbox-cls cls-${esc((r.classification || '').replace(/[^a-z_]/g, ''))}">${esc(r.classification)}</span>` : '';
    // P22 SLA: first-response state per thread — breached is the operator-actionable signal
    const sla = r.sla || null;
    const slaBadge = sla && sla.state === 'breached'
      ? `<span class="inbox-cls" style="background:#7f1d1d;color:#fecaca" title="First response overdue — target 4h">SLA overdue</span>`
      : sla && sla.state === 'met'
        ? `<span class="inbox-cls" style="background:#14532d;color:#bbf7d0" title="First response within target">SLA met</span>`
        : sla && sla.state === 'pending' && sla.due_at
          ? `<span class="inbox-cls" style="background:#713f12;color:#fde68a" title="Awaiting first response">SLA pending</span>`
          : '';
    return `<div class="inbox-item${inboxSelected === r.id ? ' sel' : ''}" data-id="${r.id}">
      <div class="inbox-item-top"><strong>${esc(r.company_name || r.sender)}</strong>${r.positive_unworked ? '<span class="inbox-hot">HOT</span>' : ''}${ageTxt}</div>
      <div class="inbox-item-sub">${esc((r.snippet || '').slice(0, 70))}</div>
      <div class="inbox-item-meta">${esc(fmtCT(r.created_at, true))} ${clsBadge} ${slaBadge}${r.resolved_at ? ' <span class="inbox-cls" style="background:#1f2937;color:#9ca3af" title="Thread resolved">resolved</span>' : ''}</div>
    </div>`;
  }).join('');
  list.querySelectorAll('.inbox-item').forEach(el => el.addEventListener('click', () => selectInboxThread(Number(el.dataset.id))));
  if (window.innerWidth > 900 && (!inboxSelected || !rows.find(r => r.id === inboxSelected))) {
    selectInboxThread(rows[0].id, true);
  }
}

async function selectInboxThread(id, skipListRefresh) {
  inboxSelected = id;
  document.body.classList.add('inbox-thread-open');
  document.querySelectorAll('.inbox-item').forEach(el => el.classList.toggle('sel', Number(el.dataset.id) === id));
  const r = inboxRows.find(x => x.id === id);
  if (!r) return;
  const thread = $('inboxThread');
  const cls = (r.classification || '').toLowerCase();
  const isOoo = cls.includes('out_of_office') || cls === 'ooo';
  let convo = [];
  try {
    const c = await fetchJson(`/api/ses/replies/${id}/conversation`);
    convo = c.messages || [];
  } catch (e) {}
  const convoHtml = convo.length ? convo.map(m => `
    <div class="thread-msg ${m.direction === 'out' ? 'thread-out' : 'thread-in'}"${m.channel === 'sms' ? ' style="border-left:3px solid #22c55e"' : ''}>
      <div class="thread-meta">${m.channel === 'sms' ? 'SMS · ' : ''}${m.direction === 'out' ? 'You' : esc(m.sender || r.sender)} · ${esc(fmtCT(m.created_at, true) || '')}</div>
      <div class="thread-body">${esc((m.body || m.snippet || '').slice(0, 30000))}</div>
    </div>`).join('') : `<div class="thread-msg thread-in"><div class="thread-meta">${esc(r.sender)} · ${esc(fmtCT(r.created_at, true))}</div><div class="thread-body">${esc(r.body || r.snippet || '')}</div></div>`;

  const oooBar = isOoo ? `<div class="ooo-bar">Out of office — funnel paused${r.paused_until ? ' until <strong>' + esc(String(r.paused_until).slice(0, 10)) + '</strong>' : ''}. <button class="button secondary small" id="oooResumeBtn" type="button">Resume now</button> <button class="button secondary small danger" id="oooStopBtn" type="button">Stop funnel</button></div>` : '';

  thread.innerHTML = `<button class="inbox-back" onclick="document.body.classList.remove('inbox-thread-open')">&larr; Back to inbox</button>
    <div class="thread-head"><strong>${esc(r.subject || '(no subject)')}</strong><div class="muted">${esc(r.sender)}${r.company_name ? ' · ' + esc(r.company_name) : ''}</div>
    <div class="muted" style="font-size:12px;margin-top:2px">${r.resolved_at ? '<span style="color:#34d399">Resolved</span>' + (r.resolution_type && r.resolution_type !== 'resolved' ? ' ' + esc(r.resolution_type.replace(/_/g, ' ')) : '') + ' · ' + esc(fmtCT(r.resolved_at, true) || '') + (r.resolved_by ? ' · ' + esc(r.resolved_by) : '') : (r.responded_at ? '<span style="color:#60a5fa">Replied</span> · open' : '<span style="color:#fbbf24">Unreplied</span> · open')} · received ${esc(fmtCT(r.created_at, true) || '')}</div></div>
    ${oooBar}
    <div class="thread-scroll">${convoHtml}</div>
    <div class="thread-actions">
      <button class="button secondary inbox-cls-btn" data-cls="positive">Positive</button>
      <button class="button secondary inbox-cls-btn" data-cls="negative">Negative</button>
      <button class="button secondary inbox-cls-btn" data-cls="not_interested">Not interested</button>
      <button class="button secondary inbox-cls-btn" data-cls="wrong_person">Wrong person</button>
      ${r.resolved_at ? '<button class="button secondary" id="threadReopenBtn" type="button">Reopen</button>' : '<button class="button secondary" id="threadResolveBtn" type="button" style="color:#34d399">Resolve</button>'}
      <button class="button secondary" id="threadDraftBtn" type="button">AI draft</button>
      ${r.dot_number ? `<button class="button secondary" id="threadTaskBtn" type="button">+ Task</button>` : ''}
      ${r.dot_number ? `<button class="button secondary" id="threadOpenLeadBtn" type="button">Open lead</button>` : ''}
      ${r.dot_number ? `<button class="button secondary" id="threadLogCallBtn" type="button">Log call</button>` : ''}
      <button class="button secondary danger" id="threadDncBtn" type="button">Do not contact</button>
    </div>
    ${r.dot_number ? `<div id="callLogBox" class="hidden" style="display:flex;gap:6px;flex-wrap:wrap;margin:6px 0;padding:8px;border:1px solid var(--border,#333);border-radius:8px">
      <span class="muted" style="font-size:12px;align-self:center">Call outcome:</span>
      <button class="button secondary small call-outcome" data-outcome="called — interested" data-status="interested">Interested</button>
      <button class="button secondary small call-outcome" data-outcome="called — no answer" data-status="">No answer</button>
      <button class="button secondary small call-outcome" data-outcome="called — call back later" data-status="">Call back later</button>
      <button class="button secondary small call-outcome" data-outcome="called — not interested" data-status="not_interested">Not interested</button>
      <button class="button secondary small call-outcome" data-outcome="called — wrong number" data-status="">Wrong number</button>
      <span id="callLogStatus" class="muted" style="font-size:12px;align-self:center"></span>
    </div>` : ''}
    <div class="thread-reply">
      <textarea id="threadReplyBox" rows="4" placeholder="Write a reply… (or generate an AI draft)"></textarea>
      <div style="display:flex;gap:8px;margin-top:6px"><button class="button primary" id="threadSendBtn" type="button">Send reply</button><span id="threadSendStatus" class="muted" style="align-self:center"></span></div>
    </div>
    ${r.dot_number ? `<div class="thread-sms">
      <div style="display:flex;gap:8px;align-items:center"><button class="button secondary small" id="smsToggleBtn" type="button">Text message</button><span id="smsStatus" class="muted"></span></div>
      <div id="smsBox" class="hidden" style="margin-top:6px">
        <div id="smsHistory" style="max-height:120px;overflow-y:auto;font-size:12px;margin-bottom:6px"></div>
        <div style="display:flex;gap:6px"><input id="smsInput" type="text" maxlength="300" placeholder="Text the carrier…" style="flex:1;padding:6px;border:1px solid var(--border,#444);border-radius:6px;background:var(--panel,#111);color:inherit"><button class="button secondary small" id="smsSendBtn" type="button">Send SMS</button></div>
      </div>
    </div>` : ''}`;
  // speed-to-lead: positive replies with a ready AI draft open with the draft pre-filled —
  // the operator reviews/edits and hits Send, no extra clicks. never auto-sends.
  if (r.positive_unworked && (r.drafted_reply || '').trim()) {
    const box = $('threadReplyBox');
    if (box && !box.value.trim()) {
      box.value = r.drafted_reply;
      const hint = document.createElement('div');
      hint.className = 'muted';
      hint.style.cssText = 'font-size:12px;margin-top:4px';
      hint.textContent = 'AI draft pre-filled — review, edit if needed, send.';
      box.parentElement && box.parentElement.insertBefore(hint, box);
    }
  }
  const scroller = thread.querySelector('.thread-scroll');
  if (scroller) scroller.scrollTop = scroller.scrollHeight;
  if (window.innerWidth <= 900) thread.scrollIntoView({ block: 'start', behavior: 'smooth' });

  const smsToggle = $('smsToggleBtn');
  if (smsToggle && r.dot_number) {
    const loadSmsHistory = async () => {
      try {
        const d = await fetchJson(`/api/sms/thread/${r.dot_number}`);
        const hist = $('smsHistory');
        if (hist) {
          hist.innerHTML = (d.messages || []).map(m =>
            `<div style="margin:3px 0"><span class="muted">${m.direction === 'out' ? 'You' : 'Them'} · ${esc(fmtCT(m.created_at, true) || '')}:</span> ${esc(m.body)}</div>`
          ).join('') || '<div class="muted">No texts yet</div>';
        }
      } catch (e) {}
    };
    smsToggle.addEventListener('click', () => {
      const box = $('smsBox');
      if (box) { box.classList.toggle('hidden'); if (!box.classList.contains('hidden')) loadSmsHistory(); }
    });
    const smsSend = $('smsSendBtn');
    if (smsSend) smsSend.addEventListener('click', async () => {
      const inp = $('smsInput');
      const body = (inp?.value || '').trim();
      if (!body) return;
      smsSend.disabled = true;
      try {
        const res = await postJson('/api/sms/send', {dot_number: r.dot_number, body});
        if (res.ok) { inp.value = ''; $('smsStatus').textContent = 'SMS sent'; loadSmsHistory(); }
        else $('smsStatus').textContent = 'SMS failed — check logs';
      } catch (e) { $('smsStatus').textContent = e.message || 'SMS failed'; }
      smsSend.disabled = false;
    });
  }

  $('threadResolveBtn')?.addEventListener('click', async () => {
    $('threadResolveBtn').disabled = true;
    try {
      await postJson(`/api/ses/replies/${id}/resolve`, {resolution: 'resolved'});
      showToast('Thread resolved');
      await loadInbox();
      selectInboxThread(id, true).catch(() => {});
    } catch (e) { showError(e.message); $('threadResolveBtn').disabled = false; }
  });
  $('threadReopenBtn')?.addEventListener('click', async () => {
    $('threadReopenBtn').disabled = true;
    try {
      await postJson(`/api/ses/replies/${id}/reopen`, {});
      showToast('Thread reopened');
      await loadInbox();
      selectInboxThread(id, true).catch(() => {});
    } catch (e) { showError(e.message); $('threadReopenBtn').disabled = false; }
  });
  thread.querySelectorAll('.inbox-cls-btn').forEach(btn => btn.addEventListener('click', async () => {
    btn.disabled = true;
    try {
      const result = await postJson('/api/ses/replies/classify', {reply_id: id, classification: btn.dataset.cls});
      showToast(result.enrolled_sequence_name ? `Classified — enrolled in "${result.enrolled_sequence_name}"` : 'Classified');
      await loadInbox();
      selectInboxThread(id, true).catch(() => {});
    } catch (e) { showError(e.message); btn.disabled = false; }
  }));
  $('threadDraftBtn')?.addEventListener('click', async () => {
    $('threadDraftBtn').disabled = true;
    try {
      const d = await postJson(`/api/ses/replies/${id}/draft`, {});
      $('threadReplyBox').value = d.draft || '';
    } catch (e) { showError(e.message); }
    finally { $('threadDraftBtn').disabled = false; }
  });
  $('threadSendBtn')?.addEventListener('click', async () => {
    const body = $('threadReplyBox').value.trim();
    if (!body) return showError('Write something first');
    $('threadSendBtn').disabled = true;
    try {
      await postJson('/api/ses/reply', {reply_id: id, body});
      $('threadSendStatus').textContent = 'Sent.';
      $('threadReplyBox').value = '';
      showToast('Reply sent');
    } catch (e) { showError(e.message); }
    finally { $('threadSendBtn').disabled = false; }
  });
  $('threadOpenLeadBtn')?.addEventListener('click', () => r.dot_number && openDetail(r.dot_number));
  $('threadTaskBtn')?.addEventListener('click', async () => {
    const note = prompt('Task note:', 'Follow up on reply');
    if (!note) return;
    try {
      await postJson('/api/outreach/tasks', {dot_number: r.dot_number, note, due_date: new Date().toISOString().slice(0, 10), workspace_id: currentWorkspaceId() ? Number(currentWorkspaceId()) : 1});
      showToast('Task added');
    } catch (e) { showError(e.message); }
  });
  $('threadDncBtn')?.addEventListener('click', async () => {
    if (!r.dot_number) return showError('No lead record linked');
    if (!await appConfirm('Mark do-not-contact? All sending stops immediately.')) return;
    try {
      await postJson('/api/outreach/leads/' + encodeURIComponent(r.dot_number), {status: 'do_not_contact'});
      showToast('Marked do-not-contact');
      await loadInbox();
    } catch (e) { showError(e.message); }
  });
  $('oooResumeBtn')?.addEventListener('click', async () => {
    try {
      await postJson('/api/outreach/leads/' + encodeURIComponent(r.dot_number), {paused_until: '', next_follow_up: new Date().toISOString().slice(0, 10)});
      showToast('Resumed — steps back in the queue');
    } catch (e) { showError(e.message); }
  });
  $('oooStopBtn')?.addEventListener('click', async () => {
    if (!await appConfirm('Stop this funnel? Remaining steps are cancelled.')) return;
    try {
      await postJson('/api/outreach/leads/' + encodeURIComponent(r.dot_number), {status: 'nurture', paused_until: ''});
      showToast('Funnel stopped');
      await loadInbox();
    } catch (e) { showError(e.message); }
  });

  $('threadLogCallBtn')?.addEventListener('click', () => {
    $('callLogBox')?.classList.toggle('hidden');
  });
  document.querySelectorAll('.call-outcome').forEach(btn => btn.addEventListener('click', async () => {
    const st = $('callLogStatus');
    try {
      btn.disabled = true;
      const payload = {event_type: 'call_outcome', notes: btn.dataset.outcome, last_contacted_at: new Date().toISOString().slice(0,10)};
      if (btn.dataset.status) payload.status = btn.dataset.status;
      await postJson('/api/outreach/leads/' + encodeURIComponent(r.dot_number) + '/events', payload);
      if (st) st.textContent = 'logged ✓';
      showToast('Call logged: ' + btn.dataset.outcome);
      setTimeout(() => $('callLogBox')?.classList.add('hidden'), 900);
    } catch (e) { showError(e.message); }
    finally { btn.disabled = false; }
  }));

  // side panel: lead details
  const side = $('inboxSide');
  if (r.dot_number && /^\d+$/.test(String(r.dot_number))) {
    side.innerHTML = '<div class="empty">Loading lead…</div>';
    try {
      const lead = await fetchJson('/api/leads/' + encodeURIComponent(r.dot_number));
      side.innerHTML = `
        <div class="side-block"><strong>${esc(lead.legal_name || r.company_name || r.sender)}</strong><div class="muted">DOT ${esc(r.dot_number)}</div></div>
        <div class="side-row"><span>Phone</span><a href="tel:${esc(lead.phone || lead.cell_phone || '')}">${esc(fmtPhone(lead.phone || lead.cell_phone || '') || '—')}</a></div>
        <div class="side-row"><span>State</span>${esc(lead.phy_state || '—')}</div>
        <div class="side-row"><span>Trucks</span>${esc(String(lead.power_units || '—'))}</div>
        <div class="side-row"><span>Stage</span>${esc(lead.outreach_status || 'not in outreach')}</div>
        ${lead.duplicate_of ? `<div class="side-row"><span class="dup-badge">Duplicate of DOT ${esc(lead.duplicate_of)}</span></div>` : ''}
        ${lead.paused_until ? `<div class="side-row"><span class="paused-badge">Paused until ${esc(String(lead.paused_until).slice(0, 10))} — out of office</span></div>` : ''}
        ${lead.sequence_id ? `<div class="side-row"><span>Funnel</span>step ${Number(lead.current_step || 0)}${lead.next_follow_up ? ' · next ' + esc(String(lead.next_follow_up).slice(0, 10)) : ''}</div>` : ''}
        <div class="side-row"><span>Opens</span>${r.opens || 0} of ${r.sends || 0} sent</div>
        <div class="side-row" id="tagRow"><span>Tags</span><span id="tagChips" class="muted" style="font-size:11px">…</span></div>
        <div class="side-row" id="assignRow"><span>Owner</span><span id="assignChip" class="muted" style="font-size:11px">…</span></div>
        <div class="side-row" style="margin-top:8px"><a href="#leads/search" onclick="openDetail('${esc(String(r.dot_number))}');return false" style="font-size:12px">Open full CRM record →</a></div>`;
      window._renderTagChips && window._renderTagChips(r.sender || '');
      window._renderAssignChip && window._renderAssignChip(r.sender || '');
    } catch (e) {
      side.innerHTML = '<div class="empty">Lead details unavailable.</div>';
    }
  } else {
    side.innerHTML = '<div class="empty">Not linked to a lead record.</div>';
  }
}

// in-app confirm dialog replacing window.confirm
function appConfirm(message) {
  return new Promise(resolve => {
    let m = $('appConfirmModal');
    if (!m) {
      m = document.createElement('div');
      m.id = 'appConfirmModal';
      m.className = 'modal';
      m.innerHTML = '<div class="modal-card" style="max-width:420px"><div class="modal-head"><h3 id="appConfirmMsg"></h3></div><div style="display:flex;gap:10px;justify-content:flex-end;margin-top:14px"><button class="button secondary" id="appConfirmNo" type="button">Cancel</button><button class="button primary" id="appConfirmYes" type="button">Confirm</button></div></div>';
      document.body.appendChild(m);
    }
    $('appConfirmMsg').textContent = message;
    m.classList.remove('hidden');
    $('appConfirmYes').onclick = () => { m.classList.add('hidden'); resolve(true); };
    $('appConfirmNo').onclick = () => { m.classList.add('hidden'); resolve(false); };
  });
}

// ── Tasks tab ──
function wireTasksCalendarToggle() {
  const btn = $('tasksCalToggle');
  if (!btn || btn._wired) return;
  btn._wired = true;
  btn.onclick = () => {
    const box = $('tasksCalBox');
    const wrap = document.querySelector('#tasksView .table-wrap');
    if (!box) return;
    const showing = box.style.display !== 'none';
    box.style.display = showing ? 'none' : 'block';
    if (wrap) wrap.style.display = showing ? '' : 'none';
    btn.textContent = showing ? 'Calendar' : 'Agenda';
    if (!showing) loadTasksTab().catch(() => {});
  };
}

async function loadTasksTab() {
  const body = $('tasksBody');
  if (!body) return;
  const wsQ = currentWorkspaceId() ? '?workspace=' + currentWorkspaceId() : '';
  const data = await fetchJson('/api/outreach/tasks' + wsQ);
  const rows = data.rows || [];
  wireTasksCalendarToggle();
  const calBox = $('tasksCalBox');
  if (calBox && calBox.style.display !== 'none' && typeof renderCalendarView === 'function') {
    calBox.innerHTML = '';
    renderCalendarView(calBox, rows, {
      onTaskClick: (t) => { if (t && t.dot_number) openDetail(t.dot_number); },
    });
  }
  const today0 = new Date().toISOString().slice(0, 10);
  tasksDueCount = rows.filter(t => t.due_date && t.due_date <= today0).length;
  setTabCount('tasksView', rows.length || 0);
  if (!rows.length) {
    body.innerHTML = '<tr><td colspan="4" class="empty">No open tasks.</td></tr>';
    return;
  }
  const today = new Date().toISOString().slice(0, 10);
  const renderRow = t => `<tr class="${t.due_date && t.due_date < today ? 'task-row-overdue' : ''}">
    <td>${esc(t.note)}</td>
    <td><a href="#" class="task-lead-link" data-dot="${esc(t.dot_number)}">${esc(t.company || t.legal_name || t.dot_number)}</a></td>
    <td>${esc(t.due_date || '—')}</td>
    <td><button class="button secondary small task-done-btn" data-id="${t.id}" type="button">Done</button> <button class="button secondary small task-resched-btn" data-id="${t.id}" data-due="${esc(t.due_date || '')}" type="button">Reschedule</button> <button class="button ghost small task-del-btn" data-id="${t.id}" type="button">Delete</button></td>
  </tr>`;
  const overdue = rows.filter(t => t.due_date && t.due_date < today);
  const dueToday = rows.filter(t => t.due_date === today);
  const upcoming = rows.filter(t => !t.due_date || t.due_date > today);
  const section = (label, list, cls) => list.length ? `<tr class="task-agenda-head ${cls}"><td colspan="4"><strong>${label}</strong> (${list.length})</td></tr>` + list.map(renderRow).join('') : '';
  body.innerHTML = section('Overdue', overdue, 'task-head-overdue') + section('Today', dueToday, '') + section('Upcoming', upcoming, '') || '<tr><td colspan="4" class="empty">No open tasks.</td></tr>';
  body.querySelectorAll('.task-done-btn').forEach(btn => btn.addEventListener('click', async () => {
    try {
      await postJson('/api/outreach/tasks/' + btn.dataset.id + '/done', {});
      showToast('Task done');
      loadTasksTab();
    } catch (e) { showError(e.message); }
  }));
  body.querySelectorAll('.task-del-btn').forEach(btn => btn.addEventListener('click', async () => {
    try {
      await fetchJson('/api/outreach/tasks/' + btn.dataset.id, {method: 'DELETE'});
      loadTasksTab();
    } catch (e) { showError(e.message); }
  }));
  body.querySelectorAll('.task-resched-btn').forEach(btn => btn.addEventListener('click', async () => {
    const due = prompt('New due date (YYYY-MM-DD):', btn.dataset.due || '');
    if (!due) return;
    if (!/^\d{4}-\d{2}-\d{2}$/.test(due.trim())) { showToast('Use YYYY-MM-DD format'); return; }
    try {
      await fetchJson('/api/outreach/tasks/' + btn.dataset.id, {method: 'PATCH', headers: {'Content-Type': 'application/json'}, body: JSON.stringify({due_date: due.trim()})});
      showToast('Rescheduled');
      loadTasksTab();
    } catch (e) { showError(e.message); }
  }));
  body.querySelectorAll('.task-lead-link').forEach(a => a.addEventListener('click', e => {
    e.preventDefault();
    if (a.dataset.dot) openDetail(a.dataset.dot);
  }));
}

// ── Automation settings ──
async function loadAutomationSettings() {
  try {
    const s = await fetchJson('/api/ses/settings');
    const m = s.settings || s;
    if ($('setOooPauseDays')) $('setOooPauseDays').value = m.ooo_pause_days || 10;
    if ($('setOooMaxDays')) $('setOooMaxDays').value = m.ooo_max_days || 30;
    if ($('setDupeWindow')) $('setDupeWindow').value = m.duplicate_window_days || 30;
    if ($('setSharedThreshold')) $('setSharedThreshold').value = m.shared_address_threshold || 3;
    if ($('setAllowedUsers')) $('setAllowedUsers').value = m.allowed_users || 'stan@truckprovider.com';
    if ($('setNoReStates')) $('setNoReStates').value = m.no_re_prefix_states || 'WA';
    if ($('setExcludedStates')) $('setExcludedStates').value = m.excluded_states || '';
    if ($('setWaStrict')) $('setWaStrict').value = m.wa_strict_subjects || '1';
    const ssm = {ssActive:'send_status_active', ssPending:'send_status_pending', ssWithdrawn:'send_status_withdrawn', ssInactive:'send_status_inactive', ssRevoked:'send_status_revoked', ssNone:'send_status_none', ssOther:'send_status_other'};
    Object.entries(ssm).forEach(([id, key]) => { const el = $(id); if (el) el.checked = (m[key] || '1') === '1'; });
    // dynamic authority targeting panel (spec phase 2): live inventory counts + hold states
    try {
      const tg = await fetchJson('/api/ses/targeting');
      const host = $('ssActive') ? $('ssActive').closest('div') : null;
      if (host && tg && tg.statuses) {
        let panel = $('targetingPanel');
        if (!panel) {
          panel = document.createElement('div');
          panel.id = 'targetingPanel';
          host.parentElement.insertBefore(panel, host.nextSibling);
        }
        const keyToBox = {active:'ssActive', pending:'ssPending', inactive:'ssInactive', withdrawn:'ssWithdrawn', revoked:'ssRevoked', none:'ssNone', other:'ssOther'};
        const rows = tg.statuses.map(s => {
          const holdBadge = s.hold ? '<span class="tg-hold">HOLD</span>' : '';
          const inv = (s.inventory_untouched || 0).toLocaleString();
          const horizon = s.horizon_days != null ? s.horizon_days + 'd' : '—';
          const hzColor = s.horizon_days != null && s.horizon_days < 30 ? ' style="color:var(--danger,#c62828);font-weight:600"' : s.horizon_days != null && s.horizon_days < 90 ? ' style="color:var(--warning,#e65100)"' : '';
          const stCls = s.state === 'restricted' ? 'tg-restricted' : s.state === 'selected' ? 'tg-selected' : 'tg-off';
          const pr = s.positive_rate != null ? s.positive_rate + '%' : (s.carriers_sent ? '0%' : '—');
          const prColor = s.positive_rate != null && s.positive_rate >= 0.3 ? ' style="color:var(--success,#2e7d32);font-weight:600"' : (s.carriers_sent > 100 && s.positives === 0) ? ' style="color:var(--danger,#c62828)"' : '';
          const prTitle = (s.positives || 0) + ' positive / ' + (s.carriers_sent || 0) + ' carriers contacted — conversion evidence';
          const chk = `<input type="checkbox" id="dynSs_${s.key}" ${s.selected ? 'checked' : ''} title="include in intake targeting (new enrollment only — never stops running sequences)" style="margin-right:4px;vertical-align:middle">`;
          const enr = (s.enrolled != null ? s.enrolled : '—');
          const src = s.restriction_source ? ` <span class="muted" style="font-size:9px">(${esc(s.restriction_source)})</span>` : '';
          return `<div class="tg-row ${stCls}"><span class="tg-name">${chk}${esc(s.key)}${holdBadge}${src}</span><span class="tg-inv" title="untouched qualified inventory">${inv}</span><span class="tg-inv"${hzColor} title="days of inventory remaining at current intake rate">${horizon}</span><span class="tg-inv" title="enrolled leads in pipeline">${enr}</span><span class="tg-inv"${prColor} title="${prTitle}">${pr}</span></div>`;
        }).join('');
        const redistrib = tg.redistribute ? 'on' : 'off';
        panel.innerHTML = `<div style="display:flex;gap:6px;align-items:center;font-size:11px;margin-bottom:3px;flex-wrap:wrap"><strong>authority control center</strong><button class="button secondary" style="padding:0 6px;font-size:10px" type="button" onclick="window._ssSelectAll(true);return false">select all</button><button class="button secondary" style="padding:0 6px;font-size:10px" type="button" onclick="window._ssSelectAll(false);return false">clear all</button><input id="ssProfileName" class="input" style="width:90px;padding:1px 4px;font-size:10px" placeholder="profile name"><button class="button secondary" style="padding:0 6px;font-size:10px" type="button" onclick="window._ssSaveProfile();return false">save</button><select id="ssProfilePick" class="input" style="padding:1px 2px;font-size:10px;max-width:110px" onchange="window._ssApplyProfile()"><option value="">profiles…</option></select></div><div class="tg-grid">${rows}</div><div class="muted" style="font-size:11px;margin-top:4px">columns: inventory · days-left · enrolled · positive-rate · redistribution ${redistrib} · HOLD = reputation restriction (clear on dashboard) · switches govern NEW intake only — running sequences finish</div>`;
        panel.style.margin = '8px 0';
        window._ssLoadProfiles && window._ssLoadProfiles();
      }
    } catch (e) { /* additive */ }
    // permission import console (release audit 3): operator-facing controlled workflow —
    // paste JSON records, preview validation/dedupe, then commit. primary-admin only server-side.
    try {
      const panel = $('targetingPanel');
      if (panel && !$('permImportPanel')) {
        const d = document.createElement('div');
        d.id = 'permImportPanel';
        d.style.margin = '10px 0';
        d.innerHTML = `<details><summary style="cursor:pointer;font-weight:600;font-size:12px">permission import — record verified affirmative consent <span class="muted" style="font-weight:400;font-size:10px">(strict intake requires affirmative records; nothing is ever inferred)</span></summary>
          <div style="margin-top:6px">
            <div class="muted" style="font-size:10px;margin-bottom:3px">paste JSON array — each record: {"contact","source","proof_ref","effective_ts","expiry_ts"?, "channel"?, "purpose"?} — proof reference is REQUIRED for every row</div>
            <textarea id="permImportInput" class="input" style="width:100%;height:80px;font-family:monospace;font-size:10px" placeholder='[{"contact":"carrier@example.com","source":"phone-verification","proof_ref":"call-log-881","effective_ts":"2026-12-22T00:00:00Z"}]'></textarea>
            <div style="display:flex;gap:6px;margin-top:4px">
              <button class="button secondary" style="padding:2px 8px;font-size:11px" onclick="window._permImportPreview()">preview</button>
              <button class="button secondary" style="padding:2px 8px;font-size:11px" onclick="window._permImportCommit()">commit</button>
              <span id="permImportOut" class="muted" style="font-size:11px"></span>
            </div>
            <div id="permImportDetail" style="font-size:10px;margin-top:4px;font-family:monospace;white-space:pre-wrap;max-height:150px;overflow:auto"></div>
          </div></details>`;
        panel.appendChild(d);
      }
    } catch (e) { /* additive */ }
    // allocation simulator (spec phase 3): dry-run requested-vs-effective per status
    try {
      const sim = await fetchJson('/api/ses/allocation-simulator');
      const panel = $('targetingPanel');
      if (panel && sim && sim.keys) {
        let simDiv = $('allocSim');
        if (!simDiv) {
          simDiv = document.createElement('div');
          simDiv.id = 'allocSim';
          panel.appendChild(simDiv);
        }
        const rows = sim.keys.map(k => {
          const note = k.note ? ` <span class="muted" style="font-size:10px">${k.note}</span>` : '';
          const effColor = k.effective_pct !== k.requested_pct && k.enabled ? ' style="color:var(--warning,#e65100)"' : '';
          return `<div class="tg-row"><span class="tg-name">${esc(k.key)}${note}</span><span class="tg-inv" title="requested share">${k.requested_pct}%</span><span class="tg-inv"${effColor} title="effective share after normalization">${k.effective_pct}%</span><span class="tg-inv" title="projected enrollment tomorrow">${k.projected}</span></div>`;
        }).join('');
        const warns = (sim.warnings || []).map(w => `<div style="color:var(--danger,#c62828);font-size:11px">⚠ ${esc(w)}</div>`).join('');
        simDiv.innerHTML = `<div style="font-weight:600;font-size:12px;margin:8px 0 3px">Dry-run allocation — tomorrow's target ~${sim.target} first-touches <span class="muted" style="font-weight:400;font-size:10px">(simulation — nothing queued)</span></div>`
          + `<div class="tg-row muted" style="font-size:10px"><span class="tg-name">status</span><span class="tg-inv">requested</span><span class="tg-inv">effective</span><span class="tg-inv">projected</span></div>`
          + rows + warns
          + `<div class="muted" style="font-size:10px;margin-top:3px">total projected ${sim.total_projected} · redistributed ${sim.redistributed} · unspent ${sim.unspent}${sim.whatif ? ' · <strong style="color:var(--warning,#e65100)">what-if — not saved</strong>' : ''}</div>`
          + `<div style="font-size:11px;margin-top:5px;display:flex;gap:5px;align-items:center;flex-wrap:wrap">what-if: `
          + ['active','pending','inactive','other'].map(k => `<input id="sim_${k}" class="input" style="width:44px;padding:1px 4px;font-size:11px" placeholder="${k.slice(0,3)}" title="${k} share %">`).join('')
          + `<button class="button secondary" style="padding:1px 8px;font-size:11px" onclick="window._simWhatif()">simulate</button></div>`;
        // prefill with current shares
        (sim.keys||[]).forEach(k => { const inp = document.getElementById('sim_' + k.key); if (inp && !inp.value) inp.value = k.requested_pct; });
      }
    } catch (e) { /* additive */ }
    if ($('aqShareActive')) $('aqShareActive').value = m.aq_share_active || 70;
    if ($('aqSharePending')) $('aqSharePending').value = m.aq_share_pending || 15;
    if ($('aqShareInactive')) $('aqShareInactive').value = m.aq_share_inactive || 10;
    if ($('aqShareOther')) $('aqShareOther').value = m.aq_share_other || 5;
    for (const fk of ['Withdrawn','Revoked','Suspended','None']) { const el = $('aqShare'+fk); if (el) el.value = m['aq_share_'+fk.toLowerCase()] || ''; }
    if ($('switchFunnelOnChange')) $('switchFunnelOnChange').checked = (m.switch_funnel_on_status_change || '0') === '1';
    if ($('alertSmsNumber')) $('alertSmsNumber').value = m.alert_sms_number || '';
    if ($('alertEmailEnabled')) $('alertEmailEnabled').value = m.alert_email_enabled || '1';
    if ($('alertSmsEnabled')) $('alertSmsEnabled').value = m.alert_sms_enabled || '1';
    const grid = $('seqMapGrid');
    if (grid && !grid.dataset.built) {
      grid.dataset.built = '1';
      const seqs = (crmMeta.sequences || []);
      ['active','pending','inactive','revoked','withdrawn','none','other'].forEach(st => {
        const wrap = document.createElement('div');
        wrap.innerHTML = `<label class="filter-label" style="text-transform:capitalize">${st}</label><select id="seqMap_${st}" class="input"><option value="">(default funnel)</option>${seqs.map(s => `<option value="${s.id}">${esc(s.name || ('Funnel ' + s.id))}</option>`).join('')}</select>`;
        grid.appendChild(wrap);
        const sel = wrap.querySelector('select');
        sel.value = m['seq_for_status_' + st] || '';
      });
    } else if (grid) {
      ['active','pending','inactive','revoked','withdrawn','none','other'].forEach(st => {
        const sel = $('seqMap_' + st);
        if (sel) sel.value = m['seq_for_status_' + st] || '';
      });
    }
  } catch (e) {}  try {
    const ec = await fetchJson('/api/ses/email-counts-status');
    const el2 = $('emailCountsRebuilt');
    if (el2) el2.textContent = ec.rebuilt_at ? `Filing-agent index: ${ec.count.toLocaleString()} addresses, rebuilt ${ec.rebuilt_at}` : 'Filing-agent index: not built yet';
  } catch {}
}


// ── opportunity intelligence + profitability panels (spec 07) ──
async function loadOpportunityPanel() {
  const panel = $('oppPanel');
  if (!panel) return;
  try {
    const d = await fetchJson('/api/opportunities?limit=30');
    const evs = (d && d.events) || [];
    if (!evs.length) { panel.innerHTML = '<div class="ana-note">No opportunity events yet — the daily scan records authority changes, reinstatements, fleet reductions and new single-truck carriers here. Intelligence only: nothing auto-enrolls.</div>'; return; }
    const rows = evs.map(e => {
      const worked = e.worked_at ? '<span class="muted">worked</span>' : `<button class="button secondary" style="padding:0 6px;font-size:10px" type="button" onclick="window._oppWork(${e.id})">mark worked</button>`;
      const detail = e.prior_value ? esc(e.prior_value) + ' → ' + esc(e.current_value) : esc(e.current_value || '');
      return `<tr><td style="text-align:left">${esc(e.event_kind)}</td><td>${esc(e.dot_number || '')}</td><td style="text-align:left">${detail}</td><td>${esc(e.confidence || '')}</td><td>${esc((e.event_date || e.observed_at || '').slice(0, 10))}</td><td>${worked}</td></tr>`;
    }).join('');
    panel.innerHTML = '<table class="ana-table"><thead><tr><th style="text-align:left">event</th><th>DOT</th><th style="text-align:left">detail</th><th>confidence</th><th>date</th><th></th></tr></thead><tbody>' + rows + '</tbody></table>'
      + '<div class="ana-note">Registry-diff intelligence — no event ever auto-enrolls a carrier.</div>';
  } catch (e) { panel.innerHTML = '<div class="ana-note">unavailable</div>'; }
}
window._oppWork = async function (id) {
  try { await postJson('/api/opportunities/' + id + '/work', {}); loadOpportunityPanel(); } catch (e) { showError(e.message); }
};
async function loadProfitPanel() {
  const panel = $('profitPanel');
  if (!panel) return;
  try {
    const d = await fetchJson('/api/profitability');
    if (!d || d.error) { panel.innerHTML = '<div class="ana-note">unavailable</div>'; return; }
    const money = v => v == null ? '<span class="muted">no data</span>' : '$' + Number(v).toLocaleString(undefined, {maximumFractionDigits: 0});
    const num = v => (v == null ? '<span class="muted">—</span>' : Number(v).toLocaleString());
    const notes = [d.attribution_note, d.forecast_note, d.cohort_maturity].filter(Boolean).join(' · ');
    panel.innerHTML = '<table class="ana-table"><tbody>'
      + `<tr><td style="text-align:left">eligible carriers</td><td>${num(d.eligible_carriers)}</td></tr>`
      + `<tr><td style="text-align:left">applications</td><td>${num(d.applications)}</td></tr>`
      + `<tr><td style="text-align:left">activated trucks</td><td>${num(d.activated)}</td></tr>`
      + `<tr><td style="text-align:left">cost per application</td><td>${money(d.cost_per_application)}</td></tr>`
      + `<tr><td style="text-align:left">cost per activated truck</td><td>${money(d.cost_per_activated_truck)}</td></tr>`
      + `<tr><td style="text-align:left">median activation time</td><td>${d.median_activation_days == null ? '<span class="muted">no data</span>' : d.median_activation_days + ' days'}</td></tr>`
      + `<tr><td style="text-align:left">ROI ratio</td><td>${d.roi_ratio == null ? '<span class="muted">no data</span>' : d.roi_ratio + '×'}</td></tr>`
      + `<tr><td style="text-align:left">contribution per 1,000 eligible</td><td>${money(d.contribution_per_1000_eligible)}</td></tr>`
      + `<tr><td style="text-align:left">contribution margin</td><td>${money(d.contribution_margin)}</td></tr>`
      + '</tbody></table>'
      + (notes ? '<div class="ana-note">' + esc(notes) + '</div>' : '')
      + '<div class="ana-note">Import recruiter CSV exports (preview first) at POST /api/import/recruiting-csv. Immature cohorts are labeled, never silently averaged; missing data is null, never zero.</div>';
  } catch (e) { panel.innerHTML = '<div class="ana-note">unavailable</div>'; }
}

// ── Global search ──
function wireGlobalSearch() {
  const inp = $('globalSearch');
  const box = $('globalSearchResults');
  if (!inp || !box) return;
  let timer = null;
  inp.addEventListener('input', () => {
    clearTimeout(timer);
    const q = inp.value.trim();
    if (q.length < 2) { box.classList.add('hidden'); return; }
    timer = setTimeout(async () => {
      try {
        const d = await fetchJson('/api/leads?q=' + encodeURIComponent(q) + '&page_size=8&fit=all&months=0');
        const rows = d.rows || [];
        if (!rows.length) { box.innerHTML = '<div class="gs-empty">No matches</div>'; box.classList.remove('hidden'); return; }
        box.innerHTML = rows.map(l => `<div class="gs-row" data-dot="${esc(l.dot_number)}"><strong>${esc(l.legal_name || l.company_officer || l.dot_number)}</strong><span class="muted">DOT ${esc(l.dot_number)}${l.phy_state ? ' · ' + esc(l.phy_state) : ''}${l.email_address ? ' · ' + esc(l.email_address) : ''}</span></div>`).join('');
        box.classList.remove('hidden');
        box.querySelectorAll('.gs-row').forEach(el => el.addEventListener('click', () => {
          box.classList.add('hidden');
          inp.value = '';
          openDetail(el.dataset.dot);
        }));
      } catch (e) {}
    }, 300);
  });
  document.addEventListener('click', e => {
    if (!box.contains(e.target) && e.target !== inp) box.classList.add('hidden');
  });
}

// ── hash routing init ──
function initHashRouting() {
  const routeHash = rawHash => {
    let hh = (rawHash || '').replace(/^#/, '');
    if (!hh) return;
    if (OLD_HASH_REDIRECTS[hh]) {
      hh = OLD_HASH_REDIRECTS[hh];
      history.replaceState(null, '', '#' + hh);
    }
    if (HASH_VIEWS[hh]) switchView(HASH_VIEWS[hh], true);
  };
  routeHash(location.hash);
  window.addEventListener('hashchange', () => routeHash(location.hash));
}

// ── mobile tab bar ──
function wireMobileTabbar() {
  const toggleNav = () => {
    const nav = document.querySelector('.app-nav');
    nav?.classList.toggle('nav-open');
    document.body.classList.toggle('nav-open', nav?.classList.contains('nav-open'));
  };
  const closeNav = () => {
    document.querySelector('.app-nav')?.classList.remove('nav-open');
    document.body.classList.remove('nav-open');
  };
  const handleTap = (e) => {
    if (e.target.closest('#navToggle') || e.target.closest('#navClose')) { toggleNav(); return; }
    const tab = e.target.closest('.mtab');
    if (tab) {
      if (tab.dataset.view === 'more') { toggleNav(); return; }
      closeNav();
      try {
        if (tab.dataset.section) openSection(tab.dataset.section);
        else switchView(tab.dataset.view);
      } catch (err) { console.error('nav failed', err); }
      return;
    }
    const navTab = e.target.closest('.app-nav .nav-tab');
    if (navTab) {
      closeNav();  // close first: if navigation throws (e.g. settings init), the drawer still closes
      try {
        if (navTab.dataset.section) openSection(navTab.dataset.section);
        else switchView(navTab.dataset.view);
      } catch (err) { console.error('nav failed', err); }
      return;
    }
    // outside tap closes the drawer (covers iOS where pseudo-element taps target body)
    const nav = document.querySelector('.app-nav');
    if (nav?.classList.contains('nav-open') && !e.target.closest('.app-nav')) closeNav();
  };
  let lastTouch = 0;
  document.addEventListener('touchstart', (e) => { lastTouch = Date.now(); handleTap(e); }, { passive: true });
  document.addEventListener('click', (e) => { if (Date.now() - lastTouch < 600) return; handleTap(e); });
}

// ── inbox wiring ──
function wireInbox() {
  document.querySelectorAll('.inbox-filter').forEach(btn => btn.addEventListener('click', () => {
    document.querySelectorAll('.inbox-filter').forEach(b => b.classList.remove('active'));
    btn.classList.add('active');
    inboxFilter = btn.dataset.filter;
    inboxSelected = null;
    loadInbox().catch(() => {});
  }));
  const inboxSortEl = $('inboxSort');
  if (inboxSortEl) {
    try { inboxSortEl.value = localStorage.getItem('inboxSort') || 'newest'; } catch (e) {}
    inboxSortEl.addEventListener('change', () => {
      try { localStorage.setItem('inboxSort', inboxSortEl.value); } catch (e) {}
      renderInboxList();
    });
  }
  const inboxMineEl = $('inboxMine');
  if (inboxMineEl && !inboxMineEl.dataset.wired) {
    inboxMineEl.dataset.wired = '1';
    inboxMineEl.addEventListener('change', () => { renderInboxList(); });

  }
  $('inboxSearch')?.addEventListener('input', e => {
    inboxSearch = e.target.value.trim();
    loadInbox().catch(() => {});
  });
  $('kbdHelpBtn')?.addEventListener('click', () => $('kbdHelp')?.classList.toggle('hidden'));
  $('pollInboxBtn2')?.addEventListener('click', async () => {
    $('pollInboxBtn2').disabled = true;
    try {
      const result = await postJson('/api/ses/poll-inbox', {});
      showToast(`Inbox check: ${result.replies || 0} replies, ${result.bounces || 0} bounces`);
      await loadInbox();
    } catch (e) { showError(e.message); }
    finally { $('pollInboxBtn2').disabled = false; }
  });
  // g+letter section navigation (capture phase: consumed before single-letter handlers)
  let lastGTime = 0;
  document.addEventListener('keydown', e => {
    if (e.target.matches('input, textarea, select, [contenteditable]')) { lastGTime = 0; return; }
    if (e.key === 'g') { lastGTime = Date.now(); return; }
    if (lastGTime && Date.now() - lastGTime < 1000) {
      const map = { i: 'inbox', t: 'todo', l: 'leads', p: 'pipelineView' };
      const tgt = map[e.key];
      lastGTime = 0;
      if (tgt) {
        e.preventDefault();
        e.stopPropagation();
        if (tgt.endsWith('View')) switchView(tgt); else openSection(tgt);
      }
      return;
    }
    lastGTime = 0;
  }, true);
  // keyboard shortcuts
  document.addEventListener('keydown', e => {
    if (!document.getElementById('inboxView') || document.getElementById('inboxView').classList.contains('hidden')) return;
    if (e.target.tagName === 'TEXTAREA' || e.target.tagName === 'INPUT') return;
    const domRows = [...document.querySelectorAll('#inboxList .inbox-item')];
    if (!domRows.length) return;
    const ids = domRows.map(el => el.dataset.id);
    let idx = ids.findIndex(id => id === String(inboxSelected));
    const idAt = i => { const v = ids[i]; return v != null && v !== '' && v !== 'undefined' ? (isNaN(+v) ? v : +v) : null; };
    if (e.key === 'j' && idx < ids.length - 1) { const v = idAt(idx + 1); if (v != null) { selectInboxThread(v); domRows[idx + 1]?.scrollIntoView({block:'nearest'}); } e.preventDefault(); }
    if (e.key === 'k' && idx >= 0) { const v = idAt(idx - 1); if (v != null) { selectInboxThread(v); domRows[idx - 1]?.scrollIntoView({block:'nearest'}); } e.preventDefault(); }
    if (e.key === 'p' && inboxSelected) postJson('/api/ses/replies/classify', {reply_id: inboxSelected, classification: 'positive'}).then(async () => { const id = inboxSelected; await loadInbox(); selectInboxThread(id, true).catch(() => {}); }).catch(() => {});
    if (e.key === 'n' && inboxSelected) postJson('/api/ses/replies/classify', {reply_id: inboxSelected, classification: 'negative'}).then(async () => { const id = inboxSelected; await loadInbox(); selectInboxThread(id, true).catch(() => {}); }).catch(() => {});
    if (e.key === 'x' && inboxSelected) postJson('/api/ses/replies/classify', {reply_id: inboxSelected, classification: 'not_interested'}).then(async () => { const id = inboxSelected; await loadInbox(); selectInboxThread(id, true).catch(() => {}); }).catch(() => {});
    if (e.key === 'd' && inboxSelected) $('threadDraftBtn')?.click();
    if (e.key === 'r') $('threadReplyBox')?.focus();
  });
}

// ── tasks wiring ──
function wireTasks() {
  $('reloadTasksBtn')?.addEventListener('click', () => loadTasksTab().catch(() => {}));
  $('addTaskBtn')?.addEventListener('click', async (ev) => {
    const note = $('newTaskNote').value.trim();
    const dot = $('newTaskDot').value.trim();
    const dt = $('newTaskDate').value;
    if (!note) return showError('Task needs a note');
    const btn = $('drawerAddTaskBtn');
    if (btn._busy) return;
    btn._busy = true;
    try {
      await postJson('/api/outreach/tasks', {dot_number: dot, note, due_date: dt || new Date().toISOString().slice(0, 10), workspace_id: currentWorkspaceId() ? Number(currentWorkspaceId()) : 1});
      $('newTaskNote').value = '';
      showToast('Task added');
      loadTasksTab();
    } catch (e) { showError(e.message); }
    finally { btn._busy = false; }
  });
}



window._permImportPreview = async function() {
  const out = $('permImportOut'), det = $('permImportDetail');
  try {
    const records = JSON.parse($('permImportInput').value || '[]');
    const r = await postJson('/api/permission-import-preview', { records });
    if (r.error) { out.textContent = r.error; return; }
    out.textContent = `valid ${r.valid_count} · would insert ${r.would_insert} · rejected ${(r.rejected||[]).length}`;
    det.textContent = JSON.stringify({dedupe: r.dedupe_summary, rejected: r.rejected, sample: (r.records||[]).slice(0,5)}, null, 1);
  } catch (e) { out.textContent = 'invalid JSON or request failed: ' + (e.message || e); }
};
window._permImportCommit = async function() {
  const out = $('permImportOut'), det = $('permImportDetail');
  if (!confirm('Commit the permission import? Only rows classed as NEW will be inserted — withdrawn contacts are never re-granted.')) return;
  try {
    const records = JSON.parse($('permImportInput').value || '[]');
    const r = await postJson('/api/permission-import-commit', { records });
    if (r.error || r.detail) { out.textContent = r.error || r.detail; return; }
    out.textContent = `inserted ${r.inserted} · skipped duplicates ${r.skipped_duplicates} · blocked-withdrawn ${(r.blocked_withdrawn||[]).length} · batch ${r.batch}`;
    det.textContent = JSON.stringify({blocked: r.blocked_withdrawn, rejected: r.rejected}, null, 1);
  } catch (e) { out.textContent = 'commit failed: ' + (e.message || e); }
};

window._ssSaveProfile = async function () {
  const inp = document.getElementById('ssProfileName');
  const name = (inp && inp.value || '').trim();
  if (!name) { showError && showError('enter a profile name first'); return; }
  try {
    // persist current selections first so the profile snapshots what the operator sees
    const r = await postJson('/api/ses/selection-profiles', { name });
    showToast && showToast('profile saved — note: snapshot reads server-side saved settings, save settings first');
    window._ssLoadProfiles();
  } catch (e) { showError && showError(e.message); }
};
window._ssApplyProfile = async function () {
  const sel = document.getElementById('ssProfilePick');
  const name = sel && sel.value;
  if (!name) return;
  if (!confirm('Apply profile "' + name + '"? This changes authority targeting and shares (never holds or the global pause). Save settings afterwards to persist.')) { sel.value = ''; return; }
  try {
    await postJson('/api/ses/selection-profiles/apply', { name });
    showToast && showToast('profile applied — reloading settings');
    setTimeout(() => location.reload(), 600);
  } catch (e) { showError && showError(e.message); sel.value = ''; }
};
window._ssLoadProfiles = async function () {
  try {
    const d = await fetchJson('/api/ses/selection-profiles');
    const sel = document.getElementById('ssProfilePick');
    if (!sel) return;
    sel.innerHTML = '<option value="">profiles…</option>' + ((d.profiles || []).map(p => `<option value="${esc(p.name)}">${esc(p.name)}</option>`).join(''));
  } catch (e) { /* additive */ }
};

// authority control center: select-all / clear-all across every canonical status checkbox
window._ssCanonical = ['active','pending','inactive','withdrawn','revoked','suspended','discontinued','cancelled','unknown','none','other'];
window._ssSelectAll = function (on) {
  window._ssCanonical.forEach(k => { const el = document.getElementById('dynSs_' + k); if (el) el.checked = !!on; });
};

// ── automation settings wiring ──
function wireAutomation() {
  $('saveAutomationBtn')?.addEventListener('click', async () => {
    try {
      // authority control center: dynamic panel checkboxes are authoritative — sync into
      // the static ids so the payload below needs no per-status branching
      window._ssCanonical.forEach(k => {
        const dyn = document.getElementById('dynSs_' + k);
        if (dyn) {
          const staticId = {active:'ssActive', pending:'ssPending', inactive:'ssInactive', withdrawn:'ssWithdrawn', revoked:'ssRevoked', none:'ssNone', other:'ssOther'}[k];
          if (staticId && document.getElementById(staticId)) document.getElementById(staticId).checked = dyn.checked;
        }
      });
      await postJson('/api/ses/settings', {
        send_status_suspended: (document.getElementById('dynSs_suspended')?.checked ?? true) ? '1' : '0',
        send_status_discontinued: (document.getElementById('dynSs_discontinued')?.checked ?? true) ? '1' : '0',
        send_status_cancelled: (document.getElementById('dynSs_cancelled')?.checked ?? true) ? '1' : '0',
        send_status_unknown: (document.getElementById('dynSs_unknown')?.checked ?? true) ? '1' : '0',
        ooo_pause_days: $('setOooPauseDays').value,
        ooo_max_days: $('setOooMaxDays').value,
        duplicate_window_days: $('setDupeWindow').value,
        shared_address_threshold: $('setSharedThreshold').value,
        allowed_users: $('setAllowedUsers').value,
        no_re_prefix_states: $('setNoReStates').value,
        excluded_states: $('setExcludedStates').value,
        wa_strict_subjects: $('setWaStrict').value,
        send_status_active: $('ssActive').checked ? '1' : '0',
        send_status_pending: $('ssPending').checked ? '1' : '0',
        send_status_withdrawn: $('ssWithdrawn').checked ? '1' : '0',
        send_status_inactive: $('ssInactive').checked ? '1' : '0',
        send_status_revoked: $('ssRevoked').checked ? '1' : '0',
        send_status_none: $('ssNone').checked ? '1' : '0',
        send_status_other: $('ssOther').checked ? '1' : '0',
        aq_share_active: $('aqShareActive').value,
        aq_share_pending: $('aqSharePending').value,
        aq_share_inactive: $('aqShareInactive').value,
        aq_share_other: $('aqShareOther').value,
        aq_share_withdrawn: $('aqShareWithdrawn') ? $('aqShareWithdrawn').value : '',
        aq_share_revoked: $('aqShareRevoked') ? $('aqShareRevoked').value : '',
        aq_share_suspended: $('aqShareSuspended') ? $('aqShareSuspended').value : '',
        aq_share_none: $('aqShareNone') ? $('aqShareNone').value : '',
        switch_funnel_on_status_change: $('switchFunnelOnChange').checked ? '1' : '0',
        alert_sms_number: $('alertSmsNumber').value,
        alert_email_enabled: $('alertEmailEnabled').value,
        alert_sms_enabled: $('alertSmsEnabled').value,
        seq_for_status_active: $('seqMap_active')?.value || '',
        seq_for_status_pending: $('seqMap_pending')?.value || '',
        seq_for_status_inactive: $('seqMap_inactive')?.value || '',
        seq_for_status_revoked: $('seqMap_revoked')?.value || '',
        seq_for_status_withdrawn: $('seqMap_withdrawn')?.value || '',
        seq_for_status_none: $('seqMap_none')?.value || '',
        seq_for_status_other: $('seqMap_other')?.value || '',
      });
      $('automationSaved').textContent = 'Saved ✓';
      setTimeout(() => { if ($('automationSaved')) $('automationSaved').textContent = ''; }, 3000);
    } catch (e) { showError(e.message); if ($('automationSaved')) $('automationSaved').textContent = 'Save failed'; }
  });
  $('anaPeriod')?.addEventListener('change', () => { loadSesAnalytics(); loadStatusAnalytics(); });
  loadStatusAnalytics();
  loadOpportunityPanel();
  loadProfitPanel();
  $('oppScanBtn')?.addEventListener('click', async () => {
    try { await postJson('/api/opportunities/scan', {}); loadOpportunityPanel(); } catch (e) { showError(e.message); }
  });
}

wireGlobalSearch();
wireMobileTabbar();
wireInbox();
wireTasks();
wireAutomation();
initHashRouting();

wireEvents();
wireCrmEvents();
renderSavedFilters();
loadDashboard().catch(() => {});
loadWarmupStrip().catch(() => {});
ensureCrmMeta().then(() => {
  renderTemplateList();
  renderSequenceList();
}).catch(() => {});
loadStats();
loadFilterOptions();
loadLeads();

// ── Dark mode toggle ──
(function(){
  var btn = document.getElementById("themeToggle");
  if (!btn) return;
  function sync(){ btn.textContent = document.documentElement.classList.contains("dark") ? "☀️" : "🌙"; }
  btn.addEventListener("click", function(){
    var dark = document.documentElement.classList.toggle("dark");
    try { localStorage.setItem("fmcsa-theme", dark ? "dark" : "light"); } catch(e){}
    sync();
  });
  sync();
})();

// ── Per-status analytics ──
async function loadStatusAnalytics() {
  const host = $('statusAnalytics');
  if (!host) return;
  try {
    const apDays = {today: 1, yesterday: 1, last7: 7, last30: 30, week: 7, month: 31, all: 3650}[($('anaPeriod') && $('anaPeriod').value) || 'all'] || 30;
    const d = await fetchJson('/api/ses/analytics-by-status?days=' + apDays);
    if (!d.rows || !d.rows.length) { host.innerHTML = '<div class="empty">No sends in the last 30 days yet.</div>'; return; }
    host.innerHTML = '<table class="data-table"><thead><tr><th>Status</th><th>Sends</th><th>Bounces</th><th>Complaints</th><th>Replies</th><th>Positive</th><th>Pos/100</th><th>Bounce %</th><th>Reply %</th></tr></thead><tbody>' +
      d.rows.map(r => `<tr><td>${esc(r.status)}</td><td>${r.sends}</td><td>${r.bounces}</td><td>${r.complaints}</td><td>${r.replies}</td><td>${r.positive}</td><td style="color:${r.positive_rate > 0 ? 'var(--green,#0a0)' : 'inherit'};font-weight:600">${r.positive_rate || 0}%</td><td style="color:${r.bounce_rate > 3 ? 'var(--red,#c00)' : 'inherit'}">${r.bounce_rate}%</td><td>${r.reply_rate}%</td></tr>`).join('') +
      '</tbody></table>';
  } catch (e) { host.innerHTML = `<div class="empty">${esc(e.message)}</div>`; }
}

async function loadSenderHealth() {
  const host = $('senderHealth');
  if (!host) return;
  try {
    const d = await fetchJson('/api/sender-health');
    if (!d.senders || !d.senders.length) { host.innerHTML = '<div class="empty">No sender accounts configured.</div>'; return; }
    const thrColor = s => s === 'above-0.3-danger' ? 'var(--red,#c00)' : s === 'above-0.1-warning' ? 'var(--amber,#b80)' : 'inherit';
    const rows = d.senders.map(s => {
      const w = s.d30 || {};
      const rate = w.complaint_rate;
      return `<tr>
        <td>${esc(s.label || s.sender_email)}${s.enabled ? '' : ' <span class="muted">(off)</span>'}${s.throttled_until ? ' <span style="color:var(--amber,#b80)" title="throttled">⏸</span>' : ''}</td>
        <td>${w.sends != null ? Number(w.sends).toLocaleString() : '—'}</td>
        <td style="color:${w.bounce_rate > 3 ? 'var(--red,#c00)' : 'inherit'}">${w.bounce_rate != null ? w.bounce_rate + '%' : '—'}</td>
        <td style="color:${thrColor(w.complaint_threshold_state)};font-weight:${w.complaint_threshold_state && w.complaint_threshold_state.startsWith('above') ? 600 : 400}">${rate != null ? rate + '%' : '—'}</td>
        <td>${w.unsubscribes != null ? w.unsubscribes : '—'}</td>
        <td>${w.replies != null ? w.replies : '—'}</td>
      </tr>`;
    }).join('');
    host.innerHTML = '<table class="data-table"><thead><tr><th>Sender</th><th>Sends 30d</th><th>Bounce</th><th>Complaint</th><th>Unsub</th><th>Replies</th></tr></thead><tbody>' + rows + '</tbody></table>' +
      '<div class="muted" style="font-size:12px;margin-top:6px">complaint targets: below 0.1% (gmail) — 0.3%+ is danger. no delivery event = delivery unknown, never assumed.</div>';
  } catch (e) { host.innerHTML = `<div class="empty">${esc(e.message)}</div>`; }
}
loadSenderHealth();

async function loadStatusCounts() {
  const el = $('statusCountsStrip');
  if (!el) return;
  try {
    const d = await fetchJson('/api/ses/status-counts');
    const fmt = rows => rows.map(r => `${esc(r.status)}: ${Number(r.count).toLocaleString()} (${Number(r.with_email).toLocaleString()} w/ email)`).join(' · ');
    const parts = [];
    if (d.authority && d.authority.length) parts.push('<strong>Authority</strong> — ' + fmt(d.authority));
    if (d.usdot && d.usdot.length) parts.push('<strong>USDOT</strong> — ' + fmt(d.usdot));
    el.innerHTML = parts.join('<br>');
  } catch (e) {}
}
loadStatusCounts();

// ── Phone DNC ──
async function loadPhoneDncStats() {
  const el = $('phoneDncStats');
  if (!el) return;
  try {
    const d = await fetchJson('/api/phone-dnc');
    el.textContent = `${d.total} numbers on list` + (d.stale_count ? ` — ${d.stale_count} scrubbed 31+ days ago (rescrub needed)` : '');
    el.style.color = d.stale_count ? 'var(--amber,#b80)' : '';
  } catch (e) {}
}
$('phoneDncAddBtn')?.addEventListener('click', async () => {
  try {
    const r = await postJson('/api/phone-dnc', {text: $('phoneDncText').value});
    showToast(`Added ${r.added} numbers`);
    $('phoneDncText').value = '';
    loadPhoneDncStats();
  } catch (e) { showError(e.message); }
});
loadPhoneDncStats();

async function loadOnboarding(dot) {
  const block = $('onboardBlock');
  if (!block) return;
  block.style.display = 'block';
  try {
    const d = await fetchJson('/api/outreach/leads/' + encodeURIComponent(dot) + '/onboarding');
    const o = d.onboarding || {};
    const set = (id, v) => { if ($(id)) $(id).checked = !!v; };
    set('obAgreementSent', o.agreement_sent); set('obAgreementSigned', o.agreement_signed);
    set('obW9', o.w9_received); set('obInsurance', o.insurance_cert);
    set('obAuthority', o.authority_verified); set('obFirstLoad', o.first_load);
    if ($('obSignedDate')) $('obSignedDate').value = o.signed_date || '';
    if ($('obRevenue')) $('obRevenue').value = o.revenue || '';
    const docs = $('obDocs');
    if (docs) docs.innerHTML = (d.documents || []).map(x => '<a href="/api/outreach/leads/' + encodeURIComponent(dot) + '/documents/' + x.id + '">' + esc(x.filename) + '</a>').join(' &middot; ');
    if ($('obSaveBtn')) {
      $('obSaveBtn').onclick = async () => {
        await postJson('/api/outreach/leads/' + encodeURIComponent(dot) + '/onboarding', {
          agreement_sent: $('obAgreementSent').checked ? 1 : 0, agreement_signed: $('obAgreementSigned').checked ? 1 : 0,
          w9_received: $('obW9').checked ? 1 : 0, insurance_cert: $('obInsurance').checked ? 1 : 0,
          authority_verified: $('obAuthority').checked ? 1 : 0, first_load: $('obFirstLoad').checked ? 1 : 0,
          signed_date: $('obSignedDate').value, revenue: parseFloat($('obRevenue').value) || 0});
        showError('Onboarding saved');
      };
    }
    if ($('obFileInput')) {
      $('obFileInput').onchange = async () => {
        const f = $('obFileInput').files[0];
        if (!f) return;
        const fd = new FormData();
        fd.append('file', f);
        await fetch('/api/outreach/leads/' + encodeURIComponent(dot) + '/documents', {method: 'POST', body: fd, credentials: 'same-origin'});
        loadOnboarding(dot);
      };
    }
  } catch (e) { console.warn('onboarding load', e); }
}

let _perfRangeWired = false;
function wirePerfRange() {
  if (_perfRangeWired) return;
  _perfRangeWired = true;
  const sel = $('perfPeriod');
  if (!sel) return;
  const sync = () => {
    const cr = $('perfCustomRange');
    if (cr) cr.style.display = sel.value === 'custom' ? 'inline-flex' : 'none';
  };
  sel.addEventListener('change', () => { sync(); loadPerfPanel(); });
  sync();
  for (const id of ['perfCustomStart', 'perfCustomEnd']) {
    const el = $(id);
    if (el) el.addEventListener('change', () => loadPerfPanel());
  }
}

async function loadPerfPanel() {
  const kpis = $('perfKpis');
  if (!kpis) return;
  const sel = $('perfPeriod');
  const period = sel ? sel.value : 'all';
  let url = '/api/ses/analytics-trend?days=14&period=' + encodeURIComponent(period);
  if (period === 'custom') {
    const cs = $('perfCustomStart'), ce = $('perfCustomEnd');
    if (cs && cs.value) url += '&start=' + cs.value;
    if (ce && ce.value) url += '&end=' + ce.value;
  }
  const data = await fetchJson(url).catch(() => null);
  if (!data || !data.days) return;
  const t = data.totals || {};
  const todayRow = data.days[data.days.length - 1] || {};
  const yestRow = data.days[data.days.length - 2] || {};
  const week = data.days.slice(-7).reduce((a, d) => a + d.sent, 0);
  let delta = '';
  if (yestRow.sent) {
    const pct = Math.round(((todayRow.sent || 0) - yestRow.sent) / yestRow.sent * 100);
    delta = ` <span class="pk-delta ${pct >= 0 ? 'up' : 'down'}">${pct >= 0 ? '▲' : '▼'} ${Math.abs(pct)}%</span>`;
  }
  // labels are honest about the window: never say "all time" unless the unbounded
  // all-time view is actually selected (the totals are range-scoped otherwise)
  const win = {all: 'all time', today: 'today', yesterday: 'yesterday', last7: 'last 7 days', last30: 'last 30 days', custom: 'in range'}[period] || 'all time';
  const k = [
    [(todayRow.sent || 0).toLocaleString() + delta, 'sent today', week.toLocaleString() + ' last 7 days', ''],
    [(t.sent || 0).toLocaleString(), 'sent ' + win, (t.replies_inbox || 0) + ' replies ' + win, ''],
    [(t.open_rate || 0) + '%', 'open rate', (t.opened || 0).toLocaleString() + ' human opens ' + win, t.open_rate >= 15 ? 'good' : ''],
    [(t.click_rate || 0) + '%', 'click rate', (t.clicked || 0).toLocaleString() + ' human clicks ' + win, (t.clicked || 0) > 0 ? 'good' : ''],
    [(t.reply_rate || 0) + '%', 'reply rate', (t.replied || 0).toLocaleString() + ' replied of ' + (t.sent || 0).toLocaleString(), t.reply_rate >= 1 ? 'good' : ''],
    [(t.bounce_rate || 0) + '%', 'bounce rate', (t.bounced || 0).toLocaleString() + ' bounces · keep under 2%', t.bounce_rate > 2 ? 'warn' : 'good'],
    [(t.positive || 0).toLocaleString(), 'positive replies', (t.positive_rate || 0) + '% of sends ' + win, 'good'],
  ];
  kpis.innerHTML = k.map(([n, l, s, cls]) =>
    `<div class="perf-kpi${cls ? ' pk-' + cls : ''}"><div class="pk-num">${n}</div><div class="pk-lbl">${l}</div><div class="pk-sub">${s}</div></div>`
  ).join('');

  const tl = $('perfTopLinks');
  if (tl) {
    const links = data.top_links || [];
    tl.innerHTML = links.length
      ? '<div class="perf-links-h">Top clicked links ' + win + ' (human only)</div>' +
        links.map(l => `<div class="perf-link-row"><span class="perf-link-url">${esc(l.url)}</span><span class="perf-link-n">${l.clicks} clicks · ${l.leads} leads</span></div>`).join('')
      : '';
  }

  const sd = $('perfSenders');
  if (sd) {
    const senders = data.senders || [];
    if (senders.length) {
      sd.innerHTML = '<div class="perf-links-h">Deliverability by mailbox ' + win + ' — human opens (placement is per-domain)</div>' +
        '<div class="perf-sender-row perf-sender-head"><span>mailbox</span><span>sent</span><span>open %</span><span>bounce %</span><span>reply %</span></div>' +
        senders.map(s => {
          const oc = s.sent >= 50 ? (s.open_rate >= 10 ? 'good' : s.open_rate >= 3 ? 'mid' : 'bad') : '';
          const bc = s.bounce_rate >= 3 ? 'bad' : s.bounce_rate >= 1.5 ? 'mid' : 'good';
          return `<div class="perf-sender-row"><span class="perf-sender-email">${esc(s.email)}</span><span>${s.sent.toLocaleString()}</span><span class="psr-${oc}">${s.open_rate}%</span><span class="psr-${bc}">${s.bounce_rate}%</span><span>${s.reply_rate}%</span></div>`;
        }).join('');
    } else {
      sd.innerHTML = '';
    }
  }

  const ch = $('perfChart');
  const W = 720, H = 150, padL = 34, padB = 20, padT = 8, padR = 6;
  const n = data.days.length;
  const maxSent = Math.max(10, ...data.days.map(d => d.sent));
  const bw = (W - padL - padR) / n;
  const x = i => padL + i * bw + bw * 0.18;
  const bh = v => (H - padT - padB) * (v / maxSent);
  const y = v => H - padB - bh(v);
  let svg = `<svg viewBox="0 0 ${W} ${H}" role="img" aria-label="sending activity chart">
  <defs>
    <linearGradient id="barGrad" x1="0" y1="0" x2="0" y2="1">
      <stop offset="0" stop-color="#3b8ee8"/><stop offset="1" stop-color="#0b5cb8"/>
    </linearGradient>
    <linearGradient id="repArea" x1="0" y1="0" x2="0" y2="1">
      <stop offset="0" stop-color="#1a7f4b" stop-opacity="0.22"/><stop offset="1" stop-color="#1a7f4b" stop-opacity="0"/>
    </linearGradient>
  </defs>`;
  for (let g = 0; g <= 2; g++) {
    const gv = Math.round(maxSent * g / 2);
    const gy = y(gv);
    svg += `<line x1="${padL}" y1="${gy}" x2="${W - padR}" y2="${gy}" stroke="var(--line-soft)" stroke-width="1" stroke-dasharray="${g === 0 ? '0' : '3 4'}"/>`;
    svg += `<text x="${padL - 4}" y="${gy + 3}" text-anchor="end" font-size="9" fill="var(--muted)">${gv}</text>`;
  }
  data.days.forEach((d, i) => {
    const bx = x(i), bwid = bw * 0.64, hh = bh(d.sent);
    const op = i === n - 1 ? '1' : '0.82';
    svg += `<rect x="${bx}" y="${H - padB - hh}" width="${bwid}" height="${hh}" rx="3" fill="url(#barGrad)" fill-opacity="${op}"><title>${d.label}: ${d.sent} sent, ${d.opened} opens, ${d.replies} replies</title></rect>`;
    if (d.opened) svg += `<circle cx="${bx + bwid / 2}" cy="${Math.max(padT + 3, y(d.opened))}" r="2.6" fill="#e8930c" stroke="var(--panel)" stroke-width="1"><title>${d.label}: ${d.opened} human opens</title></circle>`;
    if (i % 2 === 0 || i === n - 1) svg += `<text x="${bx + bwid / 2}" y="${H - 5}" text-anchor="middle" font-size="8.5" fill="var(--muted)">${d.label}</text>`;
  });
  const maxRep = Math.max(1, ...data.days.map(d => d.replies));
  const ry = v => H - padB - (H - padT - padB) * (v / Math.max(maxRep, maxSent * 0.06)) * 0.5;
  const pts = data.days.map((d, i) => `${x(i) + bw * 0.32},${ry(d.replies)}`).join(' ');
  const areaPts = `${x(0) + bw * 0.32},${H - padB} ` + pts + ` ${x(n - 1) + bw * 0.32},${H - padB}`;
  svg += `<polygon points="${areaPts}" fill="url(#repArea)"/>`;
  svg += `<polyline points="${pts}" fill="none" stroke="#22a35e" stroke-width="2" stroke-linejoin="round" stroke-linecap="round"/>`;
  data.days.forEach((d, i) => {
    if (d.replies) svg += `<circle cx="${x(i) + bw * 0.32}" cy="${ry(d.replies)}" r="2.8" fill="#1a7f4b"><title>${d.label}: ${d.replies} replies</title></circle>`;
  });
  svg += '</svg>';
  ch.innerHTML = svg;

  const fu = $('perfFunnel');
  const stages = [
    ['Sent', t.sent || 0, ''],
    ['Opened', t.opened || 0, t.open_rate + '% of sent'],
    ['Replied', t.replied || 0, t.reply_rate + '% of sent'],
    ['Positive', t.positive || 0, t.positive_rate + '% of sent'],
  ];
  fu.innerHTML = stages.map(([l, num, rate]) =>
    `<div class="pf-stage"><div class="pf-num">${(num || 0).toLocaleString()}</div><div class="pf-lbl">${l}</div>${rate ? `<div class="pf-rate">${rate}</div>` : ''}</div>`
  ).join('');
}
async function loadTimingPanel() {
  const el = $('timingPanel');
  if (!el) return;
  try {
    const d = await fetchJson('/api/ses/send-timing');
    const names = ['Sun','Mon','Tue','Wed','Thu','Fri','Sat'];
    const rows = (d.by_dow || []).map(x => {
      const rate = x.sent >= 100 ? x.open_rate.toFixed(1) + '%' : 'n/a';
      const barW = Math.min(100, x.open_rate * 12);
      return `<div class="tm-row"><span class="tm-day">${names[x.dow]}</span><div class="tm-barwrap"><div class="tm-fill" style="width:${barW}%"></div></div><b class="tm-rate">${rate}</b><span class="tm-sent muted">${fmtNum(x.sent)} sent</span></div>`;
    }).join('');
    el.innerHTML = `<div class="panel-title">Human open rate by send day <span class="muted" style="font-weight:400">(opens within 24h, bots excluded)</span></div>${rows || '<div class="muted">Not enough data yet</div>'}`;
  } catch (e) {
    el.innerHTML = '';
  }
}
window.loadTimingPanel = loadTimingPanel;
window.loadPerfPanel = loadPerfPanel;

// spec phase 17: persistent operational status banner — sending state, remaining
// capacity, eligible pending, next replenishment, active restrictions. visible on
// every tab, refreshed every 60s. data sources: why-low + send-progress (both live).
async function renderOpsBanner(){
  const el = document.getElementById('opsBanner');
  if(!el) return;
  try{
    const [whyLow, prog] = await Promise.all([
      fetchJson('/api/ses/why-low'),
      fetchJson('/api/ses/send-progress')
    ]);
    const reasons = (whyLow && whyLow.reasons) || [];
    const crit = reasons.filter(r=>r.severity==='critical');
    const warn = reasons.filter(r=>r.severity==='warning');
    const sent = (prog && prog.sent_today) || 0;
    const cap = (prog && prog.combined_cap) || 0;
    const remaining = Math.max(0, cap - sent);
    const pending = (prog && prog.pending_in_queue) ?? '';
    const projected = (prog && prog.projected_today) || 0;
    const windowOpen = prog && prog.window_open;
    const cls = crit.length ? 'crit' : (warn.length ? 'warn' : 'ok');
    const stateLabel = crit.length ? 'restricted' : (warn.length ? 'degraded' : 'operational');
    let html = '<span class="ob-dot"></span><span class="ob-item"><strong>Sending: '+stateLabel+'</strong></span>';
    html += '<span class="ob-sep">·</span><span class="ob-item">'+sent+'/'+cap+' sent ('+remaining+' left'+(projected?', proj '+projected:'')+')</span>';
    if(windowOpen===false) html += '<span class="ob-item">· window closed</span>';
    if(pending !== '' && pending != null) html += '<span class="ob-sep">·</span><span class="ob-item">'+pending+' pending</span>';
    html += '<span class="ob-sep">·</span><span class="ob-item">next intake 4:30am PT</span>';
    if(crit.length || warn.length){
      const r = (crit[0] || warn[0]);
      html += '<span class="ob-sep">·</span><span class="ob-item" title="'+String(r.detail||r.action||'').replace(/"/g,'&quot;')+'">⚠ '+String(r.title||r.id||'restriction')+'</span>';
      if(reasons.length>1) html += '<span class="ob-item">(+'+(reasons.length-1)+' more)</span>';
    }
    el.innerHTML = html;
    el.className = 'ops-banner ' + cls;
    el.style.display = 'flex';
  }catch(e){ /* banner is informational — never break the app over it */ }
}
renderOpsBanner();
setInterval(renderOpsBanner, 60000);

// ---- round-5 B1: workspace/campaign switcher (server-validated context) ----
var _wsSwitchToken = 0;
async function loadWorkspaceSwitcher() {
  var sel = document.getElementById('wsSelect');
  if (!sel) return;
  var tok = ++_wsSwitchToken;
  try {
    var res = await fetch('/api/workspaces');
    if (!res.ok) { sel.innerHTML = '<option>Truck Provider / Owner-Operator Recruiting</option>'; return; }
    var data = await res.json();
    if (tok !== _wsSwitchToken) return; // stale response discarded (B1: simultaneous tabs)
    var list = (data && data.workspaces) || [];
    if (!list.length) { sel.innerHTML = '<option>Truck Provider / Owner-Operator Recruiting</option>'; return; }
    var html = '';
    list.forEach(function(w) {
      var camps = w.campaigns || [];
      if (!camps.length) {
        html += '<option value="w' + w.id + ':">' + (w.name + (w.configured ? '' : ' (unconfigured)')) + '</option>';
      }
      camps.forEach(function(c) {
        html += '<option value="w' + w.id + ':c' + c.id + '">' + w.name + ' / ' + c.name +
                (c.lifecycle === 'draft' ? ' (draft)' : '') + '</option>';
      });
    });
    sel.innerHTML = html;
    var saved = '';
    try { saved = localStorage.getItem('wsContext') || ''; } catch (e) {}
    if (saved && sel.querySelector('option[value="' + saved + '"]')) sel.value = saved;
    window._wsListCache = list;
    applyCyberTabVisibility();
    updateContextBadge();
    sel.onchange = function() {
      try { localStorage.setItem('wsContext', sel.value); } catch (e) {}
      updateContextBadge();
      // workspace data separation: never render one business's data under another's
      // context — reload so every panel refetches scoped to the selected workspace.
      setTimeout(function() { location.reload(); }, 30);
    };
  } catch (e) {
    sel.innerHTML = '<option>Truck Provider / Owner-Operator Recruiting</option>';
  }
}
function applyCyberTabVisibility() {
  try {
    var list = window._wsListCache || [];
    var wid = currentWorkspaceId();
    var wsRow = null;
    list.forEach(function(w) { if (String(w.id) === String(wid)) wsRow = w; });
    // fall back to the well-known id when the list is unavailable (bootstrap ordering)
    var isCyber = wsRow ? (wsRow.slug === 'cybersecurity') : (String(wid) === '2');
    var tab = document.querySelector('.nav-tab[data-view="cyberView"]');
    if (tab) tab.style.display = isCyber ? '' : 'none';
    var mtab = document.getElementById('mtabCyber');
    if (mtab) mtab.style.display = isCyber ? '' : 'none';
    if (!isCyber) {
      var sec = document.getElementById('cyberView');
      if (sec && !sec.classList.contains('hidden')) {
        // operator is sitting on the cyber view outside its workspace — take them home
        // rather than render one workspace's program under another's context
        if (location.hash.indexOf('#cyber') === 0) location.hash = '#';
        sec.classList.add('hidden');
        var dash = document.querySelector('.nav-tab[data-view="dashboardView"], .nav-tab[data-view]');
        if (dash) dash.click();
      }
    }
  } catch (e) {}
}
async function updateContextBadge() {
  var sel = document.getElementById('wsSelect');
  var badge = document.getElementById('wsContextBadge');
  if (!sel || !badge) return;
  var v = sel.value || '';
  var m = v.match(/:c(\d+)$/);
  if (!m) { badge.style.display = 'none'; return; }
  try {
    var res = await fetch('/api/campaigns/' + m[1] + '/context');
    if (!res.ok) { badge.style.display = 'none'; return; }
    var ctx = await res.json();
    // server-validated context: lifecycle + audience from the authoritative source
    badge.style.display = '';
    var lc = (ctx.campaign && ctx.campaign.lifecycle) || 'draft';
    badge.className = 'ws-badge ' + lc;
    var aud = (ctx.audience && ctx.audience.active) || 0;
    badge.textContent = lc.toUpperCase() + ' · ' + aud + ' enrolled' + (ctx.workspace && !ctx.workspace.configured ? ' · unconfigured' : '');
  } catch (e) { badge.style.display = 'none'; }
}
function _bootWorkspaceUI() {
  // fetchMe first so admin controls (New campaign, brand) render on ANY landing view,
  // not only after visiting Settings — then re-render campaigns if it's the current view.
  fetchMe().catch(function(){}).then(function() {
    loadWorkspaceSwitcher();
    // direct landing on the campaigns view: the view-entry path only fires on nav
    // clicks, not initial hash routing — invoke the renderer once it's exposed.
    if (location.hash.indexOf('#campaigns') === 0) {
      var tries = 0;
      var tick = function() {
        if (typeof window.renderCampaigns === 'function') { window.renderCampaigns(); return; }
        if (++tries < 20) setTimeout(tick, 250);
      };
      tick();
    }
  });
}
if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', _bootWorkspaceUI);
else _bootWorkspaceUI();

// ---- round-5 B1/P09: campaign creation studio — modal wizard, server-validated ----
window._wsStartWizard = async function(wsId) {
  const name = prompt('Campaign name:');
  if (!name) return;
  const purpose = (prompt('Purpose — "recruiting" or "security services":', 'recruiting') || '').trim().toLowerCase();
  try {
    const r = await fetchJson('/api/workspaces/' + wsId + '/wizard', { method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify({name, purpose}) });
    window._wizardState = { campaignId: r.campaign_id, wsId: wsId, step: 1,
      data: { purpose: purpose, statuses: ['active','pending','withdrawn'], state: '', min_power_units: '', max_power_units: '', tags_include: '', tags_exclude: '', template_ids: [], sender_account_ids: [], daily_limit: 50 } };
    window._studioRender();
  } catch (e) { showToast(e.message); }
};

window._studioSteps = ['audience','templates','route','schedule','review'];
window._studioStepLabels = { purpose: 'Purpose', audience: 'Audience', templates: 'Templates', route: 'Senders', schedule: 'Schedule', review: 'Review' };
window._authStatuses = ['active','pending','inactive','withdrawn','revoked','suspended','discontinued','cancelled','unknown','none','other'];

window._studioRender = async function() {
  const st = window._wizardState;
  if (!st) return;
  let host = document.getElementById('studioModal');
  if (!host) {
    host = document.createElement('div');
    host.id = 'studioModal';
    host.className = 'studio-overlay';
    document.body.appendChild(host);
  }
  const stepKey = window._studioSteps[st.step - 1];
  const tabs = window._studioSteps.map((k, i) =>
    '<span class="studio-tab' + (i + 1 === st.step ? ' active' : '') + (i + 1 < st.step ? ' done' : '') + '">' + (i + 1) + ' ' + window._studioStepLabels[k] + '</span>').join('');
  let body = '';
  if (stepKey === 'audience') {
    const checks = window._authStatuses.map(s =>
      '<label class="studio-check"><input type="checkbox" class="wiz-status" value="' + s + '"' + (st.data.statuses.includes(s) ? ' checked' : '') + '> ' + s + '</label>').join('');
    body = '<div class="studio-field"><label>Authority statuses</label>'
      + '<label class="studio-check"><input type="checkbox" id="wizStatusAll"> select all</label>'
      + '<div class="studio-grid">' + checks + '</div></div>'
      + '<div class="studio-field" style="display:flex;gap:10px">'
      + '<span><label>State (optional)</label><input id="wizState" class="studio-input" style="width:70px" maxlength="2" placeholder="TX" value="' + esc(st.data.state) + '"></span>'
      + '<span><label>Min trucks</label><input id="wizMinPU" class="studio-input" style="width:80px" type="number" min="0" value="' + esc(String(st.data.min_power_units)) + '"></span>'
      + '<span><label>Max trucks</label><input id="wizMaxPU" class="studio-input" style="width:80px" type="number" min="0" value="' + esc(String(st.data.max_power_units)) + '"></span></div>'
      + '<div class="studio-field" style="display:flex;gap:10px">'
      + '<span style="flex:1"><label>Require tags (optional)</label><input id="wizTagsInc" class="studio-input" placeholder="warm, opened-no-reply" value="' + esc(String(st.data.tags_include || '')) + '"></span>'
      + '<span style="flex:1"><label>Exclude tags (optional)</label><input id="wizTagsExc" class="studio-input" placeholder="bad-fit, do-not-contact" value="' + esc(String(st.data.tags_exclude || '')) + '"></span></div>'
      + '<div class="muted" style="font-size:11px">Cybersecurity audience: set min trucks to 50. Require tags = contact must carry at least one; exclude tags = any match drops them. Preview and fill apply identical semantics.</div>'
      + '<div id="wizTagPanel" style="margin-top:10px"></div>';
  } else if (stepKey === 'templates') {
    body = '<div class="studio-field"><label>Sequence templates</label><div id="wizTemplates" class="studio-list">loading…</div></div>';
  } else if (stepKey === 'route') {
    body = '<div class="studio-field"><label>Sender identities (workspace-owned only)</label><div id="wizSenders" class="studio-list">loading…</div></div>';
  } else if (stepKey === 'schedule') {
    body = '<div class="studio-field"><label>Daily send limit</label>'
      + '<input id="wizDaily" class="studio-input" type="number" min="0" max="2000" value="' + st.data.daily_limit + '" style="width:110px">'
      + '<div class="muted" style="font-size:11px;margin-top:4px">0 means zero sends — explicit. Actual volume is also capped by sender warmup and global limits.</div></div>';
  } else if (stepKey === 'review') {
    body = '<div id="wizReview" class="studio-field">loading review…</div>';
  }
  host.innerHTML = '<div class="studio-card">'
    + '<div class="studio-head"><strong>Campaign studio</strong><button class="studio-close" onclick="window._studioClose()">✕</button></div>'
    + '<div class="studio-tabs">' + tabs + '</div>'
    + '<div class="studio-body">' + body + '</div>'
    + '<div id="studioErrors" class="studio-errors"></div>'
    + '<div class="studio-foot">'
    + (st.step > 1 && stepKey !== 'review' ? '<button class="button secondary" onclick="window._studioNav(-1)">← back</button>' : '<span></span>')
    + (stepKey !== 'review'
       ? '<button class="button primary" onclick="window._studioNext()">save &amp; continue →</button>'
       : '')
    + '</div></div>';
  if (stepKey === 'audience') window._studioLoadTagPanel();
  if (stepKey === 'templates') window._studioLoadTemplates();
  if (stepKey === 'route') window._studioLoadSenders();
  if (stepKey === 'review') window._studioLoadReview();
  const allBox = document.getElementById('wizStatusAll');
  if (allBox) allBox.onchange = function() {
    document.querySelectorAll('.wiz-status').forEach(cb => { cb.checked = allBox.checked; });
  };
};

window._studioLoadTagPanel = async function() {
  const host = document.getElementById('wizTagPanel');
  if (!host || typeof renderAudienceFilterPanel !== 'function') return;
  const wid = currentWorkspaceId();
  if (!wid) return;
  let tags = [];
  try {
    const res = await fetchJson('/api/workspaces/' + wid + '/tags');
    tags = (res.tags || []).map(t => t.tag).filter(Boolean);
  } catch (e) { tags = []; }
  if (!tags.length) return;
  const st = window._wizardState;
  const split = v => String(v || '').split(',').map(s => s.trim().toLowerCase()).filter(Boolean);
  renderAudienceFilterPanel(host, {
    available_tags: tags,
    selected_include: split(st && st.data.tags_include),
    selected_exclude: split(st && st.data.tags_exclude),
    on_change: function(sel) {
      const inc = document.getElementById('wizTagsInc');
      const exc = document.getElementById('wizTagsExc');
      if (inc) inc.value = sel.tags_include;
      if (exc) exc.value = sel.tags_exclude;
    }
  });
};

window._studioClose = function(opts) {
  const host = document.getElementById('studioModal');
  if (host) host.remove();
  window._wizardState = null;
  if (!opts || !opts.silent) showToast('Draft saved — resume anytime');
  try { ensureCrmMeta(true); } catch (e) {}
  renderCampaigns();
};

window._studioNav = function(d) {
  const st = window._wizardState;
  if (!st) return;
  st.step = Math.max(1, st.step + d);
  window._studioRender();
};

window._studioErr = function(msg) {
  const el = document.getElementById('studioErrors');
  if (el) el.innerHTML = msg ? esc(msg) : '';
};

window._studioCollect = function() {
  const st = window._wizardState;
  const stepKey = window._studioSteps[st.step - 1];
  if (stepKey === 'audience') {
    const statuses = [...document.querySelectorAll('.wiz-status:checked')].map(cb => cb.value);
    const minpu = document.getElementById('wizMinPU').value.trim();
    const maxpu = document.getElementById('wizMaxPU').value.trim();
    return { step: 'audience', payload: { statuses: statuses,
      state: document.getElementById('wizState').value.trim().toUpperCase(),
      min_power_units: minpu ? parseInt(minpu, 10) : null,
      max_power_units: maxpu ? parseInt(maxpu, 10) : null,
      tags_include: (document.getElementById('wizTagsInc') || {}).value || '',
      tags_exclude: (document.getElementById('wizTagsExc') || {}).value || '' } };
  }
  if (stepKey === 'templates') {
    const ids = [...document.querySelectorAll('.wiz-template:checked')].map(cb => parseInt(cb.value, 10));
    return { step: 'templates', payload: { template_ids: ids } };
  }
  if (stepKey === 'route') {
    const ids = [...document.querySelectorAll('.wiz-sender:checked')].map(cb => parseInt(cb.value, 10));
    return { step: 'route', payload: { sender_account_ids: ids } };
  }
  if (stepKey === 'schedule') {
    return { step: 'schedule', payload: { daily_limit: parseInt(document.getElementById('wizDaily').value, 10) || 0 } };
  }
  return null;
};

window._studioNext = async function() {
  const st = window._wizardState;
  if (!st) return;
  const got = window._studioCollect();
  if (!got) return;
  window._studioErr('');
  try {
    const r = await fetchJson('/api/campaigns/' + st.campaignId + '/wizard/' + got.step, { method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify(got.payload) });
    if (!r.ok) { window._studioErr('Step rejected: ' + (r.errors || []).join('; ')); return; }
    if (got.step === 'audience') Object.assign(st.data, got.payload);
    if (got.step === 'templates') st.data.template_ids = got.payload.template_ids;
    if (got.step === 'route') st.data.sender_account_ids = got.payload.sender_account_ids;
    if (got.step === 'schedule') st.data.daily_limit = got.payload.daily_limit;
    st.step = Math.min(st.step + 1, window._studioSteps.length);
    window._studioRender();
  } catch (e) { window._studioErr(e.message); }
};

window._studioLoadTemplates = async function() {
  const st = window._wizardState;
  const host = document.getElementById('wizTemplates');
  if (!host) return;
  try {
    const meta = await fetchJson('/api/outreach/meta?workspace=' + encodeURIComponent(st.wsId));
    const list = (meta && meta.templates) || [];
    if (!list.length) { host.innerHTML = '<div class="muted">No templates in this workspace yet — create one in Settings → templates first.</div>'; return; }
    host.innerHTML = list.map(t =>
      '<label class="studio-check"><input type="checkbox" class="wiz-template" value="' + t.id + '"' + (st.data.template_ids.includes(t.id) ? ' checked' : '') + '> '
      + '<strong>#' + t.id + '</strong> ' + esc(t.name || '(unnamed)') + ' <span class="muted">' + esc(t.channel || 'email') + '</span></label>').join('');
  } catch (e) { host.innerHTML = '<div class="muted">' + esc(e.message) + '</div>'; }
};

window._studioLoadSenders = async function() {
  const st = window._wizardState;
  const host = document.getElementById('wizSenders');
  if (!host) return;
  try {
    const data = await fetchJson('/api/sender-health?workspace=' + encodeURIComponent(st.wsId));
    let list = (data && data.senders) || [];
    const wid = String(st.wsId);
    list = list.filter(s => String(s.workspace_id || '') === wid || (wid === '1' && !s.workspace_id));
    if (!list.length) { host.innerHTML = '<div class="muted">No sender identities configured for this workspace — nothing can send until at least one exists. Configure senders in Settings.</div>'; return; }
    host.innerHTML = list.map(s =>
      '<label class="studio-check"><input type="checkbox" class="wiz-sender" value="' + s.id + '"' + (st.data.sender_account_ids.includes(s.id) ? ' checked' : '') + (s.enabled ? '' : ' disabled') + '> '
      + esc(s.sender_email) + ' <span class="muted">' + esc(s.label || '') + (s.enabled ? '' : ' — disabled') + '</span></label>').join('');
  } catch (e) { host.innerHTML = '<div class="muted">' + esc(e.message) + '</div>'; }
};

window._studioLoadReview = async function() {
  const st = window._wizardState;
  const host = document.getElementById('wizReview');
  if (!host) return;
  try {
    const review = await fetchJson('/api/campaigns/' + st.campaignId + '/wizard');
    const rev = review.current_revision;
    const blockers = review.gate_blockers || [];
    let html = '<label>Review — revision ' + rev + '</label>';
    if (blockers.length) {
      html += '<div class="studio-blockers"><strong>Activation blockers:</strong><ul>'
        + blockers.map(b => '<li>' + esc(b.reason + (b.detail ? ' — ' + b.detail : '')) + '</li>').join('') + '</ul></div>';
    } else {
      html += '<div style="color:var(--success,#22c55e);font-size:12px;margin:6px 0">Gate clear — ready for activation request.</div>';
    }
    html += '<div class="muted" style="font-size:11px;margin:8px 0">Activation flips the campaign lifecycle to ACTIVE. Sending stays OFF regardless until separately enabled — the wizard can never start sending by itself.</div>'
      + '<label>Type the revision number <strong>' + rev + '</strong> to confirm:</label>'
      + '<input id="wizConfirmRev" class="studio-input" style="width:90px" type="number">'
      + '<button class="button primary" style="margin-left:8px" onclick="window._studioActivate(' + rev + ')">request activation</button>';
    host.innerHTML = html;
  } catch (e) { host.innerHTML = '<div class="muted">' + esc(e.message) + '</div>'; }
};

window._studioActivate = async function(rev) {
  const st = window._wizardState;
  if (!st) return;
  const typed = parseInt((document.getElementById('wizConfirmRev') || {}).value || '', 10);
  if (typed !== rev) { window._studioErr('Revision confirmation does not match — activation refused'); return; }
  try {
    const res = await fetchJson('/api/campaigns/' + st.campaignId + '/wizard/complete', { method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify({ confirm_revision: rev }) });
    if (res.activated) {
      showToast('Campaign activated — sending remains OFF until separately enabled');
      window._studioClose({ silent: true });
    } else {
      var blockers = (res.gate && res.gate.blockers) || [];
      window._studioErr(blockers.length
        ? 'Activation blocked: ' + blockers.map(function(b) { return (b.reason || '').replace(/_/g, ' ') + (b.detail ? ' — ' + b.detail : ''); }).join('; ')
        : 'Activation blocked: ' + ((res.errors || []).join('; ') || 'gate not passing'));
    }
  } catch (e) { window._studioErr(e.message); }
};

// legacy prompt-chain entry retained as alias; the studio modal is the implementation.
window._wizardRenderStep = window._studioRender;

// ---- P07: workspace brand identity editor (postal/signature/label — owner only) ----
window._wsBrandEdit = function(wsId) {
  const w = (window._wsBrandData || {})[wsId];
  if (!w) { showToast('workspace data not loaded — reopen the campaigns view'); return; }
  w.postal = w.postal_address || ''; w.sig = w.signature_block || ''; w.label = w.brand_label || '';
  let host = document.getElementById('studioModal');
  if (!host) {
    host = document.createElement('div');
    host.id = 'studioModal';
    host.className = 'studio-overlay';
    document.body.appendChild(host);
  }
  host.innerHTML = '<div class="studio-card">'
    + '<div class="studio-head"><strong>Brand identity — ' + esc(w.name) + '</strong><button class="studio-close" onclick="document.getElementById(\'studioModal\').remove()">✕</button></div>'
    + '<div class="studio-body">'
    + '<div class="studio-field"><label>Brand label (shown in the portal)</label>'
    + '<input id="brandLabel" class="studio-input" style="width:100%" maxlength="120" value="' + esc(w.label) + '"></div>'
    + '<div class="studio-field"><label>Postal address — CAN-SPAM identity on every email this business sends</label>'
    + '<input id="brandPostal" class="studio-input" style="width:100%" maxlength="300" placeholder="Business, Street, City, ST ZIP" value="' + esc(w.postal) + '">'
    + '<div class="muted" style="font-size:11px;margin-top:3px">When set, this overrides the global postal address for this workspace\'s sends. When empty, the global setting applies (legacy behavior).</div></div>'
    + '<div class="studio-field"><label>Signature block (available to templates)</label>'
    + '<textarea id="brandSig" class="studio-input" style="width:100%;min-height:70px" maxlength="600">' + esc(w.sig) + '</textarea></div>'
    + '</div>'
    + '<div id="studioErrors" class="studio-errors"></div>'
    + '<div class="studio-foot"><span></span><button class="button primary" onclick="window._wsBrandSave(' + w.id + ')">save brand identity</button></div>'
    + '</div>';
};



// ---- P22: thread assignment in the inbox lead panel ----
window._renderAssignChip = async function(emailAddr) {
  const host = document.getElementById('assignChip');
  if (!host || !emailAddr) return;
  const wid = currentWorkspaceId();
  if (!wid) { host.textContent = '—'; return; }
  try {
    const r = await fetchJson('/api/workspaces/' + wid + '/assignments');
    const a = (r.assignments || {})[emailAddr.toLowerCase()];
    let html = '';
    if (a) {
      html = '<span style="font-size:11px">' + esc(a.assignee_email) + (a.status !== 'open' ? ' (' + esc(a.status) + ')' : '') + '</span>'
        + ' <a href="#" onclick="window._threadUnassign(\'' + esc(emailAddr) + '\');return false" style="font-size:11px;color:var(--muted)">unassign</a>'
        + (a.status === 'open' ? ' <a href="#" onclick="window._threadStatus(\'' + esc(emailAddr) + '\',\'done\');return false" style="font-size:11px">done</a>' : '');
    } else {
      html = '<span class="muted" style="font-size:11px">unassigned</span> <a href="#" onclick="window._threadAssign(\'' + esc(emailAddr) + '\');return false" style="font-size:11px">assign</a>';
    }
    host.innerHTML = html;
  } catch (e) { host.textContent = '—'; }
};

window._threadAssign = async function(emailAddr) {
  const assignee = prompt('Assign to (email address):');
  if (!assignee) return;
  const wid = currentWorkspaceId();
  try {
    await fetchJson('/api/workspaces/' + wid + '/assignments', { method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify({ thread_key: emailAddr, assignee }) });
    window._renderAssignChip(emailAddr);
  } catch (e) { showToast(e.message); }
};

window._threadUnassign = async function(emailAddr) {
  const wid = currentWorkspaceId();
  try {
    await fetchJson('/api/workspaces/' + wid + '/assignments?thread_key=' + encodeURIComponent(emailAddr), { method: 'DELETE' });
    window._renderAssignChip(emailAddr);
  } catch (e) { showToast(e.message); }
};

window._threadStatus = async function(emailAddr, status) {
  const wid = currentWorkspaceId();
  try {
    await fetchJson('/api/workspaces/' + wid + '/assignments/status', { method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify({ thread_key: emailAddr, status }) });
    window._renderAssignChip(emailAddr);
  } catch (e) { showToast(e.message); }
};

// ---- P17: contact tags in the inbox lead panel ----
window._renderTagChips = async function(emailAddr) {
  const host = document.getElementById('tagChips');
  if (!host || !emailAddr) return;
  const wid = currentWorkspaceId();
  if (!wid) { host.textContent = '—'; return; }
  try {
    const r = await fetchJson('/api/workspaces/' + wid + '/tags?email_addr=' + encodeURIComponent(emailAddr));
    const tags = r.tags || [];
    let html = tags.map(t =>
      '<span style="display:inline-block;background:var(--panel);border:1px solid var(--line);border-radius:10px;padding:1px 7px;margin:1px 2px;font-size:11px">'
      + esc(t) + ' <a href="#" onclick="window._tagRemove(\'' + esc(emailAddr) + '\',\'' + esc(t) + '\');return false" style="color:var(--muted)">×</a></span>'
    ).join('');
    html += ' <a href="#" onclick="window._tagAdd(\'' + esc(emailAddr) + '\');return false" style="font-size:11px">+ add</a>';
    host.innerHTML = html;
  } catch (e) { host.textContent = '—'; }
};

window._tagAdd = async function(emailAddr) {
  const tag = prompt('Tag (letters, numbers, dashes):');
  if (!tag) return;
  const wid = currentWorkspaceId();
  try {
    await fetchJson('/api/workspaces/' + wid + '/tags', { method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify({ email: emailAddr, tag }) });
    window._renderTagChips(emailAddr);
  } catch (e) { showToast(e.message); }
};

window._tagRemove = async function(emailAddr, tag) {
  const wid = currentWorkspaceId();
  try {
    await fetchJson('/api/workspaces/' + wid + '/tags?email_addr=' + encodeURIComponent(emailAddr) + '&tag=' + encodeURIComponent(tag), { method: 'DELETE' });
    window._renderTagChips(emailAddr);
  } catch (e) { showToast(e.message); }
};




// ---- DNS verification — SPF/DKIM/DMARC truth per sender domain ----
window._wsDnsCheck = async function(wsId) {
  const body = document.getElementById('sendersBody');
  if (!body) return;
  body.innerHTML = '<div class="muted" style="font-size:12px">querying DNS — a few seconds…</div>';
  try {
    const r = await fetchJson('/api/workspaces/' + wsId + '/dns-check');
    const ds = r.domains || [];
    if (!ds.length) {
      body.innerHTML = '<div class="muted" style="font-size:12px">no senders yet — nothing to verify</div>';
      return;
    }
    let html = '';
    ds.forEach(d => {
      const mark = (ok) => ok ? '<span style="color:#15803d">✓</span>' : '<span style="color:#b45309">✗</span>';
      html += '<div style="border:1px solid var(--line);border-radius:8px;padding:8px;margin-bottom:6px;font-size:12px">'
        + '<strong>' + esc(d.domain) + '</strong> ' + (d.ready ? '<span style="color:#15803d">ready</span>' : '<span style="color:#b45309">not ready</span>')
        + '<div style="margin-top:4px">' + mark(d.spf && d.spf.present) + ' SPF ' + (d.spf && d.spf.includes_google ? '<span class="muted">(google included)</span>' : '')
        + '<br>' + mark(d.dkim && d.dkim.present) + ' DKIM ' + (d.dkim && !d.dkim.present ? '<span class="muted" style="font-size:10px">' + esc(d.dkim.note || '') + '</span>' : '')
        + '<br>' + mark(d.dmarc && d.dmarc.present) + ' DMARC ' + (d.dmarc && d.dmarc.policy ? '<span class="muted">p=' + esc(d.dmarc.policy) + '</span>' : '') + '</div>'
        + '</div>';
    });
    html += '<div style="margin-top:8px"><a href="#" onclick="window._wsSendersList(' + wsId + ');return false" style="font-size:11px">← back to sender list</a></div>';
    body.innerHTML = html;
  } catch (e) {
    body.innerHTML = '<div class="studio-errors">' + esc(e.message) + '</div>';
  }
};

// ---- workspace sender manager — onboard/monitor sending mailboxes (owner only) ----
window._wsSenders = async function(wsId) {
  let host = document.getElementById('studioModal');
  if (!host) {
    host = document.createElement('div');
    host.id = 'studioModal';
    host.className = 'studio-overlay';
    document.body.appendChild(host);
  }
  host.innerHTML = '<div class="studio-card"><div class="studio-head"><strong>Workspace senders</strong><button class="studio-close" onclick="document.getElementById(\'studioModal\').remove()">✕</button></div>'
    + '<div class="studio-body" id="sendersBody">loading…</div>'
    + '<div class="studio-body" style="border-top:1px solid var(--line);margin-top:8px;padding-top:8px">'
    + '<div style="font-size:12px;font-weight:600;margin-bottom:4px">Add a sending mailbox</div>'
    + '<div class="muted" style="font-size:11px;margin-bottom:6px">Google Workspace mailbox with 2FA + an app password. New senders are created DISABLED — verify DNS and warm up before enabling.</div>'
    + '<input id="sndEmail" class="studio-input" style="width:100%;margin-bottom:4px" placeholder="sender email (ops@yourdomain.com)">'
    + '<input id="sndName" class="studio-input" style="width:100%;margin-bottom:4px" placeholder="sender name (e.g. Alex at CyberSec)">'
    + '<input id="sndPassword" type="password" class="studio-input" style="width:100%;margin-bottom:4px" placeholder="Google app password (write-only — never shown again)">'
    + '<input id="sndLimit" type="number" class="studio-input" style="width:110px" placeholder="daily limit" value="40">'
    + '</div>'
    + '<div id="studioErrors" class="studio-errors"></div>'
    + '<div class="studio-foot"><button class="button secondary" onclick="window._wsDnsCheck(' + wsId + ')">verify DNS</button><button class="button primary" onclick="window._wsSenderAdd(' + wsId + ')">add sender</button></div>'
    + '</div>';
  window._wsSendersList(wsId);
};

window._wsSendersList = async function(wsId) {
  const body = document.getElementById('sendersBody');
  if (!body) return;
  try {
    const r = await fetchJson('/api/workspaces/' + wsId + '/senders');
    const rows = r.senders || [];
    if (!rows.length) {
      body.innerHTML = '<div class="muted" style="font-size:12px">no senders yet — this workspace cannot send until at least one is added, DNS-verified and enabled</div>';
      return;
    }
    let html = '<table style="width:100%;font-size:12px;border-collapse:collapse"><tr style="text-align:left;color:var(--muted)"><th style="padding:3px">mailbox</th><th>limit</th><th>state</th><th></th></tr>';
    rows.forEach(s => {
      html += '<tr style="border-top:1px solid var(--line)"><td style="padding:3px">' + esc(s.sender_email) + (s.sender_name ? '<div class="muted" style="font-size:10px">' + esc(s.sender_name) + '</div>' : '') + '</td>'
        + '<td>' + (s.enabled && s.effective_cap != null && s.effective_cap < (s.daily_limit || 0) ? '<strong>' + s.effective_cap + '</strong> <span class="muted" style="font-size:10px">of ' + (s.daily_limit || 0) + '/day — warming</span>' : (s.daily_limit || 0) + '/day') + '</td>'
        + '<td>' + (s.enabled ? '<span style="color:#15803d">enabled</span>' : '<span style="color:#b45309">disabled</span>') + '</td>'
        + '<td><a href="#" onclick="window._wsSenderToggle(' + wsId + ',' + s.id + ');return false" style="font-size:11px">' + (s.enabled ? 'disable' : 'enable') + '</a></td></tr>';
    });
    html += '</table>';
    body.innerHTML = html;
  } catch (e) {
    body.innerHTML = '<div class="studio-errors">' + esc(e.message) + '</div>';
  }
};

window._wsSenderAdd = async function(wsId) {
  const err = (m) => { const el = document.getElementById('studioErrors'); if (el) el.textContent = m || ''; };
  err('');
  try {
    const r = await fetchJson('/api/workspaces/' + wsId + '/senders', { method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify({
      sender_email: document.getElementById('sndEmail').value,
      sender_name: document.getElementById('sndName').value,
      app_password: document.getElementById('sndPassword').value,
      daily_limit: Number(document.getElementById('sndLimit').value || 40),
    }) });
    showToast('Sender added — DISABLED until you deliberately enable it');
    window._wsSenders(wsId);
  } catch (e) { err(e.message); }
};

window._wsSenderToggle = async function(wsId, senderId) {
  try {
    const r = await fetchJson('/api/workspaces/' + wsId + '/senders/' + senderId + '/toggle', { method: 'POST', headers: {'Content-Type': 'application/json'}, body: '{}' });
    const warns = (r.dns_warnings || []).length ? ' — heads-up: ' + r.dns_warnings.join('; ') : '';
    showToast((r.enabled ? 'Sender enabled — warmup starts at 8/day and climbs automatically' : 'Sender disabled — zero capacity') + warns);
    window._wsSendersList(wsId);
  } catch (e) { showToast(e.message); }
};

// ---- workspace readiness checklist — what this business still needs before it can send ----
window._wsReadiness = async function(wsId) {
  const host = document.getElementById('wsReady' + wsId);
  if (!host) return;
  try {
    const r = await fetchJson('/api/workspaces/' + wsId + '/readiness');
    const gaps = (r.checks || []).filter(c => !c.ok);
    if (r.ready) {
      host.innerHTML = '<span style="color:#15803d">✓ ready to send</span>';
    } else if (!gaps.length) {
      host.innerHTML = '<span style="color:#b45309">configured — workspace ' + esc(r.status) + ' (activation required)</span>';
    } else {
      host.innerHTML = '<span style="color:#b45309">needs:</span> ' + gaps.map(g =>
        '<span title="' + esc(g.action || g.label) + '">' + esc(g.key) + '</span>'
      ).join(' · ');
    }
  } catch (e) { /* readiness is advisory — never block the panel */ }
};

// ---- P15: workspace activity — owner-visible audit trail ----
window._wsActivity = async function(wsId) {
  let host = document.getElementById('studioModal');
  if (!host) {
    host = document.createElement('div');
    host.id = 'studioModal';
    host.className = 'studio-overlay';
    document.body.appendChild(host);
  }
  host.innerHTML = '<div class="studio-card"><div class="studio-head"><strong>Workspace activity</strong><button class="studio-close" onclick="document.getElementById(\'studioModal\').remove()">✕</button></div><div class="studio-body" id="auditBody">loading…</div></div>';
  try {
    const r = await fetchJson('/api/workspaces/' + wsId + '/audit-log?limit=100');
    const rows = r.entries || [];
    if (!rows.length) {
      document.getElementById('auditBody').innerHTML = '<div class="muted">no recorded activity yet — campaign lifecycle, brand and tag changes appear here</div>';
      return;
    }
    let html = '<table style="width:100%;font-size:12px;border-collapse:collapse"><tr style="text-align:left;color:var(--muted)"><th style="padding:4px">when</th><th>who</th><th>action</th><th>target</th></tr>';
    rows.forEach(e => {
      html += '<tr style="border-top:1px solid var(--line)"><td style="padding:4px;white-space:nowrap">' + esc((e.ts || '').replace('T', ' ').slice(0, 19)) + '</td>'
        + '<td>' + esc(e.actor_email || '') + '</td>'
        + '<td>' + esc(e.action || '') + '</td>'
        + '<td>' + esc((e.entity || '') + (e.entity_id ? ' #' + e.entity_id : '')) + '</td></tr>';
    });
    html += '</table>';
    document.getElementById('auditBody').innerHTML = html;
  } catch (e) {
    document.getElementById('auditBody').innerHTML = '<div class="studio-errors">' + esc(e.message) + '</div>';
  }
};

window._wsBrandSave = async function(wsId) {
  const err = (m) => { const el = document.getElementById('studioErrors'); if (el) el.textContent = m || ''; };
  err('');
  try {
    await fetchJson('/api/workspaces/' + wsId + '/brand', { method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify({
      postal_address: document.getElementById('brandPostal').value,
      signature_block: document.getElementById('brandSig').value,
      brand_label: document.getElementById('brandLabel').value,
    }) });
    showToast('Brand identity saved — applies to the next send');
    const host = document.getElementById('studioModal');
    if (host) host.remove();
    renderCampaigns();
  } catch (e) { err(e.message); }
};

// ---- P16/P20: self-service workspace provisioning (any authenticated operator) ----
window._wsCreate = function() {
  let host = document.getElementById('studioModal');
  if (!host) {
    host = document.createElement('div');
    host.id = 'studioModal';
    host.className = 'studio-overlay';
    document.body.appendChild(host);
  }
  host.innerHTML = '<div class="studio-card">'
    + '<div class="studio-head"><strong>New business workspace</strong><button class="studio-close" onclick="document.getElementById(\'studioModal\').remove()">\u2715</button></div>'
    + '<div class="studio-body">'
    + '<div class="studio-field"><label>Business name</label>'
    + '<input id="wsCreateName" class="studio-input" style="width:100%" maxlength="120" placeholder="e.g. Factoring Partners"></div>'
    + '<div class="studio-field"><label>Slug (permanent, lowercase letters/digits/dashes)</label>'
    + '<input id="wsCreateSlug" class="studio-input" style="width:100%" maxlength="61" placeholder="auto-generated from name if blank"></div>'
    + '<div class="muted" style="font-size:11px;margin-top:6px">Born disabled and unconfigured: it cannot send anything until you add senders, set the brand identity, create templates and a campaign, and enable it. You become its owner.</div>'
    + '</div>'
    + '<div id="studioErrors" class="studio-errors"></div>'
    + '<div class="studio-foot"><span></span><button class="button primary" onclick="window._wsCreateSave()">create workspace</button></div>'
    + '</div>';
};
window._wsCreateSave = async function() {
  const name = (document.getElementById('wsCreateName') || {}).value || '';
  const slug = (document.getElementById('wsCreateSlug') || {}).value || '';
  const errHost = document.getElementById('studioErrors');
  try {
    const res = await fetch('/api/workspaces', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ name: name, slug: slug }),
    });
    const data = await res.json().catch(function() { return {}; });
    if (!res.ok) {
      if (errHost) errHost.textContent = data.detail || ('creation failed (' + res.status + ')');
      return;
    }
    const modal = document.getElementById('studioModal');
    if (modal) modal.remove();
    showToast('workspace created — disabled until configured');
    window.location.reload();
  } catch (e) {
    if (errHost) errHost.textContent = 'creation failed — network error';
  }
};

// audience autofill toggle — biggest-first pipeline filling on the worker cadence
window._wsAutofillToggle = async function(campaignId, enable) {
  try {
    const r = await fetchJson('/api/campaigns/' + campaignId + '/audience-autofill', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ enabled: !!enable, min_trucks: 50 }),
    });
    showToast(r.audience_autofill
      ? 'Autofill on — the pipeline tops itself up biggest-first as capacity grows (enrollment only, never sends)'
      : 'Autofill off — pipeline stays as-is');
    const panel = document.getElementById('campaignsPanel') || document.body;
    if (window.renderCampaigns) { /* re-render through the canonical entry */
      try { window.renderCampaigns(); } catch (e) {}
    } else {
      window.location.reload();
    }
  } catch (e) { showToast(e.message); }
};

window._wsEnrollments = async function(btn, campaignId) {
  var row = btn.closest('div');
  var existing = row.nextElementSibling;
  if (existing && existing.dataset && existing.dataset.enrollmentsFor === String(campaignId)) {
    existing.remove();
    return;
  }
  try {
    const r = await fetchJson('/api/campaigns/' + campaignId + '/enrollments');
    const counts = r.counts || {};
    const rows = r.enrollments || [];
    var div = document.createElement('div');
    div.dataset.enrollmentsFor = String(campaignId);
    div.style.cssText = 'padding:8px 12px;border-bottom:1px solid var(--border,#333);background:rgba(255,255,255,.02);font-size:12px';
    var html = '<div style="margin-bottom:6px">'
      + Object.keys(counts).map(function(k) { return '<span class="muted">' + esc(k) + ': </span><strong>' + counts[k] + '</strong>'; }).join('<span class="muted"> · </span>')
      + '</div>';
    if (!rows.length) {
      html += '<div class="muted">No enrollments yet — fill the pipeline or enable autofill.</div>';
    } else {
      html += '<div style="max-height:280px;overflow-y:auto"><table style="width:100%;border-collapse:collapse">'
        + '<tr style="text-align:left;border-bottom:1px solid var(--border,#333)"><th style="padding:3px 6px">company</th><th style="padding:3px 6px">trucks</th><th style="padding:3px 6px">contact</th><th style="padding:3px 6px">status</th><th style="padding:3px 6px">step</th><th style="padding:3px 6px">next send</th><th style="padding:3px 6px"></th></tr>';
      rows.forEach(function(e) {
        html += '<tr style="border-bottom:1px solid var(--border,#222)">'
          + '<td style="padding:3px 6px">' + esc(e.legal_name || ('DOT ' + e.dot_number)) + '</td>'
          + '<td style="padding:3px 6px">' + (e.power_units != null ? e.power_units : '') + '</td>'
          + '<td style="padding:3px 6px">' + esc(e.contact_email || '') + '</td>'
          + '<td style="padding:3px 6px">' + esc(e.status) + '</td>'
          + '<td style="padding:3px 6px">' + (e.step != null ? e.step : '') + '</td>'
          + '<td style="padding:3px 6px">' + esc((e.next_follow_up || '').slice(0, 10)) + '</td>'
          + '<td style="padding:3px 6px;white-space:nowrap">'
          + (e.status === 'active' ? '<button class="button secondary" style="padding:1px 5px;font-size:10px" onclick="window._wsEnrStatus(' + e.id + ',\'paused\',' + campaignId + ',this)">pause</button>' : '')
          + (e.status === 'paused' ? '<button class="button secondary" style="padding:1px 5px;font-size:10px" onclick="window._wsEnrStatus(' + e.id + ',\'active\',' + campaignId + ',this)">resume</button>' : '')
          + (e.status !== 'closed' ? '<button class="button secondary" style="padding:1px 5px;font-size:10px" onclick="window._wsEnrStatus(' + e.id + ',\'closed\',' + campaignId + ',this)">remove</button>' : '')
          + '</td>'
          + '</tr>';
      });
      html += '</table></div>';
    }
    div.innerHTML = html;
    row.parentNode.insertBefore(div, row.nextSibling);
  } catch (e) { showToast(e.message); }
};

window._wsActivateWorkspace = async function(workspaceId) {
  if (!confirm('Activate this business? It becomes eligible for campaign activation. Requires: at least one assigned sender and a postal identity.')) return;
  try {
    const r = await fetchJson('/api/workspaces/' + workspaceId + '/activate', {
      method: 'POST', headers: { 'Content-Type': 'application/json' }, body: '{}',
    });
    if (r.activated) {
      showToast('Workspace active — campaigns can now be activated');
    } else if (r.gaps && r.gaps.length) {
      showToast('not ready: ' + r.gaps.map(function(g) { return g.detail; }).join('; '), 'err');
    } else {
      showToast('not activated', 'err');
    }
    if (window.renderCampaigns) { try { window.renderCampaigns(); } catch (e) {} } else { window.location.reload(); }
  } catch (e) { showToast(e.message); }
};

window._wsEnrStatus = async function(enrollmentId, status, campaignId, btn) {
  if (status === 'closed' && !confirm('Remove this enrollment? Any staged sends are cancelled. This is terminal for the enrollment.')) return;
  try {
    const r = await fetchJson('/api/enrollments/' + enrollmentId + '/status', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ status: status }),
    });
    showToast('enrollment ' + status + (r.queue_cancelled ? ' — ' + r.queue_cancelled + ' staged send(s) cancelled' : ''));
    // re-open the drill-in to refresh
    var div = btn.closest('div[data-enrollments-for]');
    var trigger = div && div.previousElementSibling ? div.previousElementSibling.querySelector('button[onclick*="_wsEnrollments"]') : null;
    if (div) div.remove();
    if (trigger) window._wsEnrollments(trigger, campaignId);
  } catch (e) { showToast(e.message); }
};

window._wsSendingToggle = async function(campaignId, enable) {
  var enabling = Number(enable) === 1;
  if (enabling && !confirm('Start sending real mail for this campaign? This is the final deliberate step — mail will go out from this point forward, subject to warmup caps.')) return;
  try {
    const r = await fetchJson('/api/campaigns/' + campaignId + '/sending-enabled', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ enabled: !!enable }),
    });
    showToast(r.sending_enabled ? 'Sending enabled — mail flows per warmup caps' : 'Sending disabled — queue holds');
    if (window.renderCampaigns) { try { window.renderCampaigns(); } catch (e) {} } else { window.location.reload(); }
  } catch (e) { showToast(e.message); }
};



// ---- cyber autofill: plan scan + commit UI ----
async function cyberRunPlan() {
  const st = $('cyberPlanStatus'), res = $('cyberPlanResults');
  if (st) st.textContent = 'scanning the registry…';
  const r = await fetch('/api/cyber2027/autofill/plan', { method: 'POST' });
  if (!r.ok) { if (st) st.textContent = 'scan failed to start (' + r.status + ')'; return; }
  const { job_id } = await r.json();
  for (let i = 0; i < 240; i++) {
    await new Promise(res2 => setTimeout(res2, 2000));
    const jr = await fetch('/api/cyber2027/autofill/jobs/' + job_id);
    if (!jr.ok) continue;
    const j = await jr.json();
    const c = j.counts || {};
    if (st) st.textContent = j.status === 'running'
      ? 'scanning… ' + (c.scanned || 0) + ' carriers evaluated'
      : '';
    if (j.status === 'completed' || j.status === 'failed') {
      if (j.status === 'failed') { if (st) st.textContent = 'scan failed: ' + (j.error || 'unknown'); return; }
      const rows = [['eligible — would enroll', c.eligible || 0], ['excluded', c.excluded || 0], ['held for review', c.held || 0],
                    ['already enrolled', c.already_enrolled_duplicate || 0], ['multi-DOT collapsed', c.multi_dot_collapsed || 0], ['total scanned', c.scanned || 0]];
      if (res) res.innerHTML = rows.map(([k, v]) => '<div class="bd-row"><span>' + k + '</span><strong>' + v + '</strong></div>').join('');
      const box = $('cyberCommitBox');
      if (box) box.style.display = (c.eligible || 0) > 0 ? '' : 'none';
      return;
    }
  }
  if (st) st.textContent = 'scan still running — reload the panel to check again';
}

async function cyberRunCommit() {
  const ev = ($('cyberCommitEvidence') || {}).value || '';
  const st = $('cyberCommitStatus');
  if (ev.trim().length < 10) { if (st) st.textContent = 'attestation too short — write the real basis'; return; }
  const btn = $('cyberCommitBtn');
  if (btn) btn.disabled = true;
  const r = await fetch('/api/cyber2027/autofill/commit', {
    method: 'POST', headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ permission_evidence: ev.trim(), confirm: true }),
  });
  if (!r.ok) {
    if (st) st.textContent = 'commit rejected (' + r.status + ')';
    if (btn) btn.disabled = false;
    return;
  }
  const { job_id } = await r.json();
  for (let i = 0; i < 600; i++) {
    await new Promise(res2 => setTimeout(res2, 2000));
    const jr = await fetch('/api/cyber2027/autofill/jobs/' + job_id);
    if (!jr.ok) continue;
    const j = await jr.json();
    const c = j.counts || {};
    if (st) st.textContent = j.status === 'running'
      ? 'enrolling… ' + (c.enrolled || 0) + ' enrolled of ' + (c.scanned || 0) + ' scanned'
      : j.status === 'completed'
        ? 'done — ' + (c.enrolled || 0) + ' enrolled, ' + (c.duplicate || 0) + ' already present, ' + (c.excluded || 0) + ' excluded, ' + (c.held || 0) + ' held'
        : 'commit failed: ' + (j.error || 'unknown');
    if (j.status !== 'running') {
      if (j.status === 'completed') loadCyberPanel().catch(() => {});
      return;
    }
  }
}

function wireCyberAutofill() {
  const pb = $('cyberPlanBtn');
  if (pb && !pb.dataset.wired) { pb.dataset.wired = '1'; pb.onclick = () => cyberRunPlan().catch(e => showToast(e.message)); }
  const cb = $('cyberCommitBtn');
  const cf = $('cyberCommitConfirm');
  if (cf && !cf.dataset.wired) { cf.dataset.wired = '1'; cf.onchange = () => { if (cb) cb.disabled = !cf.checked; }; }
  if (cb && !cb.dataset.wired) { cb.dataset.wired = '1'; cb.onclick = () => cyberRunCommit().catch(e => showToast(e.message)); }
}


// feature-flagged private preview: web-security header subscore, synthetic evidence only.
// invisible unless the server-side flag is on (404); one rendering truth — the server
// already applied the em-dash rules, the client just displays rows verbatim.
async function loadCyberHeaderPreview() {
  const card = $('cyberHeaderPreviewCard');
  const host = $('cyberHeaderPreview');
  if (!card || !host) return;
  const r = await fetch('/api/cyber2027/header-scoring-preview');
  if (!r.ok) { card.style.display = 'none'; return; }
  const d = await r.json();
  card.style.display = '';
  const escT = (s) => esc(String(s == null ? '' : s));
  const scenHtml = Object.entries(d.scenarios || {}).map(([name, s]) => {
    const rows = (s.rows || []).map(row =>
      `<div class="bd-row" style="display:flex;justify-content:space-between"><span style="font-size:12px">${escT(row.title)}</span><span style="font-size:12px;white-space:nowrap"><strong>${escT(row.display)}</strong><span class="muted"> /${row.max}</span></span></div>` +
      (row.decided ? '' : `<div class="bd-row"><span class="muted" style="font-size:11px;padding-left:8px">${escT(row.reason)}</span><span></span></div>`)
    ).join('');
    return `<div style="border:1px solid var(--border,#333);border-radius:8px;padding:10px;margin-bottom:10px">
      <div class="bd-row" style="display:flex;justify-content:space-between"><strong>${escT(name)}</strong><strong style="font-size:18px">${escT(s.display)}</strong></div>
      <div class="muted" style="font-size:11px;margin:2px 0 8px">${escT(s.reason)} · coverage ${s.coverage_pct}/100</div>
      ${rows}
    </div>`;
  }).join('');
  host.innerHTML =
    `<div class="muted" style="font-size:11px;margin-bottom:8px">${escT((d.scenarios && d.scenarios.strong && d.scenarios.strong.caveat) || '')}</div>` +
    scenHtml +
    `<div style="border-top:1px solid var(--border,#333);padding-top:8px;margin-top:4px">
      <div class="bd-row" style="display:flex;justify-content:space-between"><strong>Overall (draft guard demo)</strong><strong style="font-size:18px">${escT(d.overall_demo.display)}</strong></div>
      <div class="muted" style="font-size:11px">${escT(d.overall_demo.reason)}</div>
    </div>`;
}

var cmsState = { editing: null };
async function loadCmsContent() {
  const el = $('cmsList');
  if (!el) return;
  const r = await fetch('/api/cyber2027/content');
  if (!r.ok) { el.innerHTML = `<div class="muted">content management unavailable (${r.status})</div>`; return; }
  const data = await r.json();
  const recs = data.records || [];
  if (!recs.length) {
    el.innerHTML = '<div class="muted">no content overrides yet — the page renders its embedded defaults. Edit a key below to override.</div>' + cmsKeyButtons(recs);
  } else {
    el.innerHTML = recs.map(rec => {
      const state = rec.published ? (rec.draft && rec.draft !== rec.published ? 'published + draft changes' : 'published v' + rec.version) : 'draft only';
      return `<div style="display:flex;gap:8px;align-items:center;padding:4px 0;border-bottom:1px solid rgba(0,0,0,.06)">
        <code style="font-size:12px;width:170px">${esc(rec.key)}</code>
        <span class="muted" style="font-size:11px;width:150px">${state}</span>
        <span style="flex:1;font-size:12px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap">${esc((rec.draft || rec.published || '').slice(0, 80))}</span>
        <button class="button secondary" style="padding:2px 10px;font-size:12px" onclick="cmsEdit('${esc(rec.key)}')">Edit</button>
      </div>`;
    }).join('') + cmsKeyButtons(recs);
  }
}
function cmsKeyButtons(recs) {
  const existing = new Set((recs || []).map(r => r.key));
  const known = ['hero.A.headline','hero.A.sub','hero.B.headline','hero.B.sub','hero.C.headline','hero.C.sub','calc.headline','threats.headline','score.headline','proof.headline','services.headline','faq.headline'];
  const missing = known.filter(k => !existing.has(k));
  if (!missing.length) return '';
  return '<div style="margin-top:8px"><span class="muted" style="font-size:11px">start editing: </span>' +
    missing.map(k => `<button class="button secondary" style="padding:1px 8px;font-size:11px;margin:2px" onclick="cmsEdit('${k}')">${k}</button>`).join('') + '</div>';
}
window.cmsEdit = async function(key) {
  cmsState.editing = key;
  const r = await fetch('/api/cyber2027/content');
  const data = r.ok ? await r.json() : { records: [] };
  const rec = (data.records || []).find(x => x.key === key) || {};
  $('cmsEditor').style.display = 'block';
  $('cmsEditKey').textContent = key;
  $('cmsEditState').textContent = rec.published ? 'published v' + rec.version + (rec.draft !== rec.published ? ' — editing draft' : '') : 'never published';
  $('cmsEditText').value = rec.draft || '';
  $('cmsVersionList').innerHTML = '';
  $('cmsStatus').textContent = '';
  if (!$('cmsSaveDraft').dataset.wired) {
    $('cmsSaveDraft').dataset.wired = '1';
    $('cmsSaveDraft').addEventListener('click', async () => {
      const rr = await fetch('/api/cyber2027/content/' + encodeURIComponent(cmsState.editing), {
        method: 'PUT', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ text: $('cmsEditText').value })});
      $('cmsStatus').textContent = rr.ok ? 'draft saved — not public yet' : 'save failed (' + rr.status + ')';
      loadCmsContent().catch(() => {});
    });
    $('cmsPublish').addEventListener('click', async () => {
      await fetch('/api/cyber2027/content/' + encodeURIComponent(cmsState.editing), {
        method: 'PUT', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ text: $('cmsEditText').value })});
      const rr = await fetch('/api/cyber2027/content/' + encodeURIComponent(cmsState.editing) + '/publish', { method: 'POST' });
      $('cmsStatus').textContent = rr.ok ? 'PUBLISHED — live on the page now' : 'publish failed (' + rr.status + ')';
      loadCmsContent().catch(() => {});
    });
    $('cmsVersions').addEventListener('click', async () => {
      const rr = await fetch('/api/cyber2027/content/' + encodeURIComponent(cmsState.editing) + '/versions');
      const vd = rr.ok ? await rr.json() : { versions: [] };
      $('cmsVersionList').innerHTML = (vd.versions || []).map(v =>
        `<div style="padding:3px 0;border-top:1px solid rgba(0,0,0,.06)">v${v.version}: ${esc((v.text||'').slice(0,90))}
         <button class="button secondary" style="padding:1px 8px;font-size:11px" onclick="cmsRollback('${esc(cmsState.editing)}',${v.version})">rollback to this</button></div>`).join('') || '<span class="muted">no prior versions</span>';
    });
    $('cmsCancel').addEventListener('click', () => { $('cmsEditor').style.display = 'none'; });
  }
};
window.cmsRollback = async function(key, version) {
  const rr = await fetch('/api/cyber2027/content/' + encodeURIComponent(key) + '/rollback/' + version, { method: 'POST' });
  $('cmsStatus').textContent = rr.ok ? 'rolled back — live version updated' : 'rollback failed (' + rr.status + ')';
  loadCmsContent().catch(() => {});
};

async function loadCyberFunnel() {
  const el = $('cyberFunnel');
  if (!el) return;
  const daysSel = $('funnelDays');
  const days = daysSel ? daysSel.value : 7;
  if (daysSel && !daysSel.dataset.wired) {
    daysSel.dataset.wired = '1';
    daysSel.addEventListener('change', () => loadCyberFunnel().catch(() => {}));
  }
  const r = await fetch('/api/cyber2027/funnel?days=' + encodeURIComponent(days));
  if (!r.ok) { el.innerHTML = `<div class="muted">funnel unavailable (${r.status})</div>`; return; }
  const f = await r.json();
  if ($('funnelVisitors')) $('funnelVisitors').textContent = f.unique_visitors + ' unique visitors';
  if (!f.available || !f.steps || !f.steps.length) {
    el.innerHTML = '<div class="muted">no funnel events yet — events appear as visitors use the landing page</div>';
    $('cyberFunnelVariants').innerHTML = '';
    $('cyberFunnelSources').innerHTML = '';
    return;
  }
  const max = Math.max(...f.steps.map(s => s.unique_visitors), 1);
  let html = '';
  let prev = null;
  f.steps.forEach(s => {
    const pct = Math.round(100 * s.unique_visitors / max);
    const conv = prev ? Math.round(100 * s.unique_visitors / prev) : null;
    html += `<div style="display:flex;align-items:center;gap:10px;margin:3px 0">
      <span style="width:170px;font-size:12px">${esc(s.event)}</span>
      <span style="flex:1;background:var(--line,#22395c);height:14px;border-radius:4px;overflow:hidden"><span style="display:block;height:100%;width:${pct}%;background:#2ee6c8"></span></span>
      <span style="width:110px;text-align:right;font-size:12px">${s.unique_visitors}${conv !== null ? ` <span class="muted">(${conv}%)</span>` : ''}</span>
    </div>`;
    prev = s.unique_visitors || prev;
  });
  el.innerHTML = html;
  const bv = f.by_variant || {};
  const variants = Object.keys(bv);
  $('cyberFunnelVariants').innerHTML = variants.length
    ? '<div class="muted" style="font-size:12px;margin-bottom:4px"><strong>By hero variant</strong> — view / assessed / booking-click</div>' +
      variants.map(v => {
        const d = bv[v];
        return `<div style="font-size:12px;margin:2px 0"><strong>${esc(v)}</strong>: ${d.page_view||0} / ${d.assessment_completed||0} / ${d.booking_cta_click||0}</div>`;
      }).join('')
    : '';
  const bs = f.by_src || {};
  const srcs = Object.entries(bs).slice(0, 8);
  $('cyberFunnelSources').innerHTML = srcs.length
    ? '<div class="muted" style="font-size:12px;margin-bottom:4px"><strong>Top sources</strong></div>' +
      srcs.map(([s, n]) => `<div style="font-size:12px;margin:2px 0">${esc(s)}: ${n.unique_visitors||0}</div>`).join('')
    : '';
}

async function loadCyberPanel() {
  wireCyberAutofill();
  loadCyberHeaderPreview().catch(() => {});
  loadCyberPdfSettings().catch(() => {});
  loadCyberFunnel().catch(() => {});
  loadCmsContent().catch(() => {});
  const r = await fetch('/api/cyber2027/panel');
  if (!r.ok) {
    const errEl = $('cyberBreakdown');
    if (errEl) errEl.innerHTML = `<div class="muted">program panel unavailable (${r.status}) — the cybersecurity workspace may not be provisioned yet</div>`;
    return;
  }
  const p = await r.json();
  if ($('cyberFleetRule')) $('cyberFleetRule').textContent = p.fleet_rule || '';

  const bl = $('cyberBlockers');
  if (bl) {
    const rows = [];
    if (!p.postal_address_present) rows.push('BLOCKER: sender postal address missing — all live delivery holds (never prints placeholders)');
    if (!p.senders || !p.senders.length || !p.senders.some(s => s.enabled)) rows.push('BLOCKER: no enabled sender account in the cybersecurity workspace — nothing can dispatch');
    Object.entries(p.release_blockers || {}).forEach(([cid, arr]) => arr.forEach(b => rows.push(b)));
    if (p.program_paused) rows.push('Program is PAUSED by operator');
    bl.innerHTML = rows.map(x => `<div class="cyber-blocker">${esc(x)}</div>`).join('');
  }

  const bd = $('cyberBreakdown');
  if (bd) {
    const br = p.exclusion_breakdown || {};
    const total = {};
    let html = '';
    for (const bucket of ['eligible', 'excluded', 'held']) {
      const entries = Object.entries(br[bucket] || {});
      const sum = entries.reduce((a, [, n]) => a + n, 0);
      html += `<div class="bd-row"><strong>${bucket}</strong><strong>${sum}</strong></div>`;
      entries.slice(0, 8).forEach(([reason, n]) => {
        html += `<div class="bd-row"><span class="muted" style="font-size:12px">${esc(reason)}</span><span>${n}</span></div>`;
      });
    }
    bd.innerHTML = html || '<div class="muted">no audience records yet</div>';
  }

  const ph = $('cyberPhases');
  if (ph) {
    const ph2 = p.series_phases || {};
    ph.innerHTML = Object.entries(ph2).map(([k, n]) => `<div class="bd-row"><span>${esc(k)}</span><strong>${n}</strong></div>`).join('') || '<div class="muted">no active series</div>';
  }
  const sd = $('cyberSenders');
  if (sd) {
    sd.innerHTML = (p.senders || []).map(s => `<div class="bd-row"><span>${esc(s.sender_email)}</span><span>${s.enabled ? 'enabled' : 'disabled'} · cap ${s.daily_limit ?? '?'}</span></div>`).join('');
  }

  const ct = $('cyberContent');
  if (ct) {
    try {
      const cr = await fetch('/api/cyber2027/content');
      if (cr.ok) {
        const cdata = await cr.json();
        const recs = cdata.records || [];
        if (!recs.length) {
          ct.innerHTML = '<div class="muted">no content imported yet — run the manifest import</div>';
        } else {
          const kindLabel = { intro: 'Introductions', newsletter: 'Newsletters', alternate: 'Conditional items' };
          const groups = {};
          recs.forEach(r => { (groups[r.kind] = groups[r.kind] || []).push(r); });
          ct.innerHTML = Object.entries(groups).map(([kind, rs]) => {
            const rows = rs.map(r => {
              const subj = (r.subjects || []).map(s => `<div class="cyber-subj">• ${esc(s)}</div>`).join('');
              const note = r.internal_note ? `<div class="cyber-note">operator note: ${esc(r.internal_note)}</div>` : '';
              return `<details class="cyber-rec"><summary><strong>${esc(r.content_id)}</strong>${r.arm ? ' · arm ' + esc(r.arm) : ''}${r.step ? ' · step ' + r.step : ''}</summary>${subj}<pre class="cyber-body">${esc(r.body)}</pre>${note}</details>`;
            }).join('');
            return `<h4 class="cyber-kind">${kindLabel[kind] || kind} (${rs.length})</h4>${rows}`;
          }).join('');
        }
      } else {
        ct.innerHTML = `<div class="muted">copy unavailable (${cr.status})</div>`;
      }
    } catch (e) { ct.innerHTML = '<div class="muted">copy unavailable</div>'; }
  }

  const up = $('cyberUpcoming');
  if (up) {
    const rows = (p.upcoming || []).map(u => `<tr><td>${esc(u.legal_name || u.dot_number)}</td><td>${esc(u.arm)}</td><td>${esc(u.kind)} ${u.step_or_issue}</td><td>${esc(u.content_id)}</td><td class="${u.overdue_days > 0 ? 'overdue' : ''}">${esc(u.due)}${u.overdue_days > 0 ? ` (+${u.overdue_days}d)` : ''}</td></tr>`).join('');
    up.innerHTML = rows ? `<table><tr><th>Business</th><th>Arm</th><th>Message</th><th>Content</th><th>Due</th></tr>${rows}</table>` : '<div class="muted">nothing due</div>';
  }

  const kp = $('cyberKpis');
  if (kp) {
    const k = p.kpis_by_arm || {};
    const metrics = ['assigned_businesses', 'accepted_sends', 'interested_replies', 'score_requests', 'meetings', 'proposals', 'customers', 'bounces', 'complaints', 'optouts'];
    let html = '<div class="kpi-row"><strong>metric</strong><strong>A</strong><strong>B</strong></div>';
    metrics.forEach(m => {
      const fmt = v => (v === null || v === undefined) ? '—' : v;
      html += `<div class="kpi-row"><span>${m.replace(/_/g, ' ')}</span><span>${fmt((k.A || {})[m])}</span><span>${fmt((k.B || {})[m])}</span></div>`;
    });
    kp.innerHTML = html;
  }

  const ap = $('cyberApprovals');
  if (ap) {
    const labels = { c2a_forecast_verified: 'C2A: 2027 vendor forecast verified', c3_pricing_confirmed: 'C3A/B: illustrative pricing confirmed', c4_targets_confirmed: 'C4A: critical-incident targets confirmed' };
    ap.innerHTML = Object.entries(labels).map(([key, label]) => {
      const on = (p.content_approvals || {})[key];
      return `<label style="display:block;padding:4px 0"><input type="checkbox" data-cyber-approval="${key}" ${on ? 'checked' : ''}> ${esc(label)}</label>`;
    }).join('');
    ap.querySelectorAll('[data-cyber-approval]').forEach(cb => cb.addEventListener('change', async () => {
      await postJson('/api/cyber2027/approvals', { [cb.dataset.cyberApproval]: cb.checked });
      showToast(cb.checked ? 'approval recorded — content unblocked' : 'approval withdrawn — content holds');
      loadCyberPanel().catch(() => {});
    }));
  }

  const pauseBtn = $('cyberPauseBtn');
  if (pauseBtn && !pauseBtn._wired) {
    pauseBtn._wired = true;
    pauseBtn.addEventListener('click', async () => {
      const cur = pauseBtn.dataset.paused === '1';
      await postJson('/api/cyber2027/pause', { paused: !cur });
      showToast(!cur ? 'program paused' : 'program resumed');
      loadCyberPanel().catch(() => {});
    });
  }
  if (pauseBtn) {
    pauseBtn.dataset.paused = p.program_paused ? '1' : '0';
    pauseBtn.textContent = p.program_paused ? 'Resume program' : 'Pause program';
  }
  const recBtn = $('cyberReconcileBtn');
  if (recBtn && !recBtn._wired) {
    recBtn._wired = true;
    recBtn.addEventListener('click', async () => {
      const res = await postJson('/api/cyber2027/reconcile', {});
      showToast(`reconcile: ${res.series_processed} series processed`);
      loadCyberPanel().catch(() => {});
    });
  }
  const dryBtn = $('cyberDryRunBtn');
  if (dryBtn && !dryBtn._wired) {
    dryBtn._wired = true;
    dryBtn.addEventListener('click', async () => {
      const dots = ($('cyberDryRunInput').value || '').split(/\s+/).filter(Boolean);
      const out = $('cyberDryRunOut');
      if (!dots.length) { out.innerHTML = '<div class="muted">enter at least one DOT number</div>'; return; }
      try {
        const res = await postJson('/api/cyber2027/preview', { dot_numbers: dots });
        const counts = res.counts || {};
        let html = `<div class="bd-row"><strong>eligible ${counts.eligible || 0}</strong><strong>excluded ${counts.excluded || 0}</strong><strong>held ${counts.held || 0}</strong></div>`;
        ['eligible', 'excluded', 'held'].forEach(bucket => {
          (res[bucket] || []).slice(0, 20).forEach(x => {
            html += `<div class="bd-row"><span>${esc(String(x.dot_number))} ${esc((x.legal_name || '').slice(0, 30))}${x.arm ? ' · arm ' + x.arm : ''}${x.fleet ? ' · ' + x.fleet + ' trucks' : ''}</span><span class="muted" style="font-size:12px">${esc((x.reasons || [bucket])[0] || '')}</span></div>`;
          });
        });
        out.innerHTML = html;
      } catch (e) { out.innerHTML = `<div class="muted">${esc(e.message)}</div>`; }
    });
  }
}


// PDF report settings — workspace-isolated operator panel. Load fills the form,
// save posts only the editable fields; preview links render sample PDFs with the
// current saved settings applied (server-side, in-memory).
async function loadCyberPdfSettings() {
  const card = $('cyberPdfSettingsCard');
  if (!card) return;
  const r = await fetch('/api/cyber2027/pdf-report-settings');
  if (!r.ok) return; // endpoint absent (older deploy) — card stays hidden
  card.style.display = '';
  const d = await r.json();
  const s = d.settings || {};
  Object.keys(s).forEach(k => {
    const el = $('pdfSet_' + k);
    if (el) el.value = s[k];
  });
  const hist = $('pdfSettingsHistory');
  if (hist) {
    hist.textContent = d.version_count
      ? ('version history: ' + d.version_count + ' revisions — latest ' + ((d.history || [])[0] || {}).at || '')
      : 'no saved revisions yet';
  }
  const btn = $('pdfSettingsSave');
  if (btn && !btn.dataset.wired) {
    btn.dataset.wired = '1';
    btn.onclick = async () => {
      const payload = {};
      ['report_title','brand_line','advisor_name','advisor_title','phone','email','website','booking_url','score_url','disclaimer','template'].forEach(k => {
        const el = $('pdfSet_' + k);
        if (el) payload[k] = el.value;
      });
      const st = $('pdfSettingsStatus');
      try {
        const resp = await fetch('/api/cyber2027/pdf-report-settings', {
          method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify(payload),
        });
        if (!resp.ok) {
          const err = await resp.json().catch(() => ({}));
          throw new Error(err.detail || ('save failed ' + resp.status));
        }
        if (st) st.textContent = 'saved — new reports will use these settings';
        loadCyberPdfSettings().catch(() => {});
  loadCyberFunnel().catch(() => {});
      } catch (e) {
        if (st) st.textContent = String(e.message || e);
      }
    };
  }
  const mbox = $('pdfReportMetrics');
  if (mbox) {
    try {
      const mr = await fetch('/api/cyber2027/pdf-report-metrics');
      if (mr.ok) {
        const m = await mr.json();
        const t = m.totals || {};
        const rows = [
          ['assessments completed', t.assessments_completed],
          ['report requests', t.report_requests],
          ['reports generated', t.reports_generated],
          ['generation failures', t.report_failures],
          ['downloads', t.report_downloads],
          ['avg generation time', m.avg_generation_ms != null ? (m.avg_generation_ms + ' ms') : null],
          ['consultation CTA clicks', t.cta_clicks],
          ['assessment-to-CTA conversion', m.cta_conversion != null ? ((m.cta_conversion * 100).toFixed(1) + '%') : null],
        ].filter(r => r[1] != null);
        mbox.textContent = rows.length
          ? ('report analytics (last 30 days, aggregate only): ' + rows.map(r => r[0] + ' ' + r[1]).join(' · '))
          : 'report analytics: no activity yet';
      }
    } catch (e) { /* metrics display is best-effort */ }
  }
}
