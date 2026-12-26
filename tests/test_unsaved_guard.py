from pathlib import Path
import json
import subprocess
import textwrap

ROOT = Path(__file__).resolve().parents[1]
SRC_PATH = ROOT / "static" / "unsaved_guard.js"
SRC = SRC_PATH.read_text(encoding="utf-8")


def run_node(script: str):
    proc = subprocess.run(["node", "-e", script], cwd=str(ROOT), capture_output=True, text=True)
    if proc.returncode != 0:
        raise AssertionError("node failed\nSTDOUT:\n" + proc.stdout + "\nSTDERR:\n" + proc.stderr)
    out = proc.stdout.strip()
    return json.loads(out) if out else None


def test_unsaved_guard_exists_and_exports():
    assert SRC_PATH.exists()
    assert "function createUnsavedGuard(options)" in SRC
    assert "global.createUnsavedGuard = createUnsavedGuard" in SRC
    assert "module.exports = api" in SRC


def test_unsaved_guard_safe_dom_no_network():
    assert "innerHTML" not in SRC
    assert "textContent" in SRC
    for token in ["fetch(", "XMLHttpRequest", "WebSocket", "sendBeacon", "<img", "src=", "href="]:
        assert token not in SRC
    assert "url(" not in SRC.lower()
    assert "http" not in SRC.lower()


def test_unsaved_guard_accessibility_and_api_surface():
    for token in ["role", "dialog", "aria-modal", "aria-label", "focus-visible", "min-height:30px", "requestNavigation", "enableBeforeUnload", "disableBeforeUnload", "beforeunload", "Escape", "Tab"]:
        assert token in SRC
    assert "createElement('button')" in SRC


def test_unsaved_guard_behavior_dirty_confirm_and_discard():
    script = textwrap.dedent(r"""
    const fs = require('fs');
    const vm = require('vm');
    const src = fs.readFileSync('static/unsaved_guard.js', 'utf8');
    function makeEl(tag, owner) {
      return {
        tagName: tag.toUpperCase(), ownerDocument: owner, children: [], parentNode: null,
        attributes: {}, style: {}, className: '', textContent: '', type: '', tabIndex: 0,
        appendChild(child) { child.parentNode = this; this.children.push(child); return child; },
        removeChild(child) { const i=this.children.indexOf(child); if(i>=0){this.children.splice(i,1); child.parentNode=null;} return child; },
        setAttribute(name, value) { this.attributes[name] = String(value); if (name === 'class') this.className = String(value); },
        getAttribute(name) { return Object.prototype.hasOwnProperty.call(this.attributes,name) ? this.attributes[name] : null; },
        addEventListener(type, fn) { (this._listeners ||= {})[type] = fn; },
        dispatch(type, event={}) { const fn = (this._listeners||{})[type]; if (fn) return fn(event); },
        focus() { this.focused = true; owner.activeElement = this; },
      };
    }
    function makeDoc() {
      const doc = { activeElement: null, getElementById(){ return null; }, getElementsByTagName(){ return []; }, createElement(tag){ return makeEl(tag, doc); } };
      doc.body = makeEl('body', doc);
      doc.documentElement = makeEl('html', doc);
      return doc;
    }
    function makeWindow(doc) {
      const listeners = {};
      return {
        document: doc,
        addEventListener(type, fn) { (listeners[type] ||= []).push(fn); },
        removeEventListener(type, fn) { listeners[type] = (listeners[type]||[]).filter(f => f !== fn); },
        dispatch(type, event={}) { (listeners[type]||[]).forEach(fn => fn(event)); return event; },
        listenerCount(type) { return (listeners[type]||[]).length; }
      };
    }
    const sandbox = { module:{exports:{}}, globalThis:{}, console, process };
    sandbox.global=sandbox.globalThis; sandbox.window=sandbox.globalThis; sandbox.self=sandbox.globalThis;
    vm.runInNewContext(src, sandbox);
    const api = sandbox.module.exports;

    const doc = makeDoc();
    const win = makeWindow(doc);
    let dirty = true;
    let confirmed = 0;
    let navigated = 0;
    const guard = api.createUnsavedGuard({window: win, document: doc, isDirty: () => dirty, onConfirm: () => { confirmed++; }});
    const p1 = guard.requestNavigation(() => { navigated++; });
    const open1 = guard.isOpen();
    guard.stay();
    const afterStay = { navigated, confirmed, open: guard.isOpen() };

    const p2 = guard.requestNavigation(() => { navigated++; });
    guard.confirm();
    Promise.all([p1,p2]).then(([r1,r2]) => {
      process.stdout.write(JSON.stringify({r1,r2,open1,afterStay,navigated,confirmed,dialogCount: doc.body.children.length}));
    });
    """)
    data = run_node(script)
    assert data["r1"] is False
    assert data["r2"] is True
    assert data["open1"] is True
    assert data["afterStay"] == {"navigated": 0, "confirmed": 0, "open": False}
    assert data["navigated"] == 1
    assert data["confirmed"] == 1
    assert data["dialogCount"] == 1


