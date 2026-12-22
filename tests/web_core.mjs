// DOM-level behavior checks, with no browser/CDN/Node package dependencies.
import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import vm from 'node:vm';

let focusedElement = null;
class Element {
  constructor(tag = 'div') {
    this.tagName = tag; this.children = []; this.parentNode = null;
    this.className = ''; this.value = ''; this.disabled = false; this.hidden = false;
    this.listeners = {}; this.attrs = {}; this.dataset = {}; this.style = {};
    this.classList = {
      toggle: (name, force) => {
        const names = new Set(this.className.split(' ').filter(Boolean));
        const add = force ?? !names.has(name); if (add) names.add(name); else names.delete(name);
        this.className = [...names].join(' ');
      },
      add: name => { const names = new Set(this.className.split(' ').filter(Boolean)); names.add(name); this.className = [...names].join(' '); },
      remove: name => { const names = new Set(this.className.split(' ').filter(Boolean)); names.delete(name); this.className = [...names].join(' '); },
      contains: name => this.className.split(' ').includes(name)};
  }
  set textContent(text) { this._text = text; this.children = []; }
  get textContent() { return (this._text || '') + this.children.map(n => n.textContent).join(''); }
  append(...nodes) { for (const n of nodes) { n.parentNode = this; this.children.push(n); } }
  replaceChildren(...nodes) { this._text = ''; this.children = []; this.append(...nodes); }
  insertBefore(node, before) { const i = this.children.indexOf(before); node.parentNode = this; this.children.splice(i < 0 ? this.children.length : i, 0, node); }
  remove() { if (this.parentNode) this.parentNode.children.splice(this.parentNode.children.indexOf(this), 1); }
  replaceWith(node) { const parent = this.parentNode, i = parent.children.indexOf(this); parent.children[i] = node; node.parentNode = parent; }
  setAttribute(key, value) { this.attrs[key] = String(value); }
  getAttribute(key) { return this.attrs[key]; }
  removeAttribute(key) { delete this.attrs[key]; }
  addEventListener(type, fn) { this.listeners[type] = fn; }
  dispatch(type, event = {}) { this.listeners[type]?.(event); }
  select() {}
  querySelectorAll(selector) {
    return selector === '.option-group' ? walk(this).filter(n => n.className === 'option-group') : [];
  }
  querySelector(selector) {
    return selector === '.option:not([hidden])' ? walk(this).find(n => n.classList.contains('option') && !n.hidden) : null;
  }
  closest() { return null; }
  contains(node) { return node === this || this.children.some(child => child.contains(node)); }
  getBoundingClientRect() { return {top: 400, bottom: 432, left: 700, right: 850, width: 150}; }
  scrollIntoView() {}
  focus() { focusedElement = this; }
  showModal() {}
  close() {}
  get lastElementChild() { return this.children.at(-1); }
  get options() { return this.children.flatMap(child => child.tagName === 'optgroup' ? child.children : [child]); }
}
const elements = new Map();
function $(id) { if (!elements.has(id)) elements.set(id, new Element()); return elements.get(id); }
for (const id of ['theme', 'web']) $(id).append(new Element('span'));
$('mode').value = 'work';
const footer = new Element(), actions = new Element(); footer.append(actions); actions.append($('disconnect'));
const requests = [], prefs = new Map();
let diagnosticFailure = null;
let restoreResponse = null;
let defaultModel = '';
let sidebarProjects = [];
let sidebarChats = [];
const uploads = [];
let pendingApprovals = [];
const nextQueued = [];
const streamDone = () => {
  let consumed = false;
  const wire = new TextEncoder().encode('data: {"type": "done"}\n\n');
  return {ok: true, body: {getReader: () => ({read: async () => consumed ? {done: true} : (consumed = true, {done: false, value: wire}), releaseLock() {}})}};
};
const sandbox = {
  document: {listeners: {}, getElementById: $, createElement: tag => new Element(tag), createTextNode: text => { const e = new Element('#text'); e.textContent = text; return e; },
    querySelectorAll: () => [], addEventListener(type, fn) { this.listeners[type] = fn; }, body: new Element(), documentElement: new Element(),
    get activeElement() { return focusedElement; }},
  window: {listeners: {},
    KovaReasoning: {shown: () => true, expanded: () => false,
      seconds: ms => Math.max(1, Math.round(ms / 1000))},
    addEventListener(type, fn) { this.listeners[type] = fn; }}, location: {hash: ''},
  performance, URLSearchParams, TextDecoder, AbortController, console, FormData, File, innerWidth: 1200, innerHeight: 800,
  requestAnimationFrame: fn => { fn(); }, setTimeout() {}, clearTimeout() {}, setInterval() {},
  localStorage: {
    getItem: key => prefs.get(key) ?? (key === 'kova-theme' ? 'dark' : null),
    setItem: (key, value) => { prefs.set(key, String(value)); },
    removeItem: key => { prefs.delete(key); },
  },
  fetch: async (path, options = {}) => {
    const form = options.body instanceof FormData ? options.body : null;
    const body = !form && options.body ? JSON.parse(options.body) : null;
    requests.push({path, body});
    if (path === '/projects' && options.method === 'POST') {
      const project = {id: 'research', ...body};
      sidebarProjects.push(project);
      return {ok: true, json: async () => project};
    }
    if (path === '/projects/research' && options.method === 'PATCH') {
      Object.assign(sidebarProjects[0], body);
      return {ok: true, json: async () => sidebarProjects[0]};
    }
    if (form) uploads.push({path, file: form.get('file')});
    if (path === '/chats' && options.method === 'POST') {
      const chat = {id: 'new-chat', title: null, mode: body?.mode || 'work', project_id: body?.project_id,
        permission: 'manual', cwd: '/project', web: true, messages: [], plan: [], ephemeral: !!body?.ephemeral,
        model: body?.model ?? null, reasoning_effort: body?.reasoning_effort ?? null};
      if (body?.project_id) sidebarChats.unshift(chat);
      return {ok: true, json: async () => chat};
    }
    if (path === '/chats/attachment-chat' && options.method === 'PATCH') return {ok: true, json: async () => body};
    if (path === '/models/active') { defaultModel = body.name; return {ok: true, json: async () => ({active: defaultModel})}; }
    if (path === '/health') return {ok: true, json: async () => ({model: defaultModel, model_ok: true})};
    if (path === '/chats/new-chat/attachments' && form) {
      const file = form.get('file');
      return {ok: true, json: async () => ({id: 'uploaded', chat_id: 'new-chat', name: file.name,
        mime: file.type || 'text/plain', size: file.size, pages: null})};
    }
    if (path.endsWith('/diagnostics') && options.method === 'POST') {
      return diagnosticFailure
        ? {ok: false, status: 400, json: async () => ({detail: diagnosticFailure})}
        : {ok: true, status: 200, json: async () => ({ok: true, model_count: 7, latency_ms: 42, capabilities: ['api_key', 'tools']})};
    }
    const payloads = {
      '/chats': sidebarChats,
      '/models': [],
      '/projects': sidebarProjects,
      // The capability contract the server declares, and the catalog with it.
      '/capabilities': {provider: 'openai', capabilities: ['api_key', 'tools'],
                        offered: {chat: ['reasoning'], work: ['api_key', 'approvals', 'tools']}},
      '/capabilities?model=vision-model': {provider: 'local', capabilities: ['api_key', 'reasoning', 'tools', 'vision'],
                        offered: {chat: ['api_key', 'reasoning', 'vision'], work: ['api_key', 'approvals', 'reasoning', 'tools', 'vision']}},
      '/capabilities?model=text-model': {provider: 'local', capabilities: ['api_key', 'reasoning', 'tools'],
                        offered: {chat: ['api_key', 'reasoning'], work: ['api_key', 'approvals', 'reasoning', 'tools']}},
      // Palette toggles (#183) read the same lists their panels do.
      '/mcp': [{name: 'github', transport: 'stdio', state: 'connected', enabled: true,
                tools: [{name: 'search', enabled: true}, {name: 'issue', enabled: false}]}],
      '/extensions/plugins': [{name: 'notes', version: '1.2.0', enabled: false, description: 'Notes helpers', author: 'Kova', source: 'catalog:notes', mcp: [], skills: [], commands: [], permissions: []}],
      '/extensions/skills': [],
      '/extensions/catalog': {source: 'bundled', bundled: true, warning: null, entries: [
        {name: 'image-tools', kind: 'plugin', version: '0.1.0', featured: true, added_at: '2026-11-27', category: 'image-generation', hosting: 'configurable', description: 'Generate images with a configured backend.',
         author: 'Kova', tags: ['images'], permissions: ['Uses the configured image backend.'],
         capabilities: ['ComfyUI image backend'], dependencies: ['ComfyUI API proxy'],
         network: ['http://127.0.0.1:8188'], license: 'MIT', repository: 'https://example.test/image-tools',
         homepage: 'https://homepage.example.test', min_kova: '0.5.0', max_kova: '1.x',
         data_handling: 'Prompts and images stay on the configured local server.',
         changelog: 'Initial release.', status: 'available', source: {url: 'bundled:plugins/images'}},
        {name: 'clipboard', kind: 'plugin', version: '0.1.0', category: 'tools-integrations', hosting: 'local', description: 'Read or write clipboard text locally.',
         author: 'Kova', tags: ['clipboard'], permissions: ['Local clipboard access.'],
         status: 'available', source: {url: 'bundled:plugins/clipboard'}},
        {name: 'explain-error', kind: 'skill', version: '0.1.0', description: 'Explain an error and suggest a next step.',
         author: 'Kova', tags: ['debugging'], permissions: ['Instructions only.'],
         status: 'available', source: {url: 'bundled:skills/explain-error.md'}},
        {name: 'weekly-review', kind: 'skill', version: '0.1.0', description: 'Review the week and choose priorities.',
         author: 'Kova', tags: ['planning'], permissions: ['Instructions only.'],
         status: 'available', source: {url: 'bundled:skills/weekly-review.md'}},
        {name: 'tutor', kind: 'bot', version: '0.1.0', added_at: '2026-11-27', category: 'skills-workflows', hosting: 'configurable', description: 'Teach a topic step by step.',
         author: 'Kova', tags: ['learning'], permissions: ['Uses web search and memory.'],
         status: 'available', source: {url: 'bundled:bots/tutor'}},
      ]},
      '/chats/search?workspace=kova&q=quarterly&limit=20': [{id: 'found-chat', title: 'Old notes', role: 'user',
        snippet: 'the quarterly numbers', created: '', last_message: ''}],
      '/providers': [{id: 'openai', name: 'OpenAI', kind: 'openai',
                      base_url: 'https://api.openai.com/v1', authenticated: true}],
      '/providers/catalog': {harness_available: true, providers: [
        {id: 'openai', name: 'OpenAI', key_url: 'https://platform.openai.com/api-keys',
         capabilities: ['api_key', 'tools']},
        {id: 'chatgpt', name: 'ChatGPT subscription', key_url: '', capabilities: ['browser_login', 'reasoning', 'tools']},
        {id: 'codex', name: 'Installed Codex login', key_url: '', capabilities: ['harness_login', 'reasoning', 'tools']},
        {id: 'custom', name: 'Custom provider', key_url: '', base_url_hint: 'https://example.com/v1',
         capabilities: ['api_key', 'custom_headers', 'editable_base_url', 'reasoning', 'tools']},
      ]},
    };
    if (path.startsWith('/chats/send-chat/messages') && options.method === 'POST') return streamDone();
    if (path === '/chats/send-chat/queue/next') return {ok: true, json: async () => nextQueued.shift() || {message: null}};
    if (path === '/chats/send-chat') return {ok: true, json: async () => ({id: 'send-chat', cwd: '/project', messages: []})};
    if (path.endsWith('/compact')) return {ok: true, json: async () => ({type: 'compact_skipped', message: 'Nothing to compact'})};
    if (path.endsWith('/fork')) return {ok: true, json: async () => ({id: 'blocked'})};
    if (path.endsWith('/restore') && options.method === 'POST') {
      return {ok: true, json: async () => restoreResponse || {ok: true, restored: ['notes.txt'], deleted: [], failed: []}};
    }
    if (path.endsWith('/checkpoints')) return {ok: true, json: async () => [{id: 7, files: {'notes.txt': {status: 'modified', before: 'a', after: 'b'}}}]};
    // A chat whose turn is blocked on an approval that was asked before a reload.
    if (path === '/chats/blocked') return {ok: true, json: async () => ({id: 'blocked', cwd: '/project', state: 'blocked-on-approval', messages: [{role: 'user', content: 'clean up'}]})};
    if (path === '/chats/blocked/approvals') return {ok: true, json: async () => pendingApprovals};
    if (path.endsWith('/queue') && (options.method || 'GET') === 'GET') return {ok: true, json: async () => [{id: 9, text: 'later'}]};
    if (path.endsWith('/queue') && options.method === 'POST') return {ok: true, json: async () => ({id: 10, text: body.text})};
    if (path === '/models' && options.method === 'PATCH') return {ok: true, json: async () => ({name: body.name, vision: body.vision})};
    return {ok: true, json: async () => (path in payloads ? payloads[path] : {ok: true})};
  },
};
let source = readFileSync(new URL('../src/kova/web_assets/app.js', import.meta.url), 'utf8');
source = source.replace('controls(); start();', 'globalThis.test = {parseCommand, dispatchCommand, commandPicker, commands, state, controls, turnView, setChat, toolSummary, toolHint, toolLabel, toggleSidebar, stop, renderModels, renderProviders, refreshProviders, closeProvider, showProviderModels, readEvents, openChat, newChat, newIncognito, send, sendText, runNextQueued, queueMessage, steerMessage, loadQueue, applyCapabilities, refreshCapabilities, openModelSettings, providerKindChanged, attachFiles, pendingAttachments, renderAttachments, applyShare, readWorkerShare, openLocalModels, installLocalModel, openPalette, commandPalette, paletteSearch, paletteRunSearch, history, togglePin, noteChatState, renderActivity, activityPanel, loadingChats, disconnected, inlineRename, refreshChats, isQuickChat, QUICK_TITLE_PREFIX};');
// palette.js, shortcuts.js, chat_list.js, diff.js, tool-cards.js, reasoning.js
// and code-header.js are plain scripts, like app.js: load them first so app.js
// builds its command registry, tool cards, reasoning rows, diff hooks and code
// block headers against the same document.
vm.runInNewContext(readFileSync(new URL('../src/kova/web_assets/palette.js', import.meta.url), 'utf8'), sandbox);
vm.runInNewContext(readFileSync(new URL('../src/kova/web_assets/shortcuts.js', import.meta.url), 'utf8'), sandbox);
vm.runInNewContext(readFileSync(new URL('../src/kova/web_assets/composer-history.js', import.meta.url), 'utf8') + '\n' +
  readFileSync(new URL('../src/kova/web_assets/composer-mentions.js', import.meta.url), 'utf8') + '\n' +
  readFileSync(new URL('../src/kova/web_assets/chat_list.js', import.meta.url), 'utf8') + '\n' +
  readFileSync(new URL('../src/kova/web_assets/diff.js', import.meta.url), 'utf8') + '\n' +
  readFileSync(new URL('../src/kova/web_assets/tool-cards.js', import.meta.url), 'utf8') + '\n' +
  readFileSync(new URL('../src/kova/web_assets/reasoning.js', import.meta.url), 'utf8') + '\n' +
  readFileSync(new URL('../src/kova/web_assets/code-header.js', import.meta.url), 'utf8') + '\n' +
  readFileSync(new URL('../src/kova/web_assets/drafts.js', import.meta.url), 'utf8') + '\n' +
  readFileSync(new URL('../src/kova/web_assets/projects.js', import.meta.url), 'utf8') + '\n' + source, sandbox);
