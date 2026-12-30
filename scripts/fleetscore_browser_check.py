"""Exercise the served UI with an intercepted widget and server requests. Never contact Cloudflare."""
from pathlib import Path
import json,os,tempfile
from playwright.sync_api import sync_playwright
from pypdf import PdfReader

base=Path(__file__).resolve().parents[1]/'app/fleetscore/static'
domain='northline-fixture.us'
fixture=dict(domain=domain,method='2.0',time='TEST FIXTURE',receipt='EXAMPLE',
             all=[dict(title=k,value=v,max=m,status=d) for k,v,m,d in [
                 ('DMARC',10,35,'Monitoring only'),('SPF',20,25,'Soft fail published'),
                 ('DNSSEC',0,10,'Not confirmed'),('MTA-STS',0,10,'No ID'),
                 ('TLS reporting',0,10,'Not observed'),('Certificate policy',10,10,'Issue rule published')]],score=40)
with tempfile.TemporaryDirectory() as tmp,sync_playwright() as pw:
 out=Path(os.environ.get('PROOF',tmp))
 b=pw.chromium.launch(executable_path=os.environ.get('CHROMIUM') or None)
 for view in ['hosted']+(['demo'] if os.environ.get('PREVIEW') else []):
  pg=b.new_page(viewport={'width':1220,'height':940},accept_downloads=True)
  pg.set_default_timeout(3600)
  errors=[];hits=[]
  pg.on('pageerror',lambda x:errors.append(str(x)))
  pg.on('console',lambda m:errors.append(m.text) if m.type=='error' else None)
  def route(r):
   u=r.request.url
   if u.startswith('file:'):return r.continue_()
   assert view=='hosted'
   hits.append(u)
   if u=='https://score.invalid/score':return r.fulfill(path=base/'index.html',headers={'Content-Security-Policy':"default-src 'none'; script-src 'self' https://challenges.cloudflare.com; frame-src https://challenges.cloudflare.com; style-src 'self'; connect-src 'self'; img-src 'self' data:; frame-ancestors 'none'; form-action 'self'; base-uri 'none'"})
   if u.startswith('https://score.invalid/score/assets/'):return r.fulfill(path=base/u.split('/')[-1])
   if u.startswith('https://challenges.cloudflare.com/turnstile/'):
    return r.fulfill(content_type='application/javascript',body="""window.turnstile={render(node,opts){window.opts=opts;node.textContent='Test widget';return 'fixture'},remove(){}}""")
   payload=r.request.post_data_json
   assert payload['domain']==domain and payload['consent'] is True
   if u=='https://score.invalid/score/api/prepare':
    return r.fulfill(json={'siteKey':'dummy','ref':'x'*32,'action':'fleet_score'})
   assert u=='https://score.invalid/score/api/check'
   assert payload['token']=='local-fixture' and payload['ref']=='x'*32
   return r.fulfill(json=fixture)
  pg.route('**/*',route)
  pg.goto('https://score.invalid/score' if view=='hosted' else Path(os.environ['PREVIEW']).resolve().as_uri())
  def snap(name):
   if os.environ.get('PROOF'):pg.screenshot(path=str(out/(view+name+'.png')),full_page=True)
  assert not pg.is_checked('#consent') and pg.is_disabled('#submit')
  assert not any('api/' in u for u in hits)
  snap('input')
  if view=='hosted':
   pg.fill('#domain',domain);pg.check('#consent');pg.wait_for_selector('#widget:text("Test widget")')
   assert pg.is_disabled('#submit')
   pg.evaluate("opts.callback('local-fixture')");assert pg.is_enabled('#submit')
   pg.fill('#domain','other.invalid')
   assert not pg.is_checked('#consent') and pg.is_disabled('#submit')
   pg.fill('#domain',domain);pg.check('#consent');pg.wait_for_selector('#widget:text("Test widget")')
   pg.evaluate("opts['expired-callback']()");assert pg.is_disabled('#submit')
   pg.click('#retry');pg.wait_for_selector('#widget:text("Test widget")')
   pg.evaluate("opts.callback('local-fixture')")
  else:
   pg.check('#consent');pg.click('#simulate')
  pg.click('#submit');pg.wait_for_selector('#result')
  assert pg.inner_text('#score')==('40' if view=='hosted' else '70')
  assert pg.locator('#scopeList .scopeRow').count()==6 and pg.locator('#breakdown .policy').count()==6
  assert pg.locator('#nextList .step').count()==3
  snap('result')
  for width in [390,320]:
   pg.set_viewport_size({'width':width,'height':850})
   assert pg.evaluate('document.documentElement.scrollWidth<=innerWidth')
   if width==390:snap('mobile')
  with pg.expect_download() as dl:pg.click('#download')
  pdf=out/(view+'.pdf');dl.value.save_as(pdf)
  doc=PdfReader(pdf,strict=True)
  assert len(doc.pages)==3 and 'Scope by category' in doc.pages[2].extract_text()
  assert 'EXAMPLE' in doc.pages[2].extract_text()
  pg.click('#restart');assert pg.is_disabled('#submit') and not pg.is_checked('#consent')
  assert pg.evaluate('document.documentElement.scrollWidth<=innerWidth')
  assert not errors,errors
  if view=='demo':assert not hits
  else:assert len([u for u in hits if u.endswith('/check')])==1
  print(view,'PASS: consent, verification, results, mobile layout, PDF, reset. No live network.')
  pg.close()
 b.close()
