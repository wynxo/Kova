import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import vm from 'node:vm';
class Element {
  constructor(tag) {
    this.tagName = tag; this.children = []; this.attrs = {}; this.text = ''; this.hidden = false;
    this.className = '';
    this.classList = {
      toggle: (name, force) => {
        const names = new Set(this.className.split(' ').filter(Boolean));
        const add = force ?? !names.has(name); if (add) names.add(name); else names.delete(name);
        this.className = [...names].join(' ');
      },
      contains: name => this.className.split(' ').includes(name),
    };
  }
  set textContent(value) { this.text = String(value); this.children = []; }
  get textContent() { return this.text + this.children.map(child => child.textContent).join(''); }
  append(...nodes) { for (const node of nodes) { node.parent = this; node.parentNode = this; this.children.push(node); } }
  setAttribute(key, value) { this.attrs[key] = String(value); }
  remove() {
    const parent = this.parentNode || this.parent;
    if (!parent) return;
    const index = parent.children.indexOf(this);
    if (index >= 0) parent.children.splice(index, 1);
    this.parent = null; this.parentNode = null;
  }
}
const byClass = (node, cls) => [node, ...node.children.flatMap(child => byClass(child, cls))]
  .filter(child => child.className.split(' ').includes(cls));
let now = 0, diffs = 0;
const context = {performance: {now: () => now}, document: {createElement: tag => new Element(tag)}, KovaDiff: {file: () => { diffs++; return new Element('div'); }}};
vm.createContext(context);
vm.runInContext(readFileSync(new URL('../src/kova/web_assets/tool-cards.js', import.meta.url), 'utf8') + '\nglobalThis.cards = KovaToolCards;', context);

const group = context.cards.create({now: () => now});
const summary = group.node.children[0];
assert.equal(summary.tagName, 'button', 'the group row is a real button');
assert.equal(summary.attrs['aria-expanded'], 'false', 'a new card is closed until it has something to say');
const first = group.add({name: 'run', args: '<script>bad</script>'});
group.add({name: 'run', args: {command: 'test'}});
assert.equal(summary.attrs['aria-expanded'], 'true', 'it opens by itself while the turn runs');
assert.match(group.node.textContent, /Running 2 tools/);
assert.ok(byClass(summary, 'tool-card-mark')[0].classList.contains('running'), 'a running mark');

now = 1200;
group.result({name: 'run', ok: true, output: '<img onerror=bad>' + 'x'.repeat(7000), file_change: {}});
assert.equal(first.status, 'ok');
assert.equal(first.statusNode.textContent, 'Done', 'the step status is written, not only drawn');
assert.equal(first.time.textContent, '1.2s');
assert.equal(diffs, 1, 'a file change still renders its diff');
const output = byClass(first.body, 'tool-card-output')[0];
assert.equal(output.textContent.length, 6000, 'long output is clipped');
assert.match(first.body.textContent, /Show all \(1 line\)/);
const all = byClass(first.body, 'tool-card-all')[0];
all.onclick();
assert.equal(output.textContent.length, 7017, 'Show all reveals the rest of the output');
assert.equal(all.attrs['aria-expanded'], 'true');
all.onclick();
assert.equal(output.textContent.length, 6000, 'Show less clips it again');
assert.equal(all.attrs['aria-expanded'], 'false');

// One step opens on its own disclosure, with its arguments and result inside.
assert.equal(first.title.attrs['aria-controls'], first.body.attrs.id);
assert.equal(first.body.hidden, true, 'a step starts folded');
first.title.onclick();
assert.equal(first.body.hidden, false);
assert.equal(first.title.attrs['aria-expanded'], 'true');
assert.match(first.body.textContent, /<script>bad<\/script>/);

group.result({name: 'run', ok: false, output: 'Oops'});
assert.equal(group.node.children[2].textContent, 'run: Oops', 'a failed call repeats above the fold');
assert.match(group.node.children[3].textContent, /run failed\./, 'a failure is announced once');
assert.match(group.node.textContent, /Ran 2 tools · 2.4s · 1 failed/);
assert.ok(byClass(summary, 'tool-card-mark')[0].classList.contains('failed'), 'a failure colours the group mark');

const interrupted = group.add({name: 'read'}); group.finish();
assert.equal(interrupted.statusNode.textContent, 'Interrupted');
assert.equal(interrupted.time.textContent, '0.0s');
assert.equal(summary.attrs['aria-expanded'], 'false', 'a finished turn folds the group');
assert.equal(group.node.children[1].hidden, true);
assert.match(group.node.children[2].textContent, /read: Interrupted/, 'failed calls stay visible when folded');
assert.match(group.node.children[3].textContent, /^Ran 3 tools/, 'the finish is announced as one summary');