const {state, controls, turnView, setChat, queueMessage, steerMessage, loadQueue, applyCapabilities, providerKindChanged} = sandbox.test;
const walk = node => [node, ...node.children.flatMap(walk)];
const byClass = (node, cls) => walk(node).filter(n => n.className.split(' ').includes(cls));
const buttons = node => walk(node).filter(n => n.tagName === 'button');

// Quick ask chats keep their [quick] prefix out of the normal sidebar (#71).
const {isQuickChat, QUICK_TITLE_PREFIX} = sandbox.test;
assert.equal(QUICK_TITLE_PREFIX, '[quick] ');
assert.equal(isQuickChat({title: '[quick] summarise this'}), true);
assert.equal(isQuickChat({title: '[ask] one-shot'}), false, 'the CLI ask prefix stays visible');
assert.equal(isQuickChat({title: 'Quarterly notes'}), false);
assert.equal(isQuickChat({}), false, 'a titleless chat is not a quick ask');
assert.equal(isQuickChat(null), false);
console.log('Quick ask chats stay out of the sidebar history passed');

// Pinned chats and date groups (#195). A pinned chat appears once, on top; the
// rest fall into local-calendar buckets, and "Previous 7 days" is the seven
// complete days before yesterday.
const {groups, bucket} = sandbox.KovaChatList;
// Anchored to today, because history() groups by the real clock: a fixed date
// made the sidebar checks fail on any other day.
const today = new Date();
const now = new Date(today.getFullYear(), today.getMonth(), today.getDate(), 12, 0, 0).getTime();
const at = days => new Date(today.getFullYear(), today.getMonth(), today.getDate() - days, 9, 0, 0).toISOString();
const groupedChats = [
  {id: 'pinned', title: 'Pinned', pinned: true, last_message: at(30)},
  {id: 'today', title: 'Today', last_message: at(0)},
  {id: 'yesterday', title: 'Yesterday', last_message: at(1)},
  {id: 'week', title: 'Week', last_message: at(4)},
  {id: 'edge', title: 'Edge', last_message: at(8)},
  {id: 'older', title: 'Older', last_message: at(9)},
];
const grouped = groups(groupedChats, now);
assert.equal(Array.from(grouped.map(group => group.label)).join('|'),
             'Pinned|Today|Yesterday|Previous 7 days|Older');
assert.equal(Array.from(grouped.map(group => group.chats.map(chat => chat.id).join(','))).join('|'),
             'pinned|today|yesterday|week,edge|older');
assert.equal(bucket({last_message: at(8)}, now), 'week');
assert.equal(bucket({last_message: at(9)}, now), 'older');
assert.equal(bucket({created: 'not a date'}, now), 'older');
console.log('Pinned chats and local-calendar date groups passed');

// Contacts are a separate, alphabetical section. Their chat shortcut ignores
// pins and only considers conversations addressed directly to that bot.
const contactGroup = sandbox.KovaChatList.contacts([
  {id: 'scribe', name: 'Scribe', state: 'ok'},
  {id: 'broken', state: 'error'},
  {id: 'atlas', name: 'Atlas', state: 'ok'},
]);
assert.equal(contactGroup.label, 'Contacts');
assert.equal(contactGroup.bots.map(bot => bot.id).join(','), 'atlas,broken,scribe');
assert.equal(sandbox.KovaChatList.contacts([]).bots.length, 0);
const botChats = [
  {kind: 'bot', bot_id: 'atlas', id: 'pinned', pinned: true, last_message: at(1)},
  {kind: 'group', bot_id: 'atlas', id: 'group', last_message: at(0)},
  {kind: 'bot', bot_id: 'scribe', id: 'other', last_message: at(0)},
  {kind: 'bot', bot_id: 'atlas', id: 'latest', created: at(0)},
];
assert.equal(sandbox.KovaChatList.latestDirectChat(botChats, 'atlas').id, 'latest');
assert.equal(sandbox.KovaChatList.latestDirectChat(botChats, 'missing'), null);
const tick = () => new Promise(resolve => setImmediate(resolve));
// The controls follow the declared contract: the provider's capabilities
// intersected with the mode's, never a hardcoded mode name.
const openai = {provider: 'openai', capabilities: ['api_key', 'tools'],
                offered: {chat: ['reasoning'], work: ['api_key', 'approvals', 'tools']}};
applyCapabilities(openai);
state.connected = true; state.chat = {id: 'chat-1', cwd: '/project'};
controls(); assert.equal($('permission').disabled, false);
assert.equal($('cwd').disabled, false);
$('mode').value = 'chat'; controls(); assert.equal($('cwd').disabled, true);
assert.equal($('permission').disabled, true);
$('mode').value = 'work'; applyCapabilities({offered: {chat: [], work: []}}); controls();
assert.equal($('permission').disabled, true, 'a provider that declares nothing is offered nothing');
assert.equal($('cwd').disabled, true);
applyCapabilities(openai); controls(); assert.equal($('cwd').disabled, false);
$('mode').value = 'work'; state.busy = true; controls(); assert.equal($('permission').disabled, true);
assert.equal($('send').hidden, true, 'no provider declares steering, so send is withheld mid-reply');
state.busy = false;

for (const decision of ['allow', 'allow_session', 'allow_always', 'deny']) {
  const body = new Element(), view = turnView(body);
  view.accept({type: 'approval', id: 'approval-1', tool: 'run_command', args: {command: '<script>literal command</script>'}, risk: 'normal', summary: 'short summary'});
  const card = byClass(body, 'approval-card')[0];
  assert.ok(card.textContent.includes('<script>literal command</script>'));
  assert.ok(card.textContent.includes('/project'));
  // The card is one stop, is announced, and jumps focus to its first decision.
  assert.equal(card.getAttribute('role'), 'group');
  assert.ok($('announce').textContent.includes('Kova needs approval: run command'), $('announce').textContent);
  assert.ok($('announce').textContent.includes('/project'));
  assert.equal(sandbox.document.activeElement, buttons(card)[0], 'focus lands on the first button');
  const input = walk(card).find(n => n.tagName === 'input'); input.value = 'Read instead';
  buttons(card)[['allow', 'allow_session', 'allow_always', 'deny'].indexOf(decision)].onclick();
  await tick(); await tick();
  assert.deepEqual(requests.at(-1), {path: '/chats/chat-1/approvals/approval-1', body: {decision, message: 'Read instead'}});
  assert.equal(sandbox.document.activeElement, $('prompt'), 'focus returns to the composer');
  view.accept({type: 'approval_resolved', id: 'approval-1', decision});
  assert.equal(card.textContent.includes('Denied'), decision === 'deny');
  assert.ok(buttons(card).every(b => b.disabled));
  assert.equal(input.disabled, true);
  view.finish();
}
for (const options of [[], ['A', 'B']]) {
  const questionBody = new Element(), questionView = turnView(questionBody);
  questionView.accept({type: 'question', id: 'q1', args: {question: 'Which?', options}});
  const card = byClass(questionBody, 'approval-card')[0];
  assert.ok(card.textContent.includes('Which?'));
  assert.ok($('announce').textContent.includes('Kova asked a question: Which?'));
  const expected = options.length ? buttons(card)[0] : walk(card).find(n => n.tagName === 'input');
  assert.equal(sandbox.document.activeElement, expected, 'the answer control takes focus');
  if (!options.length) walk(card).find(n => n.tagName === 'input').value = 'typed answer';
  buttons(card)[options.length ? 1 : 0].onclick();
  await tick(); await tick();
  assert.deepEqual(requests.at(-1), {path: '/chats/chat-1/approvals/q1', body: {decision: 'allow', message: options.length ? 'B' : 'typed answer'}});
  assert.equal(sandbox.document.activeElement, $('prompt'), 'focus returns to the composer');
  questionView.accept({type: 'question_resolved', id: 'q1'});
  assert.ok(buttons(card).every(b => b.disabled));
  questionView.finish();
}

// Reloading the page loses the turn's stream, so a still-pending approval is
// rebuilt from GET /chats/{id}/approvals and can be answered from the new card.
{
  const {openChat} = sandbox.test;
  pendingApprovals = [{type: 'approval', id: 'lost-1', tool: 'run_command', args: {command: 'rm -rf build'}, risk: 'destructive', summary: 'rm -rf build'},
                      {type: 'question', id: 'lost-q', tool: 'ask_user', args: {question: 'Keep logs?', options: ['Yes', 'No']}, risk: 'normal', summary: 'ask_user: '}];
  $('messages').replaceChildren();
  await openChat('blocked'); await tick(); await tick();
  const view = byClass($('messages'), 'pending-view')[0];
  assert.ok(view, 'a pending approval is shown again after a reload');
  assert.ok(view.textContent.includes('rm -rf build') && view.textContent.includes('Keep logs?'));
  assert.ok(byClass($('messages'), 'background-turn')[0].textContent.includes('paused until you answer'));
  const [approval, question] = byClass(view, 'approval-card');
  buttons(approval)[3].onclick(); await tick(); await tick();
  assert.deepEqual(requests.at(-1), {path: '/chats/blocked/approvals/lost-1', body: {decision: 'deny', message: null}});
  assert.ok(approval.textContent.includes('Denied'));
  buttons(question)[0].onclick(); await tick(); await tick();
  assert.deepEqual(requests.at(-1), {path: '/chats/blocked/approvals/lost-q', body: {decision: 'allow', message: 'Yes'}});
  // A chat with nothing pending gets no card.
  pendingApprovals = [];
  await openChat('blocked'); await tick(); await tick();
  assert.equal(byClass($('messages'), 'pending-view').length, 0);
  state.chat = {id: 'chat-1', cwd: '/project'};
  console.log('Pending approvals recovered after reload passed');
}
const body = new Element(), view = turnView(body);
view.accept({type: 'approval', id: 'danger', risk: 'destructive', summary: 'rm file'});
const dangerous = byClass(body, 'approval-card')[0];
assert.equal(buttons(dangerous)[1].disabled, false);
assert.equal(buttons(dangerous)[0].disabled, false);
view.accept({type: 'approval_resolved', id: 'danger', decision: 'deny', message: 'Approval timed out'});
assert.ok(dangerous.textContent.includes('Approval timed out'));
assert.ok(buttons(dangerous).every(b => b.disabled));
view.accept({type: 'plan', items: [{text: 'Inspect', status: 'in_progress'}, {text: 'Edit', status: 'pending'}]});
assert.equal(byClass(body, 'plan-in_progress').length, 1);
view.accept({type: 'plan', items: [{text: 'Inspect', status: 'done'}, {text: 'Edit', status: 'done'}]});
assert.equal(byClass(body, 'plan-view').length, 1);
assert.equal(byClass(body, 'plan-done').length, 2);
view.finish();
const pending = new Element(), stopped = turnView(pending);
stopped.accept({type: 'approval', id: 'stopped', risk: 'normal', summary: 'echo x'});
stopped.finish();
assert.ok(byClass(pending, 'approval-card')[0].textContent.includes('No longer pending'));

