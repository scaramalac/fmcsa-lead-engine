(function (global) {
  'use strict';

  var STYLE_ID = 'qwen058-styles';
  var TOKEN_RE = /\{\{\s*([A-Za-z0-9_.-]+)\s*\}\}/g;

  function toText(v) { return v === null || v === undefined ? '' : String(v); }
  function normalizeDelay(v) {
    var n = Number(v);
    if (!isFinite(n) || n < 0) return 0;
    return Math.floor(n);
  }
  function humanDelay(days) {
    days = normalizeDelay(days);
    if (days === 0) return 'Day 0 (immediately)';
    if (days === 1) return 'Day 1 (1 day after previous step)';
    return 'Day ' + String(days) + ' (' + String(days) + ' days after previous step)';
  }
  function sampleValue(sample, key) {
    if (!sample || typeof sample !== 'object') return '';
    if (Object.prototype.hasOwnProperty.call(sample, key)) return toText(sample[key]);
    var lower = key.toLowerCase();
    for (var k in sample) {
      if (Object.prototype.hasOwnProperty.call(sample, k) && String(k).toLowerCase() === lower) return toText(sample[k]);
    }
    return '';
  }
  function splitTokens(text, sample) {
    var out = [];
    var src = toText(text);
    var last = 0;
    var m;
    TOKEN_RE.lastIndex = 0;
    while ((m = TOKEN_RE.exec(src)) !== null) {
      if (m.index > last) out.push({ type: 'text', value: src.slice(last, m.index) });
      var key = toText(m[1]).trim();
      var value = sampleValue(sample, key);
      if (value) out.push({ type: 'token-resolved', key: key, value: value });
      else out.push({ type: 'token-missing', key: key, value: '{{' + key + '}}' });
      last = TOKEN_RE.lastIndex;
    }
    if (last < src.length) out.push({ type: 'text', value: src.slice(last) });
    if (!out.length) out.push({ type: 'text', value: '' });
    return out;
  }
  function ensureStyles(doc) {
    if (!doc || !doc.createElement) return;
    if (doc.getElementById && doc.getElementById(STYLE_ID)) return;
    var style = doc.createElement('style');
    style.id = STYLE_ID;
    style.setAttribute('data-qwen058', 'true');
    style.textContent = [
      '.qwen058-root{display:block;width:100%;box-sizing:border-box;font-family:system-ui,-apple-system,Segoe UI,Roboto,Arial,sans-serif;color:#111827;line-height:1.4;}',
      '.qwen058-root *,.qwen058-root *::before,.qwen058-root *::after{box-sizing:border-box;}',
      '.qwen058-title{margin:0 0 4px 0;font-size:14px;font-weight:700;color:#111827;}',
      '.qwen058-help{margin:0 0 10px 0;font-size:12px;color:#6b7280;}',
      '.qwen058-list{display:flex;flex-direction:column;gap:10px;}',
      '.qwen058-step{border:1px solid #d1d5db;border-radius:8px;background:#ffffff;overflow:hidden;}',
      '.qwen058-toggle{width:100%;display:flex;align-items:flex-start;justify-content:space-between;gap:10px;padding:10px 12px;border:0;background:transparent;color:inherit;text-align:left;cursor:pointer;min-height:44px;}',
      '.qwen058-toggle:focus-visible{outline:3px solid #2563eb;outline-offset:-3px;}',
      '.qwen058-step-main{display:flex;flex-direction:column;gap:2px;min-width:0;}',
      '.qwen058-step-name{font-size:14px;font-weight:700;color:#111827;}',
      '.qwen058-step-delay{font-size:12px;color:#6b7280;}',
      '.qwen058-chev{font-size:12px;color:#6b7280;min-width:18px;text-align:right;padding-top:2px;}',
      '.qwen058-panel{display:none;padding:0 12px 12px 12px;border-top:1px solid #e5e7eb;}',
      '.qwen058-panel[data-open="true"]{display:block;}',
      '.qwen058-field{margin-top:10px;}',
      '.qwen058-label{font-size:11px;font-weight:700;color:#6b7280;text-transform:uppercase;letter-spacing:.02em;margin-bottom:4px;}',
      '.qwen058-subject,.qwen058-body{font-size:13px;color:#1f2937;white-space:pre-wrap;overflow-wrap:anywhere;word-break:break-word;}',
      '.qwen058-body{background:#f9fafb;border:1px solid #e5e7eb;border-radius:6px;padding:10px;min-height:44px;}',
      '.qwen058-token-resolved{background:#dbeafe;color:#1e40af;border-radius:3px;padding:0 2px;}',
      '.qwen058-token-missing{background:#fee2e2;color:#b91c1c;border-radius:3px;padding:0 2px;border:1px solid #fecaca;}',
      '.qwen058-empty{padding:10px;border:1px dashed #d1d5db;border-radius:8px;color:#6b7280;font-size:13px;background:#fafafa;}',
      '.qwen058-status{margin-top:10px;font-size:12px;color:#6b7280;min-height:1.2em;}',
      'html.dark .qwen058-root{color:#e2e8f0;}',
      'html.dark .qwen058-title,.qwen058-step-name{color:#f1f5f9;}',
      'html.dark .qwen058-step-name{color:#f1f5f9;}',
      'html.dark .qwen058-help,.qwen058-step-delay,.qwen058-chev,.qwen058-label,.qwen058-status{color:#94a3b8;}',
      'html.dark .qwen058-step-delay,.qwen058-chev,.qwen058-label,.qwen058-status{color:#94a3b8;}',
      'html.dark .qwen058-step{background:#162032;border-color:#2c3a55;}',
      'html.dark .qwen058-panel{border-top-color:#2c3a55;}',
      'html.dark .qwen058-subject,.qwen058-body{color:#e2e8f0;}',
      'html.dark .qwen058-body{background:#111b2e;border-color:#2c3a55;color:#e2e8f0;}',
      'html.dark .qwen058-token-resolved{background:#1e3a5f;color:#bfdbfe;}',
      'html.dark .qwen058-token-missing{background:#3b1212;color:#fca5a5;border-color:#7f1d1d;}',
      'html.dark .qwen058-empty{background:#111827;border-color:#374151;color:#94a3b8;}',
      'html.dark .qwen058-toggle:focus-visible{outline:3px solid #a5b4fc;outline-offset:-3px;}'
    ].join('');
    var head = doc.head || doc.getElementsByTagName('head')[0] || doc.documentElement;
    if (head && head.appendChild) head.appendChild(style);
  }

  function clean(node) { while (node.firstChild) node.removeChild(node.firstChild); }

  function appendTokens(el, text, sample, doc) {
    var parts = splitTokens(text, sample);
    for (var i = 0; i < parts.length; i++) {
      var p = parts[i];
      if (p.type === 'text') {
        el.appendChild(doc.createTextNode(p.value));
      } else {
        var span = doc.createElement('span');
        span.className = p.type === 'token-missing' ? 'qwen058-token-missing' : 'qwen058-token-resolved';
        span.textContent = p.value;
        span.setAttribute('data-token', p.key);
        span.setAttribute('data-token-state', p.type === 'token-missing' ? 'missing' : 'resolved');
        el.appendChild(span);
      }
    }
  }

  function normalizeStep(step, index) {
    var src = (step && typeof step === 'object') ? step : {};
    var name = toText(src.name || src.template_name || src.templateName || ('Step ' + String(index + 1))).trim();
    return {
      name: name || ('Step ' + String(index + 1)),
      delay_days: normalizeDelay(src.delay_days !== undefined ? src.delay_days : (src.delayDays !== undefined ? src.delayDays : src.delay)),
      subject: toText(src.subject),
      body: toText(src.body)
    };
  }

  function renderStepPreview(mount, input) {
    if (!mount || !mount.ownerDocument) return null;
    var doc = mount.ownerDocument;
    var opts = (input && typeof input === 'object') ? input : {};
    ensureStyles(doc);
    clean(mount);

    var steps = Array.isArray(opts.steps) ? opts.steps.map(normalizeStep) : [];
    var sample = (opts.sample_lead && typeof opts.sample_lead === 'object') ? opts.sample_lead : {};
    var open = {};

    var root = doc.createElement('div');
    root.className = 'qwen058-root';
    root.setAttribute('role', 'region');
    root.setAttribute('aria-label', 'Campaign step preview');

    var title = doc.createElement('h3');
    title.className = 'qwen058-title';
    title.textContent = 'Step preview';
    root.appendChild(title);

    var help = doc.createElement('p');
    help.className = 'qwen058-help';
    help.textContent = 'Expand a step to preview subject and body with sample lead values.';
    root.appendChild(help);

    var list = doc.createElement('div');
    list.className = 'qwen058-list';
    root.appendChild(list);

    var status = doc.createElement('div');
    status.className = 'qwen058-status';
    status.setAttribute('aria-live', 'polite');
    status.setAttribute('role', 'status');
    root.appendChild(status);

    if (!steps.length) {
      var empty = doc.createElement('div');
      empty.className = 'qwen058-empty';
      empty.textContent = 'No steps to preview.';
      list.appendChild(empty);
    }

    for (var i = 0; i < steps.length; i++) {
      (function (index) {
        var step = steps[index];
        var item = doc.createElement('div');
        item.className = 'qwen058-step';
        item.setAttribute('data-step-index', String(index));

        var btn = doc.createElement('button');
        btn.type = 'button';
        btn.className = 'qwen058-toggle';
        btn.setAttribute('aria-expanded', 'false');
        btn.setAttribute('aria-controls', 'qwen058-panel-' + String(index));
        btn.setAttribute('aria-label', 'Toggle preview for step ' + String(index + 1));

        var main = doc.createElement('div');
        main.className = 'qwen058-step-main';
        var name = doc.createElement('div');
        name.className = 'qwen058-step-name';
        name.textContent = 'Step ' + String(index + 1) + ': ' + step.name;
        main.appendChild(name);
        var delay = doc.createElement('div');
        delay.className = 'qwen058-step-delay';
        delay.textContent = humanDelay(step.delay_days);
        main.appendChild(delay);
        btn.appendChild(main);

        var chev = doc.createElement('span');
        chev.className = 'qwen058-chev';
        chev.textContent = '▸';
        btn.appendChild(chev);
        item.appendChild(btn);

        var panel = doc.createElement('div');
        panel.className = 'qwen058-panel';
        panel.id = 'qwen058-panel-' + String(index);
        panel.setAttribute('data-open', 'false');

        var subjField = doc.createElement('div');
        subjField.className = 'qwen058-field';
        var subjLabel = doc.createElement('div');
        subjLabel.className = 'qwen058-label';
        subjLabel.textContent = 'Subject';
        subjField.appendChild(subjLabel);
        var subj = doc.createElement('div');
        subj.className = 'qwen058-subject';
        appendTokens(subj, step.subject || '(no subject)', sample, doc);
        subjField.appendChild(subj);
        panel.appendChild(subjField);

        var bodyField = doc.createElement('div');
        bodyField.className = 'qwen058-field';
        var bodyLabel = doc.createElement('div');
        bodyLabel.className = 'qwen058-label';
        bodyLabel.textContent = 'Body';
        bodyField.appendChild(bodyLabel);
        var body = doc.createElement('div');
        body.className = 'qwen058-body';
        appendTokens(body, step.body || '(no body)', sample, doc);
        bodyField.appendChild(body);
        panel.appendChild(bodyField);

        btn.addEventListener('click', function () {
          var isOpen = !!open[index];
          open[index] = !isOpen;
          btn.setAttribute('aria-expanded', open[index] ? 'true' : 'false');
          panel.setAttribute('data-open', open[index] ? 'true' : 'false');
          chev.textContent = open[index] ? '▾' : '▸';
          status.textContent = (open[index] ? 'Expanded' : 'Collapsed') + ' step ' + String(index + 1) + '.';
        });

        item.appendChild(panel);
        list.appendChild(item);
      })(i);
    }

    mount.appendChild(root);
    return { root: root, getSteps: function () { return steps.slice(); } };
  }

  var api = { renderStepPreview: renderStepPreview, splitTokens: splitTokens, humanDelay: humanDelay };
  if (typeof module !== 'undefined' && module.exports) module.exports = api;
  if (global) {
    global.renderStepPreview = renderStepPreview;
    global.Qwen058StepPreview = api;
  }
})(typeof globalThis !== 'undefined' ? globalThis : this);