(()=>{
'use strict';
const by=id=>document.getElementById(id);
fetch('/score/api/sample-report',{method:'HEAD'}).then(r=>{if(!r.ok)document.querySelectorAll('a[href="/score/api/sample-report"]').forEach(a=>{const p=a.closest('p');(p||a).hidden=true})}).catch(()=>{});

function elem(tag,text='',cls=''){const n=document.createElement(tag);n.textContent=text;n.className=cls;return n}
const help=[{"title": "DMARC", "max": 35, "owner": "Email administrator", "proof": "Confirm legitimate senders are aligned and review recent delivery reports.", "explain": "How receivers are asked to handle messages that fail domain authentication.", "action": "Ask IT to check that dispatch, payroll and invoicing mail is authenticated before considering a stricter DMARC policy.", "rule": "35 reject, 30 quarantine, 10 monitoring only. A missing or unclear requested policy earns 0."}, {"title": "SPF", "max": 25, "owner": "Email administrator", "proof": "Compare the approved sender list with dispatch and billing services.", "explain": "How your domain describes who can send mail on its behalf.", "action": "Have your administrator reconcile legitimate senders with the SPF policy, including your dispatch and billing services.", "rule": "25 hard fail, 20 soft fail, 10 other single sender policy, 0 for an unrestricted, missing or ambiguous policy. Sender sources are not expanded."}, {"title": "DNSSEC", "max": 10, "owner": "Domain administrator", "proof": "Ask the registrar and DNS provider to confirm validation status.", "explain": "Whether the resolver marked the domain\u2019s authority response as authenticated.", "action": "Ask your domain provider to confirm whether DNSSEC validation is supported and correctly maintained.", "rule": "10 for an authenticated response to the domain authority query, otherwise 0."}, {"title": "MTA-STS", "max": 10, "owner": "Mail provider", "proof": "Confirm actual policy delivery and monitoring with the mail host.", "explain": "Whether the domain announces a transport security policy for inbound mail. The policy itself is not fetched.", "action": "Ask your email host whether MTA-STS is appropriate and how it monitors policy delivery.", "rule": "10 for one STSv1 marker with a policy ID, otherwise 0. Enforcement is not tested."}, {"title": "TLS reporting", "max": 10, "owner": "Mail provider", "proof": "Confirm that an assigned team receives and reads delivery reports.", "explain": "Whether the domain publishes a destination for mail transport failure reports. Delivery is not tested.", "action": "Ask your mail provider who receives and reviews reports about encrypted mail delivery.", "rule": "10 for one TLSRPTv1 record with a recognizable reporting destination, otherwise 0."}, {"title": "Certificate policy", "max": 10, "owner": "Website administrator", "proof": "Check issuer requirements against the certificate renewal process.", "explain": "Whether a CAA issuance rule is published directly on the domain.", "action": "Ask the website administrator to review certificate issuers and renewal requirements before changing CAA settings.", "rule": "10 for an issue rule in a CAA record, otherwise 0. Issuers and certificate validity are not evaluated."}];
const scopes=[
 ['Domain & DNS','Partial · DNSSEC response and CAA issue rule'],
 ['Email security','Partial · SPF, DMARC, MTA-STS and TLS reporting'],
 ['Website security','Unassessed · No website or TLS testing'],
 ['Brand protection','Unassessed · No lookalike research'],
 ['Infrastructure','Unassessed · No host or reputation inventory'],
 ['Compliance','Unassessed · No legal or controls review']
];
let report=null;
const form=by('entry'),domain=by('domain'),consent=by('consent'),submit=by('submit'),retry=by('retry'),widget=by('widget');
function say(t,error=false){by('notice').textContent=t;by('notice').className=error?'err':''}
function stage(n){document.querySelectorAll('.steps span').forEach((s,i)=>s.classList.toggle('on',i===n))}
function lock(b){domain.disabled=consent.disabled=b;submit.disabled=true}
function showResult(r){
 if(!r||r.method!=='2.0'||r.all.length!==6||r.all.some((q,i)=>q.title!==help[i].title||q.max!==help[i].max||!Number.isInteger(q.value)||q.value<0||q.value>q.max)||r.all.reduce((s,q)=>s+q.value,0)!==r.score)throw Error('Invalid response');
 const all=r.all.map((q,i)=>({...help[i],value:q.value,status:q.status})),score=r.score;
 const issues=all.filter(x=>x.value<x.max).sort((a,b)=>(b.max-b.value)-(a.max-a.value)),priority=issues.slice(0,3);
 report={...r,priority,all};
 if(r.reportToken){by('proReport').hidden=false;by('proReport').dataset.token=r.reportToken}else{by('proReport').hidden=true}
 if(!r.sample){by('sampleReport').hidden=false}
 by('resultDomain').textContent=r.domain;by('stamp').textContent=r.time+' · Method 2.0 · Ref '+r.receipt;
 by('score').textContent=score;by('ring').setAttribute('stroke-dasharray',score+' 100');
 by('stats').replaceChildren(...[[6,'Checked'],[issues.length,'To review'],[6-issues.length,'Full points']].map(([n,t])=>{let e=elem('span',t);e.prepend(elem('b',n));return e}));
 by('breakdown').replaceChildren();by('evidence').replaceChildren();
 for(const a of all){
  const div=elem('div','',a.value<a.max?'policy review':'policy'),line=elem('div','','row'),bar=elem('meter');
  const title=elem('strong',a.title+' ');title.append(elem('small',a.status));line.append(title,elem('span',a.value+' / '+a.max));bar.max=a.max;bar.value=a.value;bar.setAttribute('aria-label',a.title+' points');div.append(line,bar);by('breakdown').append(div);
  const detail=elem('details');detail.append(elem('summary',a.title+' · '+a.status),elem('p',a.explain),elem('p',a.rule),elem('p',a.action));by('evidence').append(detail)
 }
 by('nextHead').textContent=priority.length?'What to review first':'Keep your policies current';
 by('nextList').replaceChildren();
 priority.forEach((a,i)=>{let n=elem('div','','step');n.append(elem('strong',(i+1)+' · '+a.title),elem('p',a.action),elem('div','Suggested owner · '+a.owner,'micro'));by('nextList').append(n)});
 if(!priority.length)by('nextList').append(elem('p','All six indicators earned full points. Review policies after provider changes and confirm real billing and dispatch messages still authenticate.'));
 by('scopeList').replaceChildren(...scopes.map(([k,v])=>{let e=elem('div','','scopeRow');e.append(elem('strong',k),elem('span',v));return e}));
 try{window.fsEmit&&window.fsEmit('assessment_completed')}catch(e){}
 by('result').hidden=false;by('start').hidden=true;by('resultDomain').focus({preventScroll:true});window.scrollTo(0,0)
}
function makePdf(){
 const ink='0.05 0.19 0.23',teal='0 0.39 0.31',light='0.92 0.96 0.95',muted='0.27 0.36 0.4',white='1 1 1';
 const clean=t=>String(t).replace(/[–—]/g,'-').replace(/[’‘]/g,"'").replace(/[“”]/g,'"').replace(/·/g,'/').replace(/[^ -~]/g,' ');
 const quote=t=>clean(t).replace(/[\\()]/g,'\\$&');
 const out=[];let ops='';
 function box(x,y,w,h,c){ops+=c+' rg '+x+' '+(792-y-h)+' '+w+' '+h+' re f\n'}
 function text(x,y,t,pt=11,bold=false,c=ink){ops+='BT /F'+(bold?2:1)+' '+pt+' Tf '+c+' rg '+x+' '+(792-y)+' Td ('+quote(t)+') Tj ET\n'}
 const ctx=document.createElement('canvas').getContext('2d');
 function para(x,y,t,w,size=11,dy=14,c=ink,b=false){
  ctx.font=(b?'bold ':'')+size+'px Arial, sans-serif';
  let l='';
  for(const word of clean(t).split(' ')){
   const line=l?l+' '+word:word;
   if(l&&ctx.measureText(line).width>w*.96){text(x,y,l,size,b,c);l=word;y+=dy}else l=line
  }
  if(l)text(x,y,l,size,b,c);
  return y+dy
 }
 function head(title,num){
  box(0,0,612,87,ink);box(0,0,612,5,'0.23 0.75 0.58');
  text(43,31,'FLEET CYBERSECURITY    /    DOMAIN SECURITY SCORE',10,true,'0.58 0.92 0.81');
  text(43,64,title,23,true,white);text(493,61,report.sample?"EXAMPLE":report.time.slice(0,10),11,false,white);
  box(43,746,526,1,'0.76 0.84 0.82');text(43,764,'Public email and DNS policies only. No breach detection, penetration test or certification.',9,false,muted);text(538,764,num+' / 3',9,true,teal)
 }
 head('Your domain security report',1);
 box(43,104,526,105,light);
 text(57,126,report.sample?'SAMPLE REPORT   /   Fictional domain':'PUBLIC POLICY SCORE   /   '+report.time,10,true,teal);
 text(57,164,report.score+' / 100',26,true);
 const chunks=report.domain.match(/.{1,77}/g);
 chunks.forEach((s,i)=>text(57,182+i*10,s,8.4));
 text(43,237,'Published policy signals',15,true);
 report.all.forEach((a,i)=>{
  const y=263+i*34;
  text(43,y,a.title,11,true);text(198,y,a.status,10.5);text(504,y,a.value+' / '+a.max,11,true,teal);
  box(43,y+8,526,3,light);box(43,y+8,526*a.value/a.max,3,teal);
 });
 text(43,478,report.priority.length?'What to review with your IT provider':'Keep your policies current',15,true);
 if(!report.priority.length)para(43,504,'All six selected signals received full credit. Recheck when you change providers and verify how real dispatch and billing messages authenticate.',515);
 report.priority.forEach((q,i)=>{
  const y=506+66*i;
  text(43,y,(i+1)+'. '+q.title,11,true,teal);para(59,y+16,q.action,490,10.8,14)
 });
 para(43,709,'Use this report to plan a conversation with your IT team. A low score does not establish compromise. A high score cannot verify that your systems are secure.',510,10.2,14,muted);
 out.push(ops);ops='';head('How the score works',2);
 report.all.forEach((a,i)=>{
  const y=116+i*89;
  text(43,y,a.title+'   /   '+a.max+' possible points',12,true,teal);
  para(43,y+16,a.explain,515,10.8,13);
  para(43,y+46,a.rule,515,10.2,13,muted);
  box(43,y+76,526,.7,'0.78 0.86 0.85')
 });
 text(43,656,'Scope and limitations  /  Method 2.0',12,true,teal);
 para(43,675,'Add the six values to get a score out of 100. These are our own weights for public policy signals on the submitted domain. This is not a probability of compromise. It does not validate the full policy syntax, inherited settings, actual messages, encryption, certificates, website or internal controls. Review changes with your IT provider.',514,10.4,13,muted);
 out.push(ops);ops='';head('Review plan and coverage',3);
 text(43,115,'Suggested owners and follow-up',15,true);
 let y=141;
 for (const a of report.priority){
   text(43,y,a.title+'   /   '+a.owner,11,true,teal);
   y=para(43,y+17,a.action,510,10.2,13)+8;
   y=para(43,y,'Verification: '+a.proof,510,10,13,muted)+15
 }
 if (!report.priority.length)para(43,148,'No publication gaps in the six indicators. Review the evidence with your IT team after service changes.',510);
 text(43,436,'Scope by category',15,true);
 scopes.forEach(([category,fact],i)=>{text(43,463+i*26,category,10,true);text(204,463+i*26,fact,10,false,muted)});
 box(43,629,526,93,light);
 text(56,650,'Method 2.0  /  '+report.receipt,10,true,teal);
 para(56,670,'A review item means that a preferred published signal was not confirmed. This is not proof of a vulnerability. Confirm the actual configuration with the responsible provider before making any change. Do not infer a grade for any unassessed area.',490,10,13);
 out.push(ops);
 const objects=['<< /Type /Catalog /Pages 2 0 R >>','<< /Type /Pages /Kids [5 0 R 7 0 R 9 0 R] /Count 3 >>','<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>','<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica-Bold >>'];
 out.forEach((s,i)=>objects.push('<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Resources << /Font << /F1 3 0 R /F2 4 0 R >> >> /Contents '+(6+2*i)+' 0 R >>','<< /Length '+s.length+' >>\nstream\n'+s+'endstream'));
 let pdf='%PDF-1.4\n',indexes=[];
 objects.forEach((s,i)=>{indexes.push(pdf.length);pdf+=(i+1)+' 0 obj\n'+s+'\nendobj\n'});
 const pos=pdf.length;
 pdf+='xref\n0 '+(objects.length+1)+'\n0000000000 65535 f \n'+indexes.map(n=>String(n).padStart(10,'0')+' 00000 n \n').join('')+'trailer\n<< /Size '+(objects.length+1)+' /Root 1 0 R >>\nstartxref\n'+pos+'\n%%EOF\n';
 return new Blob([pdf],{type:'application/pdf'})
}
function download(){
 if(!report)return;
 const a=elem('a'),url=URL.createObjectURL(makePdf());
 a.href=url;a.download='Fleet_Domain_Score_'+(report.sample?"EXAMPLE":report.time.slice(0,10))+'.pdf';document.body.appendChild(a);a.click();a.remove();setTimeout(()=>URL.revokeObjectURL(url),30000)
};

by('download').onclick=function(){try{window.fsEmit&&window.fsEmit('pdf_downloaded')}catch(e){}download()};
by('proReport').onclick=async()=>{try{window.fsEmit&&window.fsEmit('pro_report_downloaded')}catch(e){}
 const btn=by('proReport'),status=by('proStatus'),token=btn.dataset.token;
 if(!token)return;
 btn.disabled=true;status.textContent='Building your full report — a few seconds…';
 try{
  const reply=await fetch('/score/api/report?token='+encodeURIComponent(token),{credentials:'same-origin'});
  if(!reply.ok)throw new Error('unavailable');
  const blob=await reply.blob();
  const a=elem('a'),url=URL.createObjectURL(blob);
  a.href=url;a.download='Cybersecurity_Assessment_'+(report.domain||'report').replace(/[^A-Za-z0-9.-]+/g,'_')+'_'+report.time.slice(0,10)+'.pdf';
  document.body.appendChild(a);a.click();a.remove();setTimeout(()=>URL.revokeObjectURL(url),30000);
  status.textContent='';
 }catch(e){
  status.textContent='The full report is unavailable right now — the quick PDF still works and contains the same score.';
 }finally{btn.disabled=false}
};
by('restart').onclick=()=>{report=null;by('proReport').hidden=true;by('sampleReport').hidden=true;by('proStatus').textContent='';form.reset();domain.value='';consent.checked=false;lock(false);reset();by('start').hidden=false;by('result').hidden=true;for(const id of ['stamp','resultDomain','score','stats','breakdown','evidence','nextList','scopeList'])by(id).replaceChildren();domain.focus({preventScroll:true});window.scrollTo(0,0)};
let generation=0,widgetId=null,token='',context=null,timeout,scriptWait;
async function post(path,body){
 const abort=new AbortController(),timer=setTimeout(()=>abort.abort(),23500);
 try{
  const reply=await fetch('/score/api/'+path,{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(body),credentials:'same-origin',referrerPolicy:'no-referrer',redirect:'error',signal:abort.signal});
  const data=await reply.json();
  if(!reply.ok)throw new Error(typeof data.detail==='string'?data.detail:'Verification unavailable.');
  return data
 }finally{clearTimeout(timer)}
}
function getTurnstile(){
 if(window.turnstile)return Promise.resolve();
 if(scriptWait)return scriptWait;
 scriptWait=new Promise((resolve,reject)=>{
  const script=document.createElement('script');script.src='https://challenges.cloudflare.com/turnstile/v0/api.js?render=explicit';script.async=true;
  function fail(){clearTimeout(timer);script.remove();scriptWait=null;reject(Error('Cloudflare could not load. Allow verification and try again.'))}
  const timer=setTimeout(fail,12000);
  script.onload=()=>{clearTimeout(timer);if(window.turnstile)resolve();else fail()};script.onerror=fail;document.head.append(script)
 });return scriptWait
}
function reset(){
 generation++;clearTimeout(timeout);token='';context=null;submit.disabled=true;retry.hidden=true;stage(0);
 if(widgetId!==null&&window.turnstile){try{window.turnstile.remove(widgetId)}catch{}}
 widgetId=null;widget.replaceChildren();say('Confirm your authorization to begin Cloudflare verification.')
}
function fail(message){reset();lock(false);say(message,true);retry.hidden=!consent.checked}
async function boot(){
 reset();
 if(!consent.checked)return;
 if(!domain.value.trim()||!domain.reportValidity()){consent.checked=false;say('Enter your company domain first.',true);domain.focus();return}
 const current=generation;
 stage(1);say('Preparing secure verification…');
 const body={domain:domain.value.trim(),consent:true,consentVersion:'domain-policy-2.0'};
 try{
  const c=await post('prepare',body);
  if(current!==generation)return;
  await getTurnstile();
  if(current!==generation)return;
  context={...body,ref:c.ref};
  const expired=()=>{if(current===generation)fail('Verification expired or failed. Retry to continue.')};
  say('Complete Cloudflare verification to continue.');
  timeout=setTimeout(expired,275000);
  widgetId=window.turnstile.render(widget,{
   sitekey:c.siteKey,action:c.action,cData:c.ref,theme:'auto',size:widget.clientWidth<305?'compact':'normal',
   'response-field':false,'refresh-expired':'manual',retry:'never',
   callback:t=>{if(current!==generation||!consent.checked||!t)return;token=t;submit.disabled=false;say('Verification received. Submit to validate it securely.')},
   'error-callback':()=>{queueMicrotask(expired);return true},'expired-callback':expired,'timeout-callback':expired
  })
 }catch(e){if(current===generation)fail(e.message||'Verification unavailable. Retry later.')}
}
domain.oninput=()=>{consent.checked=false;reset()};
consent.onchange=boot;retry.onclick=boot;
form.onsubmit=async e=>{
 e.preventDefault();
 if(submit.disabled||!consent.checked||!context||context.domain!==domain.value.trim()||!token)return;
 const payload={...context,token};
 reset();lock(true);stage(1);say('Validating your request and checking public policies…');
 try{showResult(await post('check',payload));lock(false);consent.checked=false}
 catch(ex){fail(ex.message||'Check unavailable. Please verify again.')}
};
window.addEventListener('pageshow',e=>{if(e.persisted){location.reload()}});
consent.checked=false;reset();

})();