// How a turn ended is announced once, in the live region.
$('announce').replaceChildren();
const ending = turnView(new Element());
ending.accept({type: 'done'});
assert.equal($('announce').textContent, 'Reply finished.');
ending.accept({type: 'stopped'});
assert.equal($('announce').textContent, 'Reply finished.Stopped.');
ending.accept({type: 'error', message: 'model offline'});
assert.ok($('announce').textContent.endsWith('Error: model offline'), $('announce').textContent);

setChat({id: 'saved', permission: 'auto', cwd: '/saved', plan: [{text: 'Saved plan', status: 'done'}], messages: []});
assert.equal($('permission').value, 'auto'); assert.equal($('cwd').value, '/saved');
assert.equal(byClass($('messages'), 'plan-done').length, 1);
$('permission').value = 'full'; $('permission').onchange(); await tick(); await tick();
assert.ok(requests.some(r => r.path === '/chats/saved' && r.body?.permission === 'full'));
$('cwd').value = '/other'; $('cwd').onchange(); await tick(); await tick();
assert.ok(requests.some(r => r.path === '/chats/saved' && r.body?.cwd === '/other'));
console.log('Frontend approval, plan, saved settings, and control behavior passed');

// Provider grouping is real DOM structure, not a label prefix on a flat list.
sandbox.test.renderModels([
  {name:'provider-a/alpha',model:'alpha',provider:'provider-a',provider_name:'Example',local:true},
  {name:'provider-b/beta',model:'beta',provider:'provider-b',provider_name:'Example',local:false},
  {name:'provider-a/gamma',model:'gamma',provider:'provider-a',provider_name:'Example',local:true},
]);
assert.deepEqual($('model').children.map(g => [g.tagName,g.label,g.dataset.location,g.children.length]),
                 [['optgroup','Example','Local',2],['optgroup','Example','Cloud',1]]);
assert.equal($('model').children[0].children[1].value, 'provider-a/gamma');
$('provider-dialog').close = () => {};
$('provider-key').value = 'never-save-this'; $('provider-headers').value = '{"X-Secret":"private"}';
sandbox.test.closeProvider();
assert.equal($('provider-key').value, ''); assert.equal($('provider-headers').value, '');
sandbox.test.showProviderModels(['alpha','beta']);
assert.equal($('provider-models').children.length, 2);
$('provider-filter').value = 'beta'; $('provider-filter').oninput();
assert.equal($('provider-models').children[0].hidden, true);
assert.equal($('provider-models').children[1].hidden, false);
const choices = $('provider-models').children.map(label => label.children[0]);
choices[0].checked = false; choices[1].checked = true; choices[1].onchange();
assert.equal($('provider-active').children.length, 1);
assert.equal($('provider-active').children[0].value, 'beta');
assert.equal($('provider-next').disabled, false);
console.log('Provider grouping, filtering, selection and secret cleanup passed');

// The setup form shows exactly the fields each kind declares, so a provider
// is never asked for something it cannot use.
$('add-provider').onclick();
await tick(); await tick(); await tick();
$('provider-kind').value = 'openai'; providerKindChanged();
assert.equal($('provider-key-row').hidden, false);
assert.equal($('provider-url-row').hidden, true);
assert.equal($('provider-headers-row').hidden, true);
assert.equal($('provider-consent-row').hidden, true);
assert.equal($('provider-next').textContent, 'List models');
$('provider-kind').value = 'chatgpt'; providerKindChanged();
assert.equal($('provider-key-row').hidden, true, 'a browser sign-in has no key field');
assert.equal($('provider-next').textContent, 'Continue with ChatGPT');
$('provider-kind').value = 'codex'; providerKindChanged();
assert.equal($('provider-key-row').hidden, true);
assert.equal($('provider-consent-row').hidden, false, 'reusing an installed login asks for consent');
$('provider-kind').value = 'custom'; providerKindChanged();
assert.equal($('provider-url-row').hidden, false);
assert.equal($('provider-url').placeholder, 'https://example.com/v1');
assert.equal($('provider-headers-row').hidden, false);
assert.equal($('provider-key-row').hidden, false);
console.log('Provider setup fields follow declared capabilities passed');

// The explicit connection test probes only the saved provider and keeps its
// status copy free of URLs and credentials.
await sandbox.test.refreshProviders(); await tick();
const providerHost = $('providers-panel');
const providerRow = byClass(providerHost, 'providers-row')[0];
assert.ok(providerRow, 'the connected provider row is rendered');
const diagnosticButton = buttons(providerRow).find(button => button.textContent === 'Test connection');
assert.ok(diagnosticButton, 'connected providers expose Test connection');
diagnosticButton.onclick(); await tick(); await tick();
assert.ok(requests.some(request => request.path === '/providers/openai/diagnostics'),
  'the button tests the selected saved provider');
const diagnosticStatus = byClass(providerRow, 'providers-row-diagnostic')[0];
assert.equal(diagnosticStatus.hidden, false);
assert.equal(diagnosticStatus.dataset.status, 'success');
assert.match(diagnosticStatus.textContent, /Connected · 7 models · 42 ms/);
assert.equal(diagnosticStatus.textContent.includes('api.openai.com'), false);

diagnosticFailure = 'Authentication failed. Check this provider key.';
diagnosticButton.onclick(); await tick(); await tick();
assert.equal(diagnosticStatus.dataset.status, 'error');
assert.match(diagnosticStatus.textContent, /Connection failed: Authentication failed/);
assert.equal(diagnosticStatus.textContent.includes('private-key'), false);
console.log('Provider diagnostics UI success and failure states passed');

// Byte-by-byte delivery covers partial UTF-8, CRLF boundaries and multiple frames.
const wire = new TextEncoder().encode('event: text\r\ndata: {"type":"text","text":"hé🔥"}\r\n\r\ndata: {"type":"done"}\n\n');
function responseFor(bytes) {
  let index = 0;
  return {body: {getReader: () => ({read: async () => index < bytes.length ? {value: bytes.slice(index, ++index), done: false} : {done: true}, releaseLock() {}})}};
}
const received = [];
await sandbox.test.readEvents(responseFor(wire), event => received.push(event));
assert.equal(received.length, 2); assert.equal(received[0].text, 'hé🔥');
await assert.rejects(sandbox.test.readEvents(responseFor(new TextEncoder().encode('data: {"type":"text"}')), () => {}), /mid-frame/);
await assert.rejects(sandbox.test.readEvents(responseFor(new TextEncoder().encode('data: not-json\n\n')), () => {}));

// A slow chat response must not overwrite a newer navigation (or a blank chat).
const oldFetch = sandbox.fetch;
let resolveFirst;
sandbox.fetch = path => path === '/chats/slow' ? new Promise(resolve => { resolveFirst = resolve; }) : Promise.resolve({ok: true, json: async () => ({id: 'fast', messages: []})});
await sandbox.test.newChat();
const first = sandbox.test.openChat('slow'); await sandbox.test.openChat('fast');
resolveFirst({ok: true, json: async () => ({id:'slow', messages:[]})}); await first;
assert.equal(state.chat.id, 'fast');
const second = sandbox.test.openChat('slow'); await sandbox.test.newChat();
resolveFirst({ok:true,json:async()=>({id:'slow',messages:[]})}); await second;
assert.equal(state.chat, null); sandbox.fetch = oldFetch;
console.log('SSE chunking, Unicode, truncation and chat navigation races passed');

// Composition, Shift+Enter, and normal submission use actual registered handlers.
let submits = 0, prevented = 0;
$('composer').requestSubmit = () => submits++;
for (const extra of [{shiftKey:true}, {isComposing:true}, {keyCode:229}]) {
  $('prompt').listeners.keydown({key:'Enter', preventDefault(){prevented++;}, ...extra});
}
assert.equal(submits, 0); assert.equal(prevented, 0);
$('prompt').listeners.keydown({key:'Enter', preventDefault(){prevented++;}});
assert.equal(submits, 1); assert.equal(prevented, 1);
// Upward user scrolling stays paused even within the old 100px threshold.
const area = $('scroll-area'); area.scrollHeight = 1000; area.clientHeight = 500; area.scrollTop = 450;
area.listeners.wheel({deltaY:-1}); area.listeners.scroll();
const followBody = new Element(), following = turnView(followBody);
following.accept({type:'tool_call',name:'test'}); assert.equal(area.scrollTop,450);
area.scrollTop = 500; area.listeners.scroll(); following.finish(); assert.equal(area.scrollTop,1000);
console.log('IME, keyboard and user-controlled auto-scroll passed');

// Per-turn change review: the card, its diff preview, and its restore call.
state.chat = {id: 'chat-1', cwd: '/project'};
const reviewBody = new Element(), reviewView = turnView(reviewBody);
reviewView.accept({type: 'review', checkpoint_id: 7, label: 'fix the notes',
                   files: [{path: 'notes.txt', status: 'modified', additions: 1, deletions: 1}]});
const changes = byClass(reviewBody, 'changes-card')[0];
assert.ok(changes.textContent.includes('Changed 1 file'), 'the end-of-turn summary counts the files');
assert.ok(changes.textContent.includes('fix the notes'));
assert.equal(byClass(changes, 'status-modified').length, 1);
assert.ok(changes.textContent.includes('+1 −1'));
const file = byClass(changes, 'change-file')[0];
file.open = true; file.listeners.toggle(); await tick(); await tick();
assert.ok(requests.some(r => r.path === '/chats/chat-1/checkpoints/7/diff?path=notes.txt'));
assert.equal(byClass(file, 'file-diff').length, 1);
buttons(changes)[0].onclick(); await tick(); await tick();
const restore = byClass(sandbox.document.body, 'restore-dialog').at(-1);
assert.ok(restore.textContent.includes('Restore to change set 7?'));
assert.ok(restore.textContent.includes('notes.txt'));
restoreResponse = {ok: false, restored: [], deleted: [], failed: [{path: 'notes.txt', error: 'restore refused'}]};
buttons(restore)[1].onclick(); await tick(); await tick();
assert.ok(requests.some(r => r.path === '/chats/chat-1/checkpoints/7/restore' && r.body === null));
assert.ok($('toasts').textContent.includes('Restore incomplete'), 'a partial restore is never reported as a success');
assert.ok($('toasts').textContent.includes('notes.txt: restore refused'), 'the failure identifies the path and reason');
restoreResponse = null;
reviewView.finish();
// With the side panel loaded, the summary offers Review changes: every file
// opens as a panel tab, the first one in front (#190).
{
  const opened = [];
  sandbox.KovaDiffPanel = {open: options => { opened.push(options); return Promise.resolve(); }};
  sandbox.window.KovaPanel = {open() {}};
  const body = new Element(), view = turnView(body);
  view.accept({type: 'review', checkpoint_id: 8, label: 'two files', files: [
    {path: 'a.txt', status: 'modified', additions: 2, deletions: 1},
    {path: 'b.txt', status: 'added', additions: 3, deletions: 0}]});
  const card = byClass(body, 'changes-card')[0];
  assert.ok(card.textContent.includes('Changed 2 files'));
  assert.ok(card.textContent.includes('+5 −1'));
  const review = buttons(card).find(button => button.textContent === 'Review changes');
  assert.ok(review, 'a Review changes button');
  assert.equal(review.attrs['aria-label'], 'Review changed 2 files in the side panel');
  review.onclick(); await tick();
  assert.deepEqual(opened.map(item => [item.path, item.checkpointId, Boolean(item.background)]),
                   [['a.txt', 8, false], ['b.txt', 8, true]]);
  assert.equal(opened[0].returnFocus, review);
  view.finish();
  delete sandbox.KovaDiffPanel; delete sandbox.window.KovaPanel;
}
console.log('Per-turn change review, preview and restore passed');

// Queue vs steer: both are explicit while a reply runs, and the queue survives a reload.
state.chat = {id: 'chat-1', cwd: '/project'};
state.busy = true; $('prompt').value = 'later please'; controls();
assert.equal($('send').hidden, true);
assert.equal($('queue').hidden, false); assert.equal($('steer').hidden, false);
assert.equal($('queue').disabled, false); assert.equal($('steer').disabled, false);
await queueMessage('later please'); await tick();
assert.ok(requests.some(r => r.path === '/chats/chat-1/queue' && r.body.text === 'later please'));
assert.equal($('queue-strip').hidden, false);
assert.ok($('queue-strip').textContent.includes('later please'));
assert.ok($('queue-strip').textContent.includes('Queued'));
$('prompt').value = 'change course';
await steerMessage(); await tick();
assert.ok(requests.some(r => r.path === '/chats/chat-1/steer' && r.body.text === 'change course'));
await loadQueue(); await tick();
assert.deepEqual(state.queued.map(row => row.text), ['later']);
assert.ok($('queue-strip').textContent.includes('later'));
const steerBody = new Element(), steerView = turnView(steerBody);
steerView.accept({type: 'steer', text: 'change course'});
assert.ok(byClass(steerBody, 'turn-status')[0].textContent.includes('Steering: change course'));
steerView.finish();
state.queued = []; state.busy = false; controls();
console.log('Queue and steer passed');

