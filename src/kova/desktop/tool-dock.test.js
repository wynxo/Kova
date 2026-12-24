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
    this.focused = false;
    this.classList = {
      add: (...names) => {
        const current = new Set(this.className.split(/\s+/).filter(Boolean));
        for (const name of names) current.add(name);
        this.className = [...current].join(' ');
        this.onClassChange?.();
      },
      remove: (...names) => {
        const current = new Set(this.className.split(/\s+/).filter(Boolean));
        for (const name of names) current.delete(name);
        this.className = [...current].join(' ');
        this.onClassChange?.();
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
  closest(selector) {
    for (let node = this; node; node = node.parentNode) {
      if (selector === '.tool-dock-item'
          && node.className.split(/\s+/).includes('tool-dock-item')) return node;
    }
    return null;
  }
  focus() { this.focused = true; }
  addEventListener(type, callback) { (this.listeners[type] ||= []).push(callback); }
  dispatch(type, event = {}) {
    for (const callback of this.listeners[type] || []) {
      callback({type, target: this, preventDefault() {}, ...event});
    }
  }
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


test('tool rail pressed state follows side-panel visibility', () => {
  const body = new Element('body');
  const topbar = new Element('header');
  const document = {
    body,
    documentElement: {dataset: {shell: 'workbench'}},
    createElement: tag => new Element(tag),
    querySelector: selector => selector === '.topbar' ? topbar : null,
    getElementById: () => null,
  };
  class MutationObserver {
    constructor(callback) { this.callback = callback; }
    observe(target) {
      if (target === body) body.onClassChange = this.callback;
    }
  }
  let activeKey = null;
  const window = {
    KovaPanel: {
      open(options) {
        activeKey = options.key;
        body.classList.add('panel-open');
        options.onSelect?.();
        body.dispatch('kova-panel-change');
      },
      close() { body.classList.remove('panel-open'); },
      isOpen() { return body.classList.contains('panel-open'); },
      isActive(key) { return activeKey === key; },
    },
  };
  window.KovaImages = {open() { window.KovaPanel.open({key: 'images-workspace'}); }};
  const sandbox = {
    document, window, MutationObserver,
    fetch: async () => ({ok: true, json: async () => ({paths: []})}),
    encodeURIComponent, setTimeout, clearTimeout,
  };
  const panelSource = fs.readFileSync(path.join(__dirname, '../web_assets/panes.js'), 'utf8');
  assert.ok(panelSource.includes("body.dispatchEvent(new Event('kova-panel-change'))"),
    'the real panel announces active-tab changes');
  assert.ok(panelSource.includes('isActive: (key) => Boolean(active && active.key === key)'),
    'the real panel exposes a key-safe active-tab query');
  const source = fs.readFileSync(path.join(__dirname, '../web_assets/tool-dock.js'), 'utf8');
  vm.runInNewContext(source, sandbox);

  const rail = body.children.find(node => node.className.split(/\s+/).includes('tool-dock'));
  const items = rail.children.filter(node => node.dataset.tool);
  const browser = items.find(node => node.dataset.tool === 'browser');
  const toggle = findByClass(topbar, 'tool-dock-toggle');

  let prevented = false;
  rail.dispatch('keydown', {target: browser, key: 'ArrowDown', preventDefault() { prevented = true; }});
  assert.equal(items[1].focused, true, 'ArrowDown focuses the next tool');
  assert.equal(prevented, true, 'handled arrow keys do not scroll the page');
  rail.dispatch('keydown', {target: items[1], key: 'ArrowUp'});
  assert.equal(browser.focused, true, 'ArrowUp returns focus to the previous tool');
  rail.dispatch('keydown', {target: items[2], key: 'Home'});
  assert.equal(browser.focused, true, 'Home focuses the first tool');
  rail.dispatch('keydown', {target: browser, key: 'End'});
  assert.equal(items[3].focused, true, 'End focuses the last tool');

  window.KovaToolDock.open('browser');
  assert.equal(browser.getAttribute('aria-pressed'), 'true');
  assert.equal(toggle.getAttribute('aria-expanded'), 'true');

  window.KovaToolDock.open('images');
  const images = items.find(item => item.dataset.tool === 'images');
  assert.equal(images.getAttribute('aria-pressed'), 'true',
    'the Images workspace uses its own stable panel key');
  assert.equal(browser.getAttribute('aria-pressed'), 'false');

  window.KovaToolDock.open('browser');
  assert.equal(browser.getAttribute('aria-pressed'), 'true');

  // A different panel tab can replace the active dock workspace without
  // closing the side panel; the dock must stop claiming Browser is selected.
  window.KovaPanel.open({key: 'artifact', onSelect() {}});
  assert.equal(browser.getAttribute('aria-pressed'), 'false');
  assert.ok(items.every(item => item.getAttribute('aria-pressed') === 'false'));

  window.KovaToolDock.open('browser');
  assert.equal(browser.getAttribute('aria-pressed'), 'true');

  toggle.dispatch('click');
  assert.equal(browser.getAttribute('aria-pressed'), 'false',
    'closing the side panel clears the selected state from the tool rail');
  assert.ok(items.every(item => item.getAttribute('aria-pressed') === 'false'));
  assert.equal(toggle.getAttribute('aria-expanded'), 'false');

  toggle.dispatch('click');
  assert.equal(browser.getAttribute('aria-pressed'), 'true',
    'reopening the tools panel restores the Browser selected state');
  assert.equal(toggle.getAttribute('aria-expanded'), 'true');
});
