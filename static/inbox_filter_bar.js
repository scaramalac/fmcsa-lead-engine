(function (global) {
  'use strict';

  var STYLE_ID = 'qwen053-styles';
  var CLASSIFICATION = ['positive', 'negative', 'ooo', 'unclassified'];
  var SLA = ['overdue', 'met', 'pending'];
  var ASSIGNMENT = ['mine', 'unassigned', 'all'];

  function toText(v) { return v === null || v === undefined ? '' : String(v); }
  function norm(v) { return toText(v).trim().toLowerCase(); }

  function uniq(values, allowed) {
    var out = [];
    if (!Array.isArray(values)) return out;
    for (var i = 0; i < values.length; i++) {
      var n = norm(values[i]);
      if (n && allowed.indexOf(n) >= 0 && out.indexOf(n) < 0) out.push(n);
    }
    return out;
  }

  function ensureStyles(doc) {
    if (!doc || !doc.createElement) return;
    if (doc.getElementById && doc.getElementById(STYLE_ID)) return;
    var style = doc.createElement('style');
    style.id = STYLE_ID;
    style.setAttribute('data-qwen053', 'true');
    style.textContent = [
      '.qwen053-root{display:block;width:100%;box-sizing:border-box;font-family:system-ui,-apple-system,Segoe UI,Roboto,Arial,sans-serif;color:#111827;}',
      '.qwen053-root *,.qwen053-root *::before,.qwen053-root *::after{box-sizing:border-box;}',
      '.qwen053-groups{display:flex;flex-wrap:wrap;gap:14px;align-items:flex-start;}',
      '.qwen053-group{min-width:180px;flex:1 1 220px;}',
      '.qwen053-label{margin:0 0 6px 0;font-size:12px;font-weight:700;color:#374151;text-transform:uppercase;letter-spacing:.02em;}',
      '.qwen053-pills{display:flex;flex-wrap:wrap;gap:8px;}',
      '.qwen053-pill{min-width:44px;min-height:30px;padding:6px 12px;border:1px solid #9ca3af;border-radius:999px;background:#f9fafb;color:#1f2937;font-size:13px;line-height:1.2;cursor:pointer;}',
      '.qwen053-pill[aria-pressed="true"]{background:#1d4ed8;border-color:#1d4ed8;color:#ffffff;}',
      '.qwen053-pill:focus-visible{outline:3px solid #2563eb;outline-offset:2px;}',
      '.qwen053-status{margin-top:10px;font-size:12px;color:#6b7280;min-height:1.2em;}',
      'html.dark .qwen053-root{color:#e2e8f0;}',
      'html.dark .qwen053-label{color:#cbd5e1;}',
      'html.dark .qwen053-pill{background:#1a2538;border-color:#3a4c6e;color:#e2e8f0;}',
      'html.dark .qwen053-pill[aria-pressed="true"]{background:#4f46e5;border-color:#6366f1;color:#ffffff;}',
      'html.dark .qwen053-pill:focus-visible{outline:3px solid #a5b4fc;outline-offset:2px;}',
      'html.dark .qwen053-status{color:#94a3b8;}'
    ].join('');
    var head = doc.head || doc.getElementsByTagName('head')[0] || doc.documentElement;
    if (head && head.appendChild) head.appendChild(style);
  }

  function clean(node) { while (node.firstChild) node.removeChild(node.firstChild); }

  function normalizeActive(input) {
    var src = (input && typeof input === 'object') ? input : {};
    var assignment = norm(src.assignment);
    if (ASSIGNMENT.indexOf(assignment) < 0) assignment = 'all';
    return {
      classification: uniq(src.classification, CLASSIFICATION),
      sla: uniq(src.sla, SLA),
      assignment: assignment
    };
  }

  function labelFor(value) {
    var map = { positive: 'Positive', negative: 'Negative', ooo: 'OOO', unclassified: 'Unclassified', overdue: 'Overdue', met: 'Met', pending: 'Pending', mine: 'Mine', unassigned: 'Unassigned', all: 'All' };
    return map[value] || value;
  }

  function renderInboxFilterBar(mount, input) {
    if (!mount || !mount.ownerDocument) return null;
    var doc = mount.ownerDocument;
    var opts = (input && typeof input === 'object') ? input : {};
    ensureStyles(doc);
    clean(mount);

    var active = normalizeActive(opts.active);
    var root = doc.createElement('div');
    root.className = 'qwen053-root';
    root.setAttribute('role', 'region');
    root.setAttribute('aria-label', 'Inbox filters');

    var groups = doc.createElement('div');
    groups.className = 'qwen053-groups';
    root.appendChild(groups);

    var status = doc.createElement('div');
    status.className = 'qwen053-status';
    status.setAttribute('aria-live', 'polite');
    status.setAttribute('role', 'status');
    root.appendChild(status);

    var refs = { classification: {}, sla: {}, assignment: {} };

    function snapshot() {
      return { classification: active.classification.slice(), sla: active.sla.slice(), assignment: active.assignment };
    }

    function emit() {
      if (typeof opts.on_change === 'function') opts.on_change(snapshot());
    }

    function updateStatus() {
      status.textContent = 'Classification: ' + (active.classification.join(', ') || 'any') + ' | SLA: ' + (active.sla.join(', ') || 'any') + ' | Assignment: ' + active.assignment;
    }

    function sync() {
      for (var c = 0; c < CLASSIFICATION.length; c++) refs.classification[CLASSIFICATION[c]].setAttribute('aria-pressed', active.classification.indexOf(CLASSIFICATION[c]) >= 0 ? 'true' : 'false');
      for (var s = 0; s < SLA.length; s++) refs.sla[SLA[s]].setAttribute('aria-pressed', active.sla.indexOf(SLA[s]) >= 0 ? 'true' : 'false');
      for (var a = 0; a < ASSIGNMENT.length; a++) refs.assignment[ASSIGNMENT[a]].setAttribute('aria-pressed', active.assignment === ASSIGNMENT[a] ? 'true' : 'false');
      updateStatus();
    }

    function toggleMulti(groupName, value) {
      var arr = active[groupName];
      var idx = arr.indexOf(value);
      if (idx >= 0) arr.splice(idx, 1); else arr.push(value);
      sync();
      emit();
    }

    function setAssignment(value) {
      active.assignment = value;
      sync();
      emit();
    }

    function makeGroup(title, values, groupName, multi) {
      var group = doc.createElement('div');
      group.className = 'qwen053-group';
      var label = doc.createElement('div');
      label.className = 'qwen053-label';
      label.textContent = title;
      group.appendChild(label);
      var pills = doc.createElement('div');
      pills.className = 'qwen053-pills';
      pills.setAttribute('role', 'group');
      pills.setAttribute('aria-label', title);
      group.appendChild(pills);
      for (var i = 0; i < values.length; i++) {
        (function (value) {
          var btn = doc.createElement('button');
          btn.type = 'button';
          btn.className = 'qwen053-pill';
          btn.textContent = labelFor(value);
          btn.setAttribute('aria-label', title + ': ' + labelFor(value));
          btn.setAttribute('aria-pressed', 'false');
          btn.addEventListener('click', function () {
            if (multi) toggleMulti(groupName, value); else setAssignment(value);
          });
          refs[groupName][value] = btn;
          pills.appendChild(btn);
        })(values[i]);
      }
      groups.appendChild(group);
    }

    makeGroup('Classification', CLASSIFICATION, 'classification', true);
    makeGroup('SLA state', SLA, 'sla', true);
    makeGroup('Assignment', ASSIGNMENT, 'assignment', false);
    sync();
    mount.appendChild(root);

    return {
      getActive: snapshot,
      setActive: function (next) { active = normalizeActive(next); sync(); }
    };
  }

  var api = { renderInboxFilterBar: renderInboxFilterBar };
  if (typeof module !== 'undefined' && module.exports) module.exports = api;
  if (global) {
    global.renderInboxFilterBar = renderInboxFilterBar;
    global.Qwen053InboxFilterBar = api;
  }
})(typeof globalThis !== 'undefined' ? globalThis : this);