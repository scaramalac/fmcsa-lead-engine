/* Sequence Funnel Canvas — read-only visual projection of the linear funnel editor.
   Design: docs/coordination/P21_CANVAS_DESIGN.md — no schema/API/runtime changes.
   The linear editor remains the source of truth; this component only renders. */
(function () {
  'use strict';

  function esc(s) {
    return String(s == null ? '' : s).replace(/[&<>"']/g, function (c) {
      return { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c];
    });
  }

  function templateName(templates, id) {
    if (id == null || id === '') return null;
    var t = (templates || []).find(function (x) { return Number(x.id) === Number(id); });
    return t ? (t.name || ('Template ' + id)) : ('Template ' + id);
  }

  function node(label, sub, cls, idx) {
    var dataIdx = idx == null ? '' : ' data-step-index="' + idx + '"';
    return '<div class="sqc-node ' + cls + '"' + dataIdx + ' role="button" tabindex="0">' +
      '<div class="sqc-label">' + esc(label) + '</div>' +
      (sub ? '<div class="sqc-sub">' + esc(sub) + '</div>' : '') +
      '</div>';
  }

  function edge(label, cls) {
    return '<div class="sqc-edge ' + (cls || '') + '">' +
      '<div class="sqc-edge-line"></div>' +
      (label ? '<div class="sqc-edge-label">' + esc(label) + '</div>' : '') +
      '</div>';
  }

  /* input: {
       steps: [{delay_days, template_id, template_b_id}],
       templates: [{id, name}],
       positiveName: string|null,   // positive branch target sequence name
       negativeName: string|null,
       onSelectStep: function(index) — optional click hook (highlights linear row)
     } */
  function renderSequenceCanvas(mount, input) {
    if (!mount) return;
    var steps = Array.isArray(input.steps) ? input.steps : [];
    var templates = input.templates || [];
    var html = '<div class="sqc-canvas" aria-label="Funnel canvas">';

    html += node('Start', 'lead enters funnel', 'sqc-start', null);
    html += edge('immediately');

    steps.forEach(function (step, i) {
      var tname = templateName(templates, step.template_id) || '(no template)';
      var subs = [];
      if (i > 0) subs.push('wait ' + (Number(step.delay_days) || 0) + 'd');
      var bname = templateName(templates, step.template_b_id);
      if (bname) subs.push('A/B: ' + bname);
      html += node('Step ' + (i + 1) + ' — ' + tname, subs.join(' · ') || null, 'sqc-step', i);
      if (i < steps.length - 1) {
        var d = Number(steps[i + 1].delay_days) || 0;
        html += edge(d + ' day' + (d === 1 ? '' : 's'));
      }
    });

    if (!steps.length) {
      html += '<div class="sqc-empty">No steps — the funnel ends immediately.</div>';
    }

    html += edge(null);
    html += node('End', 'steps stop forever on any reply', 'sqc-end', null);

    // branch targets (sequence-level, existing fields)
    html += '<div class="sqc-branches">';
    html += '<div class="sqc-branch sqc-pos">On positive reply → ' + esc(input.positiveName || 'stop / no sub-funnel') + '</div>';
    html += '<div class="sqc-branch sqc-neg">On negative reply → ' + esc(input.negativeName || 'stop / no sub-funnel') + '</div>';
    html += '</div></div>';

    mount.innerHTML = html;

    if (typeof input.onSelectStep === 'function') {
      mount.querySelectorAll('.sqc-node[data-step-index]').forEach(function (el) {
        var idx = Number(el.getAttribute('data-step-index'));
        function fire() { input.onSelectStep(idx); }
        el.addEventListener('click', fire);
        el.addEventListener('keydown', function (ev) {
          if (ev.key === 'Enter' || ev.key === ' ') { ev.preventDefault(); fire(); }
        });
      });
    }
  }

  window.renderSequenceCanvas = renderSequenceCanvas;
})();