// Chat feel: one live indicator at a time, readable tool rows, message actions and keys.
sandbox.marked = {parse: text => text}; sandbox.DOMPurify = {sanitize: html => html};
// Consecutive tools share a disclosure; intervening prose starts a new group.
{
  const body = new Element(), view = turnView(body);
  view.accept({type: 'tool_call', name: 'read_file', args: {path: 'a.txt'}});
  view.accept({type: 'tool_result', name: 'read_file', ok: true, output: 'a'});
  view.accept({type: 'tool_call', name: 'read_file', args: {path: 'b.txt'}});
  view.accept({type: 'tool_result', name: 'read_file', ok: true, output: 'b'});
  assert.equal(byClass(body, 'tool-card').length, 1);
  assert.equal(byClass(body, 'tool-card-step').length, 2);
  view.accept({type: 'text', text: 'Next step.'});
  view.accept({type: 'tool_call', name: 'run_command', args: {command: 'test'}});
  assert.equal(byClass(body, 'tool-card').length, 2);
  view.finish();
  assert.ok(byClass(body, 'tool-card-error').some(row => row.textContent.includes('Interrupted')));
}


const copied = []; sandbox.navigator = {clipboard: {writeText: async text => { copied.push(text); }}};
const {toolSummary, toolHint, toolLabel} = sandbox.test;
assert.equal(toolLabel('run_command'), 'Run command');
assert.equal(toolHint({command: 'ls  -la\n'}), 'ls -la');
assert.equal(toolHint('{"path": "notes.txt"}'), 'notes.txt', 'saved calls carry their arguments as JSON text');
assert.equal(toolHint('not json'), '');
assert.equal(toolSummary({ok: false, name: 'run_command', summary: '{"ok": false, "err', output: '{"ok": false, "error": "exit  status 1"}'}), 'exit status 1');
assert.equal(toolSummary({ok: true, name: 'web_search', output: '[{"title": "a"}, {"title": "b"}]'}), '2 results');
assert.equal(toolSummary({ok: true, name: 'read_file', summary: 'plain text', output: 'plain text'}), 'plain text');
assert.equal(toolSummary({ok: true, name: 'update_plan', output: '{}'}), 'Plan updated');

state.chat = {id: 'chat-1', cwd: '/project'};
const article = new Element('article'), liveBody = new Element(); article.append(liveBody);
const live = turnView(liveBody);
const activityRow = byClass(liveBody, 'activity')[0];
assert.equal(Boolean(activityRow.hidden), false, 'a fresh turn shows that Kova is thinking');
assert.equal(byClass(activityRow, 'thinking-mark').length, 1, 'the thinking row carries the Kova mark');
assert.equal(byClass(activityRow, 'thinking-bolt').length, 1, 'and the bolt that belongs to it');
assert.ok(activityRow.textContent.includes('Thinking'), 'the state is written, not only animated');
live.accept({type: 'reasoning', text: 'Let me think.'});
assert.equal(activityRow.hidden, false, 'the thinking row stays the one indicator while reasoning streams');
assert.ok(activityRow.textContent.includes('Thinking'));
const liveReasoning = byClass(liveBody, 'reasoning')[0];
assert.ok(liveReasoning, 'the reasoning block appears on the first delta');
assert.equal(byClass(liveReasoning, 'reasoning-text')[0].textContent, 'Let me think.',
  'reasoning text is visible before the burst ends');
assert.equal(byClass(liveReasoning, 'reasoning-summary')[0].textContent, 'Thinking…');
live.accept({type: 'tool_call', name: 'run_command', args: {command: 'npm test'}});
const reasoned = byClass(liveBody, 'reasoning')[0];
assert.ok(reasoned, 'the finished reasoning becomes a folded row');
assert.match(reasoned.textContent, /^Thought for \d+s/, reasoned.textContent);
assert.match(reasoned.textContent, /Let me think\./);
assert.equal(Boolean(reasoned.open), false, 'the row starts collapsed');
assert.equal(activityRow.hidden, true, 'the tool card is the indicator now');
const liveCard = byClass(liveBody, 'tool-card')[0];
assert.ok(liveCard, 'the tool call lands in a tool card');
assert.equal(byClass(liveCard, 'tool-card-step').length, 1);
const liveTool = byClass(liveCard, 'tool-card-step')[0];
assert.ok(liveTool.textContent.includes('Run command') && liveTool.textContent.includes('npm test'));
live.accept({type: 'tool_result', name: 'run_command', ok: false, summary: '{"ok": false', output: '{"ok": false, "error": "2 tests failed"}'});
assert.ok(liveTool.textContent.includes('2 tests failed'), 'a failed tool says why');
assert.ok(liveTool.classList.contains('failed'));
assert.equal(byClass(liveBody, 'tool-card-output').length, 1, 'the full result opens under the row');
assert.match(byClass(liveBody, 'tool-card-summary')[0].textContent, /^Ran 1 tool .* 1 failed/,
  'the card counts the tool and its failure');
assert.ok(activityRow.textContent.includes('Working'));
live.accept({type: 'text', text: 'All '}); live.accept({type: 'text', text: 'done.'});
assert.ok(byClass(liveBody, 'markdown')[0].classList.contains('live'));
live.accept({type: 'done', message_id: 3, model: 'cloud', usage: {prompt_tokens: 1234, completion_tokens: 340,
  estimated: false, ms_first_token: 800, ms_total: 9100, tokens_per_second: 38, cost_usd: 0.0041, local: false, model: 'cloud'},
  budget_warning: {monthly_usd: 10, spent_usd: 8.5, ratio: 0.85, warning: true}});
live.finish();
const liveMeter = byClass(article, 'usage-meter')[0];
assert.equal(liveMeter.textContent, '1.2k in · 340 out · ~$0.0041 · 38 tok/s', 'the answer says what it cost and how fast it was');
assert.ok(liveMeter.title.includes('First token after 0.8 s') && liveMeter.title.includes('9.1 s in total'));
assert.equal(byClass(liveBody, 'markdown')[0].classList.contains('live'), false);
const replyActions = byClass(article, 'message-actions')[0];
buttons(replyActions)[0].onclick(); await tick();
assert.deepEqual(copied, ['All done.'], 'the reply copies as the text the model wrote');

// Hiding reasoning stops new folded rows and keeps the text out of the DOM.
sandbox.window.KovaReasoning.setMode('hidden');
const hiddenBody = new Element();
const hiddenTurn = turnView(hiddenBody);
hiddenTurn.accept({type: 'reasoning', text: 'a private thought'});
hiddenTurn.accept({type: 'text', text: 'The answer.'});
hiddenTurn.finish();
assert.equal(byClass(hiddenBody, 'reasoning').length, 0, 'hidden reasoning creates no row');
assert.equal(hiddenBody.textContent.includes('a private thought'), false, 'its text never reaches the DOM');
assert.equal(byClass(hiddenBody, 'markdown').length, 1, 'the answer still arrives');

// Expanded keeps every finished row open as the turn goes on.
sandbox.window.KovaReasoning.setMode('expanded');
const openBody = new Element();
const openTurn = turnView(openBody);
openTurn.accept({type: 'reasoning', text: 'Second thoughts.'});
openTurn.accept({type: 'text', text: 'Done.'});
openTurn.finish();
const openRow = byClass(openBody, 'reasoning')[0];
assert.ok(openRow, 'expanded reasoning still becomes a row');
assert.equal(openRow.open, true, 'expanded rows arrive open');
sandbox.window.KovaReasoning.setMode('collapsed');

// A saved turn is one message, however many rounds it took.
setChat({id: 'saved-turn', messages: [
  {role: 'user', content: 'Read my notes'},
  {role: 'assistant', content: 'Looking.', tool_calls: [{function: {name: 'read_file', arguments: '{"path": "notes.txt"}'}}]},
  {role: 'tool', content: '...'},
  {role: 'assistant', content: 'They are short.', usage: {prompt_tokens: 50, completion_tokens: 9, estimated: true, local: true,
    ms_first_token: null, ms_total: 400, tokens_per_second: null, cost_usd: 0, model: 'box'}},
]});
assert.equal(byClass($('messages'), 'assistant').length, 1);
assert.equal(byClass($('messages'), 'usage-meter')[0].textContent, '~50 in · ~9 out · $0.00 local', 'a saved answer keeps its meter');
assert.ok(byClass($('messages'), 'tool-card-step')[0].textContent.includes('notes.txt'));
const savedActions = byClass($('messages'), 'message-actions');
assert.equal(savedActions.length, 2, 'your message and the reply each get actions');
buttons(savedActions[1])[0].onclick(); await tick();
assert.equal(copied.at(-1), 'Looking.\n\nThey are short.');
buttons(savedActions[0])[1].onclick();
assert.equal($('prompt').value, 'Read my notes', 'edit brings your words back to the box');

// Up in an empty box recalls the last message; it never clobbers a draft.
$('prompt').value = 'a draft'; $('prompt').listeners.keydown({key: 'ArrowUp', preventDefault() {}});
assert.equal($('prompt').value, 'a draft');
$('prompt').value = ''; $('prompt').listeners.keydown({key: 'ArrowUp', preventDefault() {}});
assert.equal($('prompt').value, 'Read my notes');

// Queue and Steer appear only when there is something to send; Escape stops the reply.
state.busy = true; $('prompt').value = ''; controls();
assert.equal($('stop').hidden, false);
assert.equal($('queue').hidden, true); assert.equal($('steer').hidden, true);
$('prompt').value = 'wait'; controls();
assert.equal($('queue').hidden, false); assert.equal($('steer').hidden, false);
const keys = sandbox.document.listeners.keydown; let handled = 0;
keys({key: 'Escape', target: $('prompt'), preventDefault() { handled++; }}); await tick(); await tick();
assert.equal(state.stopRequested, true); assert.equal(handled, 1);
state.busy = false; state.stopRequested = false; $('prompt').value = ''; controls();
keys({key: 'Escape', target: $('prompt'), preventDefault() { handled++; }});
assert.equal(handled, 1, 'Escape is left alone when nothing is running');
let focused = 0; $('prompt').focus = () => { focused++; };
keys({key: '/', target: {tagName: 'TEXTAREA'}, preventDefault() { handled++; }});
assert.equal(focused, 0, 'a slash typed into a field stays a slash');
keys({key: '/', target: {tagName: 'BODY'}, preventDefault() { handled++; }});
assert.equal(focused, 1); assert.equal(handled, 2);
let opened = 0; $('shortcuts-dialog').showModal = () => { opened++; };
keys({key: '/', ctrlKey: true, target: $('prompt'), preventDefault() {}});
keys({key: '?', target: {tagName: 'BODY'}, preventDefault() {}});
assert.equal(opened, 2);
// The drawer on a phone; without matchMedia the harness is the narrow layout.
sandbox.test.toggleSidebar();
assert.ok(sandbox.document.body.classList.contains('sidebar-open'));
assert.equal($('menu').getAttribute('aria-expanded'), 'true');
keys({key: 'Escape', target: {tagName: 'BODY'}, preventDefault() {}});
assert.equal(sandbox.document.body.classList.contains('sidebar-open'), false);
keys({key: 'z', ctrlKey: true, altKey: true, target: $('prompt'), preventDefault() {}});
assert.equal(sandbox.document.body.classList.contains('zen-mode'), true);
assert.equal($('zen-exit').hidden, false);
$('zen-exit').onclick();
assert.equal(sandbox.document.body.classList.contains('zen-mode'), false);
assert.equal($('zen-exit').hidden, true);
console.log('Live indicators, tool rows, message actions and keyboard shortcuts passed');
// Ctrl/Cmd+K opens the palette; new conversation moved to Ctrl/Cmd+Shift+K.
state.connected = true; state.busy = false; $('mode').value = 'work'; controls();
await sandbox.test.openPalette(); await tick(); await tick();
assert.equal(sandbox.test.commandPalette.isOpen(), true, 'the palette opens');
assert.ok(sandbox.test.commandPalette.dialog.textContent.includes('New chat'));
assert.ok(sandbox.test.commandPalette.dialog.textContent.includes('Settings'), 'Settings is one command away');
assert.ok(sandbox.test.commandPalette.dialog.textContent.includes('New incognito chat'), 'incognito stays in the palette');
assert.ok(sandbox.test.commandPalette.dialog.textContent.includes('Keyboard shortcuts'));
assert.ok(sandbox.test.commandPalette.dialog.textContent.includes('Privacy'));
sandbox.test.commandPalette.input.value = 'thm';
sandbox.test.commandPalette.input.listeners.input();
assert.ok(sandbox.test.commandPalette.dialog.textContent.includes('Switch to light theme'),
          'the theme command is reachable by fuzzy query');
sandbox.test.commandPalette.close();
assert.equal(sandbox.test.commandPalette.isOpen(), false);
console.log('Command palette entry, registry and fuzzy filtering passed');

// Palette gaps from #183: reasoning effort, and MCP/extension switches, now sit
// in the same registry as every other command.
state.chat = {id: 'palette-chat', model: 'vision-model', reasoning_effort: 'low'};
state.models = [{name: 'vision-model', model: 'vision', provider_name: 'Local',
                 reasoning_efforts: ['low', 'high']}];
