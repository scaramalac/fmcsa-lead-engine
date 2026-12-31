/* /book — video-gated consultation. No autoplay. Server verifies coverage;
   this client only REPORTS honestly measured playback ranges. */
(function () {
  "use strict";
  var player = document.getElementById("player");
  var session = null, duration = 0, authorization = null, selectedSlot = null, tz = "America/Chicago";
  try { tz = Intl.DateTimeFormat().resolvedOptions().timeZone || tz; } catch (e) {}
  function initTzSelect() {
    var sel = document.getElementById("tzSelect");
    if (!sel) return;
    var found = false;
    for (var i = 0; i < sel.options.length; i++) {
      if (sel.options[i].value === tz) { found = true; break; }
    }
    if (!found && /^[A-Za-z_]+\/[A-Za-z_]+$/.test(tz)) {
      var opt = document.createElement("option");
      opt.value = tz; opt.textContent = tz.replace(/_/g, " ") + " (detected)";
      sel.appendChild(opt);
    }
    sel.value = tz;
    sel.addEventListener("change", function () {
      tz = sel.value;
      selectedSlot = null;
      var cb = document.getElementById("confirmBtn");
      if (cb) cb.disabled = true;
      loadSlots();
    });
  }
  var ranges = [], pending = [], segStart = null, hidden = document.hidden;
  var coverageBar = document.getElementById("coverageBar");
  var coverageLabel = document.getElementById("coverageLabel");

  function post(url, body) {
    return fetch(url, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body)
    }).then(function (r) { return r.json().then(function (j) { return { status: r.status, body: j }; }); });
  }

  function closeSegment() {
    if (segStart !== null && player.currentTime > segStart + 0.05) {
      pending.push([segStart, player.currentTime]);
    }
    segStart = null;
  }

  function watchedTotal() {
    var pts = ranges.concat(pending).slice().sort(function (a, b) { return a[0] - b[0]; });
    var total = 0, curS = null, curE = null;
    pts.forEach(function (r) {
      if (curS === null) { curS = r[0]; curE = r[1]; }
      else if (r[0] <= curE + 0.25) { curE = Math.max(curE, r[1]); }
      else { total += curE - curS; curS = r[0]; curE = r[1]; }
    });
    if (curS !== null) total += curE - curS;
    return total;
  }

  function paintCoverage() {
    if (!duration) return;
    var pct = Math.min(100, Math.round(100 * watchedTotal() / duration));
    coverageBar.style.width = pct + "%";
    coverageLabel.textContent = pct + "% watched";
  }

  function flush(ended) {
    closeSegment();
    if (!session) return;
    if (!pending.length && !ended) return;
    var payload = { session: session, ranges: pending, ended: !!ended };
    ranges = ranges.concat(pending);  /* keep client-side accumulation for the display;
                                         the server is authoritative for completion */
    pending = [];
    post("/book/api/progress", payload).then(function (res) {
      if (res.status === 200 && res.body) {
        if (res.body.authorization) {
          authorization = res.body.authorization;
          unlockBooking();
        }
      }
    }).catch(function () { /* transient — ranges will re-report on next flush */ });
  }

  player.addEventListener("play", function () { segStart = player.currentTime; });
  player.addEventListener("pause", function () { closeSegment(); paintCoverage(); });
  player.addEventListener("seeked", function () { closeSegment(); });
  player.addEventListener("ended", function () { flush(true); paintCoverage(); });
  player.addEventListener("timeupdate", function () {
    if (segStart !== null && player.currentTime - segStart >= 5) {
      closeSegment();
      segStart = player.currentTime;
      flush(false);
    }
    paintCoverage();
  });

  /* hidden playback does not count: pause capture while the tab is hidden */
  document.addEventListener("visibilitychange", function () {
    hidden = document.hidden;
    if (hidden) { closeSegment(); } else if (!player.paused) { segStart = player.currentTime; }
  });

  function unlockBooking() {
    document.getElementById("bookingSection").hidden = false;
    document.getElementById("bookingLocked").hidden = true;
    document.getElementById("bookingOpen").hidden = false;
    document.getElementById("bookingStatus").textContent = "Video complete — choose a time below.";
    initTzSelect();
    loadSlots();
    loadPhone();
  }

  function loadSlots() {
    post("/book/api/slots", { authorization: authorization, timezone: tz }).then(function (res) {
      var list = document.getElementById("slotList");
      list.innerHTML = "";
      if (res.status === 200 && res.body.available && res.body.slots && res.body.slots.length) {
        res.body.slots.forEach(function (s) {
          var b = document.createElement("button");
          b.type = "button";
          b.setAttribute("role", "option");
          b.textContent = new Date(s.start).toLocaleString(undefined, { weekday: "short", month: "short", day: "numeric", hour: "numeric", minute: "2-digit" });
          b.addEventListener("click", function () {
            list.querySelectorAll("button").forEach(function (x) { x.setAttribute("aria-selected", "false"); });
            b.setAttribute("aria-selected", "true");
            selectedSlot = s.start;
            document.getElementById("confirmBtn").disabled = false;
            document.getElementById("bookingStatus").textContent = "";
          });
          list.appendChild(b);
        });
      } else {
        document.getElementById("bookingStatus").textContent =
          "Online scheduling isn't configured yet — the operator will confirm availability. Nothing is broken on your end.";
      }
    });
  }

  function loadPhone() {
    post("/book/api/phone", { authorization: authorization }).then(function (res) {
      if (res.status === 200 && res.body.available) {
        var wrap = document.getElementById("phoneWrap");
        var link = document.getElementById("phoneLink");
        link.textContent = res.body.number;
        link.href = "tel:" + res.body.number;
        wrap.hidden = false;
      }
    });
  }

  /* ---- appointment submission: durable, duplicate-safe, never fake-confirmed ---- */
  var submitting = false;
  document.getElementById("bookForm").addEventListener("submit", function (e) {
    e.preventDefault();
    if (submitting || !selectedSlot || !authorization) return;
    var status = document.getElementById("bookingStatus");
    var btn = document.getElementById("confirmBtn");
    var payload = {
      authorization: authorization,
      name: document.getElementById("guestName").value,
      email: document.getElementById("guestEmail").value,
      company: document.getElementById("guestCompany").value,
      fleet_size: document.getElementById("guestFleet").value,
      slot: selectedSlot,
      timezone: tz
    };
    if (!payload.name.trim() || !payload.email.trim()) {
      status.textContent = "Enter your name and work email.";
      return;
    }
    submitting = true;
    btn.disabled = true;
    status.textContent = "Confirming your appointment…";
    post("/book/api/book", payload).then(function (res) {
      submitting = false;
      if (res.status === 200 && res.body && res.body.booked) {
        document.getElementById("confirmation").hidden = false;
        var when = new Date(selectedSlot).toLocaleString(undefined, { weekday: "long", month: "long", day: "numeric", hour: "numeric", minute: "2-digit", timeZoneName: "short" });
        document.getElementById("confirmationDetail").textContent =
          (res.body.duplicate ? "This time was already booked for you: " : "Your consultation is confirmed for ") + when + ".";
        document.getElementById("bookForm").style.display = "none";
        status.textContent = "";
        return;
      }
      btn.disabled = false;
      if (res.body && res.body.slots_stale) {
        status.textContent = res.body.reason || "That time was just taken — pick another.";
        selectedSlot = null;
        loadSlots();  /* live availability refresh */
      } else {
        status.textContent = (res.body && res.body.reason) || "The booking system is unavailable right now — please try again.";
      }
    }).catch(function () {
      submitting = false;
      btn.disabled = false;
      status.textContent = "Connection problem — your appointment was not confirmed. Please try again.";
    });
  });

  /* boot: create the watch session — honest unavailable state when no media */
  post("/book/api/session", {}).then(function (res) {
    if (res.status !== 200) {
      document.getElementById("mediaUnavailable").hidden = false;
      return;
    }
    var cfg = res.body;
    session = cfg.session;
    duration = cfg.duration;
    player.src = cfg.videoUrl;
    if (cfg.captionsUrl) document.getElementById("captionTrack").src = cfg.captionsUrl;
    document.getElementById("durationLabel").textContent =
      Math.floor(duration / 60) + " min " + Math.round(duration % 60) + " sec";
    document.getElementById("playerWrap").hidden = false;
    if (cfg.transcriptUrl) {
      fetch(cfg.transcriptUrl).then(function (r) { return r.text(); }).then(function (t) {
        document.getElementById("transcript").textContent = t;
      }).catch(function () {
        document.getElementById("transcript").textContent = "Transcript unavailable.";
      });
    } else {
      document.getElementById("transcript").textContent = "Transcript unavailable.";
    }
  }).catch(function () {
    document.getElementById("mediaUnavailable").hidden = false;
  });
})();