def test_unsaved_guard_beforeunload_and_clean_navigation():
    script = textwrap.dedent(r"""
    const fs = require('fs');
    const vm = require('vm');
    const src = fs.readFileSync('static/unsaved_guard.js', 'utf8');
    function makeEl(tag, owner) { return { tagName: tag.toUpperCase(), ownerDocument: owner, children: [], parentNode:null, attributes:{}, style:{}, className:'', textContent:'', type:'', appendChild(c){c.parentNode=this;this.children.push(c);return c;}, removeChild(c){const i=this.children.indexOf(c); if(i>=0){this.children.splice(i,1);c.parentNode=null;} return c;}, setAttribute(n,v){this.attributes[n]=String(v); if(n==='class') this.className=String(v);}, getAttribute(n){return Object.prototype.hasOwnProperty.call(this.attributes,n)?this.attributes[n]:null;}, addEventListener(t,fn){(this._listeners||={})[t]=fn;}, dispatch(t,e={}){const fn=(this._listeners||{})[t]; if(fn) return fn(e);}, focus(){ owner.activeElement=this; } }; }
    function makeDoc(){ const doc={activeElement:null,getElementById(){return null;},getElementsByTagName(){return [];},createElement(tag){return makeEl(tag,doc);}}; doc.body=makeEl('body',doc); doc.documentElement=makeEl('html',doc); return doc; }
    function makeWindow(doc){ const listeners={}; return { document:doc, addEventListener(type,fn){(listeners[type]||=[]).push(fn);}, removeEventListener(type,fn){listeners[type]=(listeners[type]||[]).filter(f=>f!==fn);}, dispatch(type,event={}){(listeners[type]||[]).forEach(fn=>fn(event)); return event;}, listenerCount(type){return (listeners[type]||[]).length;} }; }
    const sandbox={module:{exports:{}},globalThis:{},console,process}; sandbox.global=sandbox.globalThis; sandbox.window=sandbox.globalThis; sandbox.self=sandbox.globalThis; vm.runInNewContext(src,sandbox); const api=sandbox.module.exports;

    const doc = makeDoc(); const win = makeWindow(doc); let dirty=false; let nav=0;
    const guard = api.createUnsavedGuard({window:win, document:doc, isDirty:()=>dirty, beforeUnloadEnabled:true});
    const clean = guard.requestNavigation(()=>{nav++;});
    dirty=true;
    const event = { preventDefaultCalled:false, preventDefault(){ this.preventDefaultCalled=true; } };
    const ret = win.dispatch('beforeunload', event);
    guard.disableBeforeUnload();
    const countAfterDisable = win.listenerCount('beforeunload');
    dirty=false;
    const clean2 = guard.requestNavigation(()=>{nav++;});
    Promise.all([clean, clean2]).then(([c1,c2]) => {
      process.stdout.write(JSON.stringify({c1,c2,nav,retType:typeof ret,prevented:event.preventDefaultCalled,returnValue:event.returnValue,countAfterDisable}));
    });
    """)
    data = run_node(script)
    assert data["c1"] is True
    assert data["c2"] is True
    assert data["nav"] == 2
    assert data["prevented"] is True
    assert isinstance(data["returnValue"], str) and len(data["returnValue"]) > 0
    assert data["countAfterDisable"] == 0


def test_unsaved_guard_dark_mode_and_scoping():
    assert "qwen048-" in SRC
    assert "qwen048-styles" in SRC
    assert "html.dark .qwen048-dialog" in SRC
    assert "html.dark .qwen048-btn" in SRC
    for token in ["Date(", "Math.random(", "setInterval(", "setTimeout(", "fetch("]:
        assert token not in SRC