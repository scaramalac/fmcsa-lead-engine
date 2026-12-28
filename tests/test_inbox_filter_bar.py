from pathlib import Path
import json
import subprocess
import textwrap

ROOT = Path(__file__).resolve().parents[1]
SRC_PATH = ROOT / "static" / "inbox_filter_bar.js"
SRC = SRC_PATH.read_text(encoding="utf-8")


def run_node(script: str):
    proc = subprocess.run(["node", "-e", script], cwd=str(ROOT), capture_output=True, text=True)
    if proc.returncode != 0:
        raise AssertionError("node failed\nSTDOUT:\n" + proc.stdout + "\nSTDERR:\n" + proc.stderr)
    out = proc.stdout.strip()
    return json.loads(out) if out else None


def test_inbox_filter_bar_exists_and_exports():
    assert SRC_PATH.exists()
    assert "function renderInboxFilterBar(mount, input)" in SRC
    assert "global.renderInboxFilterBar = renderInboxFilterBar" in SRC
    assert "module.exports = api" in SRC


def test_inbox_filter_bar_safe_dom_no_network():
    assert "innerHTML" not in SRC
    assert "textContent" in SRC
    for token in ["fetch(", "XMLHttpRequest", "WebSocket", "sendBeacon", "<img", "src=", "href="]:
        assert token not in SRC
    assert "url(" not in SRC.lower()
    assert "http" not in SRC.lower()


def test_inbox_filter_bar_has_required_filters_and_a11y():
    for token in ["positive", "negative", "ooo", "unclassified", "overdue", "met", "pending", "mine", "unassigned", "all", "aria-pressed", "aria-label", "role", "group", "aria-live", "focus-visible", "min-height:30px", "createElement('button')"]:
        assert token in SRC


def test_inbox_filter_bar_behavior_multi_and_single_select():
    script = textwrap.dedent(r"""
    const fs = require('fs');
    const vm = require('vm');
    const src = fs.readFileSync('static/inbox_filter_bar.js', 'utf8');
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
    function makeDoc(){ const doc={activeElement:null,getElementById(){return null;},getElementsByTagName(){return [];},createElement(tag){return makeEl(tag,doc);}}; doc.body=makeEl('body',doc); doc.documentElement=makeEl('html',doc); doc.head=makeEl('head',doc); return doc; }
    const sandbox={module:{exports:{}},globalThis:{},console,process}; sandbox.global=sandbox.globalThis; sandbox.window=sandbox.globalThis; sandbox.self=sandbox.globalThis;
    vm.runInNewContext(src, sandbox);
    const api=sandbox.module.exports;
    const doc=makeDoc(); const mount=makeEl('div',doc); mount.ownerDocument=doc;
    const events=[];
    api.renderInboxFilterBar(mount,{active:{classification:['positive'],sla:[],assignment:'all'}, on_change(v){ events.push(JSON.parse(JSON.stringify(v))); }});
    function walk(node,out=[]){ out.push(node); for(const c of (node.children||[])) walk(c,out); return out; }
    const nodes=walk(mount);
    function btn(label){ return nodes.find(n => n.tagName==='BUTTON' && n.textContent===label); }
    btn('Negative').dispatch('click');
    btn('Positive').dispatch('click');
    btn('Overdue').dispatch('click');
    btn('Pending').dispatch('click');
    btn('Overdue').dispatch('click');
    btn('Mine').dispatch('click');
    btn('Unassigned').dispatch('click');
    process.stdout.write(JSON.stringify({events, last: events[events.length-1]}));
    """)
    data = run_node(script)
    assert data["events"][0]["classification"] == ["positive", "negative"]
    assert data["events"][1]["classification"] == ["negative"]
    assert data["events"][2]["sla"] == ["overdue"]
    assert data["events"][3]["sla"] == ["overdue", "pending"]
    assert data["events"][4]["sla"] == ["pending"]
    assert data["events"][5]["assignment"] == "mine"
    assert data["last"]["assignment"] == "unassigned"
    assert data["last"]["classification"] == ["negative"]


def test_inbox_filter_bar_dark_mode_and_scoping():
    assert "qwen053-" in SRC
    assert "qwen053-styles" in SRC
    assert "html.dark .qwen053-pill" in SRC
    assert "html.dark .qwen053-root" in SRC
    for token in ["Date(", "Math.random(", "setInterval(", "setTimeout(", "fetch("]:
        assert token not in SRC