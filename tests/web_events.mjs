// The /events stream: a dead or closed stream is noticed, reported honestly and
// reconnected with backoff (#93). Runs the real app.js with no browser or packages.
import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import vm from 'node:vm';

class Element {
  constructor(tag = 'div') {
    this.tagName = tag; this.children = []; this.parentNode = null;
    this.className = ''; this.value = ''; this.disabled = false; this.hidden = false;
    this.listeners = {}; this.attrs = {}; this.dataset = {}; this.style = {};
    this.classList = {toggle: () => {}, contains: () => false};
  }
  set textContent(text) { this._text = text; this.children = []; }
  get textContent() { return (this._text || '') + this.children.map(n => n.textContent).join(''); }
  append(...nodes) { for (const n of nodes) { n.parentNode = this; this.children.push(n); } }
  replaceChildren(...nodes) { this._text = ''; this.children = []; this.append(...nodes); }
  insertBefore(node) { this.append(node); }
  remove() { if (this.parentNode) this.parentNode.children.splice(this.parentNode.children.indexOf(this), 1); }
  setAttribute(key, value) { this.attrs[key] = String(value); }
  getAttribute(key) { return this.attrs[key]; }
  addEventListener(type, fn) { this.listeners[type] = fn; }
  querySelectorAll() { return []; }
  focus() {} showModal() {} close() {}
  get lastElementChild() { return this.children.at(-1); }
}
const elements = new Map();
const $ = id => { if (!elements.has(id)) elements.set(id, new Element()); return elements.get(id); };
for (const id of ['theme', 'web']) $(id).append(new Element('span'));
$('mode').value = 'work';

class FakeEventSource {
  static CONNECTING = 0; static OPEN = 1; static CLOSED = 2;
  constructor(url) { this.url = url; this.readyState = 0; this.listeners = {}; this.closed = false; sources.push(this); }
  addEventListener(type, fn) { this.listeners[type] = fn; }
  emit(type, data, lastEventId = '') {
    if (type === 'open') this.readyState = 1;
    this.listeners[type]?.({data: JSON.stringify(data ?? {}), lastEventId});
  }
  fail(readyState) { this.readyState = readyState; this.onerror?.(); }
  close() { this.closed = true; this.readyState = 2; }
}
const sources = [], timers = [], intervals = [], requests = [];
let clock = 1_000_000, chatsStatus = 200, unreachable = false;
let healthPayload = {model: 'local', model_ok: true};
class FakeDate extends Date { static now() { return clock; } }
const sandbox = {
  document: {listeners: {}, getElementById: $, createElement: tag => new Element(tag),
    createTextNode: text => { const e = new Element('#text'); e.textContent = text; return e; },
    querySelectorAll: () => [], addEventListener(type, fn) { this.listeners[type] = fn; },
    body: new Element(), documentElement: new Element(), visibilityState: 'visible', hidden: false, title: ''},
  window: {listeners: {}, addEventListener(type, fn) { this.listeners[type] = fn; }, history: {replaceState() {}}},
  location: {hash: '', pathname: '/app', search: ''},
  EventSource: FakeEventSource, Date: FakeDate,
  performance, URLSearchParams, TextDecoder, console, innerHeight: 800, innerWidth: 1200,
  requestAnimationFrame: fn => fn(),
  setTimeout: (fn, delay) => { timers.push({fn, delay}); return timers.length; }, clearTimeout() {},
  setInterval: fn => { intervals.push(fn); },
  localStorage: {getItem() { return 'dark'; }, setItem() {}},
  fetch: async (path, options = {}) => {
    requests.push(path);
    if (unreachable) throw new TypeError('Failed to fetch');
    if (path === '/chats' && chatsStatus !== 200) return {ok: false, status: chatsStatus, json: async () => ({detail: 'Open kova web to connect this window.'})};
    const payloads = {
      '/chats': [], '/persona': {name: 'Kova', configured: true},
      '/models': [{name: 'local', model: 'qwen'}], '/health': healthPayload,
      '/capabilities': {offered: {work: ['approvals', 'tools']}},
    };
    return {ok: true, status: 200, json: async () => payloads[path] ?? {ok: true}};
  },
};
sandbox.window.document = sandbox.document;
vm.runInNewContext(readFileSync(new URL('../src/kova/web_assets/app.js', import.meta.url), 'utf8'), sandbox);
const tick = async () => { for (let i = 0; i < 20; i++) await new Promise(resolve => setImmediate(resolve)); };
// The header carries no connection badge. The only visible state is one quiet
// notice above the message box, and only after something actually failed.
const shown = () => !$('notice').hidden;
const said = () => $('notice-text').textContent;
const chipTitle = () => $('chat-options').title || '';
const runTimers = async () => { const due = timers.splice(0); for (const t of due) t.fn(); await tick(); };
const reconnectTimers = () => timers.filter(t => t.delay >= 1000 && t.delay <= 30000);

await tick();
assert.equal(sources.length, 1, 'start() opens the live stream');
assert.equal(sources[0].url, '/events');
assert.equal(shown(), false, 'a healthy link is not announced');
assert.ok(!chipTitle().includes('offline'), chipTitle());
sources[0].emit('open'); sources[0].emit('ping', {}, 'server-a:0');
timers.length = 0;  // the startup health timer is checked on its own below

// A reminder arrives as a toast.
sources[0].emit('reminder', {text: 'Stretch'}, 'server-a:1');
assert.ok($('toasts').textContent.includes('Stretch'));