await sandbox.test.openPalette(); await tick(); await tick();
const paletteText = () => sandbox.test.commandPalette.dialog.textContent;
sandbox.test.commandPalette.input.value = 'reasoning';
sandbox.test.commandPalette.input.listeners.input();
for (const level of ['Automatic', 'Low', 'High']) {
  assert.ok(paletteText().includes(`Reasoning effort: ${level}`), `the ${level} level is offered`);
}
sandbox.test.commandPalette.input.value = 'github';
sandbox.test.commandPalette.input.listeners.input();
assert.ok(paletteText().includes('Turn off MCP server: github'), 'an enabled MCP server can be switched off');
assert.ok(paletteText().includes('1 tool'), 'the enabled tool count is the hint');
sandbox.test.commandPalette.input.value = 'notes';
sandbox.test.commandPalette.input.listeners.input();
assert.ok(paletteText().includes('Turn on extension: notes'), 'a disabled extension can be switched on');
// Chat content, not just titles: the server search answer becomes a snippet row
// whose Enter opens the matching conversation.
sandbox.test.commandPalette.input.value = 'quarterly';
const searchVersion = sandbox.test.paletteSearch('quarterly');
await sandbox.test.paletteRunSearch('quarterly', searchVersion);
await tick();
assert.ok(paletteText().includes('Old notes'), 'a content hit is listed');
assert.ok(paletteText().includes('You: the quarterly numbers'), 'with the matching snippet');
assert.ok(paletteText().includes('In messages'), 'in its own group');
sandbox.test.commandPalette.input.value = 'quarters';
sandbox.test.commandPalette.input.listeners.input();
assert.ok(!paletteText().includes('Old notes'),
          'a hit from the previous query is dropped until the new one answers');
sandbox.test.commandPalette.close();
console.log('Palette reasoning effort, MCP and extension switches passed');
// Every menu action, including the dialog-specific ones, is one command away (#183).
state.chat = {id: 'palette-chat', model: 'vision-model', reasoning_effort: 'low', pinned: false};
state.models = [{name: 'vision-model', model: 'vision', provider_name: 'Local',
                 reasoning_efforts: ['low', 'high']}];
await sandbox.test.openPalette(); await tick(); await tick();
const everyAction = () => sandbox.test.commandPalette.dialog.textContent;
for (const label of ['Customize theme', 'Browse themes', 'Pin this conversation',
                     'Colour & icon', 'Favourite this model', 'Make this model the default']) {
  assert.ok(everyAction().includes(label), `the palette reaches ${label}`);
}
sandbox.test.commandPalette.close();
console.log('Palette reaches every menu and dialog action passed');
 // Ctrl/Cmd+Space focuses the composer, like the terminal hotkey. The harness
 // reports no platform, so this is the PC spelling of "mod".
 let spaceFocused = 0, spacePrevented = 0;
 $('prompt').focus = () => { spaceFocused++; };
 keys({key: ' ', ctrlKey: true, preventDefault() { spacePrevented++; }});
 assert.equal(spaceFocused, 1, 'Ctrl/Cmd+Space focuses the composer');
 assert.equal(spacePrevented, 1, 'and prevents the space char from being typed');

// Known commands are intercepted, including invalid arguments; paths and multiline text are not.
for (const name of Object.keys(sandbox.test.commands)) {
  assert.equal(sandbox.test.parseCommand(`/${name}`).name, name);
  assert.equal(sandbox.test.parseCommand(`/${name} bad argument`).name, name);
}
for (const text of ['/unknown', '/home/you/project', '/compact\nhello', '/fork\rhello']) {
  assert.equal(sandbox.test.parseCommand(text), null);
}
state.connected = true; state.busy = false;
for (const name of ['help', 'diff', 'restore', 'changes', 'cd', 'steer']) {
  const before = requests.length;
  await sandbox.test.dispatchCommand({name, args: ''});
  assert.equal(requests.length, before, `${name} never calls the model`);
}
await assert.rejects(sandbox.test.dispatchCommand({name: 'fork', args: 'bad'}), /Use \/fork/);
await assert.rejects(sandbox.test.dispatchCommand({name: 'mode', args: 'bad'}), /Usage/);
$('prompt').value = '/com'; sandbox.test.commandPicker();
assert.equal($('command-picker').children.length, 1);
assert.equal($('command-picker').children[0].textContent, '/compact');
console.log('Slash command catalog, dispatch guards and picker passed');

state.chat = {id: 'blocked'};
await sandbox.test.dispatchCommand({name: 'compact', args: ''});
assert.equal(requests.at(-1).path, '/chats/blocked/compact');
assert.ok($('toasts').textContent.includes('Nothing to compact'));
await sandbox.test.dispatchCommand({name: 'fork', args: ''});
assert.ok(requests.some(r => r.path === '/chats/blocked/fork'));
state.busy = true;
const beforeCommands = requests.length;
$('prompt').value = '/compact';
await sandbox.test.send({preventDefault() {}});
assert.equal(requests.length, beforeCommands, 'busy commands are never queued');
state.busy = false;

// A reloaded attachment-only turn keeps a truthful file label, not an empty bubble.
setChat({id: 'saved-files', messages: [
  {role: 'user', content: '', attachments: [{id: 'a', name: 'quarterly-notes.txt'}]},
  {role: 'assistant', content: 'Read.'},
]});
const savedAttachment = byClass($('messages'), 'user')[0];
assert.ok(savedAttachment.textContent.includes('quarterly-notes.txt'));
assert.equal(byClass(savedAttachment, 'message-attachment').length, 1);

// Composer attachment input paths and model declarations.
state.connected = true; state.busy = false; state.chat = {id: 'attachment-chat'};
applyCapabilities({offered: {work: []}});
$('mode').value = 'work'; controls();
assert.equal($('attach').classList.contains('text-only'), true);
assert.equal(typeof $('composer').listeners.drop, 'function');
assert.equal(typeof $('prompt').listeners.paste, 'function');
sandbox.test.pendingAttachments.push({id: 'a', chat_id: 'attachment-chat', name: 'demo.txt', size: 1024, pages: 2});
sandbox.test.renderAttachments();
assert.match($('attachment-chips').textContent, /demo.txt.*1.0 KB.*2 pages/);
const chip = byClass($('attachment-chips'), 'attachment-chip')[0];
assert.equal(byClass(chip, 'attachment-chip-name')[0].textContent, 'demo.txt');
assert.equal(byClass(chip, 'attachment-chip-meta')[0].textContent, '1.0 KB · 2 pages');
assert.equal(buttons(chip)[0].getAttribute('aria-label'), 'Remove demo.txt', 'each chip names what it removes');
assert.equal($('attachment-note').hidden, false);
state.chat = {id: 'other-chat'}; sandbox.test.renderAttachments();
assert.equal($('attachment-chips').textContent, '');

// A pasted screenshot can arrive as a DataTransferItem with no name; it is
// attached as an image with a name the chip can show.
applyCapabilities({offered: {work: ['vision']}}); state.chat = null; state.connected = true; state.busy = false;
sandbox.test.pendingAttachments.length = 0;
let pastePrevented = 0;
$('prompt').listeners.paste({
  clipboardData: {files: [], items: [{kind: 'file', getAsFile: () => new File(['png'], '', {type: 'image/png'})}]},
  preventDefault() { pastePrevented += 1; },
});
await tick(); await tick();
assert.equal(pastePrevented, 1, 'a pasted image does not also paste as text');
assert.equal(uploads.at(-1).file.name, 'Pasted image.png');
assert.match($('attachment-chips').textContent, /Pasted image.png/);
sandbox.test.pendingAttachments.length = 0;
// The composer asks for the selected model's contract, not only the active one.
state.connected = true; state.busy = false; state.chat = {id: 'attachment-chat'};
state.models = [
  {name: 'vision-model', model: 'vision', provider_name: 'Local', context: 32768, vision: true, reasoning_efforts: ['low', 'high'], base_url: 'http://127.0.0.1:8080/v1'},
  {name: 'text-model', model: 'text', provider_name: 'Local', context: 32768, vision: false, base_url: 'http://127.0.0.1:8080/v1'},
];
$('model').value = 'vision-model'; $('model').onchange();
await new Promise(resolve => setImmediate(resolve));
assert.ok(requests.some(r => r.path === '/capabilities?model=vision-model'));
assert.deepEqual($('reasoning-effort').options.map(o => o.value), ['', 'low', 'high']);
$('reasoning-effort').value = 'high'; $('reasoning-effort').onchange();
await new Promise(resolve => setImmediate(resolve));
const modelChip = () => `${$('chat-options-label').textContent} ${$('chat-options-effort').textContent}`.trim();
assert.equal(modelChip(), 'vision · High');
assert.deepEqual(requests.filter(r => r.path === '/chats/attachment-chat').at(-1).body,
                 {model: 'vision-model', reasoning_effort: 'high'});
assert.ok(!requests.some(r => r.path === '/models/active'));
assert.equal($('attach').classList.contains('text-only'), false);
$('model').value = 'text-model'; $('model').onchange();
await new Promise(resolve => setImmediate(resolve));
assert.ok(requests.some(r => r.path === '/capabilities?model=text-model'));
assert.equal($('reasoning-effort-row').hidden, true);
assert.equal(state.chat.reasoning_effort, null);
$('model-favourite').onclick();
assert.equal($('model').children[0].label, 'Favourites');
assert.equal($('model').children[0].children[0].value, 'text-model');
assert.deepEqual(JSON.parse(prefs.get('kova-model-favourites')), ['text-model']);
setChat({id: 'switches', model: 'vision-model', reasoning_effort: 'low', messages: [
  {role: 'user', content: 'First question'},
  {role: 'assistant', content: 'First answer'},
  {role: 'user', content: 'Second question', model_switch: 'vision-model'},
]});
assert.equal(modelChip(), 'vision · Low');
assert.deepEqual(byClass($('messages'), 'model-switch').map(node => node.textContent), ['Switched to vision']);
$('model-make-default').onclick();
await new Promise(resolve => setImmediate(resolve));
assert.deepEqual(requests.find(r => r.path === '/models/active').body, {name: 'vision-model', reasoning_effort: 'low'});
setChat(null);
assert.equal(modelChip(), 'vision · Low', 'new chat uses the made default');
setChat({id: 'attachment-chat', model: 'text-model'});
await new Promise(resolve => setImmediate(resolve));
$('model-slot').children[0].onclick();
const modelPicker = byClass(sandbox.document.body, 'model-picker-popover')[0];
const modelSearch = byClass(modelPicker, 'popover-search')[0];
assert.equal(focusedElement, modelSearch, 'model search works even with two models');
modelSearch.value = 'vision'; modelSearch.oninput();
assert.deepEqual(byClass(modelPicker, 'option').filter(node => !node.hidden)
  .map(node => byClass(node, 'option-title')[0].textContent), ['vision']);
modelPicker.listeners.keydown({key: 'Escape', stopPropagation() {}, preventDefault() {}});
assert.equal($('attach').classList.contains('text-only'), true);
const beforeDrop = requests.length, beforeToasts = $('toasts').children.length;
await sandbox.test.attachFiles([{type: 'image/png', name: 'shot.png', size: 16}]);
await tick();
assert.equal(requests.length, beforeDrop, 'a non-vision model refuses the image before uploading');
assert.equal($('toasts').children.length, beforeToasts + 1);
assert.match($('toasts').textContent, /Turn on Vision for it in Model settings/);
// Model settings exposes the same flag and saves it through the API.
$('model').value = 'vision-model';
await sandbox.test.openModelSettings();
const settings = sandbox.document.body.children.at(-1);
assert.ok(settings.textContent.includes('Model settings'));
assert.ok(settings.textContent.includes('Vision: this model can read images'));
const vision = walk(settings).find(node => node.tagName === 'input');
assert.equal(vision.checked, true);
vision.checked = false;
buttons(settings).find(button => button.textContent === 'Save').onclick();
await tick(); await tick(); await tick();
assert.ok(requests.some(r => r.path === '/models' && r.body?.name === 'vision-model' && r.body?.vision === false));
settings.remove();
console.log('Attachment chips, input handlers, selected-model gating and Model settings passed');

// Share-sheet files become native composer attachments, never base64 prose.
state.connected = true; state.busy = false; state.chat = null;
sandbox.test.pendingAttachments.length = 0;
applyCapabilities({offered: {work: ['vision']}}); $('mode').value = 'work'; controls();
const beforeShare = requests.length;
await sandbox.test.applyShare({text: 'Handle this', files: [new File(['hello'], 'note.txt', {type: 'text/plain'})]});
assert.equal($('prompt').value, 'Handle this');
assert.equal(uploads.at(-1).file.name, 'note.txt', 'shared files upload through the attachment API');
const uploaded = sandbox.test.pendingAttachments.at(-1);
assert.equal(uploaded.chat_id, 'new-chat');
assert.ok(!$('prompt').value.includes('Base64') && !$('prompt').value.includes('note.txt'));
assert.match($('attachment-chips').textContent, /note.txt/);

// A non-vision model refuses a shared image before any upload or chat is made.
applyCapabilities({offered: {work: []}}); state.chat = null;
sandbox.test.pendingAttachments.length = 0;
const beforeImage = requests.length, beforeVisionToast = $('toasts').children.length;
await sandbox.test.applyShare({text: '', files: [new File(['png'], 'shot.png', {type: 'image/png'})]});
await tick();
assert.ok(!requests.slice(beforeImage).some(r => r.path.startsWith('/chats')),
          'no chat or upload request for a refused image');
assert.equal(sandbox.test.pendingAttachments.length, 0);
assert.equal($('toasts').children.length, beforeVisionToast + 1);
assert.match($('toasts').textContent, /Turn on Vision for it in Model settings/);

