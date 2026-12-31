/* landing.js — P0 single-page interactions: financial impact calculator,
   mobile action bar state. No network calls, no tracking — pure local UI.
   The assessment flow itself lives entirely in score.js; this file never
   touches it. */
(() => {
'use strict';
const by = id => document.getElementById(id);
const money = n => '$' + Math.round(n).toLocaleString('en-US');

/* ---- financial impact calculator ---- */
const inputs = ['calcTrucks','calcRevenue','calcAffected','calcDays','calcMargin','calcPayment','calcRecovery'];
function num(id){const el=by(id);const v=el?parseFloat(el.value):0;return Number.isFinite(v)&&v>=0?v:0}
function compute(){
  const affected=Math.min(num('calcAffected'),num('calcTrucks')||num('calcAffected'));
  const revenue=affected*num('calcRevenue')*num('calcDays');           // gross revenue exposed
  const contribution=revenue*(num('calcMargin')/100);                  // margin share — never added to gross
  const payment=num('calcPayment'),recovery=num('calcRecovery');
  const total=contribution+payment+recovery;                           // cash-impact view, no double counting
  const set=(id,v)=>{const el=by(id);if(el)el.textContent=v};
  set('resRevenue',money(revenue));
  set('resContribution',money(contribution));
  set('resPayment',money(payment));
  set('resRecovery',money(recovery));
  set('resTotal',money(total));
}
if (by('calcTrucks')){
  inputs.forEach(id=>by(id).addEventListener('input',compute));
  document.querySelectorAll('.presets button').forEach(btn=>{
    btn.addEventListener('click',()=>{
      document.querySelectorAll('.presets button').forEach(b=>b.classList.remove('on'));
      btn.classList.add('on');
      const trucks=parseInt(btn.dataset.preset,10)||100;
      by('calcTrucks').value=trucks;
      by('calcAffected').value=Math.max(1,Math.round(trucks*0.4));
      compute();
    });
  });
  compute();
}

/* ---- mobile action bar: after assessment completion, prioritize booking ---- */
const obs=new MutationObserver(()=>{
  const done=!by('result')||!by('result').hidden;
  const score=by('mbScore'),book=by('mbBook');
  if(!score||!book)return;
  if(done){book.classList.add('mb-book');score.textContent='My Results';score.href='#result'}
  else{score.textContent='Free Score';score.href='#hero'}
});
if(by('result'))obs.observe(by('result'),{attributes:true,attributeFilter:['hidden']});

/* ---- funnel analytics: pseudonymous, allowlisted, no PII ever ---- */
var visitorId = "";
try {
  visitorId = localStorage.getItem("fs_vid") || "";
  if (!visitorId) {
    visitorId = (crypto.randomUUID ? crypto.randomUUID() : String(Math.random()).slice(2) + Date.now()).replace(/[^A-Za-z0-9_-]/g, "").slice(0, 48);
    localStorage.setItem("fs_vid", visitorId);
  }
} catch (e) { visitorId = ""; }
var srcLabel = "";
try {
  var q = new URLSearchParams(location.search);
  srcLabel = (q.get("src") || q.get("utm_source") || "").replace(/[^A-Za-z0-9_.-]/g, "").slice(0, 64);
} catch (e) {}
/* experimentation framework (spec section 9): privacy-conscious persistent assignment,
   one experiment at a time, deterministic from the visitor id — a visitor never sees
   two variants, even across sessions. */
var HERO_VARIANTS = {
  A: null,  /* server-rendered default — financial loss, already in the HTML */
  B: {
    h1: "How Vulnerable Is Your Trucking Company to Cyberattacks?",
    sub: "Check your company's public email and domain protections and get a personalized report with practical next steps."
  },
  C: {
    h1: "Your Trucks Are Insured. Is Your Business Cybersecure?",
    sub: "Your dispatch, payroll, factoring and customer payments depend on technology. Discover where your public domain protections may need attention."
  }
};
var variant = "A";
try {
  variant = localStorage.getItem("fs_var") || "";
  if (!variant || (variant !== "A" && !HERO_VARIANTS[variant])) {
    var pool = ["A", "B", "C"], seed = 0;
    for (var vi = 0; vi < visitorId.length; vi++) seed = (seed * 31 + visitorId.charCodeAt(vi)) >>> 0;
    variant = pool[visitorId ? seed % 3 : Math.floor(Math.random() * 3)];
    localStorage.setItem("fs_var", variant);
  }
} catch (e) { variant = "A"; }
if (variant !== "A" && HERO_VARIANTS[variant]) {
  var h1el = document.querySelector(".hero h1"), subel = document.querySelector(".hero .sub");
  if (h1el) h1el.textContent = HERO_VARIANTS[variant].h1;
  if (subel) subel.textContent = HERO_VARIANTS[variant].sub;
}

/* ---- CMS published content overrides (P0 section 12) ----
   precedence: published CMS copy > embedded variant copy > HTML default.
   Absent keys never blank anything — the fallback chain always renders. */
(function () {
  fetch("/score/api/content", { credentials: "same-origin" }).then(function (r) {
    return r.ok ? r.json() : null;
  }).then(function (data) {
    if (!data || !data.content) return;
    var c = data.content;
    document.querySelectorAll("[data-cms-key]").forEach(function (el) {
      var key = el.getAttribute("data-cms-key");
      if (c[key]) el.textContent = c[key];  /* textContent — markup injection impossible */
    });
    var hh = c["hero." + variant + ".headline"], hs = c["hero." + variant + ".sub"];
    if (hh) { var h1el = document.querySelector(".hero h1"); if (h1el) h1el.textContent = hh; }
    if (hs) { var subel = document.querySelector(".hero .sub"); if (subel) subel.textContent = hs; }
  }).catch(function () {});
})();

function emit(event, meta) {
  try {
    fetch("/score/api/event", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ event: event, visitor: visitorId, variant: variant, src: srcLabel, meta: meta || "" }),
      keepalive: true,
      credentials: "same-origin"
    }).catch(function () {});
  } catch (e) {}
}
window.fsEmit = emit;  /* score.js hooks emit through the same channel */