// A group the reader opened stays open when the turn ends.
const kept = context.cards.create({now: () => now});
const keptSummary = kept.node.children[0];
kept.add({name: 'read', args: {path: 'a.txt'}});
keptSummary.onclick(); keptSummary.onclick();
assert.equal(keptSummary.attrs['aria-expanded'], 'true');
kept.finish();
assert.equal(keptSummary.attrs['aria-expanded'], 'true', 'the reader opened it, so it stays open');

const saved = context.cards.create({saved: true});
saved.add({id: 'a', name: 'read', hint: 'notes.txt'}); saved.result({id: 'a', output: 'history'});
assert.match(saved.node.textContent, /timing unavailable/);
assert.equal(saved.node.children[0].attrs['aria-expanded'], 'false', 'history stays folded');
assert.doesNotMatch(saved.node.textContent, /OK/);
// Incomplete model tool-call arguments are shown as display-only drafts.
{
  const live = context.cards.create({now: () => now});
  const first = live.preview({index: 0, id: '', name: 'run_command', arguments: '{"command":"git '});
  assert.equal(first.status, 'draft');
  assert.ok(first.step.classList.contains('draft'));
  assert.match(first.title.textContent, /Draft · not executed/);
  assert.match(live.node.textContent, /Preparing 1 tool/);
  const updated = live.preview({index: 0, id: 'call_0', name: 'run_command', arguments: '{"command":"git status"'});
  assert.equal(updated, first, 'a late provider id still reconciles by call index');
  assert.equal(first.argsNode.textContent, '{"command":"git status"', 'partial JSON stays incomplete until the provider finishes');
  const complete = live.complete({index: 0, id: 'call_0', name: 'run_command',
    args: {command: 'git status'}, label: 'Run command'});
  assert.equal(complete, first, 'the completed call upgrades its existing draft');
  assert.equal(first.status, 'running');
  assert.equal(first.hintNode, null, 'preview-only hint is removed when completion has no hint');
  assert.ok(!first.step.classList.contains('draft'));
  assert.doesNotMatch(first.title.textContent, /Draft · not executed/);
  assert.equal(first.argsNode.textContent, '{\n  "command": "git status"\n}');
  assert.match(live.node.textContent, /Running 1 tool/);
  live.result({id: 'call_0', ok: true, output: 'On branch main'});
  assert.equal(first.status, 'ok');
  console.log('live tool-call drafts: ok');
}

// stdout and stderr stream separately, then reconcile to the authoritative combined result.
{
  const live = context.cards.create({now: () => now});
  const command = live.add({id: 'cmd-1', name: 'run_command', args: {command: 'echo hello'}});
  live.output({id: 'cmd-1', stream: 'stdout', sequence: 1, chunk: 'hello '});
  live.output({id: 'cmd-1', stream: 'stderr', sequence: 2, chunk: 'warning'});
  live.output({id: 'cmd-1', stream: 'stdout', sequence: 3, chunk: 'world\\n'});
  const streams = byClass(command.body, 'tool-card-stream');
  assert.equal(streams.length, 2, 'stdout and stderr have distinct sections');
  assert.match(command.body.textContent, /stdout/);
  assert.match(command.body.textContent, /stderr/);
  assert.equal(byClass(streams[0], 'tool-card-output')[0].textContent, 'hello world\\n');
  assert.equal(byClass(streams[1], 'tool-card-output')[0].textContent, 'warning');
  live.result({id: 'cmd-1', ok: true, output: 'hello world\\nwarning'});
  assert.equal(byClass(command.body, 'tool-card-stream').length, 0, 'live sections are replaced by the final output control');
  assert.equal(byClass(command.body, 'tool-card-output').length, 1, 'one final combined output remains');
  assert.equal(byClass(command.body, 'tool-card-output')[0].textContent, 'hello world\\nwarning');
  console.log('live stdout/stderr output: ok');
}

