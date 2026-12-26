(function (global) {
  'use strict';

  var STYLE_ID = 'qwen033-styles';

  function toText(value) {
    if (value === null || value === undefined) return '';
    return String(value);
  }

  function normalizeDelay(value) {
    var n = Number(value);
    if (!isFinite(n) || n < 0) return 0;
    return Math.floor(n);
  }

  function normalizeStep(step, index) {
    var src = (step && typeof step === 'object') ? step : {};
    return {
      delay_days: normalizeDelay(src.delay_days !== undefined ? src.delay_days : (src.delayDays !== undefined ? src.delayDays : (index === 0 ? 0 : 1))),
      template_name: toText(src.template_name !== undefined ? src.template_name : (src.templateName !== undefined ? src.templateName : '')).trim()
    };
  }

  function normalizeSteps(steps) {
    var out = [];
    if (Array.isArray(steps)) {
      for (var i = 0; i < steps.length; i++) out.push(normalizeStep(steps[i], i));
    }
    if (out.length === 0) out.push({ delay_days: 0, template_name: '' });
    return out;
  }

  function ensureStyles(doc) {
    if (!doc || !doc.createElement) return;
    if (doc.getElementById && doc.getElementById(STYLE_ID)) return;
    var style = doc.createElement('style');
    style.id = STYLE_ID;
    style.setAttribute('data-qwen033', 'true');
    style.textContent = [
      '.qwen033-root{display:block;width:100%;max-width:100%;box-sizing:border-box;font-family:system-ui,-apple-system,Segoe UI,Roboto,Arial,sans-serif;color:#111827;line-height:1.4;}',
      '.qwen033-root *,.qwen033-root *::before,.qwen033-root *::after{box-sizing:border-box;}',
      '.qwen033-header{display:flex;align-items:center;justify-content:space-between;gap:10px;margin:0 0 10px 0;flex-wrap:wrap;}',
      '.qwen033-title{margin:0;font-size:14px;font-weight:700;color:#111827;}',
      '.qwen033-help{margin:4px 0 0 0;font-size:12px;color:#6b7280;}',
      '.qwen033-list{display:flex;flex-direction:column;gap:10px;margin:0;padding:0;list-style:none;}',
      '.qwen033-step{display:grid;grid-template-columns:56px minmax(90px,140px) minmax(140px,1fr) auto;gap:10px;align-items:end;padding:10px;border:1px solid #d1d5db;border-radius:8px;background:#ffffff;}',
      '.qwen033-step-number{min-height:30px;display:flex;align-items:center;font-size:13px;font-weight:700;color:#374151;}',
      '.qwen033-field{display:flex;flex-direction:column;gap:4px;min-width:0;}',
      '.qwen033-label{font-size:12px;font-weight:600;color:#374151;}',
      '.qwen033-input{width:100%;min-width:0;min-height:36px;padding:7px 9px;border:1px solid #9ca3af;border-radius:6px;background:#ffffff;color:#111827;font-size:13px;}',
      '.qwen033-input:focus-visible,.qwen033-btn:focus-visible,.qwen033-add:focus-visible{outline:3px solid #2563eb;outline-offset:2px;}',
      '.qwen033-controls{display:flex;flex-wrap:wrap;gap:6px;align-items:center;justify-content:flex-end;}',
      '.qwen033-btn,.qwen033-add{min-width:44px;min-height:30px;padding:6px 10px;border:1px solid #9ca3af;border-radius:6px;background:#f9fafb;color:#111827;font-size:12px;cursor:pointer;}',
      '.qwen033-btn:hover,.qwen033-add:hover{background:#f3f4f6;}',
      '.qwen033-btn[disabled]{opacity:0.55;cursor:not-allowed;}',
      '.qwen033-actions{margin-top:10px;display:flex;gap:8px;align-items:center;}',
      '.qwen033-status{margin-top:10px;min-height:1.2em;font-size:12px;color:#6b7280;}',
      '@media (max-width: 720px){.qwen033-step{grid-template-columns:1fr 1fr;}.qwen033-step-number{grid-column:1 / -1;}.qwen033-controls{grid-column:1 / -1;justify-content:flex-start;}}',
      'html.dark .qwen033-root{color:#e2e8f0;}',
      'html.dark .qwen033-title{color:#f1f5f9;}',
      'html.dark .qwen033-help,.qwen033-status{color:#94a3b8;}',
      'html.dark .qwen033-status{color:#94a3b8;}',
      'html.dark .qwen033-step{background:#162032;border-color:#2c3a55;}',
      'html.dark .qwen033-step-number,.qwen033-label{color:#cbd5e1;}',
      'html.dark .qwen033-label{color:#cbd5e1;}',
      'html.dark .qwen033-input{background:#1a2538;color:#e2e8f0;border-color:#3a4c6e;}',
      'html.dark .qwen033-btn,.qwen033-add{background:#1a2538;color:#e2e8f0;border-color:#3a4c6e;}',
      'html.dark .qwen033-btn:hover,.qwen033-add:hover{background:#223050;}',
      'html.dark .qwen033-input:focus-visible,.qwen033-btn:focus-visible,.qwen033-add:focus-visible{outline:3px solid #a5b4fc;outline-offset:2px;}'
    ].join('');
    var head = doc.head || doc.getElementsByTagName('head')[0] || doc.documentElement;
    if (head && head.appendChild) head.appendChild(style);
  }

  function clean(node) {
    while (node.firstChild) node.removeChild(node.firstChild);
  }

  function emitChange(opts, steps) {
    if (typeof opts.on_change === 'function') {
      opts.on_change(getStepsPublic(steps));
    }
  }

  function getStepsPublic(steps) {
    var out = [];
    for (var i = 0; i < steps.length; i++) {
      out.push({
        step: i + 1,
        delay_days: normalizeDelay(steps[i].delay_days),
        template_name: toText(steps[i].template_name)
      });
    }
    return out;
  }

  function renderSequenceStepEditor(container, input) {
    if (!container || !container.ownerDocument) return null;
    var doc = container.ownerDocument;
    var opts = (input && typeof input === 'object') ? input : {};
    ensureStyles(doc);
    clean(container);

    var steps = normalizeSteps(opts.steps);
    var pendingFocus = null;

    var root = doc.createElement('div');
    root.className = 'qwen033-root';
    root.setAttribute('role', 'region');
    root.setAttribute('aria-label', 'Sequence step editor');

    var header = doc.createElement('div');
    header.className = 'qwen033-header';
    var headingWrap = doc.createElement('div');
    var title = doc.createElement('h3');
    title.className = 'qwen033-title';
    title.textContent = 'Sequence steps';
    headingWrap.appendChild(title);
    var help = doc.createElement('p');
    help.className = 'qwen033-help';
    help.textContent = 'Set delay days and template for each step.';
    headingWrap.appendChild(help);
    header.appendChild(headingWrap);
    root.appendChild(header);

    var list = doc.createElement('div');
    list.className = 'qwen033-list';
    root.appendChild(list);

    var actions = doc.createElement('div');
    actions.className = 'qwen033-actions';
    var addBtn = doc.createElement('button');
    addBtn.type = 'button';
    addBtn.className = 'qwen033-add';
    addBtn.textContent = 'Add step';
    addBtn.setAttribute('aria-label', 'Add step');
    actions.appendChild(addBtn);
    root.appendChild(actions);

    var status = doc.createElement('div');
    status.className = 'qwen033-status';
    status.setAttribute('aria-live', 'polite');
    status.setAttribute('role', 'status');
    root.appendChild(status);

    function announce(message) {
      status.textContent = message;
    }

    function focusPending() {
      if (!pendingFocus) return;
      var selector = '[data-qwen033-focus="' + pendingFocus + '"]';
      var el = list.querySelector(selector);
      pendingFocus = null;
      if (el && typeof el.focus === 'function') el.focus();
    }

    function moveStep(index, direction) {
      var next = index + direction;
      if (next < 0 || next >= steps.length) return;
      var temp = steps[index];
      steps[index] = steps[next];
      steps[next] = temp;
      pendingFocus = (direction < 0 ? 'up-' : 'down-') + next;
      announce('Step ' + String(index + 1) + ' moved ' + (direction < 0 ? 'up' : 'down') + ' to position ' + String(next + 1) + '.');
      renderList();
      emitChange(opts, steps);
      focusPending();
    }

    function removeStep(index) {
      if (steps.length === 1) {
        steps[0] = { delay_days: 0, template_name: '' };
        pendingFocus = 'remove-0';
        announce('Step 1 cleared.');
        renderList();
        emitChange(opts, steps);
        focusPending();
        return;
      }
      steps.splice(index, 1);
      var focusIndex = index >= steps.length ? steps.length - 1 : index;
      pendingFocus = 'remove-' + focusIndex;
      announce('Step ' + String(index + 1) + ' removed.');
      renderList();
      emitChange(opts, steps);
      focusPending();
    }

    function addStep() {
      steps.push({ delay_days: 1, template_name: '' });
      pendingFocus = 'template-' + (steps.length - 1);
      announce('Step ' + String(steps.length) + ' added.');
      renderList();
      emitChange(opts, steps);
      focusPending();
    }

    function renderList() {
      clean(list);
      for (var i = 0; i < steps.length; i++) {
        (function (index) {
          var step = steps[index];
          var row = doc.createElement('div');
          row.className = 'qwen033-step';
          row.setAttribute('data-qwen033-step', String(index));

          var number = doc.createElement('div');
          number.className = 'qwen033-step-number';
          number.textContent = 'Step ' + String(index + 1);
          row.appendChild(number);

          var delayField = doc.createElement('div');
          delayField.className = 'qwen033-field';
          var delayLabel = doc.createElement('label');
          delayLabel.className = 'qwen033-label';
          var delayId = 'qwen033-delay-' + String(index) + '-' + String(Math.floor((index + 1) * 1000 + steps.length));
          delayLabel.setAttribute('for', delayId);
          delayLabel.textContent = 'Delay days';
          delayField.appendChild(delayLabel);
          var delayInput = doc.createElement('input');
          delayInput.className = 'qwen033-input';
          delayInput.type = 'number';
          delayInput.min = '0';
          delayInput.step = '1';
          delayInput.value = String(normalizeDelay(step.delay_days));
          delayInput.id = delayId;
          delayInput.setAttribute('aria-label', 'Delay days for step ' + String(index + 1));
          delayInput.addEventListener('input', function () {
            steps[index].delay_days = normalizeDelay(delayInput.value);
            emitChange(opts, steps);
          });
          delayField.appendChild(delayInput);
          row.appendChild(delayField);

          var nameField = doc.createElement('div');
          nameField.className = 'qwen033-field';
          var nameLabel = doc.createElement('label');
          nameLabel.className = 'qwen033-label';
          var nameId = 'qwen033-template-' + String(index) + '-' + String(Math.floor((index + 1) * 1000 + steps.length));
          nameLabel.setAttribute('for', nameId);
          nameLabel.textContent = 'Template name';
          nameField.appendChild(nameLabel);
          var nameInput = doc.createElement('input');
          nameInput.className = 'qwen033-input';
          nameInput.type = 'text';
          nameInput.value = toText(step.template_name);
          nameInput.id = nameId;
          nameInput.setAttribute('aria-label', 'Template name for step ' + String(index + 1));
          nameInput.setAttribute('data-qwen033-focus', 'template-' + index);
          nameInput.addEventListener('input', function () {
            steps[index].template_name = toText(nameInput.value);
            emitChange(opts, steps);
          });
          nameField.appendChild(nameInput);
          row.appendChild(nameField);

          var controls = doc.createElement('div');
          controls.className = 'qwen033-controls';

          var upBtn = doc.createElement('button');
          upBtn.type = 'button';
          upBtn.className = 'qwen033-btn';
          upBtn.textContent = 'Up';
          upBtn.setAttribute('aria-label', 'Move step ' + String(index + 1) + ' up');
          upBtn.setAttribute('data-qwen033-focus', 'up-' + index);
          upBtn.disabled = index === 0;
          upBtn.addEventListener('click', function () { moveStep(index, -1); });
          controls.appendChild(upBtn);

          var downBtn = doc.createElement('button');
          downBtn.type = 'button';
          downBtn.className = 'qwen033-btn';
          downBtn.textContent = 'Down';
          downBtn.setAttribute('aria-label', 'Move step ' + String(index + 1) + ' down');
          downBtn.setAttribute('data-qwen033-focus', 'down-' + index);
          downBtn.disabled = index === steps.length - 1;
          downBtn.addEventListener('click', function () { moveStep(index, 1); });
          controls.appendChild(downBtn);

          var removeBtn = doc.createElement('button');
          removeBtn.type = 'button';
          removeBtn.className = 'qwen033-btn';
          removeBtn.textContent = 'Remove';
          removeBtn.setAttribute('aria-label', 'Remove step ' + String(index + 1));
          removeBtn.setAttribute('data-qwen033-focus', 'remove-' + index);
          removeBtn.addEventListener('click', function () { removeStep(index); });
          controls.appendChild(removeBtn);

          row.appendChild(controls);
          list.appendChild(row);
        })(i);
      }
    }

    addBtn.addEventListener('click', function () { addStep(); });

    renderList();
    container.appendChild(root);

    return {
      root: root,
      getSteps: function () { return getStepsPublic(steps); },
      addStep: function () { addStep(); }
    };
  }

  var api = { renderSequenceStepEditor: renderSequenceStepEditor };
  if (typeof module !== 'undefined' && module.exports) {
    module.exports = api;
  }
  if (global) {
    global.renderSequenceStepEditor = renderSequenceStepEditor;
    global.Qwen033SequenceStepEditor = api;
  }
})(typeof globalThis !== 'undefined' ? globalThis : this);