// The server fallback already saved files: the composer adopts those rows and
// deletes an image the selected model cannot read.
applyCapabilities({offered: {work: []}}); state.busy = false;
const rejectedChat = {id: 'rejected-chat', mode: 'work', permission: 'manual', cwd: '/project', web: true, messages: []};
const beforeRejected = requests.length;
await sandbox.test.applyShare({text: '', chat: rejectedChat,
  attachments: [{id: 'image-1', chat_id: 'rejected-chat', name: 'shot.png', mime: 'image/png', size: 3}]});
await tick();
assert.ok(requests.some(r => r.path === '/chats/rejected-chat/attachments/image-1'));
assert.ok(requests.some(r => r.path === '/chats/rejected-chat' && r.body === null),
          'an empty share chat is removed when every file was refused');
assert.equal(sandbox.test.pendingAttachments.length, 0);
assert.equal(state.chat, null);
applyCapabilities({offered: {work: ['vision']}});
const keptChat = {id: 'kept-chat', mode: 'work', permission: 'manual', cwd: '/project', web: true, messages: []};
await sandbox.test.applyShare({text: 'Look', chat: keptChat,
  attachments: [{id: 'file-1', chat_id: 'kept-chat', name: 'note.txt', mime: 'text/plain', size: 7},
                {id: 'image-2', chat_id: 'kept-chat', name: 'shot.png', mime: 'image/png', size: 3}]});
assert.equal(state.chat.id, 'kept-chat');
assert.equal($('prompt').value, 'Look');
assert.match($('attachment-chips').textContent, /note.txt/);
assert.match($('attachment-chips').textContent, /shot.png/);
assert.equal(sandbox.test.pendingAttachments.length, 2);

// A worker-staged share is read once and yields real File objects for the
// authenticated upload path; a second read finds nothing.
const workerFiles = new Map();
workerFiles.set('http://localhost/app/share/abc/manifest', new Response(JSON.stringify({
  created: Date.now(), text: 'From phone',
  files: [{name: 'photo.png', type: 'image/png', key: 'http://localhost/app/share/abc/file/0'}]})));
workerFiles.set('http://localhost/app/share/abc/file/0', new Response(new Blob([new Uint8Array([1, 2, 3])], {type: 'image/png'})));
sandbox.location.origin = 'http://localhost';
sandbox.caches = {open: async () => ({
  match: async key => workerFiles.get(key), delete: async key => workerFiles.delete(key)})};
const fromWorker = await sandbox.test.readWorkerShare('abc');
assert.equal(fromWorker.text, 'From phone');
assert.equal(fromWorker.files[0].name, 'photo.png');
assert.ok(fromWorker.files[0] instanceof File);
assert.equal(await sandbox.test.readWorkerShare('abc'), null, 'a worker share is consumed once');

// An expired worker share drops its staged file bytes too, not only the manifest.
const expiredFiles = new Map();
expiredFiles.set('http://localhost/app/share/old/manifest', new Response(JSON.stringify({
  created: Date.now() - 10 * 60 * 1000, text: 'stale',
  files: [{name: 'old.txt', type: 'text/plain', key: 'http://localhost/app/share/old/file/0'}]})));
expiredFiles.set('http://localhost/app/share/old/file/0', new Response('stale bytes'));
sandbox.caches = {open: async () => ({
  match: async key => expiredFiles.get(key), delete: async key => expiredFiles.delete(key)})};
assert.equal(await sandbox.test.readWorkerShare('old'), null, 'an expired worker share is refused');
assert.equal(expiredFiles.size, 0, 'expired worker share bytes are removed from the cache');
console.log('Native file shares, vision rejection and worker handoff passed');

// Native selected-text drops must remain available to the textarea.
let textDropPrevented = false;
$('composer').listeners.drop({dataTransfer: {files: []}, preventDefault() { textDropPrevented = true; }});
assert.equal(textDropPrevented, false);

// Local-model setup is opt-in, hides blocked choices and requires a terminal done.
let localStream = [{type: 'progress', total: 100, completed: 30, message: 'Downloading'}, {type: 'done'}];
const localRequests = [];
let localBackend = 'ollama';
sandbox.fetch = async (path, options = {}) => {
  localRequests.push({path, options});
  const data = {hardware: {gpu: 'Demo GPU', vram_bytes: 8589934592, ram_bytes: 17179869184, free_disk: 53687091200},
    ollama_present: localBackend === 'ollama', backend: localBackend, disk_note: 'Estimated model volume', installed: [], models: [
      {id: 'small:demo', name: 'Small demo model', quant: 'Q4_K_M', download_bytes: 2000000000, context: 4096,
       license_url: 'https://example.test/license', rating: 'fits-comfortably', reason: 'Estimated fit'},
      {id: 'huge:demo', name: 'Huge demo model', rating: 'too-big', reason: 'Need 123456 more bytes'},
    ]};
  if (path === '/local-models/install') {
    const wire = localStream.map(e => `data: ${JSON.stringify(e)}\n\n`).join('');
    let consumed = false;
    return {ok: true, body: {getReader: () => ({read: async () => consumed ? {done: true} : (consumed = true, {done: false, value: new TextEncoder().encode(wire)}), releaseLock() {}})}};
  }
  return {ok: true, json: async () => path.startsWith('/local-models') ? data : path === '/models' ? [] : {model: '', model_ok: false}};
};
assert.equal(localRequests.length, 0, 'no hardware probe until the explicit local step');
await sandbox.test.openLocalModels();
assert.ok($('local-hardware').textContent.includes('Demo GPU'));
assert.equal($('local-model-choice').children[1].disabled, true);
assert.ok($('local-fit-details').textContent.includes('123456 more bytes'), 'blocked models must show their exact shortfall too');
assert.equal($('local-install').disabled, false);
localStream = [{type: 'progress', total: 100, completed: 30, message: 'Downloading'}];
await sandbox.test.installLocalModel();
assert.ok($('provider-status').textContent.includes('before completion'));
assert.equal($('local-progress').value, 30);
assert.equal($('local-install').disabled, false, 'an interrupted download can be retried');
localStream = [{type: 'done'}];
await sandbox.test.installLocalModel();
assert.equal(JSON.parse(localRequests.find(r => r.path === '/local-models/install').options.body).model, 'small:demo');
console.log('Local hardware, fit gating, streamed progress and retry checks passed');

// A machine without Ollama offers the same explicit flow with the managed backend.
localBackend = 'managed';
await sandbox.test.openLocalModels();
assert.equal($('local-install').disabled, false, 'missing Ollama must not hide managed downloads');
assert.ok($('provider-status').textContent.includes('pinned llama.cpp engine'));
localStream = [{type: 'progress', message: 'Downloading GGUF'}, {type: 'done'}];
await sandbox.test.installLocalModel();
const lastLocalInstall = localRequests.filter(r => r.path === '/local-models/install').at(-1);
assert.equal(JSON.parse(lastLocalInstall.options.body).backend, 'managed');
console.log('Managed engine desktop selection and explicit install passed');

// Incognito uses only RAM on the server; the client never stages uploads and
// discards it on navigation, reload, and a normal tab close.
sandbox.fetch = oldFetch;
state.busy = false; state.connected = true; state.chat = null; $('search').value = '';

// The sidebar renders the groups and toggles a pin through the same PATCH as the
// chat settings; a pin needs no confirmation and no other setting.
state.chats = groupedChats;
sandbox.test.history(state.chats);
const groupLabels = () => walk($('chat-list'))
  .filter(node => node.className === 'history-group').map(node => node.textContent);
const rowFor = title => byClass($('chat-list'), 'history-row')
  .find(row => walk(row).some(node => node.className === 'history-title' && node.textContent.includes(title)));
assert.deepEqual(groupLabels(), ['Pinned', 'Today', 'Yesterday', 'Previous 7 days', 'Older']);
assert.ok(!walk(rowFor('Older')).some(node => node.className === 'icon i-pin'),
          'an unpinned row has no pin marker');
buttons(rowFor('Older')).find(button => button.textContent === 'Pin').onclick();
await tick(); await tick();
assert.deepEqual(requests.at(-1), {path: '/chats/older', body: {pinned: true}});
assert.equal(groupedChats.find(chat => chat.id === 'older').pinned, true);
assert.ok(walk(rowFor('Older')).some(node => node.className === 'icon i-pin'),
          'the pinned row shows its marker');
assert.deepEqual(groupLabels(), ['Pinned', 'Today', 'Yesterday', 'Previous 7 days']);
buttons(rowFor('Older')).find(button => button.textContent === 'Unpin').onclick();
await tick(); await tick();
assert.equal(groupedChats.find(chat => chat.id === 'older').pinned, false);
assert.deepEqual(groupLabels(), ['Pinned', 'Today', 'Yesterday', 'Previous 7 days', 'Older']);

// Inline rename and the row menu (#195). Double-click swaps only the title for
// an input; Enter saves through the same PATCH the menu uses, Escape sends
// nothing, and a right-click opens the menu the ellipsis owns.
const todayChat = groupedChats.find(chat => chat.id === 'today');
const todayRow = rowFor('Today');
const todayOpen = buttons(todayRow).find(button => button.className === 'history-open');
const originalSetTimeout = sandbox.setTimeout, originalClearTimeout = sandbox.clearTimeout;
const clickTimers = new Map();
let nextClickTimer = 0;
sandbox.setTimeout = fn => { clickTimers.set(++nextClickTimer, fn); return nextClickTimer; };
sandbox.clearTimeout = id => clickTimers.delete(id);
const beforeDoubleClick = requests.length;
todayOpen.onclick({detail: 1});
await tick();
assert.equal(requests.length, beforeDoubleClick, 'the first click waits for a possible double-click');
todayOpen.onclick({detail: 2});
todayOpen.dispatch('dblclick', {preventDefault() {}});
assert.equal(clickTimers.size, 0, 'double-click cancels navigation');
sandbox.setTimeout = originalSetTimeout;
sandbox.clearTimeout = originalClearTimeout;
const rename = walk(todayRow).find(node => node.className === 'history-rename');
assert.ok(rename, 'the title becomes one editable input');
assert.equal(rename.value, 'Today');
rename.value = '  Renamed today  ';
rename.listeners.keydown({key: 'Enter', preventDefault() {}});
await tick(); await tick();
assert.deepEqual(requests.at(-1), {path: '/chats/today', body: {title: 'Renamed today'}});
assert.ok(rowFor('Renamed today'), 'the sidebar shows the new title');
sandbox.test.history(groupedChats);
const escaped = buttons(rowFor('Renamed today')).find(button => button.className === 'history-open');
const before = requests.length;
const renamedRow = rowFor('Renamed today');
sandbox.test.inlineRename(todayChat, escaped);
walk(renamedRow).find(node => node.className === 'history-rename')
  .listeners.keydown({key: 'Escape', preventDefault() {}});
await tick();
assert.equal(requests.length, before, 'Escape saves nothing');
assert.ok(rowFor('Renamed today'), 'Escape restores the previous title');
const menuRow = rowFor('Yesterday');
menuRow.dispatch('contextmenu', {preventDefault() {}});
assert.equal(byClass(menuRow, 'history-actions')[0].open, true, 'right-click opens the row menu');
state.chats = [...groupedChats, {id: 'secret', title: 'Incognito', ephemeral: true, last_message: at(0)}];
sandbox.test.history(state.chats);
assert.ok(walk(rowFor('Incognito')).some(node => node.className === 'icon i-eye-off'),
          'an incognito row carries its icon');
console.log('Inline rename, row menu and incognito mark passed');

state.chats = [];
console.log('Sidebar pin and unpin through the chat settings PATCH passed');

// The activity center sees replies that run outside this window, offers Stop,
// and keeps a short recently-finished list (#191).
state.activity.clear(); state.finishedActivity = []; state.activityStarted = {};
state.chats = [];
sandbox.test.noteChatState('background-bot', 'working', 'Bot reply', false, 'bot');
sandbox.test.noteChatState('background-1', 'working', 'Background reply', false, 'chat');
sandbox.test.renderActivity();
assert.equal($('activity').hidden, false, 'a running reply shows the indicator');
assert.equal($('activity').dataset.active, 'true');
assert.equal($('activity-count').textContent, '1');
assert.equal($('activity').getAttribute('aria-label'), 'Activity: 1 running');
let activityTick;
const originalSetInterval = sandbox.setInterval;
sandbox.setInterval = callback => { activityTick = callback; return 1; };
sandbox.clearInterval = () => { activityTick = undefined; };
sandbox.test.activityPanel(true);
assert.equal($('activity-panel').hidden, false);
assert.equal($('activity').getAttribute('aria-expanded'), 'true');
assert.ok($('activity-panel').textContent.includes('Background reply'));
assert.ok($('activity-panel').textContent.includes('Working'));
const activityStop = buttons($('activity-panel')).find(button => button.textContent === 'Stop');
assert.ok(activityStop, 'a running reply can be stopped from the panel');
activityStop.focus();
activityTick();
assert.equal(buttons($('activity-panel')).find(button => button.textContent === 'Stop'), activityStop,
             'the elapsed clock updates without replacing the focused Stop button');
