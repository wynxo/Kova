const {test} = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

class Element {
  constructor(tag = 'div') {
    this.tagName = tag.toUpperCase();
    this.children = [];
    this.parentNode = null;
    this.className = '';
    this.dataset = {};
    this.attrs = {};
    this.listeners = {};
    this.value = '';
    this.disabled = false;
    this.hidden = false;
    this.style = {};
    this._text = '';
    this.classList = {
      add: (...names) => {
        const current = new Set(this.className.split(/\s+/).filter(Boolean));
        for (const name of names) current.add(name);
        this.className = [...current].join(' ');
      },
      remove: (...names) => {
        const current = new Set(this.className.split(/\s+/).filter(Boolean));
        for (const name of names) current.delete(name);
        this.className = [...current].join(' ');
      },
      contains: name => this.className.split(/\s+/).includes(name),
    };
  }
  set textContent(value) { this._text = String(value); this.children = []; }
  get textContent() { return this._text + this.children.map(child => child.textContent).join(''); }
  append(...nodes) {
    for (const node of nodes) {
      node.parentNode = this;
      this.children.push(node);
    }
  }
  replaceChildren(...nodes) { this._text = ''; this.children = []; this.append(...nodes); }
  setAttribute(name, value) { this.attrs[name] = String(value); }
  getAttribute(name) { return this.attrs[name] ?? null; }
  addEventListener(type, callback) { (this.listeners[type] ||= []).push(callback); }
  dispatch(type, event = {}) {
    for (const callback of this.listeners[type] || []) {
      callback({type, target: this, preventDefault() {}, ...event});
    }
  }
  focus() {}
}

function findByClass(root, name) {
  if (root.className.split(/\s+/).includes(name)) return root;
  for (const child of root.children) {
    const found = findByClass(child, name);
    if (found) return found;
  }
  return null;
}

function delay(ms) { return new Promise(resolve => setTimeout(resolve, ms)); }

test('Browser discloses its search destination', () => {
  const body = new Element('body');
  const topbar = new Element('header');
  let openedPanel;
  const document = {
    body,
    documentElement: {dataset: {shell: 'workbench'}},
    createElement: tag => new Element(tag),
    querySelector: selector => selector === '.topbar' ? topbar : null,
    getElementById: () => null,
  };
  const window = {
    KovaPanel: {
      open(options) {
        openedPanel = options;
        options.onSelect?.();
      },
    },
  };
  const sandbox = {
    document, window, fetch: async () => ({ok: true, json: async () => ({})}),
    encodeURIComponent, setTimeout, clearTimeout,
  };
  const source = fs.readFileSync(path.join(__dirname, '../web_assets/tool-dock.js'), 'utf8');
  vm.runInNewContext(source, sandbox);
  window.KovaToolDock.actions.browser();

  assert.ok(openedPanel?.node, 'the Browser workspace opens in the side panel');
  assert.match(openedPanel.node.textContent, /Search queries are sent to DuckDuckGo/);
  assert.match(openedPanel.node.textContent, /Kova fetches pages as readable text/);
});

test('file search runs the latest query queued during an in-flight request', async () => {
  const requests = [];
  let resolveInitial;
  const fetch = url => {
    requests.push(String(url));
    if (requests.length === 1) {
      return new Promise(resolve => {
        resolveInitial = () => resolve({ok: true, json: async () => ({paths: []})});
      });
    }
    return Promise.resolve({ok: true, json: async () => ({paths: []})});
  };

  const body = new Element('body');
  const topbar = new Element('header');
  let openedPanel;
  const document = {
    body,
    documentElement: {dataset: {shell: 'workbench'}},
    createElement: tag => new Element(tag),
    querySelector: selector => selector === '.topbar' ? topbar : null,
    getElementById: () => null,
  };
  const window = {
    KovaPanel: {
      open(options) {
        openedPanel = options;
        options.onSelect?.();
      },
    },
  };
  const sandbox = {document, window, fetch, setTimeout, clearTimeout, encodeURIComponent};
  const source = fs.readFileSync(path.join(__dirname, '../web_assets/tool-dock.js'), 'utf8');
  vm.runInNewContext(source, sandbox);

  window.KovaToolDock.actions.files();
  assert.equal(requests.length, 1, 'opening Files starts the initial list request');
  const search = findByClass(openedPanel.node, 'files-search');
  assert.ok(search, 'the Files workspace exposes its filter input');

  search.value = 'newest query';
  search.dispatch('input');
  await delay(220); // Let the 180 ms debounce fire while the first request is pending.
  assert.equal(requests.length, 1, 'the newer query waits instead of starting a concurrent request');

  resolveInitial();
  await delay(0);
  assert.equal(requests.length, 2, 'the queued refresh runs after the first request settles');
  assert.match(requests[1], /q=newest%20query$/,
    'the trailing request uses the latest input value, not the stale query');
});
