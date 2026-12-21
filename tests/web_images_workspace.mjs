import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import vm from 'node:vm';

class Element {
  constructor(tag) {
    this.tagName = tag;
    this.children = [];
    this.attrs = {};
    this.listeners = {};
    this.className = '';
    this.text = '';
    this.hidden = false;
    this.disabled = false;
    this.value = '';
    this.style = {};
  }
  set textContent(value) { this.text = String(value); this.children = []; }
  get textContent() { return this.text + this.children.map(child => child.textContent).join(''); }
  append(...nodes) { this.children.push(...nodes); }
  replaceChildren(...nodes) { this.text = ''; this.children = [...nodes]; }
  addEventListener(name, callback) { (this.listeners[name] ||= []).push(callback); }
  setAttribute(name, value) { this.attrs[name] = String(value); }
  querySelector(selector) {
    if (!selector.startsWith('.')) return null;
    const name = selector.slice(1);
    const visit = parent => {
      for (const child of parent.children) {
        if (child.className.split(/\\s+/).includes(name)) return child;
        const nested = visit(child);
        if (nested) return nested;
      }
      return null;
    };
    return visit(this);
  }
  click() { for (const callback of this.listeners.click || []) callback({preventDefault() {}}); }
}

const calls = [];
let releaseGenerate = null;
let failGenerate = null;
const status = {
  engine: {ready: true, source: 'server', help: null},
  active: null,
  recommended: null,
  models: [],
};
const generated = {
  name: '2026-12-21-120000-forest.png',
  prompt: 'A green forest clearing',
  width: 1024,
  height: 1024,
  model: 'configured-server',
  created: '2026-12-21T12:00:00+01:00',
};
const document = {
  createElement: tag => new Element(tag),
  getElementById: () => null,
};
const panel = {};
const window = {
  KovaPanel: {
    open(options) {
      Object.assign(panel, options);
      options.onSelect?.();
    },
  },
};
const fetch = async (path, options = {}) => {
  calls.push({path, method: options.method || 'GET'});
  let body;
  if (path === '/images') body = status;
  else if (path === '/images/gallery') body = [];
  else if (path === '/images/generate') {
    return await new Promise((resolve, reject) => {
      releaseGenerate = () => resolve({ok: true, status: 200, json: async () => generated});
      failGenerate = () => resolve({
        ok: false, status: 500,
        json: async () => ({detail: 'Image server unavailable.'}),
      });
    });
  } else throw new Error('Unexpected image workspace request: ' + path);
  return {ok: true, status: 200, json: async () => body};
};

vm.runInNewContext(
  readFileSync(new URL('../src/kova/web_assets/images-workspace.js', import.meta.url), 'utf8'),
  {window, document, fetch, FormData: class FormData {}},
);

const find = (root, predicate) => {
  if (predicate(root)) return root;
  for (const child of root.children) {
    const found = find(child, predicate);
    if (found) return found;
  }
  return null;
};
const flush = () => new Promise(resolve => setTimeout(resolve, 0));

window.KovaImages.open();
await flush();
assert.ok(panel.node, 'the workspace opens in the side panel');
assert.equal(calls.filter(call => call.path === '/images').length, 1, 'initial load checks the image backend');

const prompt = find(panel.node, item => item.tagName === 'textarea');
const generate = find(panel.node, item => item.tagName === 'button' && item.textContent === 'Generate');
const notice = find(panel.node, item => item.className.startsWith('images-workspace-notice'));
const progress = find(panel.node, item => item.className === 'images-progress');
const progressTrack = find(panel.node, item => item.className === 'images-progress-track');
assert.ok(prompt && generate && notice && progress && progressTrack,
  'the prompt, Generate button, notice, and progress controls are present');
prompt.value = 'A green forest clearing';
for (const callback of prompt.listeners.input || []) callback();
assert.equal(generate.disabled, false, 'a ready configured image server can generate without a local model');

generate.click();
await flush();
assert.equal(progress.hidden, false, 'generation shows its status region');
assert.equal(progress.attrs['aria-busy'], 'true', 'the status region announces active work');
assert.equal(progressTrack.hidden, true, 'generation does not claim an unsupported percentage');
assert.ok(calls.some(call => call.path === '/images/generate' && call.method === 'POST'));
releaseGenerate();
await flush();
await flush();
assert.equal(progress.attrs['aria-busy'], 'false', 'the status region clears its busy state');
assert.equal(progressTrack.hidden, false, 'the determinate track is restored after generation');
assert.equal(calls.filter(call => call.path === '/images').length, 2,
  'generation completion refreshes backend status');
assert.equal(generate.disabled, false, 'the Generate button is re-enabled after completion');
assert.match(notice.textContent, /Image generated and saved to your local gallery/);
assert.match(panel.node.textContent, /A green forest clearing/);
assert.equal(panel.node.textContent.includes('undefined'), false, 'status refresh completes without an undefined function error');

// A failed generation must also clear the busy state and restore the
// determinate track; only model downloads can report a real percentage.
generate.click();
await flush();
assert.equal(progress.attrs['aria-busy'], 'true', 'a second request marks the region busy');
assert.equal(progressTrack.hidden, true, 'the unsupported percentage stays hidden during retries');
failGenerate();
await flush();
await flush();
assert.equal(progress.attrs['aria-busy'], 'false', 'failure clears the accessible busy state');
assert.equal(progressTrack.hidden, false, 'failure restores the determinate track');
assert.equal(progress.hidden, true, 'the transient status panel closes after failure');
assert.equal(generate.disabled, false, 'generation can be retried after failure');
assert.match(notice.textContent, /Image server unavailable/);

console.log('browser Images generation and post-generation refresh: ok');