// 1. Network blip: the browser retries by itself (CONNECTING). Routine
// reconnecting is quiet; once the stream is back, it resyncs.
sources[0].fail(FakeEventSource.CONNECTING);
assert.equal(shown(), false, 'a routine reconnect is not announced');
assert.equal(reconnectTimers().length, 0, 'no second connection while the browser retries');
sandbox.document.listeners.visibilitychange(); await tick();
assert.equal(shown(), false, 'a health poll is not an action and says nothing');
const before = requests.length;
sources[0].emit('open'); await tick();
assert.ok(requests.slice(before).includes('/chats'), 'reconnecting resyncs the chat list');
assert.equal(shown(), false);
timers.length = 0;

// 2. Server unreachable after the stream closed: retry with growing backoff.
unreachable = true;
sources[0].fail(FakeEventSource.CLOSED);
assert.deepEqual(reconnectTimers().map(t => t.delay), [1000]);
await runTimers();
assert.deepEqual(reconnectTimers().map(t => t.delay), [2000]);
await runTimers();
assert.deepEqual(reconnectTimers().map(t => t.delay), [4000]);
assert.equal(sources.length, 1, 'no stream is opened while the server is down');
unreachable = false;
await runTimers();
assert.equal(sources.length, 2, 'the stream reopens once the server answers');
assert.equal(sources[1].url, '/events?after=server-a%3A1', 'a replacement EventSource resumes after the last delivered ID');
const beforeStaleReminder = $('toasts').textContent;
sources[0].emit('reminder', {text: 'Stale duplicate'}, 'server-a:99');
assert.equal($('toasts').textContent, beforeStaleReminder, 'events from a replaced source cannot replay a reminder');
sources[1].emit('open'); await tick();
assert.equal(shown(), false, 'background retries never painted a notice');
timers.length = 0;

// 3. A stream that stops pinging (a phone that slept) is replaced.
sources[1].emit('ping', {}, 'server-a:2');
clock += 50_000;
sandbox.document.listeners.visibilitychange(); await tick();
assert.ok(sources[1].closed);
assert.equal(shown(), false);
await runTimers();
assert.equal(sources.length, 3);
assert.equal(sources[2].url, '/events?after=server-a%3A2', 'stale-stream replacement keeps the latest cursor');
sources[2].emit('open'); sources[2].emit('ping', {}, 'server-a:3'); await tick();
timers.length = 0;
const beforeGap = requests.length;
sources[2].emit('replay_gap', {reason: 'replay-window-expired'}, 'server-a:3');
await tick();
assert.ok(requests.slice(beforeGap).includes('/chats'), 'a replay gap triggers an authoritative chat resync');

// 3b. A known-offline model is a detail of the model chip, with how old the
// check is; it is never a banner, because nothing the user did has failed.
healthPayload = {model: 'local', model_ok: false,
                 model_checked_at: new Date(clock - 120_000).toISOString()};
sandbox.document.listeners.visibilitychange(); await tick();
assert.ok(chipTitle().includes('Model offline (checked 2 min ago)'), chipTitle());
assert.equal(shown(), false);
healthPayload = {model: 'local', model_ok: true};
sandbox.document.listeners.visibilitychange(); await tick();
assert.ok(!chipTitle().includes('offline'), chipTitle());

// 3c. A hidden window skips /health and backs the poll off to 2–5 minutes.
timers.length = 0;
sandbox.document.visibilityState = 'hidden'; sandbox.document.hidden = true;
sandbox.document.listeners.visibilitychange(); await tick();
assert.equal(timers.length, 1);
assert.ok(timers[0].delay >= 120000 && timers[0].delay <= 300000, String(timers[0].delay));
const beforeHidden = requests.length;
await runTimers();
assert.equal(requests.length, beforeHidden, 'no /health request while the window is hidden');
sandbox.document.visibilityState = 'visible'; sandbox.document.hidden = false;
sandbox.document.listeners.visibilitychange(); await tick();
timers.length = 0;
assert.equal(shown(), false);

// 4. Server restarted: the stream gets a 401 and closes, and the session is gone.
chatsStatus = 401;
sources[2].fail(FakeEventSource.CLOSED);
await runTimers();
assert.equal(shown(), true, 'a signed-out window says so once, with Retry');
assert.ok(said().includes('Kova restarted'), said());
assert.equal(sources.length, 3, 'a signed-out window does not keep reconnecting');
await runTimers();
assert.equal(sources.length, 3);
console.log('Live event stream reconnect, backoff, staleness and restart passed');

// Share fragments coexist with login fragments and are stripped before consumption.
chatsStatus = 200;
let registration;
sandbox.navigator = {serviceWorker: {register: async (...args) => {registration = args;}}};
const normalFetch = sandbox.fetch;
sandbox.fetch = async (path, options) => path === '/app/share/demo-share'
  ? {ok: true, status: 200, json: async () => ({text: 'Shared title\nShared link'})}
  : normalFetch(path, options);
let stripped = false;
sandbox.window.history.replaceState = () => { stripped = true; };
sandbox.location.hash = '#ticket=demo-ticket&share=demo-share';
sandbox.window.listeners.hashchange(); await tick();
assert.ok(stripped, 'share and login secrets removed from history');
assert.ok(requests.includes('/app/login'), 'ticket exchange is preserved');
assert.equal($('prompt').value, 'Shared title\nShared link');
console.log('Combined ticket/share fragment prefill passed');

assert.equal(registration[0], '/app/sw.js');
assert.equal(registration[1].scope, '/app');
