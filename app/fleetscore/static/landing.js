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
