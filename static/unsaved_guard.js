(function (global) {
  'use strict';

  var STYLE_ID = 'qwen048-styles';

  function toText(value) {
    if (value === null || value === undefined) return '';
    return String(value);
  }

  function ensureStyles(doc) {
    if (!doc || !doc.createElement) return;
    if (doc.getElementById && doc.getElementById(STYLE_ID)) return;
    var style = doc.createElement('style');
    style.id = STYLE_ID;
    style.setAttribute('data-qwen048', 'true');
    style.textContent = [
      '.qwen048-overlay{position:fixed;inset:0;display:none;align-items:center;justify-content:center;padding:16px;background:rgba(17,24,39,0.45);z-index:9999;box-sizing:border-box;font-family:system-ui,-apple-system,Segoe UI,Roboto,Arial,sans-serif;}',
      '.qwen048-overlay[data-open="true"]{display:flex;}',
      '.qwen048-dialog{width:min(100%,440px);background:#ffffff;color:#111827;border:1px solid #d1d5db;border-radius:10px;padding:16px;box-shadow:0 10px 30px rgba(0,0,0,0.2);}',
      '.qwen048-title{margin:0 0 8px 0;font-size:18px;font-weight:700;color:#111827;}',
      '.qwen048-message{margin:0 0 16px 0;font-size:14px;line-height:1.5;color:#374151;}',
      '.qwen048-actions{display:flex;gap:8px;justify-content:flex-end;flex-wrap:wrap;}',
      '.qwen048-btn{min-width:44px;min-height:30px;padding:8px 14px;border-radius:6px;border:1px solid #9ca3af;background:#f9fafb;color:#111827;font-size:14px;cursor:pointer;}',
      '.qwen048-btn-primary{background:#b91c1c;border-color:#b91c1c;color:#ffffff;}',
      '.qwen048-btn:focus-visible{outline:3px solid #2563eb;outline-offset:2px;}',
      'html.dark .qwen048-dialog{background:#162032;color:#e2e8f0;border-color:#2c3a55;}',
      'html.dark .qwen048-title{color:#f1f5f9;}',
      'html.dark .qwen048-message{color:#cbd5e1;}',
      'html.dark .qwen048-btn{background:#1a2538;color:#e2e8f0;border-color:#3a4c6e;}',
      'html.dark .qwen048-btn-primary{background:#dc2626;border-color:#dc2626;color:#ffffff;}',
      'html.dark .qwen048-btn:focus-visible{outline:3px solid #a5b4fc;outline-offset:2px;}'
    ].join('');
    var head = doc.head || doc.getElementsByTagName('head')[0] || doc.documentElement;
    if (head && head.appendChild) head.appendChild(style);
  }

  function defaultIsDirty() { return false; }

  function createUnsavedGuard(options) {
    var opts = (options && typeof options === 'object') ? options : {};
    var doc = opts.document || (typeof document !== 'undefined' ? document : null);
    var win = opts.window || (doc && doc.defaultView) || (typeof window !== 'undefined' ? window : null);
    var isDirty = typeof opts.isDirty === 'function' ? opts.isDirty : defaultIsDirty;
    var onConfirm = typeof opts.onConfirm === 'function' ? opts.onConfirm : null;
    var beforeUnloadEnabled = !!opts.beforeUnloadEnabled;
    var message = toText(opts.message) || 'You have unsaved changes. Leave this page?';
    var title = toText(opts.title) || 'Unsaved changes';
    var stayLabel = toText(opts.stayLabel) || 'Stay';
    var discardLabel = toText(opts.discardLabel) || 'Discard changes';
    var dialogOpen = false;
    var pendingAction = null;
    var pendingResolve = null;
    var mounted = false;
    var overlay = null;
    var dialog = null;
    var stayBtn = null;
    var discardBtn = null;
    var lastActive = null;

    function getDirty() {
      try { return !!isDirty(); } catch (e) { return true; }
    }

    function closeDialog(result) {
      if (!dialogOpen) return;
      dialogOpen = false;
      if (overlay) {
        overlay.setAttribute('data-open', 'false');
        overlay.style.display = 'none';
      }
      var resolve = pendingResolve;
      var action = pendingAction;
      pendingResolve = null;
      pendingAction = null;
      if (!result && lastActive && typeof lastActive.focus === 'function') {
        try { lastActive.focus(); } catch (e) {}
      }
      lastActive = null;
      if (result) {
        if (typeof action === 'function') {
          try { action(); } catch (e) {}
        }
        if (onConfirm) {
          try { onConfirm({ action: action || null }); } catch (e) {}
        }
      }
      if (typeof resolve === 'function') resolve(!!result);
      return !!result;
    }

    function ensureMounted() {
      if (mounted || !doc || !doc.createElement) return mounted;
      ensureStyles(doc);
      overlay = doc.createElement('div');
      overlay.className = 'qwen048-overlay';
      overlay.setAttribute('data-open', 'false');
      overlay.setAttribute('data-qwen048', 'true');
      overlay.style.display = 'none';
      overlay.addEventListener('click', function (event) {
        if (event && event.target === overlay) closeDialog(false);
      });

      dialog = doc.createElement('div');
      dialog.className = 'qwen048-dialog';
      dialog.setAttribute('role', 'dialog');
      dialog.setAttribute('aria-modal', 'true');
      dialog.setAttribute('aria-label', title);
      dialog.tabIndex = -1;
      dialog.addEventListener('keydown', function (event) {
        var key = event ? (event.key || event.keyCode) : null;
        if (key === 'Escape' || key === 'Esc' || key === 27) {
          if (event.preventDefault) event.preventDefault();
          closeDialog(false);
          return;
        }
        if (key === 'Tab' || key === 9) {
          var shift = !!(event && event.shiftKey);
          var active = doc.activeElement;
          if (shift && active === stayBtn && discardBtn && discardBtn.focus) {
            event.preventDefault();
            discardBtn.focus();
          } else if (!shift && active === discardBtn && stayBtn && stayBtn.focus) {
            event.preventDefault();
            stayBtn.focus();
          }
        }
      });

      var heading = doc.createElement('h2');
      heading.className = 'qwen048-title';
      heading.textContent = title;
      dialog.appendChild(heading);

      var body = doc.createElement('p');
      body.className = 'qwen048-message';
      body.textContent = message;
      dialog.appendChild(body);

      var actions = doc.createElement('div');
      actions.className = 'qwen048-actions';

      stayBtn = doc.createElement('button');
      stayBtn.type = 'button';
      stayBtn.className = 'qwen048-btn qwen048-btn-secondary';
      stayBtn.textContent = stayLabel;
      stayBtn.setAttribute('aria-label', stayLabel);
      stayBtn.addEventListener('click', function () { closeDialog(false); });
      actions.appendChild(stayBtn);

      discardBtn = doc.createElement('button');
      discardBtn.type = 'button';
      discardBtn.className = 'qwen048-btn qwen048-btn-primary';
      discardBtn.textContent = discardLabel;
      discardBtn.setAttribute('aria-label', discardLabel);
      discardBtn.addEventListener('click', function () { closeDialog(true); });
      actions.appendChild(discardBtn);

      dialog.appendChild(actions);
      overlay.appendChild(dialog);
      var host = doc.body || doc.documentElement;
      if (host && host.appendChild) host.appendChild(overlay);
      mounted = true;
      return true;
    }

    function openDialog(action) {
      if (!ensureMounted()) {
        var ok = !getDirty();
        if (ok && typeof action === 'function') action();
        return Promise.resolve(ok);
      }
      if (dialogOpen) return Promise.resolve(false);
      if (!getDirty()) {
        if (typeof action === 'function') action();
        return Promise.resolve(true);
      }
      dialogOpen = true;
      pendingAction = typeof action === 'function' ? action : null;
      lastActive = doc && doc.activeElement ? doc.activeElement : null;
      overlay.setAttribute('data-open', 'true');
      overlay.style.display = 'flex';
      if (discardBtn && typeof discardBtn.focus === 'function') {
        try { discardBtn.focus(); } catch (e) {}
      } else if (dialog && typeof dialog.focus === 'function') {
        try { dialog.focus(); } catch (e) {}
      }
      return new Promise(function (resolve) {
        pendingResolve = resolve;
      });
    }

    function requestNavigation(action) {
      if (!getDirty()) {
        if (typeof action === 'function') action();
        return Promise.resolve(true);
      }
      return openDialog(action);
    }

    function beforeUnloadHandler(event) {
      if (!beforeUnloadEnabled || !getDirty()) return;
      if (event) {
        event.preventDefault();
        event.returnValue = message;
      }
      return message;
    }

    function enableBeforeUnload() {
      if (beforeUnloadEnabled) return;
      beforeUnloadEnabled = true;
      if (win && win.addEventListener) win.addEventListener('beforeunload', beforeUnloadHandler);
    }

    function disableBeforeUnload() {
      if (!beforeUnloadEnabled) return;
      beforeUnloadEnabled = false;
      if (win && win.removeEventListener) win.removeEventListener('beforeunload', beforeUnloadHandler);
    }

    if (beforeUnloadEnabled && win && win.addEventListener) {
      win.addEventListener('beforeunload', beforeUnloadHandler);
    }

    return {
      requestNavigation: requestNavigation,
      confirm: function () { return closeDialog(true); },
      discard: function () { return closeDialog(true); },
      cancel: function () { return closeDialog(false); },
      stay: function () { return closeDialog(false); },
      isOpen: function () { return dialogOpen; },
      isDirty: getDirty,
      enableBeforeUnload: enableBeforeUnload,
      disableBeforeUnload: disableBeforeUnload,
      isBeforeUnloadEnabled: function () { return beforeUnloadEnabled; },
      destroy: function () {
        disableBeforeUnload();
        if (dialogOpen) closeDialog(false);
        if (overlay && overlay.parentNode && overlay.parentNode.removeChild) overlay.parentNode.removeChild(overlay);
        overlay = null;
        dialog = null;
        stayBtn = null;
        discardBtn = null;
        mounted = false;
      }
    };
  }

  var api = { createUnsavedGuard: createUnsavedGuard };
  if (typeof module !== 'undefined' && module.exports) module.exports = api;
  if (global) {
    global.createUnsavedGuard = createUnsavedGuard;
    global.Qwen048UnsavedGuard = api;
  }
})(typeof globalThis !== 'undefined' ? globalThis : this);