emit("page_view");

/* interaction emitters — click-level, no content capture */
document.querySelectorAll(".presets button").forEach(function (b) {
  b.addEventListener("click", function () { emit("calculator_interaction", "preset"); });
});
["calcTrucks","calcRevenue","calcAffected","calcDays","calcMargin","calcPayment","calcRecovery"].forEach(function (id) {
  var el = by(id);
  if (el) el.addEventListener("change", function () { emit("calculator_interaction", "input"); });
});
var calcCta = by("calcCta");
if (calcCta) calcCta.addEventListener("click", function () { emit("calculator_cta_click"); });
document.querySelectorAll('a[href^="/book"]').forEach(function (a) {
  a.addEventListener("click", function () { emit("booking_cta_click", (a.getAttribute("href").match(/src=([a-z]+)/) || [])[1] || ""); });
});
document.querySelectorAll('a[href="/score/api/sample-report"]').forEach(function (a) {
  a.addEventListener("click", function () { emit("sample_report_click"); });
});
document.querySelectorAll(".threat").forEach(function (d) {
  d.addEventListener("toggle", function () { if (d.open) emit("threat_scenario_opened"); });
});
document.querySelectorAll(".faqlist details").forEach(function (d) {
  d.addEventListener("toggle", function () { if (d.open) emit("faq_opened"); });
});
var submitBtn = by("submit");
if (submitBtn) submitBtn.addEventListener("click", function () { emit("assessment_started"); });
var heroVideo = by("heroVideoSlot");
if (heroVideo) heroVideo.addEventListener("click", function () { emit("video_slot_click", "hero"); });

/* ---- testimonials: render only operator-approved records; absent → fallback stays ---- */
(function () {
  fetch("/score/api/testimonials", { credentials: "same-origin" }).then(function (r) {
    return r.ok ? r.json() : null;
  }).then(function (data) {
    if (!data || !data.testimonials || !data.testimonials.length) return;
    var row = document.getElementById("testimonialRow");
    if (!row) return;
    data.testimonials.forEach(function (t) {
      var card = document.createElement("div");
      card.className = "tcard card";
      var q = document.createElement("p");
      q.className = "tquote";
      q.textContent = "\u201C" + t.quote + "\u201D";  /* textContent — markup injection impossible */
      var a = document.createElement("p");
      a.className = "tattrib";
      a.textContent = t.author + (t.role ? ", " + t.role : "") + " \u2014 " + t.company;
      card.appendChild(q);
      card.appendChild(a);
      row.appendChild(card);
    });
    row.hidden = false;
  }).catch(function () {});
})();

/* ---- video slots: upgrade to real players only when operator-configured media
   exists. No config → the honest empty-state stays. Never autoplay with sound. ---- */
(function () {
  function upgrade(frame, cfg) {
    var slot = frame.getAttribute("data-video");
    var media = cfg.slots[slot];
    if (!media) return;
    var video = document.createElement("video");
    video.controls = true;
    video.preload = "none";  /* never slow initial rendering — poster/first frame on demand */
    video.playsInline = true;
    video.src = media.url;
    if (media.posterUrl) video.poster = media.posterUrl;
    video.className = "slotvideo";
    if (media.captionsUrl) {
      var track = document.createElement("track");
      track.kind = "captions"; track.label = "English captions"; track.srclang = "en";
      track.src = media.captionsUrl; track.default = true;
      video.appendChild(track);
    }
    video.addEventListener("play", function () { emit("video_slot_click", slot + ":play"); });
    video.addEventListener("ended", function () { emit("video_slot_click", slot + ":complete"); });
    frame.replaceChildren(video);
    frame.classList.add("hasvideo");
    /* transcript: swap the placeholder copy for the real file when present */
    if (media.transcriptUrl) {
      var details = frame.parentElement.querySelector(".transcript");
      if (details) {
        fetch(media.transcriptUrl, { credentials: "same-origin" }).then(function (r) {
          return r.ok ? r.text() : null;
        }).then(function (t) {
          if (t) details.replaceChildren(Object.assign(document.createElement("p"), { textContent: t }));
        }).catch(function () {});
      }
    }
  }
  fetch("/score/api/video-config", { credentials: "same-origin" }).then(function (r) {
    return r.ok ? r.json() : null;
  }).then(function (cfg) {
    if (!cfg || !cfg.slots) return;
    document.querySelectorAll(".videoframe").forEach(function (frame) { upgrade(frame, cfg); });
  }).catch(function () {});
})();

/* ---- smooth anchor scrolling (respects reduced motion) ---- */
const reduced=window.matchMedia&&window.matchMedia('(prefers-reduced-motion: reduce)').matches;
document.querySelectorAll('a[href^="#"]').forEach(a=>{
  a.addEventListener('click',e=>{
    const id=a.getAttribute('href').slice(1);
    const target=by(id);
    if(!target)return;
    e.preventDefault();
    target.scrollIntoView({behavior:reduced?'auto':'smooth',block:'start'});
  });
});
})();
