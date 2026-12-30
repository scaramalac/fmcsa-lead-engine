// n2-06: PDF report template selector (standard/compact).
// Allowed-file injection: adds a Template control to the existing PDF Report Settings
// panel and threads it through the existing load/save endpoints. This file is not
// referenced by static/index.html (index.html not in n2-06 allowed files); to activate,
// add: <script src="/static/cyber_pdf_settings.js"></script> near the other static scripts.
// Server-side template validation/storage and report rendering work without this UI.
(function () {
  'use strict';
  function qs(id) { return document.getElementById(id); }
  function ensureField() {
    var card = qs('cyberPdfSettingsCard');
    if (!card || qs('pdfSet_template')) return;
    var grid = card.querySelector('.grid2');
    if (!grid) return;
    var label = document.createElement('label');
    label.innerHTML = 'Template<select id="pdfSet_template" class="input">'
      + '<option value="standard">Standard (full report)</option>'
      + '<option value="compact">Compact (tighter layout)</option>'
      + '</select>';
    grid.insertBefore(label, grid.firstChild);
  }
  function patchLoad() {
    var _load = window.loadCyberPdfSettings;
    if (typeof _load !== 'function' || _load.__n2TemplatePatched) return;
    var wrapped = async function () {
      await _load.apply(this, arguments);
      ensureField();
      try {
        var r = await fetch('/api/cyber2027/pdf-settings');
        if (!r.ok) return;
        var j = await r.json();
        var s = j.settings || j || {};
        var el = qs('pdfSet_template');
        if (el) el.value = (s.template === 'compact') ? 'compact' : 'standard';
      } catch (e) { /* best-effort */ }
    };
    wrapped.__n2TemplatePatched = true;
    window.loadCyberPdfSettings = wrapped;
  }
  function patchSave() {
    // Hook the save button click by capturing the payload at fetch time.
    var _fetch = window.fetch;
    if (_fetch.__n2TemplatePatched) return;
    var wrapped = function (input, init) {
      try {
        var url = (typeof input === 'string') ? input : (input && input.url) || '';
        if (url.indexOf('/api/cyber2027/pdf-settings') !== -1 && init && init.method === 'POST' && typeof init.body === 'string') {
          var body = JSON.parse(init.body);
          var el = qs('pdfSet_template');
          if (el && !body.template) body.template = el.value || 'standard';
          init = Object.assign({}, init, { body: JSON.stringify(body) });
        }
      } catch (e) { /* pass through */ }
      return _fetch.call(this, input, init);
    };
    wrapped.__n2TemplatePatched = true;
    window.fetch = wrapped;
  }
  function init() {
    ensureField();
    patchLoad();
    patchSave();
  }
  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', init);
  else init();
})();
