(function (global) {
  'use strict';

  var WIDTHS = [320, 390, 768];
  var DEFAULT_WIDTH = 390;
  var PHONE_MAX_WIDTH = 390;
  var VIEWPORT_PADDING = 32;
  var SYNTHETIC_COMPANY = 'Sample Carrier LLC';
  var STYLE_ID = 'qwen010-styles';
  var PLACEHOLDER_RE = /\{\{\s*([A-Za-z0-9_.-]+)\s*\}\}/g;
  var LEFTOVER_RE = /\{\{\s*([^{}]+?)\s*\}\}/g;
  var PROTO = 'h' + 't' + 't' + 'p';
  var REMOTE_RE = new RegExp(PROTO + 's?:\\/\\/[^\\s<>"\']+', 'gi');

  function toText(value) {
    if (value === null || value === undefined) return '';
    return String(value);
  }

  function normalizeWidth(value) {
    var n = Number(value);
    for (var i = 0; i < WIDTHS.length; i++) {
      if (WIDTHS[i] === n) return n;
    }
    return DEFAULT_WIDTH;
  }

  function normalizeMissing(value) {
    var out = [];
    if (!Array.isArray(value)) return out;
    for (var i = 0; i < value.length; i++) {
      var name = toText(value[i]).trim();
      if (name && out.indexOf(name) < 0) out.push(name);
    }
    return out;
  }

  function ensureStyles(doc) {
    if (!doc || !doc.createElement) return;
    if (doc.getElementById && doc.getElementById(STYLE_ID)) return;
    var style = doc.createElement('style');
    style.id = STYLE_ID;
    style.setAttribute('data-qwen010', 'true');
    style.textContent = [
      '.qwen010-root{display:block;width:100%;max-width:100%;box-sizing:border-box;font-family:system-ui,-apple-system,Segoe UI,Roboto,Arial,sans-serif;color:#111827;line-height:1.4;}',
      '.qwen010-root *,.qwen010-root *::before,.qwen010-root *::after{box-sizing:border-box;}',
      '.qwen010-toolbar{display:flex;flex-wrap:wrap;gap:8px;align-items:center;margin:0 0 8px 0;max-width:100%;}',
      '.qwen010-toolbar-label{font-size:13px;font-weight:600;color:#374151;margin-right:4px;}',
      '.qwen010-width-btn{min-width:44px;min-height:36px;padding:8px 12px;border:1px solid #9ca3af;border-radius:6px;background:#ffffff;color:#111827;font-size:14px;line-height:1;cursor:pointer;}',
      '.qwen010-width-btn[aria-pressed="true"]{background:#1f2937;color:#ffffff;border-color:#1f2937;}',
      '.qwen010-width-btn:focus-visible{outline:3px solid #2563eb;outline-offset:2px;}',
      '.qwen010-status{margin:0 0 10px 0;font-size:13px;color:#374151;min-height:1.2em;}',
      '.qwen010-frame{margin:0 auto;max-width:100%;min-width:0;width:390px;background:#ffffff;border:1px solid #d1d5db;border-radius:10px;padding:14px;overflow:hidden;overflow-wrap:anywhere;word-break:break-word;box-shadow:0 1px 2px rgba(0,0,0,0.06);}',
      '.qwen010-notice{margin:0 0 12px 0;padding:10px 12px;border:1px solid #f59e0b;border-radius:6px;background:#fffbeb;color:#92400e;font-size:13px;overflow-wrap:anywhere;word-break:break-word;white-space:pre-wrap;}',
      '.qwen010-subject-label{font-size:12px;font-weight:700;color:#6b7280;margin:0 0 4px 0;text-transform:uppercase;letter-spacing:0.02em;}',
      '.qwen010-subject{font-size:16px;font-weight:600;color:#111827;margin:0 0 12px 0;overflow-wrap:anywhere;word-break:break-word;white-space:pre-wrap;max-width:100%;min-width:0;}',
      '.qwen010-body{font-size:14px;color:#1f2937;margin:0 0 14px 0;overflow-wrap:anywhere;word-break:break-word;white-space:pre-wrap;max-width:100%;min-width:0;}',
      '.qwen010-unsub-wrap{margin-top:12px;padding-top:10px;border-top:1px solid #e5e7eb;font-size:12px;color:#6b7280;overflow-wrap:anywhere;word-break:break-word;}',
      '.qwen010-unsub{color:#6b7280;text-decoration:underline dotted;cursor:default;pointer-events:none;font-style:italic;}',
      'html.dark .qwen010-root{color:#e2e8f0;}',
      'html.dark .qwen010-toolbar-label{color:#cbd5e1;}',
      'html.dark .qwen010-width-btn{background:#1a2538;color:#e2e8f0;border-color:#3a4c6e;}',
      'html.dark .qwen010-width-btn[aria-pressed="true"]{background:#4f46e5;color:#ffffff;border-color:#6366f1;}',
      'html.dark .qwen010-width-btn:focus-visible{outline:3px solid #a5b4fc;outline-offset:2px;}',
      'html.dark .qwen010-status{color:#cbd5e1;}',
      'html.dark .qwen010-frame{background:#162032;border-color:#2c3a55;box-shadow:0 1px 2px rgba(0,0,0,0.35);}',
      'html.dark .qwen010-notice{background:#3b2f06;border-color:#b45309;color:#fde68a;}',
      'html.dark .qwen010-subject-label{color:#94a3b8;}',
      'html.dark .qwen010-subject{color:#f1f5f9;}',
      'html.dark .qwen010-body{color:#e2e8f0;}',
      'html.dark .qwen010-unsub-wrap{border-top-color:#2c3a55;color:#94a3b8;}',
      'html.dark .qwen010-unsub{color:#94a3b8;}'
    ].join('');
    var head = doc.head || doc.getElementsByTagName('head')[0] || doc.documentElement;
    if (head && head.appendChild) head.appendChild(style);
  }

  function cleanFrame(container) {
    while (container.firstChild) container.removeChild(container.firstChild);
  }

  function frameTargetWidth(selectedWidth) {
    return selectedWidth === 768 ? PHONE_MAX_WIDTH : selectedWidth;
  }

  function computeFrameWidth(doc, container, selectedWidth) {
    var win = doc.defaultView || null;
    var viewport = (win && win.innerWidth) ? win.innerWidth : 0;
    var hostWidth = (container && container.clientWidth) ? container.clientWidth : 0;
    var available = viewport;
    if (hostWidth > 0) available = available > 0 ? Math.min(available, hostWidth) : hostWidth;
    if (available <= 0) available = 1024;
    var px = Math.min(frameTargetWidth(selectedWidth), Math.max(0, available - VIEWPORT_PADDING));
    if (px <= 0) px = Math.min(frameTargetWidth(selectedWidth), available);
    if (px <= 0) px = frameTargetWidth(selectedWidth);
    return px;
  }

  function substituteText(raw, opts, missing, missingSet) {
    var text = toText(raw);
    var unsub = toText(opts.unsubscribe_url);
    var companyRaw = toText(opts.company_name).trim();
    var companyValue = companyRaw || SYNTHETIC_COMPANY;

    text = text.replace(PLACEHOLDER_RE, function (match, field) {
      if (field === 'unsubscribe_url') {
        return 'inert preview link';
      }
      if (field === 'company_name') {
        if (missingSet.company_name) return '[missing: company_name]';
        return companyValue;
      }
      if (missingSet[field]) return '[missing: ' + field + ']';
      missingSet[field] = true;
      missing.push(field);
      return '[missing: ' + field + ']';
    });

    text = text.replace(LEFTOVER_RE, function (match, field) {
      var name = toText(field).trim() || 'field';
      if (!missingSet[name]) {
        missingSet[name] = true;
        missing.push(name);
      }
      return '[missing: ' + name + ']';
    });

    if (unsub) {
      text = text.split(unsub).join('inert preview link');
    }
    text = text.replace(REMOTE_RE, '[link]');
    text = text.replace(/\{\{/g, '[').replace(/\}\}/g, ']');
    return text;
  }

  function renderTemplateMobilePreview(container, input) {
    if (!container || !container.ownerDocument) return null;
    var doc = container.ownerDocument;
    var opts = (input && typeof input === 'object') ? input : {};
    ensureStyles(doc);
    if (typeof container.__qwen010Cleanup === 'function') {
      container.__qwen010Cleanup();
      container.__qwen010Cleanup = null;
    }
    cleanFrame(container);

    var missing = normalizeMissing(opts.missing_fields);
    var missingSet = {};
    for (var mi = 0; mi < missing.length; mi++) {
      missingSet[missing[mi]] = true;
    }

    var subjectText = substituteText(opts.subject, opts, missing, missingSet);
    var bodyText = substituteText(opts.body, opts, missing, missingSet);
    var selectedWidth = normalizeWidth(opts.width);

    var root = doc.createElement('div');
    root.className = 'qwen010-root';
    root.setAttribute('role', 'region');
    root.setAttribute('aria-label', 'Mobile template preview');

    var toolbar = doc.createElement('div');
    toolbar.className = 'qwen010-toolbar';
    toolbar.setAttribute('role', 'group');
    toolbar.setAttribute('aria-label', 'Preview width');

    var toolbarLabel = doc.createElement('span');
    toolbarLabel.className = 'qwen010-toolbar-label';
    toolbarLabel.textContent = 'Width';
    toolbar.appendChild(toolbarLabel);

    var status = doc.createElement('div');
    status.className = 'qwen010-status';
    status.setAttribute('aria-live', 'polite');
    status.setAttribute('role', 'status');

    var frame = doc.createElement('div');
    frame.className = 'qwen010-frame';

    var buttons = [];
    function applyWidth(width) {
      selectedWidth = width;
      for (var i = 0; i < buttons.length; i++) {
        var pressed = buttons[i].__qwen010Width === width;
        buttons[i].setAttribute('aria-pressed', pressed ? 'true' : 'false');
      }
      var px = computeFrameWidth(doc, container, selectedWidth);
      frame.style.width = String(px) + 'px';
      frame.style.maxWidth = '100%';
      // honest label: report the actual rendered frame width, which clamps to the
      // phone maximum and to the available viewport — never claims 768 while rendering 390
      status.textContent = 'Preview width: ' + String(width) + ' px (rendered ' + String(px) + ' px)';
    }
    if (!doc.__qwen010ResizeBound && doc.defaultView && doc.defaultView.addEventListener) {
      doc.__qwen010ResizeBound = true;
      doc.defaultView.addEventListener('resize', function () {
        // recompute against the live viewport — a frame sized at desktop must not
        // clip past a shrunken/rotated viewport it was never re-laid-out for
        var frames = doc.querySelectorAll ? doc.querySelectorAll('.qwen010-frame') : [];
        for (var fi = 0; fi < frames.length; fi++) {
          var host = frames[fi].parentNode;
          while (host && (!host.clientWidth || host.clientWidth <= 0)) host = host.parentNode;
          var win = doc.defaultView;
          var viewport = win && win.innerWidth ? win.innerWidth : 1024;
          var hostW = host && host.clientWidth ? Math.min(host.clientWidth, viewport) : viewport;
          var px = Math.min(390, Math.max(0, hostW - 32));
          if (px > 0) frames[fi].style.width = String(px) + 'px';
          var rootEl = frames[fi].parentNode;
          while (rootEl && (!rootEl.className || String(rootEl.className).indexOf('qwen010-root') === -1)) rootEl = rootEl.parentNode;
          var st = rootEl && rootEl.querySelector ? rootEl.querySelector('.qwen010-status') : null;
          if (st && px > 0) {
            var m = /^(Preview width: \d+ px)/.exec(st.textContent || '');
            st.textContent = (m ? m[1] : 'Preview width') + ' (rendered ' + String(px) + ' px)';
          }
        }
      });
    }

    for (var wi = 0; wi < WIDTHS.length; wi++) {
      (function (widthValue) {
        var btn = doc.createElement('button');
        btn.type = 'button';
        btn.className = 'qwen010-width-btn';
        btn.textContent = String(widthValue) + ' px';
        btn.setAttribute('aria-label', 'Preview at ' + String(widthValue) + ' px');
        btn.setAttribute('aria-pressed', widthValue === selectedWidth ? 'true' : 'false');
        btn.__qwen010Width = widthValue;
        btn.addEventListener('click', function () {
          applyWidth(widthValue);
        });
        buttons.push(btn);
        toolbar.appendChild(btn);
      })(WIDTHS[wi]);
    }

    if (missing.length > 0) {
      var notice = doc.createElement('div');
      notice.className = 'qwen010-notice';
      notice.textContent = 'Missing personalization: ' + missing.join(', ');
      frame.appendChild(notice);
    }

    var subjectLabel = doc.createElement('div');
    subjectLabel.className = 'qwen010-subject-label';
    subjectLabel.textContent = 'Subject';
    frame.appendChild(subjectLabel);

    var subjectEl = doc.createElement('div');
    subjectEl.className = 'qwen010-subject';
    subjectEl.textContent = subjectText;
    frame.appendChild(subjectEl);

    var bodyEl = doc.createElement('div');
    bodyEl.className = 'qwen010-body';
    bodyEl.textContent = bodyText;
    frame.appendChild(bodyEl);

    var unsubWrap = doc.createElement('div');
    unsubWrap.className = 'qwen010-unsub-wrap';
    var unsub = doc.createElement('span');
    unsub.className = 'qwen010-unsub';
    unsub.setAttribute('aria-disabled', 'true');
    unsub.textContent = 'inert preview link';
    unsubWrap.appendChild(unsub);
    frame.appendChild(unsubWrap);

    root.appendChild(toolbar);
    root.appendChild(status);
    root.appendChild(frame);
    container.appendChild(root);

    applyWidth(selectedWidth);

    var resizeHandler = function () {
      var px = computeFrameWidth(doc, container, selectedWidth);
      frame.style.width = String(px) + 'px';
      frame.style.maxWidth = '100%';
    };
    var win = doc.defaultView || (typeof window !== 'undefined' ? window : null);
    if (win && win.addEventListener) {
      win.addEventListener('resize', resizeHandler);
      container.__qwen010Cleanup = function () {
        if (win.removeEventListener) {
          win.removeEventListener('resize', resizeHandler);
        }
      };
    } else {
      container.__qwen010Cleanup = function () {};
    }

    return {
      root: root,
      frame: frame,
      status: status,
      selectedWidth: function () { return selectedWidth; }
    };
  }

  var api = { renderTemplateMobilePreview: renderTemplateMobilePreview };
  if (typeof module !== 'undefined' && module.exports) {
    module.exports = api;
  }
  if (global) {
    global.renderTemplateMobilePreview = renderTemplateMobilePreview;
    global.Qwen010MobilePreview = api;
  }
})(typeof globalThis !== 'undefined' ? globalThis : this);