// File writes expose lifecycle state and reconcile the completed diff once.
{
  const files = context.cards.create({now: () => now});
  const write = files.add({id: 'write-1', name: 'write_file', args: {path: 'src/demo.py'}});
  files.fileEvent({id: 'write-1', path: 'src/demo.py', phase: 'staged', diff: '--- a/src/demo.py\\n+++ b/src/demo.py\\n+new'});
  assert.match(write.body.textContent, /Preview — not applied/);
  files.fileEvent({id: 'write-1', path: 'src/demo.py', phase: 'applying'});
  assert.ok(write.title.textContent.includes('Writing src/demo.py'));
  const beforeDiffs = diffs;
  const fileChange = {path: 'src/demo.py', status: 'modified',
    diff: '--- a/src/demo.py\\n+++ b/src/demo.py\\n@@ -1 +1 @@\\n-old\\n+new'};
  files.fileEvent({id: 'write-1', path: 'src/demo.py', phase: 'applied', file_change: fileChange});
  assert.ok(write.title.textContent.includes('Saved src/demo.py'));
  assert.doesNotMatch(write.body.textContent, /Preview — not applied/, 'the staged preview is replaced after applying');
  assert.equal(diffs, beforeDiffs + 1, 'the completed lifecycle renders one diff');
  files.result({id: 'write-1', name: 'write_file', ok: true, output: 'saved', file_change: fileChange});
  assert.equal(diffs, beforeDiffs + 1, 'final result must not duplicate lifecycle diff');
  const failed = files.add({id: 'write-2', name: 'edit_file', args: {path: 'bad.py'}});
  files.fileEvent({id: 'write-2', path: 'bad.py', phase: 'failed'});
  assert.match(failed.title.textContent, /Write failed: bad.py/);
}

console.log('tool cards: ok');

// A long output can be opened in the side panel (#182), as text.
{
  const opened = [];
  const panelContext = {performance: {now: () => 0}, document: {createElement: tag => new Element(tag)},
                        KovaDiff: {file: () => new Element('div')}, KovaPanel: {open: options => opened.push(options)}};
  vm.createContext(panelContext);
  vm.runInContext(readFileSync(new URL('../src/kova/web_assets/tool-cards.js', import.meta.url), 'utf8') + '\nglobalThis.cards = KovaToolCards;', panelContext);
  const cards = panelContext.cards.create({now: () => 0});
  const step = cards.add({name: 'shell', args: {}});
  cards.result({name: 'shell', ok: true, output: '<b>' + 'y'.repeat(7000)});
  const [, side] = byClass(step.body, 'tool-card-all');
  assert.equal(side.textContent, 'Open in panel');
  assert.equal(side.attrs['aria-label'], 'Open the output of shell in the side panel');
  side.onclick();
  assert.equal(opened.length, 1);
  assert.equal(opened[0].title, 'shell output');
  assert.equal(opened[0].node.tagName, 'pre');
  assert.equal(opened[0].node.textContent.length, 7003, 'the panel shows all of it, as text');
  assert.equal(opened[0].returnFocus, side);
  const short = cards.add({name: 'shell', args: {}});
  cards.result({name: 'shell', ok: true, output: 'short'});
  assert.equal(byClass(short.body, 'tool-card-all').length, 0, 'short output needs no panel');
  console.log('Tool output opens in the side panel passed');
}

// Live file diffs only offer full review once the saved change set confirms the path.
vm.runInContext(readFileSync(new URL('../src/kova/web_assets/diff.js', import.meta.url), 'utf8'), context);
const changes = context.cards.create();
const diff = ['--- a/file.txt', '+++ b/file.txt', '@@ -1,2 +1,15 @@', ' context', '-old',
  ...Array.from({length: 14}, (_, index) => `+line ${index + 1}`)].join('\n');
const tool = changes.add({name: 'write_file', id: 'write'});
changes.result({id: 'write', ok: true, file_change: {path: 'file.txt', status: 'created', diff}});
assert.equal(byClass(tool.body, 'file-diff-context').length, 1);
assert.equal(byClass(tool.body, 'file-diff-del').length, 1);
assert.equal(byClass(tool.body, 'file-diff-add').length, 11);
assert.match(tool.body.textContent, /\+3 more changed lines/);
assert.equal(byClass(tool.body, 'tool-card-all').length, 0);
const reviewed = [];
const openReview = (path, opener) => reviewed.push([path, opener]);
changes.enableFileReview(new Set(['other.txt']), openReview);
assert.equal(byClass(tool.body, 'tool-card-all').length, 0);
changes.enableFileReview(new Set(['file.txt']), openReview);
const [review] = byClass(tool.body, 'tool-card-all');
assert.equal(review.tagName, 'button');
assert.equal(review.attrs['aria-label'], 'Review full diff for file.txt');
review.onclick();
assert.deepEqual(reviewed, [['file.txt', review]]);
const clipped = vm.runInContext('KovaDiff.file', context)({path: 'file.txt', diff, truncated: true});
assert.match(clipped.textContent, /not all changes are shown/);
assert.doesNotMatch(clipped.textContent, /\+3 more/);
changes.enableFileReview(new Set(['file.txt']), openReview);
assert.equal(byClass(tool.body, 'tool-card-all').length, 1, 'repeated review events do not duplicate controls');
const savedDiff = vm.runInContext('KovaDiff.render', context)({diff});
assert.equal(byClass(savedDiff, 'file-diff-add').length, 14, 'saved change-set previews keep their existing rendering');
