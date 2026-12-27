from pathlib import Path
import json
import subprocess
import textwrap

ROOT = Path(__file__).resolve().parents[1]
SRC_PATH = ROOT / "static" / "step_preview.js"
SRC = SRC_PATH.read_text(encoding="utf-8")


def run_node(script: str):
    proc = subprocess.run(["node", "-e", script], cwd=str(ROOT), capture_output=True, text=True)
    if proc.returncode != 0:
        raise AssertionError("node failed\nSTDOUT:\n" + proc.stdout + "\nSTDERR:\n" + proc.stderr)
    out = proc.stdout.strip()
    return json.loads(out) if out else None


def test_step_preview_exists_and_exports():
    assert SRC_PATH.exists()
    assert "function renderStepPreview(mount, input)" in SRC
    assert "global.renderStepPreview = renderStepPreview" in SRC
    assert "module.exports = api" in SRC
    assert "splitTokens" in SRC
    assert "humanDelay" in SRC


def test_step_preview_safe_dom_no_network():
    assert "innerHTML" not in SRC
    assert "textContent" in SRC
    for token in ["fetch(", "XMLHttpRequest", "WebSocket", "sendBeacon", "<img", "src=", "href="]:
        assert token not in SRC
    assert "url(" not in SRC.lower()
    assert "http" not in SRC.lower()


def test_step_preview_accessibility_dark_and_structure():
    for token in ["aria-expanded", "aria-controls", "aria-label", "aria-live", "createElement('button')", "focus-visible", "min-height:44px", "qwen058-", "html.dark .qwen058-root", "html.dark .qwen058-step"]:
        assert token in SRC


def test_step_preview_behavior_expand_tokens_and_delay():
    script = textwrap.dedent(r"""
    const fs = require('fs');
    const vm = require('vm');
    const src = fs.readFileSync('static/step_preview.js', 'utf8');
    function makeEl(tag, owner) {
      return {
        tagName: tag.toUpperCase(), ownerDocument: owner, children: [], parentNode: null,
        attributes: {}, style: {}, className: '', textContent: '', type: '',
        appendChild(child) { child.parentNode = this; this.children.push(child); return child; },
        removeChild(child) { const i=this.children.indexOf(child); if(i>=0){this.children.splice(i,1); child.parentNode=null;} return child; },
        setAttribute(name, value) { this.attributes[name] = String(value); if (name === 'class') this.className = String(value); },
        getAttribute(name) { return Object.prototype.hasOwnProperty.call(this.attributes,name) ? this.attributes[name] : null; },
        addEventListener(type, fn) { (this._listeners ||= {})[type] = fn; },
        dispatch(type, event={}) { const fn=(this._listeners||{})[type]; if (fn) return fn(event); },
        focus() { owner.activeElement = this; this.focused = true; }
      };
    }
    function makeDoc(){ const doc={activeElement:null,getElementById(){return null;},getElementsByTagName(){return [];},createElement(tag){return makeEl(tag,doc);},createTextNode(text){ return {nodeType:3,textContent:String(text),parentNode:null}; }}; doc.body=makeEl('body',doc); doc.documentElement=makeEl('html',doc); doc.head=makeEl('head',doc); return doc; }
    const sandbox={module:{exports:{}},globalThis:{},console,process}; sandbox.global=sandbox.globalThis; sandbox.window=sandbox.globalThis; sandbox.self=sandbox.globalThis;
    vm.runInNewContext(src, sandbox);
    const api=sandbox.module.exports;
    const doc=makeDoc(); const mount=makeEl('div',doc); mount.ownerDocument=doc;
    const steps=[
      {name:'Intro', delay_days:0, subject:'Hi {{company_name}}', body:'Hello {{first_name}} from {{state}}.\n{{missing_field}}'},
      {name:'Follow up', delay_days:3, subject:'Checking in', body:'Second touch for {{company_name}}'}
    ];
    const sample={company_name:'Acme Logistics', first_name:'Sam', state:'TX'};
    api.renderStepPreview(mount,{steps,sample_lead:sample});
    function walk(node,out=[]){ out.push(node); for(const c of (node.children||[])) walk(c,out); return out; }
    const nodes=walk(mount);
    const toggles = nodes.filter(n=>n.tagName==='BUTTON' && (n.className||'').includes('qwen058-toggle'));
    const panels = nodes.filter(n=>(n.className||'').includes('qwen058-panel'));
    const delays = nodes.filter(n=>(n.className||'').includes('qwen058-step-delay')).map(n=>n.textContent);
    const before = panels[0].getAttribute('data-open');
    toggles[0].dispatch('click');
    const after = panels[0].getAttribute('data-open');
    const missing = nodes.filter(n=>n.getAttribute && n.getAttribute('data-token-state')==='missing').map(n=>({key:n.getAttribute('data-token'), text:n.textContent}));
    const resolved = nodes.filter(n=>n.getAttribute && n.getAttribute('data-token-state')==='resolved').map(n=>n.textContent);
    process.stdout.write(JSON.stringify({toggleCount:toggles.length, delays, before, after, expanded:toggles[0].getAttribute('aria-expanded'), missing, resolved: Array.from(new Set(resolved))}));
    """)
    data = run_node(script)
    assert data["toggleCount"] == 2
    assert data["delays"][0] == "Day 0 (immediately)"
    assert data["delays"][1] == "Day 3 (3 days after previous step)"
    assert data["before"] == "false"
    assert data["after"] == "true"
    assert data["expanded"] == "true"
    assert {"key": "missing_field", "text": "{{missing_field}}"} in data["missing"]
    assert "Acme Logistics" in data["resolved"]
    assert "Sam" in data["resolved"]
    assert "TX" in data["resolved"]


def test_step_preview_pure_helpers():
    script = r"""
const fs=require('fs'); const vm=require('vm'); const src=fs.readFileSync('static/step_preview.js','utf8');
const sandbox={module:{exports:{}},globalThis:{},console,process}; sandbox.global=sandbox.globalThis; sandbox.window=sandbox.globalThis; sandbox.self=sandbox.globalThis; vm.runInNewContext(src,sandbox);
const api=sandbox.module.exports;
process.stdout.write(JSON.stringify({
  d0: api.humanDelay(0),
  d1: api.humanDelay(1),
  d7: api.humanDelay(7),
  tokens: api.splitTokens('Hi {{company_name}} {{x}}', {company_name:'Acme'})
}));
"""
    data = run_node(script)
    assert data["d0"] == "Day 0 (immediately)"
    assert data["d1"] == "Day 1 (1 day after previous step)"
    assert data["d7"] == "Day 7 (7 days after previous step)"
    assert data["tokens"] == [
        {"type": "text", "value": "Hi "},
        {"type": "token-resolved", "key": "company_name", "value": "Acme"},
        {"type": "text", "value": " "},
        {"type": "token-missing", "key": "x", "value": "{{x}}"},
    ]