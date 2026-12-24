/* Right-side tool dock: focused tools, one reusable workspace surface per tool. */
(() => {
  'use strict';
  if (document.documentElement.dataset.shell !== 'workbench') return;

  const $ = id => document.getElementById(id);
  const make = (tag, cls, value) => {
    const node = document.createElement(tag);
    if (cls) node.className = cls;
    if (value !== undefined) node.textContent = String(value);
    return node;
  };
  const button = (label, cls, action) => {
    const node = make('button', cls, label);
    node.type = 'button';
    node.addEventListener('click', action);
    return node;
  };
  const icon = name => {
    const node = make('span', 'icon i-' + name);
    node.setAttribute('aria-hidden', 'true');
    return node;
  };
  const notify = message => window.KovaToast?.show?.(message, {severity: 'error', desktop: false});

  async function request(path, options = {}) {
    let response;
    try {
      response = await fetch(path, {credentials: 'same-origin', ...options,
        headers: {'Content-Type': 'application/json', ...(options.headers || {})}});
    } catch (_) {
      throw new Error('Kova is offline. Reconnect to the local server and try again.');
    }
    if (!response.ok) {
      let message = 'Request failed (' + response.status + ').';
      try {
        const payload = await response.json();
        if (typeof payload.detail === 'string') message = payload.detail;
      } catch (_) {}
      if (response.status === 401) message = 'Your Kova session expired. Reload to reconnect.';
      throw new Error(message);
    }
    return response.json();
  }
  const post = (path, body) => request(path, {method: 'POST', body: JSON.stringify(body)});
  const openPanel = (key, title, node, onSelect) => {
    if (!window.KovaPanel?.open) {
      notify('The tool panel is unavailable in this client.');
      return;
    }
    window.KovaPanel.open({key: 'dock:' + key, title, node, onSelect});
  };

  function createBrowser() {
    const root = make('section', 'tool-workspace browser-workspace');
    root.setAttribute('aria-label', 'Browser');
    const heading = make('header', 'tool-workspace-heading');
    const copy = make('div', 'tool-workspace-heading-copy');
    copy.append(make('p', 'tool-workspace-eyebrow', 'Web reader'));
    copy.append(make('h2', 'tool-workspace-title', 'Browser'));
    copy.append(make('p', 'tool-workspace-description',
      'Search queries are sent to DuckDuckGo; Kova fetches pages as readable text.'));
    const privacy = make('span', 'tool-workspace-mode', 'Read only');
    heading.append(copy, privacy);

    const form = make('form', 'browser-toolbar');
    const back = button('Back', 'browser-nav-button', () => move(-1));
    back.setAttribute('aria-label', 'Back');
    const forward = button('Next', 'browser-nav-button', () => move(1));
    forward.setAttribute('aria-label', 'Forward');
    const address = make('input', 'browser-address');
    address.type = 'search';
    address.placeholder = 'Search the web or enter a URL';
    address.autocomplete = 'off';
    address.spellcheck = false;
    address.setAttribute('aria-label', 'Search the web or enter a URL');
    const go = make('button', 'btn primary small', 'Go');
    go.type = 'submit';
    form.append(back, forward, address, go);

    const status = make('p', 'tool-workspace-status',
      'Public web content only · Pages are shown as text.');
    status.setAttribute('role', 'status');
    status.setAttribute('aria-live', 'polite');
    const content = make('div', 'browser-content');
    content.append(make('div', 'browser-empty',
      'Search for something, or paste a public URL above.'));
    root.append(heading, form, status, content);

    const history = [];
    let cursor = -1;
    let busy = false;

    function sync() {
      back.disabled = busy || cursor <= 0;
      forward.disabled = busy || cursor < 0 || cursor >= history.length - 1;
      address.disabled = busy;
      go.disabled = busy;
    }
    function push(entry) {
      history.splice(cursor + 1);
      history.push(entry);
      if (history.length > 30) history.shift();
      cursor = history.length - 1;
      address.value = entry.query || entry.url || '';
      sync();
    }
    function setBusy(value, message) {
      busy = value;
      status.textContent = message;
      sync();
    }
    function showResults(entry) {
      content.replaceChildren();
      const intro = make('div', 'browser-section-heading');
      intro.append(make('h3', '', 'Search results'));
      intro.append(make('span', 'browser-result-count', entry.results.length + ' results'));
      content.append(intro);
      if (!entry.results.length) {
        content.append(make('p', 'browser-empty', 'No results. Try a different search.'));
        return;
      }
      const list = make('div', 'browser-results');
      for (const result of entry.results) {
        if (!result || typeof result.url !== 'string' || typeof result.title !== 'string') continue;
        const row = make('article', 'browser-result');
        const title = button(result.title, 'browser-result-title', () => void visit(result.url));
        const source = make('p', 'browser-result-url', result.url);
        const snippet = make('p', 'browser-result-snippet', result.snippet || '');
        const actions = make('div', 'browser-result-actions');
        actions.append(button('Read here', 'btn quiet small', () => void visit(result.url)));
        row.append(title, source, snippet, actions);
        list.append(row);
      }
      content.append(list);
    }
    function showPage(entry) {
      content.replaceChildren();
      const page = make('article', 'browser-page');
      const top = make('div', 'browser-page-heading');
      const copy = make('div', 'browser-page-heading-copy');
      copy.append(make('p', 'browser-page-source', entry.url));
      copy.append(make('h3', 'browser-page-title', entry.title || entry.url));
      top.append(copy);
      page.append(top);
      page.append(make('p', 'browser-page-note',
        'Readable text extracted by Kova. Scripts, embeds and page code are not executed.'));
      page.append(make('pre', 'browser-page-text',
        entry.text || 'This page did not contain readable text.'));
      content.append(page);
    }
    function restore() {
      const entry = history[cursor];
      if (!entry) {
        content.replaceChildren(make('div', 'browser-empty',
          'Search for something, or paste a public URL above.'));
        address.value = '';
        sync();
        return;
      }
      address.value = entry.query || entry.url || '';
      if (entry.kind === 'search') showResults(entry);
      else showPage(entry);
      status.textContent = entry.kind === 'search'
        ? 'Search results for "' + entry.query + '"'
        : 'Reading ' + (entry.title || entry.url);
      sync();
    }
    async function search(query) {
      const value = String(query || '').trim();
      if (!value || busy) return;
      setBusy(true, 'Searching the public web…');
      try {
        const payload = await post('/browser/search', {query: value});
        push({kind: 'search', query: value, results: Array.isArray(payload.results) ? payload.results : []});
        restore();
      } catch (error) {
        content.replaceChildren(make('p', 'browser-error', error.message || 'Search failed.'));
        setBusy(false, 'Search failed.');
        return;
      }
      setBusy(false, 'Search results for "' + value + '"');
      sync();
    }
    async function visit(rawUrl) {
      const value = String(rawUrl || '').trim();
      if (!value || busy) return;
      const url = /^https?:\/\//i.test(value) ? value : 'https://' + value;
      setBusy(true, 'Loading a safe, text-only page…');
      try {
        const payload = await post('/browser/open', {url});
        push({kind: 'page', url: payload.url || url, title: payload.title || url, text: payload.text || ''});
        restore();
      } catch (error) {
        content.replaceChildren(make('p', 'browser-error', error.message || 'Page could not be opened.'));
        setBusy(false, 'Page could not be opened.');
        return;
      }
      setBusy(false, 'Reading ' + url);
      sync();
    }
    function move(delta) {
      const next = cursor + delta;
      if (busy || next < 0 || next >= history.length) return;
      cursor = next;
      restore();
    }
    form.addEventListener('submit', event => {
      event.preventDefault();
      const value = address.value.trim();
      if (!value) return;
      const looksLikeUrl = /^https?:\/\//i.test(value) || /^www\./i.test(value)
        || /^[a-z0-9.-]+\.[a-z]{2,}(?:[/:?#]|$)/i.test(value);
      if (looksLikeUrl) void visit(value);
      else void search(value);
    });
    return {root, refresh: restore};
  }

  function createFiles() {
    const root = make('section', 'tool-workspace files-workspace');
    root.setAttribute('aria-label', 'Files');
    const heading = make('header', 'tool-workspace-heading');
    const copy = make('div', 'tool-workspace-heading-copy');
    copy.append(make('p', 'tool-workspace-eyebrow', 'Local files'));
    copy.append(make('h2', 'tool-workspace-title', 'Files'));
    copy.append(make('p', 'tool-workspace-description',
      'Find files in your default Kova folder and reference them in a chat.'));
    const refresh = button('Refresh', 'btn quiet small', () => void load());
    heading.append(copy, refresh);
    const search = make('input', 'files-search');
    search.type = 'search';
    search.placeholder = 'Filter files by name';
    search.setAttribute('aria-label', 'Filter files by name');
    const status = make('p', 'tool-workspace-status', 'Files stay in your local Kova folder.');
    status.setAttribute('role', 'status');
    status.setAttribute('aria-live', 'polite');
    const list = make('div', 'file-results');
    root.append(heading, search, status, list);
    let timer = null;
    let busy = false;
    let reloadPending = false;

    function insert(path) {
      const prompt = $('prompt');
      if (!prompt) return;
      const mention = '@' + path;
      prompt.value = prompt.value.trim() ? prompt.value.trimEnd() + ' ' + mention : mention;
      prompt.dispatchEvent(new Event('input', {bubbles: true}));
      prompt.focus();
      window.KovaToast?.show?.('Added @' + path + ' to your message.', {severity: 'success', desktop: false});
    }
    async function load() {
      if (busy) {
        // Keep only the latest filter request; run it when the active request settles.
        reloadPending = true;
        return;
      }
      busy = true;
      refresh.disabled = true;
      status.textContent = 'Searching your local files…';
      try {
        const query = encodeURIComponent(search.value.trim());
        const payload = await request('/files?limit=50&q=' + query);
        list.replaceChildren();
        const paths = Array.isArray(payload.paths) ? payload.paths : [];
        if (!paths.length) {
          list.append(make('p', 'tool-workspace-empty',
            search.value ? 'No matching files.' : 'No files in the default folder yet.'));
        }
        for (const path of paths) {
          const row = make('div', 'file-result');
          const detail = make('div', 'file-result-copy');
          detail.append(icon('folder'), make('span', 'file-result-name', path));
          row.append(detail, button('Insert @', 'btn quiet small', () => insert(path)));
          list.append(row);
        }
        status.textContent = paths.length + ' ' + (paths.length === 1 ? 'file' : 'files')
          + ' · Default Kova folder';
      } catch (error) {
        list.replaceChildren(make('p', 'browser-error', error.message || 'Could not load files.'));
        status.textContent = 'Files could not be loaded.';
      } finally {
        busy = false;
        refresh.disabled = false;
        if (reloadPending) {
          reloadPending = false;
          void load();
        }
      }
    }
    search.addEventListener('input', () => {
      clearTimeout(timer);
      timer = setTimeout(() => void load(), 180);
    });
    return {root, refresh: () => void load()};
  }

  function createActivity() {
    const root = make('section', 'tool-workspace activity-workspace');
    root.setAttribute('aria-label', 'Activity');
    const heading = make('header', 'tool-workspace-heading');
    const copy = make('div', 'tool-workspace-heading-copy');
    copy.append(make('p', 'tool-workspace-eyebrow', 'Run status'));
    copy.append(make('h2', 'tool-workspace-title', 'Activity'));
    copy.append(make('p', 'tool-workspace-description',
      'See which conversations are running or waiting for your approval.'));
    const refresh = button('Refresh', 'btn quiet small', () => void load());
    heading.append(copy, refresh);
    const status = make('p', 'tool-workspace-status', 'Checking conversations…');
    status.setAttribute('role', 'status');
    const active = make('div', 'activity-section');
    const recent = make('div', 'activity-section');
    root.append(heading, status, active, recent);
    let busy = false;

    async function load() {
      if (busy) return;
      busy = true;
      refresh.disabled = true;
      status.textContent = 'Updating activity…';
      try {
        const chats = await request('/chats');
        const rows = Array.isArray(chats) ? chats : [];
        const running = rows.filter(chat => chat.state === 'working' || chat.state === 'blocked-on-approval');
        active.replaceChildren(make('h3', 'activity-section-title', 'In progress'));
        if (!running.length) active.append(make('p', 'tool-workspace-empty', 'Nothing running right now.'));
        for (const chat of running) {
          const row = make('div', 'activity-result');
          const name = make('strong', 'activity-result-name', chat.title || 'Untitled conversation');
          const label = chat.state === 'blocked-on-approval' ? 'Needs your approval' : 'Working';
          row.append(name, make('span', 'activity-result-state', label));
          active.append(row);
        }
        recent.replaceChildren(make('h3', 'activity-section-title', 'Recent conversations'));
        for (const chat of rows.filter(item => item.state === 'done').slice(0, 8)) {
          const row = make('div', 'activity-result');
          row.append(make('span', 'activity-result-name', chat.title || 'Untitled conversation'));
          row.append(make('span', 'activity-result-state', chat.mode === 'work' ? 'Work' : 'Chat'));
          recent.append(row);
        }
        if (!rows.length) recent.append(make('p', 'tool-workspace-empty', 'Your conversations will appear here.'));
        status.textContent = running.length + ' active · ' + rows.length + ' conversations';
      } catch (error) {
        active.replaceChildren(make('p', 'browser-error', error.message || 'Could not load activity.'));
        status.textContent = 'Activity could not be loaded.';
      } finally {
        busy = false;
        refresh.disabled = false;
      }
    }
    return {root, refresh: () => void load()};
  }

  let browser = null;
  let files = null;
  let activity = null;
  const makeBrowser = () => browser || (browser = createBrowser());
  const makeFiles = () => files || (files = createFiles());
  const makeActivity = () => activity || (activity = createActivity());

  const actions = {
    browser() {
      const view = makeBrowser();
      openPanel('browser', 'Browser', view.root, view.refresh);
    },
    files() {
      const view = makeFiles();
      openPanel('files', 'Files', view.root, view.refresh);
    },
    activity() {
      const view = makeActivity();
      openPanel('activity', 'Activity', view.root, view.refresh);
    },
    images() {
      if (window.KovaImages?.open) window.KovaImages.open();
      else notify('The Images workspace is unavailable in this client.');
    },
  };

  const rail = make('nav', 'tool-dock');
  rail.id = 'tool-dock';
  rail.setAttribute('aria-label', 'Tools');
  rail.append(make('p', 'tool-dock-heading', 'Tools'));
  const names = [
    ['browser', 'globe', 'Browser'],
    ['files', 'folder', 'Files'],
    ['activity', 'activity', 'Activity'],
    ['images', 'image', 'Images'],
  ];
  const entries = new Map();
  const PANEL_KEYS = {images: 'images-workspace'};
  function select(name) {
    const action = actions[name];
    if (!action) return;
    action();
    syncPanel();
  }
  for (const [name, glyph, title] of names) {
    const item = button('', 'tool-dock-item', () => select(name));
    item.dataset.tool = name;
    item.setAttribute('aria-pressed', 'false');
    item.append(icon(glyph), make('span', 'tool-dock-label', title));
    item.setAttribute('aria-label', title);
    item.title = title;
    entries.set(name, item);
    rail.append(item);
  }

  const topbar = document.querySelector('.topbar');
  const toolsToggle = button('', 'icon-button tool-dock-toggle', () => {
    if (window.KovaPanel?.isOpen?.()) window.KovaPanel.close();
    else select('browser');
  });
  toolsToggle.append(icon('panel-right'), make('span', 'tool-dock-toggle-label', 'Tools'));
  toolsToggle.setAttribute('aria-label', 'Open tools');
  toolsToggle.title = 'Open tools';
  toolsToggle.setAttribute('aria-expanded', 'false');
  toolsToggle.setAttribute('aria-controls', 'side-panel');
  if (topbar) topbar.append(toolsToggle);
  document.body.append(rail);
  document.body.classList.add('tool-dock-ready');

  const syncPanel = () => {
    const open = document.body.classList.contains('panel-open');
    for (const [key, node] of entries) {
      const panelKey = PANEL_KEYS[key] || 'dock:' + key;
      const active = open && window.KovaPanel?.isActive?.(panelKey) === true;
      node.setAttribute('aria-pressed', String(active));
    }
    toolsToggle.setAttribute('aria-expanded', String(open));
    toolsToggle.setAttribute('aria-label', open ? 'Close panel' : 'Open tools');
    toolsToggle.title = open ? 'Close panel' : 'Open tools';
  };
  if (typeof MutationObserver === 'function') {
    new MutationObserver(syncPanel).observe(document.body, {attributes: true, attributeFilter: ['class']});
  }
  document.body.addEventListener('kova-panel-change', syncPanel);
  syncPanel();

  rail.addEventListener('keydown', event => {
    const list = [...entries.values()];
    const current = list.indexOf(event.target.closest('.tool-dock-item'));
    if (current < 0) return;
    let next = null;
    if (event.key === 'ArrowDown') next = (current + 1) % list.length;
    else if (event.key === 'ArrowUp') next = (current - 1 + list.length) % list.length;
    else if (event.key === 'Home') next = 0;
    else if (event.key === 'End') next = list.length - 1;
    if (next === null) return;
    event.preventDefault();
    list[next].focus();
  });

  window.KovaToolDock = {open: select, actions};
})();
