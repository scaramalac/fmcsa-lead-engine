(function (global) {
  'use strict';

  var STYLE_ID = 'qwen013-styles';

  function toText(value) {
    if (value === null || value === undefined) return '';
    return String(value);
  }

  function normalizeTag(value) {
    return toText(value).trim().toLowerCase();
  }

  function normalizeTags(values) {
    var out = [];
    if (!Array.isArray(values)) return out;
    for (var i = 0; i < values.length; i++) {
      var tag = normalizeTag(values[i]);
      if (tag && out.indexOf(tag) < 0) out.push(tag);
    }
    return out;
  }

  function ensureStyles(doc) {
    if (!doc || !doc.createElement) return;
    if (doc.getElementById && doc.getElementById(STYLE_ID)) return;
    var style = doc.createElement('style');
    style.id = STYLE_ID;
    style.setAttribute('data-qwen013', 'true');
    style.textContent = [
      '.qwen013-root{display:block;width:100%;max-width:100%;box-sizing:border-box;font-family:system-ui,-apple-system,Segoe UI,Roboto,Arial,sans-serif;color:#111827;line-height:1.4;}',
      '.qwen013-root *,.qwen013-root *::before,.qwen013-root *::after{box-sizing:border-box;}',
      '.qwen013-groups{display:grid;gap:16px;grid-template-columns:repeat(auto-fit,minmax(220px,1fr));}',
      '.qwen013-group{border:1px solid #d1d5db;border-radius:8px;padding:12px;background:#ffffff;min-width:0;}',
      '.qwen013-title{margin:0 0 4px 0;font-size:14px;font-weight:700;color:#111827;}',
      '.qwen013-help{margin:0 0 10px 0;font-size:12px;color:#6b7280;}',
      '.qwen013-tags{display:flex;flex-wrap:wrap;gap:8px;min-width:0;}',
      '.qwen013-tag{min-width:44px;min-height:32px;padding:7px 10px;border:1px solid #9ca3af;border-radius:999px;background:#f9fafb;color:#1f2937;font-size:13px;line-height:1.2;cursor:pointer;max-width:100%;overflow-wrap:anywhere;}',
      '.qwen013-tag[aria-pressed="true"]{background:#1d4ed8;border-color:#1d4ed8;color:#ffffff;}',
      '.qwen013-tag[aria-disabled="true"]{background:#f3f4f6;border-color:#d1d5db;color:#9ca3af;cursor:not-allowed;}',
      '.qwen013-tag:focus-visible{outline:3px solid #2563eb;outline-offset:2px;}',
      '.qwen013-empty{font-size:13px;color:#6b7280;}',
      '.qwen013-status{margin-top:10px;font-size:12px;color:#6b7280;min-height:1.2em;}',
      'html.dark .qwen013-root{color:#e2e8f0;}',
      'html.dark .qwen013-group{background:#162032;border-color:#2c3a55;}',
      'html.dark .qwen013-title{color:#f1f5f9;}',
      'html.dark .qwen013-help{color:#94a3b8;}',
      'html.dark .qwen013-tag{background:#1a2538;border-color:#3a4c6e;color:#e2e8f0;}',
      'html.dark .qwen013-tag[aria-pressed="true"]{background:#4f46e5;border-color:#6366f1;color:#ffffff;}',
      'html.dark .qwen013-tag[aria-disabled="true"]{background:#111827;border-color:#2c3a55;color:#6b7280;}',
      'html.dark .qwen013-tag:focus-visible{outline:3px solid #a5b4fc;outline-offset:2px;}',
      'html.dark .qwen013-empty{color:#94a3b8;}',
      'html.dark .qwen013-status{color:#94a3b8;}'
    ].join('');
    var head = doc.head || doc.getElementsByTagName('head')[0] || doc.documentElement;
    if (head && head.appendChild) head.appendChild(style);
  }

  function clean(node) {
    while (node.firstChild) node.removeChild(node.firstChild);
  }

  function contains(list, value) {
    return list.indexOf(value) >= 0;
  }

  function removeValue(list, value) {
    var out = [];
    for (var i = 0; i < list.length; i++) {
      if (list[i] !== value) out.push(list[i]);
    }
    return out;
  }

  function emitChange(opts, selectedInclude, selectedExclude) {
    if (typeof opts.on_change === 'function') {
      opts.on_change({
        tags_include: selectedInclude.join(','),
        tags_exclude: selectedExclude.join(',')
      });
    }
  }

  function renderGroup(doc, config) {
    var group = doc.createElement('section');
    group.className = 'qwen013-group';

    var title = doc.createElement('h3');
    title.className = 'qwen013-title';
    title.textContent = config.title;
    group.appendChild(title);

    var help = doc.createElement('p');
    help.className = 'qwen013-help';
    help.textContent = config.help;
    group.appendChild(help);

    var tagsWrap = doc.createElement('div');
    tagsWrap.className = 'qwen013-tags';
    tagsWrap.setAttribute('role', 'group');
    tagsWrap.setAttribute('aria-label', config.title);
    group.appendChild(tagsWrap);

    var buttons = [];
    if (config.tags.length === 0) {
      var empty = doc.createElement('div');
      empty.className = 'qwen013-empty';
      empty.textContent = 'No tags available';
      tagsWrap.appendChild(empty);
    } else {
      for (var i = 0; i < config.tags.length; i++) {
        (function (tag) {
          var btn = doc.createElement('button');
          btn.type = 'button';
          btn.className = 'qwen013-tag';
          btn.textContent = tag;
          btn.setAttribute('aria-pressed', 'false');
          btn.setAttribute('aria-disabled', 'false');
          btn.setAttribute('aria-label', config.title + ': ' + tag);
          btn.addEventListener('click', function () {
            if (btn.getAttribute('aria-disabled') === 'true') return;
            config.onToggle(tag);
          });
          btn.__qwen013Tag = tag;
          buttons.push(btn);
          tagsWrap.appendChild(btn);
        })(config.tags[i]);
      }
    }

    return { group: group, buttons: buttons };
  }

  function syncButtons(includeButtons, excludeButtons, selectedInclude, selectedExclude) {
    for (var i = 0; i < includeButtons.length; i++) {
      var iTag = includeButtons[i].__qwen013Tag;
      var iSelected = contains(selectedInclude, iTag);
      var iBlocked = contains(selectedExclude, iTag);
      includeButtons[i].setAttribute('aria-pressed', iSelected ? 'true' : 'false');
      includeButtons[i].setAttribute('aria-disabled', iBlocked ? 'true' : 'false');
      includeButtons[i].disabled = iBlocked;
    }
    for (var j = 0; j < excludeButtons.length; j++) {
      var eTag = excludeButtons[j].__qwen013Tag;
      var eSelected = contains(selectedExclude, eTag);
      var eBlocked = contains(selectedInclude, eTag);
      excludeButtons[j].setAttribute('aria-pressed', eSelected ? 'true' : 'false');
      excludeButtons[j].setAttribute('aria-disabled', eBlocked ? 'true' : 'false');
      excludeButtons[j].disabled = eBlocked;
    }
  }

  function renderAudienceFilterPanel(container, input) {
    if (!container || !container.ownerDocument) return null;
    var doc = container.ownerDocument;
    var opts = (input && typeof input === 'object') ? input : {};
    ensureStyles(doc);
    clean(container);

    var available = normalizeTags(opts.available_tags);
    var selectedInclude = normalizeTags(opts.selected_include).filter(function (tag) { return contains(available, tag); });
    var selectedExclude = normalizeTags(opts.selected_exclude).filter(function (tag) { return contains(available, tag); });

    var filteredInclude = [];
    for (var ii = 0; ii < selectedInclude.length; ii++) {
      if (!contains(selectedExclude, selectedInclude[ii])) filteredInclude.push(selectedInclude[ii]);
    }
    selectedInclude = filteredInclude;
    selectedExclude = selectedExclude.filter(function (tag) { return !contains(selectedInclude, tag); });

    var root = doc.createElement('div');
    root.className = 'qwen013-root';
    root.setAttribute('role', 'region');
    root.setAttribute('aria-label', 'Audience filter panel');

    var groups = doc.createElement('div');
    groups.className = 'qwen013-groups';

    var status = doc.createElement('div');
    status.className = 'qwen013-status';
    status.setAttribute('aria-live', 'polite');
    status.setAttribute('role', 'status');

    function updateStatus() {
      status.textContent = 'Include: ' + (selectedInclude.join(', ') || 'none') + ' | Exclude: ' + (selectedExclude.join(', ') || 'none');
    }

    var includeGroup = renderGroup(doc, {
      title: 'Include tags',
      help: 'Leads must match these tags.',
      tags: available,
      onToggle: function (tag) {
        if (contains(selectedExclude, tag)) return;
        if (contains(selectedInclude, tag)) {
          selectedInclude = removeValue(selectedInclude, tag);
        } else {
          selectedInclude = selectedInclude.concat([tag]);
        }
        syncButtons(includeGroup.buttons, excludeGroup.buttons, selectedInclude, selectedExclude);
        updateStatus();
        emitChange(opts, selectedInclude, selectedExclude);
      }
    });

    var excludeGroup = renderGroup(doc, {
      title: 'Exclude tags',
      help: 'Leads with these tags are excluded.',
      tags: available,
      onToggle: function (tag) {
        if (contains(selectedInclude, tag)) return;
        if (contains(selectedExclude, tag)) {
          selectedExclude = removeValue(selectedExclude, tag);
        } else {
          selectedExclude = selectedExclude.concat([tag]);
        }
        syncButtons(includeGroup.buttons, excludeGroup.buttons, selectedInclude, selectedExclude);
        updateStatus();
        emitChange(opts, selectedInclude, selectedExclude);
      }
    });

    groups.appendChild(includeGroup.group);
    groups.appendChild(excludeGroup.group);
    root.appendChild(groups);
    root.appendChild(status);
    container.appendChild(root);

    syncButtons(includeGroup.buttons, excludeGroup.buttons, selectedInclude, selectedExclude);
    updateStatus();

    return {
      root: root,
      getState: function () {
        return { tags_include: selectedInclude.join(','), tags_exclude: selectedExclude.join(',') };
      }
    };
  }

  var api = { renderAudienceFilterPanel: renderAudienceFilterPanel };
  if (typeof module !== 'undefined' && module.exports) {
    module.exports = api;
  }
  if (global) {
    global.renderAudienceFilterPanel = renderAudienceFilterPanel;
    global.Qwen013AudienceFilterPanel = api;
  }
})(typeof globalThis !== 'undefined' ? globalThis : this);