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
let deferFirstGenerate = true;
let releaseGenerate = null;
const status = {
  engine: {ready: true, source: 'server', help: null},
  backend: {id: 'openai-compatible', label: 'Configured image server', remote: true, uses_local_model: false,
    capabilities: {seed: false, steps: false, negative_prompt: false, image_editing: false, progress: false, cancellation: false}},
  active: null,
  recommended: null,
  models: [],
};
const generated = {
  name: '2026-12-21-120000-forest.png',
  prompt: 'A green forest clearing',
  width: 1024,
  height: 1024,
  model: 'image-model',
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
  calls.push({path, method: options.method || 'GET', body: options.body});
  let body;
  if (path === '/images') body = status;
  else if (path === '/images/gallery') body = [];
  else if (path === '/images/generate') {
    if (deferFirstGenerate) {
      deferFirstGenerate = false;
      return await new Promise(resolve => {
        releaseGenerate = () => resolve({ok: true, status: 200, json: async () => generated});
      });
    }
    body = generated;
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
const flush = async () => {
  await new Promise(resolve => setTimeout(resolve, 0));
  await new Promise(resolve => setTimeout(resolve, 0));
};

window.KovaImages.open();
await flush();
assert.ok(panel.node, 'the workspace opens in the side panel');
assert.equal(calls.filter(call => call.path === '/images').length, 1, 'initial load checks the image backend');

const prompt = find(panel.node, item => item.tagName === 'textarea' && item.attrs['aria-label'] === 'Image description');
const generate = find(panel.node, item => item.tagName === 'button' && item.textContent === 'Generate');
const notice = find(panel.node, item => item.className.startsWith('images-workspace-notice'));
const advanced = find(panel.node, item => item.className === 'images-advanced');
assert.ok(prompt && generate && notice && advanced, 'the prompt, Generate button, notice, and advanced settings are present');
assert.equal(advanced.hidden, true, 'advanced local controls are hidden for a configured image server');

prompt.value = 'A green forest clearing';
for (const callback of prompt.listeners.input || []) callback();
assert.equal(generate.disabled, false, 'a ready configured image server can generate without a local model');

const progress = find(panel.node, item => item.className === 'images-progress');
const progressTrack = find(panel.node, item => item.className === 'images-progress-track');
generate.click();
await flush();
assert.equal(progress.hidden, false, 'generation shows its status region');
assert.equal(progress.attrs['aria-busy'], 'true', 'the status region announces active work');
assert.equal(progressTrack.hidden, true, 'generation does not claim unsupported percentage progress');
assert.ok(calls.some(call => call.path === '/images/generate' && call.method === 'POST'));
releaseGenerate();
await flush();
await flush();
assert.equal(progress.attrs['aria-busy'], 'false', 'completion clears the busy state');
assert.equal(progressTrack.hidden, false, 'the determinate track is restored after completion');
const remoteRequest = JSON.parse(calls.find(call => call.path === '/images/generate').body);
assert.equal(remoteRequest.prompt, 'A green forest clearing');
assert.equal('seed' in remoteRequest, false, 'remote server mode omits the local seed control');
assert.equal('steps' in remoteRequest, false, 'remote server mode omits local sampling steps');
assert.equal('negative' in remoteRequest, false, 'remote server mode omits the local negative prompt');
assert.equal(calls.filter(call => call.path === '/images').length, 2,
  'generation completion refreshes backend status');
assert.equal(generate.disabled, false, 'the Generate button is re-enabled after completion');
assert.match(notice.textContent, /Image generated and saved to your local gallery/);
assert.match(panel.node.textContent, /A green forest clearing/);
assert.equal(panel.node.textContent.includes('undefined'), false, 'status refresh completes without an undefined function error');

// Switch the same workspace to the local engine and exercise its extra fields.
status.engine = {ready: true, source: 'managed', help: null};
status.backend = {id: 'stable-diffusion.cpp', label: 'Local stable-diffusion.cpp', remote: false, uses_local_model: true,
  capabilities: {seed: true, steps: true, negative_prompt: true, image_editing: false, progress: false, cancellation: false}};
status.active = 'sd15';
status.recommended = 'sd15';
status.models = [{
  id: 'sd15', name: 'Stable Diffusion 1.5', installed: true, download_bytes: 100,
  license: 'OpenRAIL-M', rating: 'fits-comfortably', reason: 'Fits.', about: 'Local model.',
  sizes: ['512x512'],
}];
const refresh = find(panel.node, item => item.tagName === 'button' && item.textContent === 'Refresh');
refresh.click();
await flush();
assert.equal(advanced.hidden, false, 'local backend reveals advanced generation settings');

const seed = find(panel.node, item => item.attrs['aria-label'] === 'Seed');
const steps = find(panel.node, item => item.attrs['aria-label'] === 'Steps');
const negative = find(panel.node, item => item.attrs['aria-label'] === 'Negative prompt');
assert.ok(seed && steps && negative, 'advanced fields are present for local generation');
const seedField = find(panel.node, item => item.tagName === 'label' && item.textContent.includes('Seed'));
const stepsField = find(panel.node, item => item.tagName === 'label' && item.textContent.includes('Steps'));
const negativeField = find(panel.node, item => item.tagName === 'label' && item.textContent.includes('Negative prompt'));
status.backend.capabilities.seed = false;
status.backend.capabilities.steps = true;
status.backend.capabilities.negative_prompt = false;
refresh.click();
await flush();
assert.equal(advanced.hidden, false, 'the workspace shows advanced controls when any are supported');
assert.equal(seedField.hidden, true, 'unsupported seed control is hidden individually');
assert.equal(stepsField.hidden, false, 'supported step control remains visible');
assert.equal(negativeField.hidden, true, 'unsupported negative prompt is hidden individually');
status.backend.capabilities.seed = true;
status.backend.capabilities.negative_prompt = true;
refresh.click();
await flush();

generate.click();
await flush();
const defaultRequest = JSON.parse(calls.filter(call => call.path === '/images/generate').at(-1).body);
assert.equal('seed' in defaultRequest, false, 'blank seed preserves the random default');
assert.equal('steps' in defaultRequest, false, 'blank steps preserve the model default');
assert.equal('negative' in defaultRequest, false, 'blank negative prompt is omitted');

seed.value = '0';
steps.value = '24';
negative.value = 'blurry';
generate.click();
await flush();
const localRequest = JSON.parse(calls.filter(call => call.path === '/images/generate').at(-1).body);
assert.equal(localRequest.seed, 0, 'seed zero is preserved');
assert.equal(localRequest.steps, 24);
assert.equal(localRequest.negative, 'blurry');

const beforeInvalid = calls.filter(call => call.path === '/images/generate').length;
steps.value = '61';
generate.click();
await flush();
assert.equal(calls.filter(call => call.path === '/images/generate').length, beforeInvalid,
  'out-of-range sampling steps are rejected before the request');
assert.match(notice.textContent, /Steps must be a whole number from 1 to 60/);

seed.value = '2147483648';
steps.value = '';
const beforeInvalidSeed = calls.filter(call => call.path === '/images/generate').length;
generate.click();
await flush();
assert.equal(calls.filter(call => call.path === '/images/generate').length, beforeInvalidSeed,
  'out-of-range seeds are rejected before the request');
assert.match(notice.textContent, /Seed must be a whole number from 0 to 2147483647/);

seed.value = '';
negative.value = 'x'.repeat(2001);
const beforeInvalidNegative = calls.filter(call => call.path === '/images/generate').length;
generate.click();
await flush();
assert.equal(calls.filter(call => call.path === '/images/generate').length, beforeInvalidNegative,
  'oversized negative prompts are rejected before the request');
assert.match(notice.textContent, /negative prompt under 2000 characters/);

console.log('browser Images generation, backend-aware settings, and validation: ok');