activityStop.onclick();
await tick(); await tick();
assert.ok(requests.slice(-3).some(row => row.path === '/chats/background-1/stop'), 'Stop reaches the server');
sandbox.test.noteChatState('background-1', 'working', 'Background reply', false, 'chat');
sandbox.test.renderActivity();
sandbox.test.activityPanel(true);
// An approval that waits is said in words, because it needs the person.
sandbox.test.noteChatState('background-2', 'blocked-on-approval', 'Needs a decision', false, 'chat');
sandbox.test.renderActivity();
assert.equal($('activity-count').textContent, '2');
assert.ok($('activity-panel').textContent.includes('Needs your answer'));
// A finished reply leaves the count but stays visible for a while.
sandbox.test.noteChatState('background-1', 'done');
sandbox.test.renderActivity();
assert.equal($('activity-count').textContent, '1');
assert.equal($('activity').dataset.active, 'true');
sandbox.test.noteChatState('background-2', 'done');
sandbox.test.renderActivity();
assert.equal($('activity-count').hidden, true);
assert.equal($('activity').dataset.active, 'false');
assert.equal($('activity').hidden, false, 'recent results keep the entry reachable');
assert.ok($('activity-panel').textContent.includes('Recently finished'));
sandbox.test.activityPanel(false);
assert.equal($('activity-panel').hidden, true);
for (const row of state.finishedActivity) row.at -= 121000;
assert.equal(typeof activityTick, 'function', 'recent items expire even with the panel closed');
activityTick();
assert.equal($('activity').hidden, true, 'nothing running and nothing recent hides it again');
sandbox.test.noteChatState('incognito-demo', 'working', 'Private title', true, 'chat');
sandbox.test.activityPanel(true);
assert.ok($('activity-panel').textContent.includes('Incognito'));
assert.ok(!$('activity-panel').textContent.includes('Private title'));
sandbox.test.noteChatState('incognito-demo', 'done');
sandbox.test.renderActivity();
assert.equal($('activity').hidden, true, 'a finished incognito reply does not linger');
sandbox.setInterval = originalSetInterval;
delete sandbox.clearInterval;
console.log('Activity center for background replies and waiting approvals passed');
// The first list shows a still skeleton with one polite status line; an empty
// list offers the action that fills it, and stale bones never survive a
// failed connection (#199).
state.chats = [];
sandbox.test.loadingChats();
const bones = $('chat-list');
assert.equal(bones.getAttribute('aria-busy'), 'true');
assert.equal(byClass(bones, 'history-skeleton-row').length, 4);
assert.ok(walk(bones).some(node => node.className === 'sr-only' && node.textContent.includes('Loading conversations')));
assert.ok(byClass(bones, 'history-skeleton')[0].getAttribute('aria-hidden') === 'true',
          'bones are decoration, not content');
sandbox.test.history([]);
assert.ok(!bones.getAttribute('aria-busy'), 'the first answer ends the busy state');
const emptyState = byClass(bones, 'history-empty')[0];
assert.ok(emptyState.textContent.includes('No chats yet.'));
const startButton = buttons(emptyState).find(button => button.textContent === 'Start a chat');
assert.ok(startButton, 'an empty list names the action that fills it');
const beforeFocus = spaceFocused;
startButton.onclick();
assert.equal(spaceFocused, beforeFocus + 1, 'the action puts the cursor in the composer');
sandbox.test.loadingChats();
sandbox.test.disconnected('offline');
assert.equal(byClass(bones, 'history-skeleton-row').length, 0, 'a failed start clears the bones');
assert.ok(!bones.getAttribute('aria-busy'));
state.connected = true;
console.log('Chat-list skeleton and empty action passed');

// The hairline follows the selected chat and clears when the next chat has
// only an icon. An older cached appearance helper must not break opening chats.
const topbar = new Element();
sandbox.document.querySelector = selector => selector === '.topbar' ? topbar : null;
sandbox.window.KovaChatAppearance = {};
sandbox.test.setChat({id: 'demo', colour: 'accent'});
vm.runInNewContext(readFileSync(new URL('../src/kova/web_assets/chat-appearance.js', import.meta.url), 'utf8'), sandbox);
sandbox.test.setChat({id: 'demo', colour: 'accent'});
assert.equal(topbar.dataset.chatColour, 'accent');
sandbox.test.setChat({id: 'other', icon: 'moon'});
assert.equal(topbar.dataset.chatColour, undefined);
delete sandbox.window.KovaChatAppearance;
delete sandbox.document.querySelector;

// Incognito starts from the + menu on the start screen; inside a chat the item steps aside.
await sandbox.test.newChat(); controls();
assert.equal($('new-incognito').hidden, false, 'the start screen offers an incognito chat');
assert.equal($('chat-menu').hidden, true, 'no chat actions before a chat exists');
await sandbox.test.newIncognito();
assert.equal($('new-incognito').hidden, true, 'an open chat does not offer it again');
assert.equal($('chat-menu').hidden, false, 'an open chat has its actions menu');
assert.equal(requests.filter(r => r.path === '/chats' && r.body).at(-1).body.ephemeral, true);
assert.equal(state.chat.ephemeral, true);
assert.equal($('incognito-note').hidden, false);
assert.equal($('chat-title').textContent, 'Incognito');
assert.equal($('attach').disabled, true);
assert.equal($('mode').disabled, true);
const beforeUpload = uploads.length;
await sandbox.test.attachFiles([new File(['private'], 'private.txt', {type: 'text/plain'})]);
assert.equal(uploads.length, beforeUpload, 'incognito must not upload or stage a file');
await assert.rejects(sandbox.test.dispatchCommand({name: 'fork', args: ''}), /Incognito/);
$('prompt').value = 'incognito-draft-canary';
const closedId = state.chat.id;
const beforeClose = requests.length;
sandbox.window.listeners.pagehide();
assert.equal(requests[beforeClose].path, `/chats/${closedId}`);
await sandbox.test.newChat();
assert.equal(state.chat, null);
assert.equal($('prompt').value, '', 'an unsent incognito draft must not enter a saved chat');
assert.equal($('incognito-note').hidden, true);
assert.ok(requests.slice(beforeClose).filter(r => r.path === `/chats/${closedId}`).length >= 2);
console.log('Incognito entry, marking, upload prevention, fork refusal and cleanup passed');

// An unsent message belongs to its chat and comes back when it is reopened;
// incognito text never reaches browser storage (#197).
state.busy = false; state.chat = null;
const draftChat = {id: 'draft-a', title: 'Draft A', mode: 'work', permission: 'manual', messages: []};
const draftOther = {id: 'draft-b', title: 'Draft B', mode: 'work', permission: 'manual', messages: []};
setChat(draftChat);
$('prompt').value = 'keep this until I return';
setChat(draftOther);
assert.equal($('prompt').value, '', 'another chat starts on its own draft');
$('prompt').value = 'second draft';
setChat(draftChat);
assert.equal($('prompt').value, 'keep this until I return', 'the first draft comes back');
setChat(draftOther);
assert.equal($('prompt').value, 'second draft');
setChat({id: 'incognito-draft', ephemeral: true, title: 'Incognito', mode: 'chat', web: false, messages: []});
$('prompt').value = 'private draft';
setChat(null);
assert.equal(sandbox.KovaDrafts.read({id: 'incognito-draft', ephemeral: true}), '',
             'an incognito draft is never stored');
setChat(draftChat);
assert.equal($('prompt').value, 'keep this until I return', 'other drafts survive the excursion');
$('prompt').value = '/new';
$('prompt').listeners.input();
await sandbox.test.send({preventDefault() {}});
assert.equal(sandbox.KovaDrafts.read(draftChat), '', 'a submitted slash command does not become a draft on navigation');
setChat(null); $('prompt').value = '';
console.log('Per-chat drafts and the incognito exclusion passed');

// Sending a message: earlier checks only sent while busy (the queue path) or a
// slash command, so a broken sendText went unnoticed. Errors inside it become a
// toast, so this asserts the request itself went out.
{
  state.connected = true; state.busy = false; state.chat = {id: 'send-chat', model: 'text-model'};
  sandbox.test.pendingAttachments.splice(0);
  $('prompt').value = 'hello there';
  const before = requests.length;
  await sandbox.test.send({preventDefault() {}});
  const sent = requests.slice(before).filter(r => r.path === '/chats/send-chat/messages');
  assert.equal(sent.length, 1, 'a typed message reaches the server');
  assert.equal(sent[0].body.text, 'hello there');
  assert.equal(sent[0].body.model, 'text-model', 'the saved chat overrides the new-chat default');
  assert.equal('queued' in sent[0].body, false);
  assert.equal(state.busy, false, 'the turn finished cleanly');

  state.chat = {id: 'send-chat'};
  $('prompt').value = 'try this again';
  $('prompt').listeners.input();
  sandbox.fetch = async (path, options) => path === '/chats/send-chat/messages'
    ? {ok: false, status: 409, json: async () => ({detail: 'Try again'})}
    : oldFetch(path, options);
  await sandbox.test.send({preventDefault() {}});
  assert.equal($('prompt').value, 'try this again', 'a rejected send restores the unsent text');
  assert.equal(sandbox.KovaDrafts.read({id: 'send-chat'}), 'try this again');
  sandbox.fetch = oldFetch;

  // A message a paired phone queued is sent exactly as queued, bound to its row,
  // without this window's pending attachments or command parsing.
  state.chat = {id: 'send-chat'};
  $('prompt').value = 'still writing';
  $('prompt').listeners.input();
  sandbox.test.pendingAttachments.push({id: 'local-file', chat_id: 'send-chat', name: 'mine.txt', size: 1, pages: null});
  nextQueued.push({id: 41, text: '/model other', remote: true});
  const beforeQueued = requests.length;
  await sandbox.test.runNextQueued();
  const queued = requests.slice(beforeQueued).filter(r => r.path === '/chats/send-chat/messages');
  assert.equal(queued.length, 1, 'a remote queued row is sent, not dispatched as a slash command');
  assert.deepEqual([queued[0].body.text, queued[0].body.queued, queued[0].body.attachments], ['/model other', 41, []]);
  assert.equal(sandbox.test.pendingAttachments.length, 1, 'local attachments stay for the user');
  assert.equal($('prompt').value, 'still writing', 'processing the queue does not take over the composer');
  assert.equal(sandbox.KovaDrafts.read({id: 'send-chat'}), 'still writing');
  sandbox.test.pendingAttachments.splice(0);
  console.log('Sending a message and a phone-queued message passed');
}

// Hunk counters distinguish source lines beginning +++/--- from file headers.
const diffComponent = vm.runInNewContext('KovaDiff', sandbox);
const numbered = diffComponent.rows('--- a/f\n+++ b/f\n@@ -5,2 +8,2 @@\n---old\n+++new\n same');
assert.equal(numbered[3].kind, 'del');
assert.equal(numbered[3].old, 5);
assert.equal(numbered[4].kind, 'add');
assert.equal(numbered[4].next, 8);
assert.equal(numbered[5].old, 6);
assert.equal(numbered[5].next, 9);
const unsafe = '<img src=x onerror=alert(1)>';
const renderedDiff = diffComponent.file({path: unsafe, status: 'added', diff: '@@ -0,0 +1 @@\n+' + unsafe});
assert.equal(renderedDiff.tagName, 'details');
assert.ok(renderedDiff.textContent.includes(unsafe));
assert.equal(renderedDiff.children[1].children[1].children[2].tagName, 'code');
const reviewedFiles = [];
sandbox.KovaDiffPanel = {open: options => reviewedFiles.push(options)};
sandbox.window.KovaPanel = {open() {}};
state.chat = {id: 'review-chat'};
const fileToolBody = new Element(), fileToolView = turnView(fileToolBody);
fileToolView.accept({type: 'tool_call', name: 'write_file', args: {path: 'demo.txt'}});
fileToolView.accept({type: 'tool_result', name: 'write_file', ok: true, output: 'Written', file_change: {path: 'demo.txt', status: 'added', diff: '@@ -0,0 +1 @@\n+hello'}});
assert.equal(byClass(fileToolBody, 'file-diff-file').length, 1);
assert.ok(fileToolBody.textContent.includes('+hello'));
const inlineDiff = byClass(fileToolBody, 'file-diff-file')[0];
assert.equal(buttons(inlineDiff).length, 0, 'a live preview is not a saved checkpoint');
fileToolView.accept({type: 'review', checkpoint_id: 12, files: [{path: 'demo.txt', status: 'added'}]});
const [inlineReview] = buttons(inlineDiff);
state.chat = {id: 'different-chat'};
inlineReview.onclick();
await tick();
assert.equal(reviewedFiles.length, 1);
assert.equal(reviewedFiles[0].chatId, 'review-chat');
assert.equal(reviewedFiles[0].checkpointId, 12);
assert.equal(reviewedFiles[0].path, 'demo.txt');
assert.equal(reviewedFiles[0].returnFocus, inlineReview);
delete sandbox.KovaDiffPanel; delete sandbox.window.KovaPanel;


