/* Tool transcripts are untrusted text. Keep their DOM separate from Markdown.

   One turn's consecutive tool calls fold into one row: "Ran 4 tools · 3.2s" with
   a status mark (running / ok / failed). The row opens by itself while the turn
   runs and folds once it finishes, unless the reader opened it first (#186).
   Each call is a row with its name, a short argument summary, its duration and
   its own disclosure for the arguments and output; long output stays clipped
   behind "Show all". Failed calls are repeated above the fold, so a failure is
   never hidden by a collapsed group. */
const KovaToolCards = (() => {
  const LIMIT = 6000;
  const STATUS = {
    running: 'Running',
    ok: 'Done',
    failed: 'Failed',
    unknown: 'Recorded',
  };
  let nextId = 0;
  function node(tag, cls, text) {
    const result = document.createElement(tag);
    result.className = cls;
    if (text !== undefined) result.textContent = text;
    return result;
  }
  function markClass(status) {
    if (status === 'ok') return 'icon i-check tool-card-mark ok';
    if (status === 'failed') return 'icon i-triangle-alert tool-card-mark failed';
    if (status === 'running') return 'tool-card-mark running';
    return 'tool-card-mark unknown';
  }
  function paintMark(mark, status) {
    mark.className = markClass(status);
  }
  function titleCase(name) {
    const words = String(name || 'tool').replaceAll('_', ' ');
    return words.charAt(0).toUpperCase() + words.slice(1);
  }
  function lineCount(text) { return text ? text.split('\n').length : 0; }
  function duration(ms) {
    if (ms == null) return 'timing unavailable';
    const seconds = Math.max(0, ms) / 1000;
    if (seconds < 60) return `${seconds.toFixed(1)}s`;
    const whole = Math.round(seconds);
    return `${Math.floor(whole / 60)}m ${String(whole % 60).padStart(2, '0')}s`;
  }
  function create({now = () => performance.now(), saved = false} = {}) {
    const uid = `tool-card-${++nextId}`;
    const card = node('div', 'tool-card');
    card.setAttribute('role', 'group');
    card.setAttribute('aria-label', 'Tool calls');
    const summary = node('button', 'tool-card-summary');
    summary.type = 'button';
    summary.setAttribute('aria-expanded', 'false');
    summary.setAttribute('aria-controls', `${uid}-rows`);
    const summaryMark = node('span', markClass(saved ? 'unknown' : 'running'));
    summaryMark.setAttribute('aria-hidden', 'true');
    const summaryText = node('span', 'tool-card-summary-text', 'Tool calls');
    const summaryChevron = node('span', 'icon i-chevron-right tool-card-chevron');
    summaryChevron.setAttribute('aria-hidden', 'true');
    summary.append(summaryMark, summaryText, summaryChevron);
    const rows = node('div', 'tool-card-rows');
    rows.setAttribute('id', `${uid}-rows`);
    rows.hidden = true;
    const failures = node('div', 'tool-card-failures');
    const announcement = node('span', 'sr-only');
    announcement.setAttribute('role', 'status');
    card.append(summary, rows, failures, announcement);

    const tools = [];
    let expanded = false, touched = false;

    function show(open, byUser = false) {
      if (byUser) touched = true;
      expanded = open;
      rows.hidden = !open;
      summary.setAttribute('aria-expanded', String(open));
      card.classList.toggle('open', open);
    }
    summary.onclick = () => show(!expanded, true);

    function groupStatus() {
      if (tools.length && tools.every(tool => tool.status === 'draft')) return 'draft';
      if (tools.some(tool => tool.status === 'running' || tool.status === 'draft')) return 'running';
      if (tools.some(tool => tool.status === 'failed')) return 'failed';
      return tools.every(tool => tool.status === 'ok') ? 'ok' : 'unknown';
    }
    function announce(text) {
      if (announcement.textContent !== text) announcement.textContent = text;
    }
    function refresh() {
      if (!tools.length) return;
      const status = groupStatus();
      const failed = tools.filter(tool => tool.status === 'failed').length;
      const elapsed = saved ? null : tools.reduce((total, tool) => total + (tool.end ?? now()) - tool.start, 0);
      const count = `${tools.length} tool${tools.length === 1 ? '' : 's'}`;
      const verb = status === 'draft' ? 'Preparing' : status === 'running' ? 'Running' : 'Ran';
      paintMark(summaryMark, status);
      summaryText.textContent = `${verb} ${count} · ${duration(elapsed)}${failed ? ` · ${failed} failed` : ''}`;
    }
    function add(event) {
      const index = tools.length;
      const step = node('div', 'tool-card-step');
      const title = node('button', 'tool-card-title');
      title.type = 'button';
      title.setAttribute('aria-expanded', 'false');
      title.setAttribute('aria-controls', `${uid}-step-${index}`);
      const mark = node('span', markClass(saved ? 'unknown' : 'running'));
      mark.setAttribute('aria-hidden', 'true');
      const label = node('span', 'tool-card-name', event.label || titleCase(event.name));
      const status = node('span', 'tool-card-status sr-only', saved ? 'Recorded' : 'Running');
      const time = node('span', 'tool-card-time', saved ? duration(null) : '…');
      const chevron = node('span', 'icon i-chevron-right tool-card-chevron');
      chevron.setAttribute('aria-hidden', 'true');
      title.append(mark, label);
      const hintNode = event.hint ? node('span', 'tool-card-hint', event.hint) : null;
      if (hintNode) title.append(hintNode);
      const draftLabel = event.preview ? node('span', 'tool-card-draft-label', 'Draft · not executed') : null;
      if (draftLabel) title.append(draftLabel);
      title.append(status, time, chevron);

      const body = node('div', 'tool-card-body');
      body.setAttribute('id', `${uid}-step-${index}`);
      body.hidden = true;
      title.onclick = () => {
        const open = body.hidden;
        body.hidden = !open;
        title.setAttribute('aria-expanded', String(open));
        step.classList.toggle('open', open);
      };
      const args = typeof event.args === 'string' ? event.args : JSON.stringify(event.args ?? {}, null, 2);
      const argsNode = args && args !== '{}' && args !== 'null' ? node('pre', 'tool-card-input', args) : null;
      if (argsNode) body.append(argsNode);

      step.append(title, body);
      step.classList.toggle('draft', !!event.preview);
      const tool = {name: event.name, id: event.id, index: event.index, start: now(), end: null,
                    status: saved ? 'unknown' : event.preview ? 'draft' : 'running', body, title, label, hintNode,
                    statusNode: status, time, step, mark, argsNode, draftLabel};
      tools.push(tool); rows.append(step);
      if (!saved && !touched) show(true);
      refresh();
      return tool;
    }
    function preview(event) {
      const key = event.id || null;
      let tool = tools.find(item => item.status === 'draft' &&
        (key && item.id === key || Number.isInteger(event.index) && item.index === event.index));
      if (!tool) return add({...event, args: event.arguments || '', preview: true,
                             hint: 'Receiving arguments…'});
      tool.name = event.name || tool.name;
      tool.id = event.id || tool.id;
      tool.index = event.index;
      tool.label.textContent = event.label || titleCase(tool.name);
      if (tool.argsNode) tool.argsNode.textContent = event.arguments || '';
      else if (event.arguments) {
        tool.argsNode = node('pre', 'tool-card-input', event.arguments);
        tool.body.append(tool.argsNode);
      }
      refresh();
      return tool;
    }
    function complete(event) {
      const tool = tools.find(item => item.status === 'draft' &&
        (event.id && item.id === event.id || Number.isInteger(event.index) && item.index === event.index));
      if (!tool) return add(event);
      tool.name = event.name || tool.name;
      tool.id = event.id || tool.id;
      tool.label.textContent = event.label || titleCase(tool.name);
      const args = typeof event.args === 'string' ? event.args : JSON.stringify(event.args ?? {}, null, 2);
      if (tool.argsNode) tool.argsNode.textContent = args;
      else if (args && args !== '{}' && args !== 'null') {
        tool.argsNode = node('pre', 'tool-card-input', args);
        tool.body.append(tool.argsNode);
      }
      if (event.hint) {
        if (tool.hintNode) tool.hintNode.textContent = event.hint;
        else {
          tool.hintNode = node('span', 'tool-card-hint', event.hint);
          tool.title.insertBefore(tool.hintNode, tool.statusNode);
        }
      } else {
        // A preview-only hint must not leave an empty flex item after completion.
        tool.hintNode?.remove();
        tool.hintNode = null;
      }
      tool.draftLabel?.remove();
      tool.draftLabel = null;
      tool.step.classList.toggle('draft', false);
      tool.status = 'running';
      tool.statusNode.textContent = STATUS.running;
      refresh();
      return tool;
    }
    function addOutput(body, text, name) {
      const pre = node('pre', 'tool-card-output', text.slice(0, LIMIT));
      body.append(pre);
      if (text.length <= LIMIT) return;
      const more = node('div', 'tool-card-more');
      const all = node('button', 'tool-card-all');
      all.type = 'button';
      all.setAttribute('aria-expanded', 'false');
      const paintAll = open => {
        const lines = lineCount(text);
        all.textContent = open ? 'Show less' : `Show all (${lines} line${lines === 1 ? '' : 's'})`;
        all.setAttribute('aria-expanded', String(open));
      };
      paintAll(false);
      let open = false;
      all.onclick = () => {
        open = !open;
        pre.textContent = open ? text : text.slice(0, LIMIT);
        paintAll(open);
      };
      more.append(all);
      // The whole output can also be read beside the conversation (panes.js, #182).
      const panel = globalThis.KovaPanel;
      if (panel?.open) {
        const side = node('button', 'tool-card-all', 'Open in panel');
        side.type = 'button';
        side.setAttribute('aria-label', `Open the output of ${name || 'this tool'} in the side panel`);
        side.onclick = () => panel.open({title: `${name || 'Tool'} output`, node: node('pre', 'side-panel-output', text), returnFocus: side});
        more.append(side);
      }
      body.append(more);
    }
    function output(event) {
      const tool = tools.find(item => item.end === null && event.id && item.id === event.id);
      if (!tool || typeof event.chunk !== 'string') return;
      const stream = event.stream === 'stderr' ? 'stderr' : 'stdout';
      if (!tool.streamNodes) {
        tool.streamNodes = new Map();
        tool.streamText = {stdout: '', stderr: ''};
        tool.streamTotal = 0;
        tool.streamed = true;
      }
      let entry = tool.streamNodes.get(stream);
      if (!entry) {
        const container = node('div', 'tool-card-stream');
        const label = node('span', 'tool-card-stream-label', stream);
        const outputNode = node('pre', 'tool-card-output');
        container.append(label, outputNode);
        tool.body.append(container);
        entry = {container, outputNode};
        tool.streamNodes.set(stream, entry);
      }
      const room = Math.max(0, LIMIT - tool.streamTotal);
      const visible = event.chunk.slice(0, room);
      tool.streamText[stream] += visible;
      tool.streamTotal += visible.length;
      entry.outputNode.textContent = tool.streamText[stream];
    }
    function fileEvent(event) {
      const tool = tools.find(item => event.id && item.id === event.id);
      if (!tool) return;
      if (!tool.fileState) {
        tool.fileState = node('span', 'tool-card-file-state');
        tool.title.append(tool.fileState);
      }
      const path = String(event.path || 'file');
      if (event.phase === 'staged' && typeof event.diff === 'string') {
        tool.filePreview = node('pre', 'tool-card-file-preview', event.diff);
        tool.filePreviewLabel = node('span', 'tool-card-file-preview-label', 'Preview — not applied');
        const preview = node('div', 'tool-card-file-preview-wrap');
        preview.append(tool.filePreviewLabel, tool.filePreview);
        tool.filePreviewWrap = preview;
        tool.body.append(preview);
      } else if (event.phase === 'applying') {
        tool.fileState.textContent = `Writing ${path}…`;
      } else if (event.phase === 'applied') {
        tool.fileState.textContent = `Saved ${path}`;
        if (tool.filePreviewWrap) {
          // Clear first so both native DOM and lightweight DOM clients remove
          // the preview label/content even if detach handling is deferred.
          tool.filePreviewWrap.textContent = '';
          if (tool.filePreviewWrap.parentNode) tool.filePreviewWrap.remove();
        }
        tool.filePreviewWrap = null;
        tool.filePreview = null;
        tool.filePreviewLabel = null;
        if (event.file_change && !tool.fileDiff) {
          const details = KovaDiff.file(event.file_change);
          tool.fileDiff = {path: event.file_change.path, details};
          tool.body.append(details);
        }
      } else if (event.phase === 'failed') {
        tool.fileState.textContent = `Write failed: ${path}`;
        if (tool.filePreviewLabel) tool.filePreviewLabel.textContent = 'Preview — not applied';
      }
    }
    function result(event) {
      const tool = tools.find(item => item.end === null && (event.id && item.id ? event.id === item.id : (!event.name || item.name === event.name)));
      if (!tool) return;
      tool.end = now(); tool.status = event.ok === false ? 'failed' : event.ok === true ? 'ok' : 'unknown';
      tool.step.classList.toggle('failed', tool.status === 'failed');
      paintMark(tool.mark, tool.status);
      tool.statusNode.textContent = STATUS[tool.status];
      tool.time.textContent = duration(saved ? null : tool.end - tool.start);
      const output = String(event.output ?? event.summary ?? '');
      if (output && tool.streamed) {
        // Replace the live preview with the normal bounded/revealable final output.
        for (const entry of tool.streamNodes?.values() || []) entry.container.remove();
        tool.streamNodes = null;
        addOutput(tool.body, output, tool.name);
      } else if (output) addOutput(tool.body, output, tool.name);
      if (event.file_change && !tool.fileDiff) {
        const details = KovaDiff.file(event.file_change);
        tool.fileDiff = {path: event.file_change.path, details};
        tool.body.append(details);
      }
      if (tool.status === 'failed') {
        failures.append(node('p', 'tool-card-error', `${tool.name}: ${output.slice(0, 300) || 'Tool failed.'}`));
        announce(`${tool.name} failed.`);
      }
      refresh();
    }
    function enableFileReview(paths, openReview) {
      for (const tool of tools) {
        const diff = tool.fileDiff;
        if (!diff || diff.review || !paths.has(diff.path)) continue;
        const review = node('button', 'tool-card-all', 'Review full diff');
        review.type = 'button';
        review.setAttribute('aria-label', `Review full diff for ${diff.path}`);
        review.onclick = () => openReview(diff.path, review);
        diff.details.append(review);
        diff.review = review;
      }
    }
    function finish() {
      if (!tools.length) return;
      for (const tool of tools.filter(item => item.end === null)) {
        tool.end = now(); tool.status = 'failed';
        tool.step.classList.toggle('failed', true);
        paintMark(tool.mark, 'failed');
        tool.statusNode.textContent = 'Interrupted';
        tool.time.textContent = duration(saved ? null : tool.end - tool.start);
        failures.append(node('p', 'tool-card-error', `${tool.name}: Interrupted`));
      }
      refresh();
      if (saved) return;
      announce(summaryText.textContent);
      // A turn that ends folds its tools away, unless the reader opened them.
      if (!touched) show(false);
    }
    return {node: card, add, preview, complete, output, result, fileEvent, enableFileReview, finish};
  }
  return {create, duration};
})();
