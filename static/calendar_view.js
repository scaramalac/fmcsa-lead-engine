/* Calendar view component (standalone). No deps, no network calls.
 * Mount: renderCalendarView(container, tasks, options)
 */
(function (root, factory) {
  if (typeof module === "object" && module.exports) module.exports = factory();
  else root.renderCalendarView = factory();
})(typeof globalThis !== "undefined" ? globalThis : window, function () {
  "use strict";

  var TZ = "America/Chicago";
  var WEEKDAYS = ["Sun", "Mon", "Tue", "Wed", "Thu", "Fri", "Sat"];

  function pad2(n) { return String(n).padStart(2, "0"); }

  function ymdInTz(date, tz) {
    var d = date instanceof Date ? date : new Date(date);
    var parts = new Intl.DateTimeFormat("en-US", {
      timeZone: tz || TZ, year: "numeric", month: "2-digit", day: "2-digit"
    }).formatToParts(d);
    var m = {};
    for (var i = 0; i < parts.length; i++) m[parts[i].type] = parts[i].value;
    return m.year + "-" + m.month + "-" + m.day;
  }

  function todayYmd(tz) { return ymdInTz(new Date(), tz); }

  function parseYmd(ymd) {
    var m = /^([0-9]{4})-([0-9]{2})-([0-9]{2})$/.exec(String(ymd || "").slice(0, 10));
    if (!m) return null;
    return { y: +m[1], m: +m[2], d: +m[3] };
  }

  function cmpYmd(a, b) { return a === b ? 0 : (a < b ? -1 : 1); }

  function daysInMonth(y, m) { return new Date(Date.UTC(y, m, 0)).getUTCDate(); }

  function weekdayOfYmd(ymd) {
    var p = parseYmd(ymd);
    return new Date(Date.UTC(p.y, p.m - 1, p.d)).getUTCDay();
  }

  function addDays(ymd, n) {
    var p = parseYmd(ymd);
    var d = new Date(Date.UTC(p.y, p.m - 1, p.d + n));
    return d.getUTCFullYear() + "-" + pad2(d.getUTCMonth() + 1) + "-" + pad2(d.getUTCDate());
  }

  function monthLabel(y, m) {
    return new Date(Date.UTC(y, m - 1, 1)).toLocaleString("en-US", { month: "long", year: "numeric", timeZone: "UTC" });
  }

  function weekStart(ymd) {
    return addDays(ymd, -weekdayOfYmd(ymd));
  }

  function normalizeTasks(tasks) {
    var out = [];
    for (var i = 0; i < (tasks || []).length; i++) {
      var t = tasks[i] || {};
      var due = String(t.due_date || t.due || "").slice(0, 10);
      if (!parseYmd(due)) continue;
      out.push({
        id: t.id != null ? t.id : i,
        due_date: due,
        note: String(t.note || t.title || "").trim(),
        dot_number: t.dot_number != null ? String(t.dot_number) : "",
        done: !!t.done
      });
    }
    return out;
  }

  function groupByDate(tasks) {
    var map = {};
    for (var i = 0; i < tasks.length; i++) {
      var k = tasks[i].due_date;
      (map[k] = map[k] || []).push(tasks[i]);
    }
    return map;
  }

  function esc(s) {
    return String(s == null ? "" : s)
      .replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;").replace(/'/g, "&#39;");
  }

  function el(tag, cls, text) {
    var n = document.createElement(tag);
    if (cls) n.className = cls;
    if (text != null) n.textContent = text;
    return n;
  }

  function renderCalendarView(container, tasks, options) {
    if (!container) throw new Error("renderCalendarView: container required");
    options = options || {};
    var tz = options.timezone || TZ;
    var onTaskClick = typeof options.onTaskClick === "function" ? options.onTaskClick : function () {};
    var onDayClick = typeof options.onDayClick === "function" ? options.onDayClick : function () {};
    var initialView = options.initialView || ((window.innerWidth <= 768) ? "week" : "month");
    var state = {
      view: initialView === "week" ? "week" : "month",
      cursor: options.initialDate ? String(options.initialDate).slice(0, 10) : todayYmd(tz),
      selected: options.selectedDate ? String(options.selectedDate).slice(0, 10) : todayYmd(tz),
      tasks: normalizeTasks(tasks)
    };
    if (!parseYmd(state.cursor)) state.cursor = todayYmd(tz);
    if (!parseYmd(state.selected)) state.selected = state.cursor;

    container.innerHTML = "";
    container.classList.add("cv-root");

    var header = el("div", "cv-header");
    var left = el("div", "cv-header-left");
    var navPrev = el("button", "cv-nav", "\u2039");
    navPrev.type = "button"; navPrev.setAttribute("aria-label", "Previous");
    var navNext = el("button", "cv-nav", "\u203A");
    navNext.type = "button"; navNext.setAttribute("aria-label", "Next");
    var title = el("div", "cv-title");
    left.appendChild(navPrev); left.appendChild(navNext); left.appendChild(title);

    var right = el("div", "cv-header-right");
    var toggle = el("div", "cv-toggle");
    var monthBtn = el("button", "cv-toggle-btn", "Month");
    monthBtn.type = "button"; monthBtn.dataset.view = "month";
    var weekBtn = el("button", "cv-toggle-btn", "Week");
    weekBtn.type = "button"; weekBtn.dataset.view = "week";
    toggle.appendChild(monthBtn); toggle.appendChild(weekBtn);
    var todayBtn = el("button", "cv-today-btn", "Today");
    todayBtn.type = "button";
    right.appendChild(toggle); right.appendChild(todayBtn);
    header.appendChild(left); header.appendChild(right);

    var gridWrap = el("div", "cv-grid-wrap");
    var weekdaysRow = el("div", "cv-weekdays");
    for (var wi = 0; wi < WEEKDAYS.length; wi++) weekdaysRow.appendChild(el("div", "cv-weekday", WEEKDAYS[wi]));
    var grid = el("div", "cv-grid");
    gridWrap.appendChild(weekdaysRow); gridWrap.appendChild(grid);

    var detail = el("div", "cv-detail");
    var detailHead = el("div", "cv-detail-head");
    var detailTitle = el("div", "cv-detail-title");
    var detailCount = el("div", "cv-detail-count");
    detailHead.appendChild(detailTitle); detailHead.appendChild(detailCount);
    var detailList = el("div", "cv-detail-list");
    detail.appendChild(detailHead); detail.appendChild(detailList);

    container.appendChild(header);
    container.appendChild(gridWrap);
    container.appendChild(detail);
    function visibleDays() {
      var cur = parseYmd(state.cursor);
      if (state.view === "week") {
        var start = weekStart(state.cursor);
        var days = [];
        for (var i = 0; i < 7; i++) days.push(addDays(start, i));
        return { days: days, label: "Week of " + monthLabel(cur.y, cur.m).split(" ")[0] + " " + parseYmd(start).d + ", " + parseYmd(start).y };
      }
      var first = cur.y + "-" + pad2(cur.m) + "-01";
      var dim = daysInMonth(cur.y, cur.m);
      var lead = weekdayOfYmd(first);
      var cells = [];
      for (var p = 0; p < lead; p++) cells.push(addDays(first, p - lead));
      for (var d = 1; d <= dim; d++) cells.push(cur.y + "-" + pad2(cur.m) + "-" + pad2(d));
      var tail = (7 - (cells.length % 7)) % 7;
      for (var t = 1; t <= tail; t++) cells.push(addDays(cur.y + "-" + pad2(cur.m) + "-" + pad2(dim), t));
      return { days: cells, label: monthLabel(cur.y, cur.m) };
    }

    function taskStatus(task, today) {
      if (task.done) return "done";
      if (cmpYmd(task.due_date, today) < 0) return "overdue";
      if (cmpYmd(task.due_date, today) === 0) return "today";
      return "upcoming";
    }

    function render() {
      var today = todayYmd(tz);
      var byDate = groupByDate(state.tasks);
      var vis = visibleDays();
      title.textContent = vis.label;
      monthBtn.classList.toggle("is-active", state.view === "month");
      weekBtn.classList.toggle("is-active", state.view === "week");
      grid.className = "cv-grid " + (state.view === "week" ? "cv-grid-week" : "cv-grid-month");
      grid.innerHTML = "";

      for (var i = 0; i < vis.days.length; i++) {
        var ymd = vis.days[i];
        var p = parseYmd(ymd);
        var inMonth = p.m === parseYmd(state.cursor).m;
        var dayTasks = byDate[ymd] || [];
        var overdueCount = 0, openCount = 0;
        for (var k = 0; k < dayTasks.length; k++) {
          var st = taskStatus(dayTasks[k], today);
          if (st === "overdue") overdueCount++;
          if (!dayTasks[k].done) openCount++;
        }
        var cell = el("button", "cv-cell");
        cell.type = "button";
        cell.dataset.date = ymd;
        cell.setAttribute("aria-label", ymd + ", " + dayTasks.length + " tasks");
        if (!inMonth && state.view === "month") cell.className += " is-outside";
        if (ymd === today) cell.className += " is-today";
        if (ymd === state.selected) cell.className += " is-selected";
        if (overdueCount > 0) cell.className += " has-overdue";
        if (dayTasks.length === 0) cell.className += " is-empty";

        var num = el("div", "cv-daynum", String(p.d));
        cell.appendChild(num);

        var dots = el("div", "cv-dots");
        var maxDots = 3;
        for (var j = 0; j < Math.min(dayTasks.length, maxDots); j++) {
          var dot = el("span", "cv-dot cv-dot-" + taskStatus(dayTasks[j], today));
          dots.appendChild(dot);
        }
        if (dayTasks.length > maxDots) dots.appendChild(el("span", "cv-more", "+" + (dayTasks.length - maxDots)));
        cell.appendChild(dots);

        if (openCount > 0) {
          var badge = el("span", "cv-badge", String(openCount));
          if (overdueCount > 0) badge.className += " cv-badge-overdue";
          cell.appendChild(badge);
        }

        cell.addEventListener("click", (function (dateStr) {
          return function () {
            state.selected = dateStr;
            render();
            onDayClick(dateStr, (byDate[dateStr] || []).slice());
          };
        })(ymd));
        grid.appendChild(cell);
      }

      renderDetail(byDate, today);
    }

    function renderDetail(byDate, today) {
      var list = byDate[state.selected] || [];
      var p = parseYmd(state.selected);
      var label = new Date(Date.UTC(p.y, p.m - 1, p.d)).toLocaleDateString("en-US", { weekday: "long", month: "long", day: "numeric", timeZone: "UTC" });
      detailTitle.textContent = label;
      detailCount.textContent = list.length ? (list.length + " task" + (list.length === 1 ? "" : "s")) : "No tasks";
      detailList.innerHTML = "";
      if (!list.length) {
        detailList.appendChild(el("div", "cv-empty", "No tasks due this day."));
        return;
      }
      var sorted = list.slice().sort(function (a, b) {
        if (a.done !== b.done) return a.done ? 1 : -1;
        return String(a.note).localeCompare(String(b.note));
      });
      for (var i = 0; i < sorted.length; i++) {
        (function (task) {
          var st = taskStatus(task, today);
          var row = el("button", "cv-task cv-task-" + st);
          row.type = "button";
          var status = el("span", "cv-task-status", st === "overdue" ? "Overdue" : (st === "today" ? "Today" : (st === "done" ? "Done" : "Upcoming")));
          var note = el("span", "cv-task-note", task.note || "(no note)");
          var meta = el("span", "cv-task-meta", task.dot_number ? "DOT " + task.dot_number : "");
          row.appendChild(status); row.appendChild(note); row.appendChild(meta);
          row.addEventListener("click", function () { onTaskClick(task); });
          detailList.appendChild(row);
        })(sorted[i]);
      }
    }

    function shiftCursor(dir) {
      var p = parseYmd(state.cursor);
      if (state.view === "week") {
        state.cursor = addDays(state.cursor, dir * 7);
      } else {
        var m = p.m + dir;
        var y = p.y;
        if (m < 1) { m = 12; y--; }
        if (m > 12) { m = 1; y++; }
        var day = Math.min(p.d, daysInMonth(y, m));
        state.cursor = y + "-" + pad2(m) + "-" + pad2(day);
      }
      render();
    }

    navPrev.addEventListener("click", function () { shiftCursor(-1); });
    navNext.addEventListener("click", function () { shiftCursor(1); });
    monthBtn.addEventListener("click", function () { state.view = "month"; render(); });
    weekBtn.addEventListener("click", function () { state.view = "week"; render(); });
    todayBtn.addEventListener("click", function () {
      var t = todayYmd(tz);
      state.cursor = t; state.selected = t; render();
      onDayClick(t, (groupByDate(state.tasks)[t] || []).slice());
    });

    render();

    return {
      setTasks: function (next) { state.tasks = normalizeTasks(next); render(); },
      getState: function () { return { view: state.view, cursor: state.cursor, selected: state.selected, timezone: tz }; },
      goToDate: function (ymd) { if (parseYmd(ymd)) { state.cursor = ymd; state.selected = ymd; render(); } },
      destroy: function () { container.innerHTML = ""; container.classList.remove("cv-root"); }
    };
  }

  // Demo data guarded by flag. Usage: renderCalendarViewDemo(el)
  function renderCalendarViewDemo(container, options) {
    options = options || {};
    var base = todayYmd(options.timezone || TZ);
    var p = parseYmd(base);
    var m = p.y + "-" + pad2(p.m) + "-";
    var demo = [
      { id: 1, due_date: base, note: "Call back Swift owner-operator", dot_number: "1234567", done: false },
      { id: 2, due_date: base, note: "Send revised rate confirmation", dot_number: "2345678", done: false },
      { id: 3, due_date: addDays(base, -2), note: "Overdue: verify insurance cert", dot_number: "3456789", done: false },
      { id: 4, due_date: addDays(base, -1), note: "Missed follow-up: onboarding docs", dot_number: "4567890", done: true },
      { id: 5, due_date: addDays(base, 1), note: "Check MC authority status", dot_number: "5678901", done: false },
      { id: 6, due_date: addDays(base, 3), note: "Schedule safety review", dot_number: "6789012", done: false },
      { id: 7, due_date: addDays(base, 4), note: "Quarterly check-in", dot_number: "7890123", done: false },
      { id: 8, due_date: m + "15", note: "Mid-month pipeline review", dot_number: "8901234", done: false }
    ];
    return renderCalendarView(container, demo, Object.assign({ initialDate: base, selectedDate: base }, options));
  }

  renderCalendarView.renderCalendarViewDemo = renderCalendarViewDemo;
  renderCalendarView._internal = { ymdInTz: ymdInTz, addDays: addDays, weekStart: weekStart, normalizeTasks: normalizeTasks };
  return renderCalendarView;
});