// Project groups are quiet by default, keep a pinned member inside its own
// project, and retain open state through a chat refresh. Search stays flat.
sidebarProjects = [{id: 'demo', name: '<Research>', instructions: 'Cite sources.', cwd: null}];
sidebarChats = [
  {id: 'p', title: 'Pinned project chat', project_id: 'demo', pinned: true, last_message: at(0)},
  {id: 'u', title: 'Ungrouped chat', last_message: at(0)},
];
state.chat = null;
state.connected = true;
state.busy = false;
await sandbox.test.refreshChats();
const shell = $('chat-list');
let group = byClass(shell, 'project-group')[0];
assert.ok(group, 'the sidebar shows a project section');
assert.equal(group.children[0].tagName, 'summary');
assert.equal(group.children[0].textContent, '<Research>');
assert.ok(!group.open, 'a project starts collapsed');
assert.equal(shell.children.indexOf(group) < shell.children.indexOf(rowFor('Ungrouped chat')), true);
assert.equal(byClass(group, 'history-row').length, 1, 'project pin is not promoted above the group');
assert.equal(byClass(shell, 'history-row').length, 2, 'no duplicated chats');
group.open = true;
sandbox.test.history(sidebarChats);
group = byClass(shell, 'project-group')[0];
assert.equal(group.open, true, 'refresh preserves the open project');

$('search').value = 'match';
sandbox.test.history(sidebarChats);
assert.equal(byClass(shell, 'project-group').length, 0);
assert.equal(byClass(shell, 'history-row').length, 2);
$('search').value = '';
sidebarProjects = []; sidebarChats = [];
await sandbox.test.refreshChats();

const projectButton = label => buttons(shell).find(button => button.textContent === label);
const editProject = async (label, values) => {
  projectButton(label).onclick();
  const dialog = walk(sandbox.document.body).filter(node => node.tagName === 'dialog').at(-1);
  assert.ok(dialog, 'project editor opens');
  const fields = walk(dialog).filter(node => ['input', 'textarea'].includes(node.tagName));
  for (const [name, value] of Object.entries(values)) fields.find(field => field.name === name).value = value;
  await walk(dialog).find(node => node.tagName === 'form').onsubmit({preventDefault() {}});
};
await editProject('New project', {name: 'Field notes', instructions: 'Keep a log.', cwd: '/workspace'});
assert.deepEqual(requests.findLast(request => request.path === '/projects' && request.body)?.body,
                 {name: 'Field notes', instructions: 'Keep a log.', cwd: '/workspace'});
group = byClass(shell, 'project-group')[0];
assert.equal(group.children[0].textContent, 'Field notes');
await editProject('Edit project', {name: 'Lab notes', cwd: ''});
assert.deepEqual(requests.findLast(request => request.path === '/projects/research')?.body,
                 {name: 'Lab notes', instructions: 'Keep a log.', cwd: null});
const startProjectChat = projectButton('New chat in project');
const createsBefore = requests.filter(request => request.path === '/chats' && request.body?.project_id).length;
startProjectChat.onclick();
startProjectChat.onclick();
await tick(); await tick();
assert.equal(requests.filter(request => request.path === '/chats' && request.body?.project_id).length, createsBefore + 1);
assert.equal(requests.findLast(request => request.path === '/chats' && request.body)?.body.project_id, 'research');
assert.equal(state.chat?.project_id, 'research');
assert.equal(byClass(byClass(shell, 'project-group')[0], 'history-row').length, 1);
console.log('Project groups, editor and chat creation passed');

// A project's colour, icon and default model, its at-a-glance overview, and
// moving an existing chat into it (#196).
state.models = [{name: 'local', model: 'demo'}, {name: 'unset', model: ''}];
sidebarProjects[0].cwd = '/workspace';
sidebarChats.push({id: 'loose', title: 'Loose chat', last_message: at(0)});
await sandbox.test.refreshChats();
projectButton('Edit project').onclick();
let projectDialog = walk(sandbox.document.body).filter(node => node.tagName === 'dialog').at(-1);
const selects = walk(projectDialog).filter(node => node.tagName === 'select');
const select = name => selects.find(node => node.name === name);
assert.deepEqual(selects.map(node => node.name), ['model', 'colour', 'icon']);
assert.deepEqual(select('model').options.map(option => option.value), ['', 'local'],
                 'only configured models are offered as a default');
assert.equal(select('colour').options.length, 9);
select('model').value = 'local'; select('colour').value = 'info'; select('icon').value = 'brain';
await walk(projectDialog).find(node => node.tagName === 'form').onsubmit({preventDefault() {}});
assert.deepEqual(requests.findLast(request => request.path === '/projects/research')?.body,
                 {name: 'Lab notes', instructions: 'Keep a log.', cwd: '/workspace',
                  colour: 'info', icon: 'brain', model: 'local'});
group = byClass(shell, 'project-group')[0];
const projectSummary = group.children[0];
assert.equal(projectSummary.dataset.chatColour, 'info');
assert.equal(byClass(projectSummary, 'i-brain').length, 1);
assert.equal(projectSummary.textContent, 'Lab notes');
assert.deepEqual(byClass(group, 'project-fact').map(node => node.textContent),
                 ['Folder/workspace', 'Modellocal', 'InstructionsKeep a log.']);
// Pinned files are references in the overview and one path per line in the
// editor; the dialog never reads a file or offers one.
sidebarProjects[0].files = ['notes/a.md', 'src/b.py'];
sandbox.test.history(sidebarChats);
group = byClass(shell, 'project-group')[0];
assert.equal(byClass(group, 'project-fact').at(-2).textContent, 'Filesnotes/a.md, src/b.py');
projectButton('Edit project').onclick();
projectDialog = walk(sandbox.document.body).filter(node => node.tagName === 'dialog').at(-1);
const pinnedField = walk(projectDialog).find(node => node.tagName === 'textarea' && node.name === 'files');
assert.equal(pinnedField.value, 'notes/a.md\nsrc/b.py');
pinnedField.value = 'notes/c.md\n\n';
await walk(projectDialog).find(node => node.tagName === 'form').onsubmit({preventDefault() {}});
assert.deepEqual(requests.findLast(request => request.path === '/projects/research')?.body.files,
                 ['notes/c.md']);
// Saving without touching the look sends no colour, icon or model.
projectButton('Edit project').onclick();
projectDialog = walk(sandbox.document.body).filter(node => node.tagName === 'dialog').at(-1);
await walk(projectDialog).find(node => node.tagName === 'form').onsubmit({preventDefault() {}});
assert.deepEqual(Object.keys(requests.findLast(request => request.path === '/projects/research').body),
                 ['name', 'instructions', 'cwd']);

const looseRow = rowFor('Loose chat');
const moveAction = buttons(looseRow).find(node => node.textContent === 'Move to project');
assert.ok(moveAction, 'saved chats offer a move once a project exists');
moveAction.onclick();
await tick();
const moveDialog = walk(sandbox.document.body).filter(node => node.tagName === 'dialog').at(-1);
const radios = walk(moveDialog).filter(node => node.tagName === 'input' && node.type === 'radio');
assert.deepEqual(radios.map(node => node.value), ['', 'research']);
assert.equal(radios[0].checked, true, 'an ungrouped chat starts on "No project"');
radios[0].checked = false; radios[1].checked = true;
await walk(moveDialog).find(node => node.tagName === 'form').onsubmit({preventDefault() {}});
assert.deepEqual(requests.findLast(request => request.path === '/chats/loose')?.body, {project_id: 'research'});
console.log('Project look, overview and chat moves passed');

// The marketplace is a separate entry from the installed-extension manager.
// Its filters operate across all catalog kinds without changing the install
// preview/confirmation path.
const marketplace = $('open-marketplace');
assert.equal(typeof marketplace.onclick, 'function');
marketplace.onclick();
await tick(); await tick(); await tick();
const extensionDialog = walk(sandbox.document.body).find(node =>
  node.tagName === 'dialog' && node.getAttribute('aria-label') === 'Plugin marketplace');
assert.ok(extensionDialog, 'the dedicated marketplace dialog opens');
assert.ok(extensionDialog.textContent.includes('image-tools'));
assert.ok(extensionDialog.textContent.includes('explain-error'));
assert.ok(extensionDialog.textContent.includes('tutor'));
assert.ok(extensionDialog.textContent.includes('weekly-review'));
assert.ok(extensionDialog.textContent.includes('Image generation'), 'cards show the marketplace category');
assert.ok(extensionDialog.textContent.includes('Depends on configuration'), 'cards disclose configurable deployment');
assert.ok(extensionDialog.textContent.includes('ComfyUI image backend'), 'entry details expose declared capabilities');
assert.ok(extensionDialog.textContent.includes('ComfyUI API proxy'), 'entry details expose dependencies');
assert.ok(extensionDialog.textContent.includes('http://127.0.0.1:8188'), 'entry details expose network destinations');
assert.ok(extensionDialog.textContent.includes('Prompts and images stay on the configured local server.'), 'entry details disclose data handling');
assert.ok(extensionDialog.textContent.includes('MIT'), 'entry details expose the license');
assert.ok(extensionDialog.textContent.includes('Initial release.'), 'entry details expose the changelog');
assert.ok(extensionDialog.textContent.includes('https://example.test/image-tools'), 'entry details expose the repository');
assert.ok(extensionDialog.textContent.includes('https://homepage.example.test'), 'entry details expose the homepage');
assert.ok(extensionDialog.textContent.includes('0.5.0'), 'entry details expose minimum Kova compatibility');
assert.ok(extensionDialog.textContent.includes('1.x'), 'entry details expose maximum Kova compatibility');
const detailSummaries = walk(extensionDialog).filter(node => node.tagName === 'summary' && node.textContent === 'Full details');
assert.ok(detailSummaries.length >= 1, 'catalog entries have an accessible native details view');
const marketplaceSearch = walk(extensionDialog).find(node => node.tagName === 'input' && node.getAttribute('aria-label') === 'Search the marketplace');
marketplaceSearch.value = 'ComfyUI image backend'; marketplaceSearch.oninput();
assert.ok(extensionDialog.textContent.includes('image-tools'), 'search includes declared capabilities');
assert.ok(!extensionDialog.textContent.includes('explain-error'), 'capability search filters unrelated entries');
marketplaceSearch.value = 'image-generation'; marketplaceSearch.oninput();
assert.ok(extensionDialog.textContent.includes('image-tools'), 'search includes the declared marketplace category');
marketplaceSearch.value = ''; marketplaceSearch.oninput();
const categoryFilter = walk(extensionDialog).find(node => node.tagName === 'select' && node.getAttribute('aria-label') === 'Filter marketplace by category');
assert.ok(categoryFilter, 'the marketplace exposes category filtering');
assert.ok(!categoryFilter.options.some(option => option.value === 'image-editing'), 'empty catalog categories are not shown');
assert.ok(categoryFilter.options.some(option => option.value === 'uncategorized'), 'legacy entries remain discoverable as uncategorized');
categoryFilter.value = 'image-generation'; categoryFilter.onchange();
assert.ok(extensionDialog.textContent.includes('image-tools'));
assert.ok(!extensionDialog.textContent.includes('clipboard'), 'image category hides unrelated extensions');
categoryFilter.value = 'tools-integrations'; categoryFilter.onchange();
assert.ok(extensionDialog.textContent.includes('clipboard'), 'tools category finds local integrations');
assert.ok(extensionDialog.textContent.includes('Local'), 'local deployment is disclosed');
assert.ok(!extensionDialog.textContent.includes('image-tools'));
categoryFilter.value = 'uncategorized'; categoryFilter.onchange();
assert.ok(extensionDialog.textContent.includes('explain-error'), 'legacy entries remain filterable');
assert.ok(!extensionDialog.textContent.includes('clipboard'));
categoryFilter.value = 'all'; categoryFilter.onchange();
const sort = walk(extensionDialog).find(node => node.tagName === 'select' && node.getAttribute('aria-label') === 'Sort marketplace');
assert.ok(sort, 'the marketplace exposes sorting');
sort.value = 'name-asc'; sort.onchange();
const sortedText = extensionDialog.textContent;
assert.ok(sortedText.indexOf('Featured') < sortedText.indexOf('image-tools'), 'featured entries are grouped first');
assert.ok(sortedText.indexOf('image-tools') < sortedText.indexOf('Recently added'), 'featured entries precede recently added');
assert.ok(sortedText.indexOf('Recently added') < sortedText.indexOf('tutor'), 'recent entries are grouped second');
assert.ok(sortedText.indexOf('tutor') < sortedText.indexOf('explain-error'), 'recent entries precede Explore');
assert.ok(sortedText.indexOf('explain-error') < sortedText.indexOf('weekly-review'), 'A–Z sorts entries within Explore');
sort.value = 'default'; sort.onchange();
const categoryButtons = buttons(extensionDialog);
const skillsFilter = categoryButtons.find(button => button.textContent === 'Skills');
skillsFilter.onclick();
assert.ok(extensionDialog.textContent.includes('explain-error'));
assert.ok(!extensionDialog.textContent.includes('image-tools'), 'the Skills filter hides plugins');
assert.equal(skillsFilter.getAttribute('aria-pressed'), 'true');
const pluginsFilter = categoryButtons.find(button => button.textContent === 'Plugins');
pluginsFilter.onclick();
assert.ok(extensionDialog.textContent.includes('image-tools'));
assert.ok(!extensionDialog.textContent.includes('explain-error'), 'the Plugins filter hides skills');
const installedTab = categoryButtons.find(button => button.textContent === 'Installed');
categoryFilter.value = 'image-generation';
installedTab.onclick();
assert.ok(extensionDialog.textContent.includes('notes'), 'Installed remains a separate manager');
assert.equal(walk(extensionDialog).find(node => node.className === 'segmented ext-filters').hidden, true);
console.log('Marketplace discovery, type filters and installed separation passed');
