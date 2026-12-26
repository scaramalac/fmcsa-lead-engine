(function (global) {
  'use strict';

  var STYLE_ID = 'qwen038-styles';

  function toText(value) {
    if (value === null || value === undefined) return '';
    return String(value);
  }

  function normalizeVersion(item) {
    var src = (item && typeof item === 'object') ? item : {};
    var rawVersion = Number(src.version);
    return {
      version: isFinite(rawVersion) ? rawVersion : 0,
      created_at: toText(src.created_at),
      body_len: Number(src.body_len || 0),
      active: !!src.active,
      name: toText(src.name),
      subject: toText(src.subject),
      body: src.body === undefined || src.body === null ? null : toText(src.body)
    };
  }

  function normalizeVersions(list) {
    var out = [];
    if (!Array.isArray(list)) return out;
    for (var i = 0; i < list.length; i++) out.push(normalizeVersion(list[i]));
    out.sort(function (a, b) { return b.version - a.version; });
    return out;
  }

  function splitLines(text) {
    var s = toText(text).replace(/\r\n/g, '\n').replace(/\r/g, '\n');
    if (s === '') return [];
    return s.split('\n');
  }

  function diffLines(leftText, rightText) {
    var left = splitLines(leftText);
    var right = splitLines(rightText);
    var n = left.length;
    var m = right.length;
    var dp = [];
    var i;
    var j;
    for (i = 0; i <= n; i++) {
      dp[i] = [];
      for (j = 0; j <= m; j++) dp[i][j] = 0;
    }
    for (i = n - 1; i >= 0; i--) {
      for (j = m - 1; j >= 0; j--) {
        if (left[i] === right[j]) dp[i][j] = dp[i + 1][j + 1] + 1;
        else dp[i][j] = dp[i + 1][j] >= dp[i][j + 1] ? dp[i + 1][j] : dp[i][j + 1];
      }
    }
    var out = [];
    i = 0;
    j = 0;
    while (i < n && j < m) {
      if (left[i] === right[j]) {
        out.push({ type: 'same', line: left[i], left_line: i + 1, right_line: j + 1 });
        i++; j++;
      } else if (dp[i + 1][j] >= dp[i][j + 1]) {
        out.push({ type: 'del', line: left[i], left_line: i + 1, right_line: null });
        i++;
      } else {
        out.push({ type: 'add', line: right[j], left_line: null, right_line: j + 1 });
        j++;
      }
    }
    while (i < n) {
      out.push({ type: 'del', line: left[i], left_line: i + 1, right_line: null });
      i++;
    }
    while (j < m) {
      out.push({ type: 'add', line: right[j], left_line: null, right_line: j + 1 });
      j++;
    }
    return out;
  }

  function ensureStyles(doc) {
    if (!doc || !doc.createElement) return;
    if (doc.getElementById && doc.getElementById(STYLE_ID)) return;
    var style = doc.createElement('style');
    style.id = STYLE_ID;
    style.setAttribute('data-qwen038', 'true');
    style.textContent = [
      '.qwen038-root{display:block;width:100%;max-width:100%;box-sizing:border-box;font-family:system-ui,-apple-system,Segoe UI,Roboto,Arial,sans-serif;color:#111827;line-height:1.4;}',
      '.qwen038-root *,.qwen038-root *::before,.qwen038-root *::after{box-sizing:border-box;}',
      '.qwen038-title{margin:0 0 4px 0;font-size:14px;font-weight:700;color:#111827;}',
      '.qwen038-help{margin:0 0 10px 0;font-size:12px;color:#6b7280;}',
      '.qwen038-layout{display:grid;grid-template-columns:minmax(220px,1fr) minmax(220px,1fr);gap:12px;}',
      '@media (max-width: 800px){.qwen038-layout{grid-template-columns:1fr;}}',
      '.qwen038-list{display:flex;flex-direction:column;gap:8px;}',
      '.qwen038-row{display:grid;grid-template-columns:1fr auto;gap:8px;align-items:stretch;padding:8px;border:1px solid #d1d5db;border-radius:8px;background:#ffffff;}',
      '.qwen038-row[data-selected="true"]{border-color:#4f46e5;box-shadow:inset 0 0 0 1px #4f46e5;background:#f8faff;}',
      '.qwen038-main{display:flex;flex-direction:column;align-items:flex-start;gap:3px;min-width:0;padding:6px 8px;border:0;background:transparent;color:inherit;text-align:left;cursor:pointer;min-height:30px;border-radius:6px;}',
      '.qwen038-main:focus-visible,.qwen038-compare:focus-visible{outline:3px solid #2563eb;outline-offset:2px;}',
      '.qwen038-ver{font-size:13px;font-weight:700;color:#111827;}',
      '.qwen038-meta{font-size:12px;color:#6b7280;overflow-wrap:anywhere;}',
      '.qwen038-badge{display:inline-block;padding:2px 6px;border-radius:999px;background:#dcfce7;color:#166534;font-size:11px;font-weight:700;}',
      '.qwen038-badge-inactive{background:#f3f4f6;color:#6b7280;}',
      '.qwen038-compare{min-width:44px;min-height:30px;padding:6px 10px;border:1px solid #9ca3af;border-radius:6px;background:#f9fafb;color:#111827;font-size:12px;cursor:pointer;align-self:center;}',
      '.qwen038-compare[aria-pressed="true"]{background:#eef2ff;border-color:#4f46e5;color:#312e81;}',
      '.qwen038-empty{padding:10px;border:1px dashed #d1d5db;border-radius:8px;color:#6b7280;font-size:13px;background:#fafafa;}',
      '.qwen038-diff-wrap{border:1px solid #d1d5db;border-radius:8px;background:#ffffff;min-width:0;overflow:hidden;}',
      '.qwen038-diff-head{padding:8px 10px;border-bottom:1px solid #e5e7eb;font-size:12px;font-weight:700;color:#374151;background:#f9fafb;}',
      '.qwen038-diff{margin:0;padding:0;max-height:320px;overflow:auto;font-family:ui-monospace,SFMono-Regular,Consolas,monospace;font-size:12px;line-height:1.5;}',
      '.qwen038-line{display:grid;grid-template-columns:28px 1fr;gap:8px;padding:2px 10px;white-space:pre-wrap;overflow-wrap:anywhere;border-bottom:1px solid #f3f4f6;}',
      '.qwen038-line-sign{font-weight:700;}',
      '.qwen038-line-same{background:#ffffff;color:#374151;}',
      '.qwen038-line-add{background:#ecfdf5;color:#166534;}',
      '.qwen038-line-del{background:#fef2f2;color:#991b1b;}',
      '.qwen038-status{margin-top:10px;font-size:12px;color:#6b7280;min-height:1.2em;}',
      'html.dark .qwen038-root{color:#e2e8f0;}',
      'html.dark .qwen038-title,html.dark .qwen038-ver{color:#f1f5f9;}',
      'html.dark .qwen038-ver{color:#f1f5f9;}',
      'html.dark .qwen038-help,html.dark .qwen038-meta,html.dark .qwen038-status{color:#94a3b8;}',
      'html.dark .qwen038-meta,.qwen038-status{color:#94a3b8;}',
      'html.dark .qwen038-row,html.dark .qwen038-diff-wrap{background:#162032;border-color:#2c3a55;}',
      'html.dark .qwen038-row[data-selected="true"]{background:#1d2a44;border-color:#818cf8;box-shadow:inset 0 0 0 1px #818cf8;}',
      'html.dark .qwen038-main:focus-visible,.qwen038-compare:focus-visible{outline:3px solid #a5b4fc;outline-offset:2px;}',
      'html.dark .qwen038-badge{background:#14532d;color:#86efac;}',
      'html.dark .qwen038-badge-inactive{background:#1f2937;color:#94a3b8;}',
      'html.dark .qwen038-compare{background:#1a2538;color:#e2e8f0;border-color:#3a4c6e;}',
      'html.dark .qwen038-compare[aria-pressed="true"]{background:#24345a;color:#c7d2fe;border-color:#818cf8;}',
      'html.dark .qwen038-empty{background:#111827;border-color:#374151;color:#94a3b8;}',
      'html.dark .qwen038-diff-head{background:#1a2538;border-bottom-color:#2c3a55;color:#e2e8f0;}',
      'html.dark .qwen038-line{border-bottom-color:#1f2a3d;}',
      'html.dark .qwen038-line-same{background:#162032;color:#cbd5e1;}',
      'html.dark .qwen038-line-add{background:#052e1a;color:#86efac;}',
      'html.dark .qwen038-line-del{background:#3b1212;color:#fca5a5;}'
    ].join('');
    var head = doc.head || doc.getElementsByTagName('head')[0] || doc.documentElement;
    if (head && head.appendChild) head.appendChild(style);
  }

  function clean(node) {
    while (node.firstChild) node.removeChild(node.firstChild);
  }

  function renderDiffLines(doc, diffEl, diff) {
    clean(diffEl);
    for (var i = 0; i < diff.length; i++) {
      var entry = diff[i];
      var row = doc.createElement('div');
      row.className = 'qwen038-line qwen038-line-' + entry.type;
      row.setAttribute('data-diff-type', entry.type);
      var sign = doc.createElement('span');
      sign.className = 'qwen038-line-sign';
      sign.textContent = entry.type === 'add' ? '+' : (entry.type === 'del' ? '-' : ' ');
      var text = doc.createElement('span');
      text.className = 'qwen038-line-text';
      text.textContent = entry.line;
      row.appendChild(sign);
      row.appendChild(text);
      diffEl.appendChild(row);
    }
    if (diff.length === 0) {
      var empty = doc.createElement('div');
      empty.className = 'qwen038-line qwen038-line-same';
      var sign0 = doc.createElement('span');
      sign0.className = 'qwen038-line-sign';
      sign0.textContent = ' ';
      var text0 = doc.createElement('span');
      text0.className = 'qwen038-line-text';
      text0.textContent = '(no content)';
      empty.appendChild(sign0);
      empty.appendChild(text0);
      diffEl.appendChild(empty);
    }
  }

  function renderVersionHistory(mount, input) {
    if (!mount || !mount.ownerDocument) return null;
    var doc = mount.ownerDocument;
    var opts = (input && typeof input === 'object') ? input : {};
    ensureStyles(doc);
    clean(mount);

    var versions = normalizeVersions(opts.versions);
    var byVersion = {};
    for (var vi = 0; vi < versions.length; vi++) byVersion[String(versions[vi].version)] = versions[vi];
    var selected = [];

    var root = doc.createElement('div');
    root.className = 'qwen038-root';
    root.setAttribute('role', 'region');
    root.setAttribute('aria-label', 'Template version history');

    var title = doc.createElement('h3');
    title.className = 'qwen038-title';
    title.textContent = 'Version history';
    root.appendChild(title);

    var help = doc.createElement('p');
    help.className = 'qwen038-help';
    help.textContent = 'Preview a version or select two versions to compare.';
    root.appendChild(help);

    var layout = doc.createElement('div');
    layout.className = 'qwen038-layout';
    root.appendChild(layout);

    var list = doc.createElement('div');
    list.className = 'qwen038-list';
    list.setAttribute('role', 'list');
    list.setAttribute('aria-label', 'Template versions');
    layout.appendChild(list);

    var diffWrap = doc.createElement('div');
    diffWrap.className = 'qwen038-diff-wrap';
    var diffHead = doc.createElement('div');
    diffHead.className = 'qwen038-diff-head';
    diffHead.textContent = 'Select two versions to compare';
    diffWrap.appendChild(diffHead);
    var diffEl = doc.createElement('div');
    diffEl.className = 'qwen038-diff';
    diffEl.setAttribute('aria-label', 'Version diff');
    diffWrap.appendChild(diffEl);
    layout.appendChild(diffWrap);

    var status = doc.createElement('div');
    status.className = 'qwen038-status';
    status.setAttribute('aria-live', 'polite');
    status.setAttribute('role', 'status');
    root.appendChild(status);

    var compareButtons = [];

    function getSelectedVersions() {
      var out = [];
      for (var i = 0; i < selected.length; i++) {
        var v = byVersion[String(selected[i])];
        if (v) out.push(v);
      }
      out.sort(function (a, b) { return a.version - b.version; });
      return out;
    }

    function updateCompareUi() {
      for (var i = 0; i < compareButtons.length; i++) {
        var btn = compareButtons[i];
        var ver = Number(btn.getAttribute('data-version'));
        var pressed = selected.indexOf(ver) >= 0;
        btn.setAttribute('aria-pressed', pressed ? 'true' : 'false');
        var row = btn.parentNode;
        if (row && row.setAttribute) row.setAttribute('data-selected', pressed ? 'true' : 'false');
      }
      var sel = getSelectedVersions();
      if (sel.length < 2) {
        diffHead.textContent = sel.length === 1 ? ('Selected v' + sel[0].version + '. Select one more version to compare.') : 'Select two versions to compare';
        clean(diffEl);
        return null;
      }
      var left = sel[0];
      var right = sel[1];
      var leftBody = left.body === null ? '' : left.body;
      var rightBody = right.body === null ? '' : right.body;
      var diff = diffLines(leftBody, rightBody);
      diffHead.textContent = 'Comparing v' + left.version + ' to v' + right.version;
      renderDiffLines(doc, diffEl, diff);
      status.textContent = 'Comparing version ' + left.version + ' and version ' + right.version + '.';
      return { left: left, right: right, diff: diff };
    }

    function toggleCompare(versionNum) {
      var idx = selected.indexOf(versionNum);
      if (idx >= 0) {
        selected.splice(idx, 1);
      } else {
        selected.push(versionNum);
        if (selected.length > 2) selected.shift();
      }
      var result = updateCompareUi();
      if (result && typeof opts.on_rollback_compare === 'function') {
        opts.on_rollback_compare(result);
      }
    }

    if (versions.length === 0) {
      var empty = doc.createElement('div');
      empty.className = 'qwen038-empty';
      empty.textContent = 'No versions yet.';
      list.appendChild(empty);
    }

    for (var i = 0; i < versions.length; i++) {
      (function (item) {
        var row = doc.createElement('div');
        row.className = 'qwen038-row';
        row.setAttribute('role', 'listitem');
        row.setAttribute('data-version', String(item.version));
        row.setAttribute('data-selected', 'false');

        var main = doc.createElement('button');
        main.type = 'button';
        main.className = 'qwen038-main';
        main.setAttribute('aria-label', 'Preview version ' + item.version);
        main.addEventListener('click', function () {
          status.textContent = 'Previewing version ' + item.version + '.';
          if (typeof opts.on_preview === 'function') opts.on_preview(item);
        });

        var ver = doc.createElement('div');
        ver.className = 'qwen038-ver';
        ver.textContent = 'Version ' + item.version;
        main.appendChild(ver);

        var meta = doc.createElement('div');
        meta.className = 'qwen038-meta';
        var created = item.created_at || 'unknown time';
        meta.textContent = created + ' · ' + String(item.body_len || 0) + ' chars';
        main.appendChild(meta);

        var badge = doc.createElement('span');
        badge.className = 'qwen038-badge ' + (item.active ? 'qwen038-badge-active' : 'qwen038-badge-inactive');
        badge.textContent = item.active ? 'Active' : 'Inactive';
        main.appendChild(badge);

        row.appendChild(main);

        var compareBtn = doc.createElement('button');
        compareBtn.type = 'button';
        compareBtn.className = 'qwen038-compare';
        compareBtn.textContent = 'Compare';
        compareBtn.setAttribute('aria-label', 'Compare version ' + item.version);
        compareBtn.setAttribute('aria-pressed', 'false');
        compareBtn.setAttribute('data-version', String(item.version));
        compareBtn.addEventListener('click', function () {
          toggleCompare(item.version);
        });
        compareButtons.push(compareBtn);
        row.appendChild(compareBtn);

        list.appendChild(row);
      })(versions[i]);
    }

    mount.appendChild(root);
    updateCompareUi();

    return {
      root: root,
      getSelectedVersions: getSelectedVersions,
      getDiff: function () {
        var sel = getSelectedVersions();
        if (sel.length < 2) return [];
        return diffLines(sel[0].body === null ? '' : sel[0].body, sel[1].body === null ? '' : sel[1].body);
      }
    };
  }

  var api = {
    renderVersionHistory: renderVersionHistory,
    diffLines: diffLines,
    splitLines: splitLines,
    normalizeVersions: normalizeVersions
  };
  if (typeof module !== 'undefined' && module.exports) {
    module.exports = api;
  }
  if (global) {
    global.renderVersionHistory = renderVersionHistory;
    global.Qwen038VersionHistory = api;
  }
})(typeof globalThis !== 'undefined' ? globalThis : this);