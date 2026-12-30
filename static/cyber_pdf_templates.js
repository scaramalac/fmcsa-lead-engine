
// n2: PDF report template selector (standard/compact). Injects into existing settings panel.
(function () {
  function ensureTemplateField() {
    const form = document.getElementById('pdfSettingsForm');
    if (!form || document.getElementById('pdfSet_template')) return;
    const label = document.createElement('label');
    label.textContent = 'Report template';
    const sel = document.createElement('select');
    sel.id = 'pdfSet_template';
    sel.className = 'input';
    const optStd = document.createElement('option');
    optStd.value = 'standard';
    optStd.textContent = 'Standard (full layout)';
    const optCompact = document.createElement('option');
    optCompact.value = 'compact';
    optCompact.textContent = 'Compact (tighter, 6-9 pages)';
    sel.appendChild(optStd);
    sel.appendChild(optCompact);
    label.appendChild(sel);
    form.appendChild(label);
  }

  async function loadTemplate() {
    ensureTemplateField();
    const sel = document.getElementById('pdfSet_template');
    if (!sel) return;
    try {
      const r = await fetch('/api/cyber2027/pdf-report-settings');
      if (!r.ok) return;
      const d = await r.json();
      const t = (d.settings || {}).template || 'standard';
      sel.value = (t === 'compact') ? 'compact' : 'standard';
    } catch (e) { /* best-effort */ }
  }

  function wireSave() {
    const btn = document.getElementById('pdfSettingsSave');
    const sel = () => document.getElementById('pdfSet_template');
    if (!btn || btn.dataset.templateWired) return;
    btn.dataset.templateWired = '1';
    // Wrap existing onclick to include template. app.js sets btn.onclick.
    const prev = btn.onclick;
    btn.onclick = async function (ev) {
      // If app.js handler runs it will save other fields; we follow up with template save.
      if (typeof prev === 'function') {
        await prev.call(this, ev);
      }
      const s = sel();
      if (!s) return;
      const st = document.getElementById('pdfSettingsStatus');
      try {
        const resp = await fetch('/api/cyber2027/pdf-report-settings', {
          method: 'POST',
          headers: {'Content-Type': 'application/json'},
          body: JSON.stringify({template: s.value})
        });
        if (!resp.ok) {
          const err = await resp.json().catch(() => ({}));
          throw new Error(err.detail || ('template save failed ' + resp.status));
        }
        if (st && !/failed/i.test(st.textContent || '')) {
          st.textContent = 'saved - new reports will use these settings (template: ' + s.value + ')';
        }
      } catch (e) {
        if (st) st.textContent = String(e.message || e);
      }
    };
  }

  function wirePreviews() {
    // append template to preview links when clicked
    document.querySelectorAll('a[href*="/api/cyber2027/pdf-report-preview"]').forEach(a => {
      if (a.dataset.templateWired) return;
      a.dataset.templateWired = '1';
      a.addEventListener('click', function (ev) {
        const sel = document.getElementById('pdfSet_template');
        if (!sel) return;
        const url = new URL(a.href, window.location.origin);
        url.searchParams.set('template', sel.value || 'standard');
        a.href = url.toString();
      });
    });
  }

  function init() {
    ensureTemplateField();
    wireSave();
    wirePreviews();
    // load after app.js populates
    setTimeout(loadTemplate, 800);
    setTimeout(loadTemplate, 2500);
  }

  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', init);
  else init();
})();
