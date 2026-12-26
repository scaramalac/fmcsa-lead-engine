(function (global) {
  'use strict';

  var STYLE_ID = 'qwen030-styles';
  var PREFIX = 'qwen030-';

  var BLOCKS = [
    {
      id: 'header',
      label: 'Header',
      description: 'Greeting and company intro',
      text: 'Hi {{officer_first_name}},\n\nI saw {{company_name}} (DOT {{dot_number}}) in {{state}} and wanted to reach out.\n\n'
    },
    {
      id: 'cta_button',
      label: 'CTA button',
      description: 'Clear reply call to action',
      text: '[ Reply "YES" for details ]\n\nReply to this email and {{sender_name}} will follow up with next steps.\n\n'
    },
    {
      id: 'divider',
      label: 'Divider',
      description: 'Simple section break',
      text: '----------------------------------------\n\n'
    },
    {
      id: 'footer_compliance',
      label: 'Footer / compliance',
      description: 'Signature and unsubscribe',
      text: 'Best,\n{{sender_name}}\n{{sender_postal_address}}\n\nIf this is not relevant, reply "no thanks" and I will remove you, or unsubscribe here: {{unsubscribe_url}}\n'
    },
    {
      id: 'bullet_list',
      label: 'Bullet list',
      description: 'Personalized detail bullets',
      text: '- Company: {{company_name}}\n- Contact: {{officer_first_name}}\n- State: {{state}}\n- Power units: {{power_units}}\n\n'
    }
  ];

  function toText(value) {
    if (value === null || value === undefined) return '';
    return String(value);
  }

  function ensureStyles(doc) {
    if (!doc || !doc.createElement) return;
    if (doc.getElementById && doc.getElementById(STYLE_ID)) return;
    var style = doc.createElement('style');
    style.id = STYLE_ID;
    style.setAttribute('data-qwen030', 'true');
    style.textContent = [
      '.qwen030-root{display:block;width:100%;max-width:100%;box-sizing:border-box;font-family:system-ui,-apple-system,Segoe UI,Roboto,Arial,sans-serif;color:#111827;line-height:1.4;}',
      '.qwen030-root *,.qwen030-root *::before,.qwen030-root *::after{box-sizing:border-box;}',
      '.qwen030-title{margin:0 0 4px 0;font-size:14px;font-weight:700;color:#111827;}',
      '.qwen030-help{margin:0 0 10px 0;font-size:12px;color:#6b7280;}',
      '.qwen030-palette{display:grid;grid-template-columns:repeat(auto-fit,minmax(160px,1fr));gap:10px;}',
      '.qwen030-card{display:flex;flex-direction:column;align-items:flex-start;gap:4px;min-height:44px;padding:10px 12px;border:1px solid #9ca3af;border-radius:8px;background:#ffffff;color:#111827;text-align:left;cursor:pointer;width:100%;}',
      '.qwen030-card:hover{border-color:#6366f1;background:#f8faff;}',
      '.qwen030-card[aria-pressed="true"]{background:#eef2ff;border-color:#4f46e5;box-shadow:inset 0 0 0 1px #4f46e5;}',
      '.qwen030-card:focus-visible{outline:3px solid #2563eb;outline-offset:2px;}',
      '.qwen030-label{font-size:13px;font-weight:700;color:#1f2937;}',
      '.qwen030-desc{font-size:11px;color:#6b7280;}',
      '.qwen030-status{margin-top:10px;font-size:12px;color:#6b7280;min-height:1.2em;}',
      'html.dark .qwen030-root{color:#e2e8f0;}',
      'html.dark .qwen030-title{color:#f1f5f9;}',
      'html.dark .qwen030-help{color:#94a3b8;}',
      'html.dark .qwen030-card{background:#1a2538;border-color:#3a4c6e;color:#e2e8f0;}',
      'html.dark .qwen030-card:hover{background:#223050;border-color:#6366f1;}',
      'html.dark .qwen030-card[aria-pressed="true"]{background:#24345a;border-color:#818cf8;box-shadow:inset 0 0 0 1px #818cf8;}',
      'html.dark .qwen030-card:focus-visible{outline:3px solid #a5b4fc;outline-offset:2px;}',
      'html.dark .qwen030-label{color:#f1f5f9;}',
      'html.dark .qwen030-desc{color:#94a3b8;}',
      'html.dark .qwen030-status{color:#94a3b8;}'
    ].join('');
    var head = doc.head || doc.getElementsByTagName('head')[0] || doc.documentElement;
    if (head && head.appendChild) head.appendChild(style);
  }

  function clean(node) {
    while (node.firstChild) node.removeChild(node.firstChild);
  }

  function insertIntoTextarea(target, text) {
    if (!target) return false;
    var value = toText(target.value);
    var start = typeof target.selectionStart === 'number' ? target.selectionStart : value.length;
    var end = typeof target.selectionEnd === 'number' ? target.selectionEnd : start;
    var before = value.slice(0, start);
    var after = value.slice(end);
    target.value = before + text + after;
    var cursor = start + text.length;
    if (typeof target.setSelectionRange === 'function') {
      target.setSelectionRange(cursor, cursor);
    }
    if (typeof target.focus === 'function') {
      target.focus();
    }
    if (typeof Event === 'function') {
      try {
        target.dispatchEvent(new Event('input', { bubbles: true }));
      } catch (e) {
        var ev = target.ownerDocument ? target.ownerDocument.createEvent('Event') : null;
        if (ev && ev.initEvent) {
          ev.initEvent('input', true, false);
          target.dispatchEvent(ev);
        }
      }
    }
    return true;
  }

  function renderDesignBlocksPalette(container, input) {
    if (!container || !container.ownerDocument) return null;
    var doc = container.ownerDocument;
    var opts = (input && typeof input === 'object') ? input : {};
    ensureStyles(doc);
    clean(container);

    var targetId = toText(opts.target_id || opts.targetId).trim();
    var selectedId = '';

    var root = doc.createElement('div');
    root.className = 'qwen030-root';
    root.setAttribute('role', 'region');
    root.setAttribute('aria-label', 'Design blocks palette');

    var title = doc.createElement('div');
    title.className = 'qwen030-title';
    title.textContent = 'Design blocks';
    root.appendChild(title);

    var help = doc.createElement('div');
    help.className = 'qwen030-help';
    help.textContent = 'Insert a building block into the template body.';
    root.appendChild(help);

    var palette = doc.createElement('div');
    palette.className = 'qwen030-palette';
    palette.setAttribute('role', 'group');
    palette.setAttribute('aria-label', 'Insertable blocks');
    root.appendChild(palette);

    var status = doc.createElement('div');
    status.className = 'qwen030-status';
    status.setAttribute('aria-live', 'polite');
    status.setAttribute('role', 'status');
    root.appendChild(status);

    var buttons = [];

    function setSelected(id) {
      selectedId = id;
      for (var i = 0; i < buttons.length; i++) {
        var pressed = buttons[i].__qwen030Id === id;
        buttons[i].setAttribute('aria-pressed', pressed ? 'true' : 'false');
      }
    }

    function activate(block) {
      setSelected(block.id);
      var target = targetId ? doc.getElementById(targetId) : null;
      var inserted = insertIntoTextarea(target, block.text);
      if (inserted) {
        status.textContent = 'Inserted ' + block.label + ' block.';
      } else {
        status.textContent = 'Target textarea not found for ' + block.label + ' block.';
      }
      if (typeof opts.on_insert === 'function') {
        opts.on_insert({
          block_id: block.id,
          label: block.label,
          text: block.text,
          inserted: inserted,
          target_id: targetId
        });
      }
    }

    for (var i = 0; i < BLOCKS.length; i++) {
      (function (block) {
        var btn = doc.createElement('button');
        btn.type = 'button';
        btn.className = 'qwen030-card';
        btn.setAttribute('aria-pressed', 'false');
        btn.setAttribute('aria-label', 'Insert ' + block.label + ' block');
        btn.__qwen030Id = block.id;

        var label = doc.createElement('span');
        label.className = 'qwen030-label';
        label.textContent = block.label;
        btn.appendChild(label);

        var desc = doc.createElement('span');
        desc.className = 'qwen030-desc';
        desc.textContent = block.description;
        btn.appendChild(desc);

        btn.addEventListener('click', function () {
          activate(block);
        });
        btn.addEventListener('keydown', function (event) {
          var key = event.key || event.keyCode;
          if (key === 'Enter' || key === ' ' || key === 'Spacebar' || key === 13 || key === 32) {
            event.preventDefault();
            activate(block);
          }
        });

        buttons.push(btn);
        palette.appendChild(btn);
      })(BLOCKS[i]);
    }

    container.appendChild(root);

    return {
      root: root,
      blocks: BLOCKS.slice(),
      getSelectedId: function () { return selectedId; }
    };
  }

  var api = { renderDesignBlocksPalette: renderDesignBlocksPalette, DESIGN_BLOCKS: BLOCKS.slice() };
  if (typeof module !== 'undefined' && module.exports) {
    module.exports = api;
  }
  if (global) {
    global.renderDesignBlocksPalette = renderDesignBlocksPalette;
    global.Qwen030DesignBlocks = api;
  }
})(typeof globalThis !== 'undefined' ? globalThis : this);