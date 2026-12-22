/* First-class Plugins workspace: discovery and installed extensions live in main, not a settings modal. */
(() => {
  'use strict';
  const API = '/extensions';
  const categories = {
    'image-generation': ['Image generation', 'image'],
    'image-editing': ['Image editing', 'crop'],
    'model-providers': ['Model providers', 'cpu'],
    'tools-integrations': ['Tools & integrations', 'plug'],
    'productivity-automation': ['Productivity', 'calendar-clock'],
    'developer-tools': ['Developer tools', 'code'],
    'skills-workflows': ['Skills & workflows', 'workflow'],
    'ui-extensions': ['Workspace extensions', 'panels-top-left'],
    other: ['Other', 'shapes'],
  };
  const hosting = {local: 'Runs locally', hosted: 'Hosted service', configurable: 'Depends on configuration'};
  const make = (tag, cls, value) => {
    const node = document.createElement(tag);
    if (cls) node.className = cls;
    if (value !== undefined) node.textContent = String(value);
    return node;
  };
  const button = (label, cls, action) => {
    const node = make('button', cls || 'btn quiet', label);
    node.type = 'button';
    node.addEventListener('click', action);
    return node;
  };
  const icon = name => {
    const wrap = make('span', 'plugins-app-mark');
    const glyph = make('span', 'icon i-' + name);
    glyph.setAttribute('aria-hidden', 'true');
    wrap.append(glyph);
    return wrap;
  };
  const clean = value => String(value || '').trim();

  async function request(path, options) {
    options = options || {};
    let response;
    try {
      response = await fetch(path, {
        credentials: 'same-origin',
        ...options,
        headers: Object.assign(
          options.body && !(options.body instanceof FormData) ? {'Content-Type': 'application/json'} : {},
          options.headers || {}
        ),
      });
    } catch (_) {
      throw new Error('Kova is offline. Reconnect to the local server and try again.');
    }
    if (!response.ok) {
      let message = 'Request failed (' + response.status + ').';
      try {
        const body = await response.json();
        if (typeof body.detail === 'string') message = body.detail;
        else if (typeof body.message === 'string') message = body.message;
      } catch (_) {}
      if (response.status === 401) message = 'Your Kova session expired. Reload to reconnect.';
      throw new Error(message);
    }
    return response;
  }
  const json = async (path, options) => (await request(path, options)).json();
  const post = body => ({method: 'POST', body: JSON.stringify(body)});
  const patch = body => ({method: 'PATCH', body: JSON.stringify(body)});

  function start() {
    const main = document.querySelector('main');
    const sidebar = document.getElementById('sidebar');
    const searchAnchor = sidebar && sidebar.querySelector('.search');
    if (!main || !sidebar) return null;

    const root = make('section', 'plugins-workspace');
    root.id = 'plugins-workspace';
    root.hidden = true;
    root.tabIndex = -1;
    root.setAttribute('aria-label', 'Plugins');

    const masthead = make('header', 'plugins-masthead');
    const mastheadCopy = make('div', 'plugins-masthead-copy');
    mastheadCopy.append(make('p', 'plugins-eyebrow', 'KOVA EXTENSIONS'));
    mastheadCopy.append(make('h1', '', 'Plugins'));
    mastheadCopy.append(make('p', 'plugins-lede', 'Add tools, workflows and creative capabilities to Kova.'));
    const reload = button('Refresh', 'btn quiet small', () => void load());
    reload.setAttribute('aria-label', 'Refresh plugins');
    masthead.append(mastheadCopy, reload);

    const tabs = make('div', 'plugins-tabs');
    tabs.setAttribute('role', 'tablist');
    tabs.setAttribute('aria-label', 'Plugin sections');
    const tabButtons = {};
    let activeTab = 'discover';
    for (const [key, label] of [['discover', 'Discover'], ['installed', 'Installed']]) {
      const item = button(label, 'plugins-tab', () => {
        activeTab = key;
        selected = null;
        pendingReview = null;
        render();
        void load();
      });
      item.setAttribute('role', 'tab');
      item.setAttribute('aria-selected', String(key === activeTab));
      item.id = 'plugins-tab-' + key;
      tabButtons[key] = item;
      tabs.append(item);
    }
    const installedCount = make('span', 'plugins-tab-count', '0');
    tabButtons.installed.append(installedCount);

    const toolbar = make('div', 'plugins-toolbar');
    const searchWrap = make('label', 'plugins-search');
    const searchIcon = make('span', 'icon i-search');
    searchIcon.setAttribute('aria-hidden', 'true');
    const search = make('input');
    search.type = 'search';
    search.placeholder = 'Search plugins and workflows';
    search.setAttribute('aria-label', 'Search plugins');
    searchWrap.append(searchIcon, search);
    const sort = make('select', 'plugins-sort');
    sort.setAttribute('aria-label', 'Sort plugins');
    for (const [value, label] of [['featured', 'Recommended'], ['recent', 'Recently added'], ['name', 'Name A–Z']]) {
      const option = make('option', '', label);
      option.value = value;
      sort.append(option);
    }
    toolbar.append(searchWrap, sort);

    const categoryRail = make('nav', 'plugins-categories');
    categoryRail.setAttribute('aria-label', 'Plugin categories');
    let activeCategory = 'all';
    const pageBody = make('div', 'plugins-page-body');
    const status = make('p', 'plugins-status');
    status.setAttribute('role', 'status');
    status.setAttribute('aria-live', 'polite');
    const catalogContent = make('div', 'plugins-content');
    const detailContent = make('aside', 'plugins-detail');
    detailContent.hidden = true;
    root.append(masthead, tabs, toolbar, categoryRail, status, pageBody);
    pageBody.append(catalogContent, detailContent);
    main.append(root);

    let data = {catalog: null, plugins: [], skills: []};
    let selected = null;
    let pendingReview = null;
    let loading = false;
    let opened = false;
    let lastFocused = null;
    let requestVersion = 0;
    let previousHidden = new Map();

    function visibleCategory(entry) {
      return clean(entry.category) || 'uncategorized';
    }
    function entryMatches(entry, query) {
      const haystack = [
        entry.name, entry.description, entry.author, entry.kind,
        entry.category, entry.hosting, ...(entry.tags || []),
        ...(entry.capabilities || []), ...(entry.permissions || []),
      ].join(' ').toLowerCase();
      return query.split(/\s+/).filter(Boolean).every(word => haystack.includes(word));
    }
    function filteredEntries() {
      const entries = (data.catalog && data.catalog.entries || []).filter(entry =>
        (activeCategory === 'all' || visibleCategory(entry) === activeCategory)
        && entryMatches(entry, search.value.trim().toLowerCase()));
      if (sort.value === 'name') entries.sort((a, b) => a.name.localeCompare(b.name));
      else if (sort.value === 'recent') entries.sort((a, b) =>
        clean(b.added_at).localeCompare(clean(a.added_at)) || a.name.localeCompare(b.name));
      else entries.sort((a, b) =>
        Number(b.featured === true) - Number(a.featured === true)
        || clean(b.added_at).localeCompare(clean(a.added_at))
        || a.name.localeCompare(b.name));
      return entries;
    }
    function updateTabState() {
      for (const [key, item] of Object.entries(tabButtons)) {
        const current = key === activeTab;
        item.setAttribute('aria-selected', String(current));
        item.tabIndex = current ? 0 : -1;
      }
      installedCount.textContent = String(data.plugins.length + data.skills.length);
      installedCount.hidden = data.plugins.length + data.skills.length === 0;
      toolbar.hidden = activeTab !== 'discover' || Boolean(selected);
      categoryRail.hidden = activeTab !== 'discover' || Boolean(selected);
    }
    function renderCategories(entries) {
      categoryRail.replaceChildren();
      const names = ['all', ...Object.keys(categories).filter(key => entries.some(entry => entry.category === key))];
      if (entries.some(entry => !entry.category)) names.push('uncategorized');
      if (!names.includes(activeCategory)) activeCategory = 'all';
      for (const key of names) {
        const label = key === 'all' ? 'All' : key === 'uncategorized' ? 'Uncategorized' : categories[key][0];
        const item = button(label, 'plugins-category', () => {
          activeCategory = key;
          render();
        });
        item.setAttribute('aria-pressed', String(key === activeCategory));
        categoryRail.append(item);
      }
    }
    function metadataLine(entry) {
      const pieces = [];
      if (entry.author) pieces.push('by ' + entry.author);
      if (entry.version) pieces.push('v' + entry.version);
      if (hosting[entry.hosting]) pieces.push(hosting[entry.hosting]);
      return pieces.join(' · ');
    }
    function addChips(parent, entry) {
      const chips = make('div', 'plugins-card-chips');
      const category = categories[entry.category] && categories[entry.category][0]
        || (entry.category === 'uncategorized' ? 'Uncategorized' : '');
      if (category) chips.append(make('span', 'plugins-chip', category));
      if (hosting[entry.hosting]) chips.append(make('span', 'plugins-chip', hosting[entry.hosting]));
      if (entry.status === 'coming-soon') chips.append(make('span', 'plugins-chip is-muted', 'Coming soon'));
      if (entry.installed_version) chips.append(make('span', 'plugins-chip is-installed', 'Installed'));
      parent.append(chips);
    }
    function card(entry) {
      const item = make('button', 'plugins-card');
      item.type = 'button';
      item.setAttribute('aria-label', 'View ' + entry.name);
      const top = make('div', 'plugins-card-top');
      top.append(icon(categories[entry.category] ? categories[entry.category][1] : 'puzzle'));
      top.append(make('span', 'plugins-card-kind', entry.kind || 'Plugin'));
      if (entry.featured) top.append(make('span', 'plugins-featured', 'Featured'));
      item.append(top, make('strong', 'plugins-card-title', entry.name),
        make('p', 'plugins-card-description', entry.description || 'No description supplied.'),
        make('p', 'plugins-card-byline', metadataLine(entry)));
      addChips(item, entry);
      item.addEventListener('click', () => {
        selected = entry.name;
        pendingReview = null;
        render();
      });
      return item;
    }
    function section(title, note, entries) {
      if (!entries.length) return;
      const group = make('section', 'plugins-group');
      const header = make('div', 'plugins-group-head');
      const copy = make('div');
      copy.append(make('h2', '', title));
      if (note) copy.append(make('p', '', note));
      header.append(copy, make('span', 'plugins-group-count', String(entries.length)));
      group.append(header);
      const grid = make('div', 'plugins-card-grid');
      entries.forEach(entry => grid.append(card(entry)));
      group.append(grid);
      catalogContent.append(group);
    }
    function details(parent, title, lines) {
      if (!Array.isArray(lines) || !lines.length) return;
      const block = make('section', 'plugins-detail-section');
      block.append(make('h3', '', title));
      const list = make('ul', '');
      for (const value of lines) list.append(make('li', '', value));
      block.append(list);
      parent.append(block);
    }
    function reviewPanel(entry, review) {
      const box = make('section', 'plugins-review');
      box.append(make('p', 'plugins-eyebrow', 'INSTALL REVIEW'));
      box.append(make('h3', '', 'Install ' + entry.name + '?'));
      box.append(make('p', 'plugins-review-lede',
        'Nothing is installed until you confirm. Read the verified package details before proceeding.'));
      box.append(make('p', 'plugins-review-meta', 'Verified SHA-256 · ' + review.sha256));
      box.append(make('p', 'plugins-review-meta', 'Source · ' + review.source));
      if (review.plugin) {
        details(box, 'Tools and MCP servers', (review.plugin.mcp || []).map(server =>
          server.name + ' · ' + (server.url || [server.command, ...(server.args || [])].join(' '))));
        details(box, 'Skills', (review.plugin.skills || []).map(skill => skill.name + ' · ' + (skill.description || '')));
        details(box, 'Permission rules', (review.plugin.permissions || []).map(rule =>
          rule.action + ' ' + rule.tool + ' ' + rule.pattern));
      }
      if (review.skill) details(box, 'Skill instructions', [review.skill.description || '', review.skill.body || '']);
      if (review.bot) {
        details(box, 'Bot capabilities', review.bot.tools || []);
        details(box, 'Bot restrictions', review.bot.deny || []);
      }
      const actions = make('div', 'plugins-review-actions');
      const cancel = button('Cancel', 'btn quiet', () => {
        json(API + '/catalog/preview/' + encodeURIComponent(review.ticket), {method: 'DELETE'}).catch(() => {});
        pendingReview = null;
        render();
      });
      const confirm = button('Confirm install', 'btn primary', async () => {
        confirm.disabled = true;
        cancel.disabled = true;
        confirm.textContent = 'Installing…';
        try {
          await json(API + '/install', post({ticket: review.ticket, upgrade: Boolean(entry.installed_version)}));
          pendingReview = null;
          setStatus(entry.name + ' installed.', 'success');
          await load();
          openDetails(entry.name);
        } catch (error) {
          confirm.disabled = false;
          cancel.disabled = false;
          confirm.textContent = 'Retry install';
          setStatus(error.message, 'error');
        }
      });
      actions.append(cancel, confirm);
      box.append(actions);
      return box;
    }
    function renderDetail(entry) {
      detailContent.replaceChildren();
      detailContent.hidden = false;
      const back = button('Back to plugins', 'plugins-back', () => {
        selected = null;
        pendingReview = null;
        render();
      });
      const header = make('header', 'plugins-detail-head');
      const heading = make('div');
      heading.append(icon(categories[entry.category] ? categories[entry.category][1] : 'puzzle'));
      heading.append(make('h2', '', entry.name));
      heading.append(make('p', 'plugins-detail-byline', metadataLine(entry)));
      header.append(heading);
      detailContent.append(back, header);
      addChips(detailContent, entry);
      detailContent.append(make('p', 'plugins-detail-description', entry.description || 'No description supplied.'));
      const actions = make('div', 'plugins-detail-actions');
      if (entry.status !== 'available') {
        actions.append(make('span', 'plugins-coming-soon', 'Not available yet'));
      } else if (entry.installed_version && !entry.update_available) {
        actions.append(make('span', 'plugins-installed-state', 'Installed'));
      } else {
        const installing = button(entry.update_available ? 'Update plugin' : 'Install plugin',
          'btn primary', async () => {
            installing.disabled = true;
            installing.textContent = 'Verifying package…';
            try {
              pendingReview = await json(API + '/catalog/' + encodeURIComponent(entry.name) + '/preview',
                post({version: entry.version}));
              render();
            } catch (error) {
              installing.disabled = false;
              installing.textContent = entry.update_available ? 'Update plugin' : 'Install plugin';
              setStatus(error.message, 'error');
            }
          });
        actions.append(installing);
      }
      detailContent.append(actions);
      details(detailContent, 'What it can do', entry.capabilities || []);
      details(detailContent, 'Permissions', entry.permissions || []);
      details(detailContent, 'Network access', entry.network || []);
      details(detailContent, 'Dependencies', entry.dependencies || []);
      details(detailContent, 'Tags', entry.tags || []);
      const compatibility = [
        entry.min_kova ? 'Kova ' + entry.min_kova + ' or newer' : '',
        entry.max_kova ? 'Up to Kova ' + entry.max_kova : '',
      ].filter(Boolean);
      details(detailContent, 'Compatibility', compatibility);
      const disclosure = [
        entry.data_handling ? 'Data handling: ' + entry.data_handling : '',
        entry.license ? 'License: ' + entry.license : '',
        entry.changelog ? 'Changelog: ' + entry.changelog : '',
        entry.repository ? 'Repository: ' + entry.repository : '',
        entry.homepage ? 'Homepage: ' + entry.homepage : '',
        entry.source && entry.source.url ? 'Package source: ' + entry.source.url : '',
      ].filter(Boolean);
      details(detailContent, 'About this package', disclosure);
      if (pendingReview) detailContent.append(reviewPanel(entry, pendingReview));
    }
    function sectionInstalled(title, count, items) {
      const group = make('section', 'plugins-group');
      const header = make('div', 'plugins-group-head');
      header.append(make('h2', '', title), make('span', 'plugins-group-count', String(count)));
      group.append(header);
      const grid = make('div', 'plugins-installed-grid');
      items.forEach(item => grid.append(item));
      group.append(grid);
      catalogContent.append(group);
    }
    function renderInstalled() {
      catalogContent.replaceChildren();
      const plugins = data.plugins || [];
      const skills = data.skills || [];
      if (!plugins.length && !skills.length) {
        const empty = make('div', 'plugins-empty');
        empty.append(icon('puzzle'), make('h2', '', 'Nothing installed yet'),
          make('p', '', 'Explore the catalog to find tools and workflows for Kova.'));
        catalogContent.append(empty);
        return;
      }
      if (plugins.length) {
        sectionInstalled('Installed plugins', plugins.length, plugins.map(plugin => {
          const item = make('article', 'plugins-installed-card');
          const top = make('div', 'plugins-installed-top');
          top.append(icon('puzzle'), make('strong', '', plugin.name),
            make('span', 'plugins-installed-version', plugin.version ? 'v' + plugin.version : ''));
          item.append(top, make('p', 'plugins-card-description', plugin.description || ''));
          const actions = make('div', 'plugins-installed-actions');
          const enabled = make('label', 'plugins-toggle');
          const checkbox = make('input');
          checkbox.type = 'checkbox';
          checkbox.checked = Boolean(plugin.enabled);
          checkbox.setAttribute('aria-label', (plugin.enabled ? 'Disable ' : 'Enable ') + plugin.name);
          checkbox.addEventListener('change', async () => {
            checkbox.disabled = true;
            try {
              await json(API + '/plugins/' + encodeURIComponent(plugin.name), patch({enabled: checkbox.checked}));
              await load();
            } catch (error) {
              checkbox.checked = !checkbox.checked;
              checkbox.disabled = false;
              setStatus(error.message, 'error');
            }
          });
          enabled.append(checkbox, make('span', '', plugin.enabled ? 'Enabled' : 'Disabled'));
          const remove = button('Remove', 'btn quiet small', async () => {
            if (!window.confirm('Remove ' + plugin.name + '? Its bundled skills, commands and rules will also be removed.')) return;
            remove.disabled = true;
            try {
              await json(API + '/plugins/' + encodeURIComponent(plugin.name), {method: 'DELETE'});
              await load();
            } catch (error) {
              remove.disabled = false;
              setStatus(error.message, 'error');
            }
          });
          actions.append(enabled, remove);
          item.append(actions);
          return item;
        }));
      }
      if (skills.length) {
        sectionInstalled('Installed skills', skills.length, skills.map(skill => {
          const item = make('article', 'plugins-installed-card');
          item.append(make('strong', '', skill.name), make('p', 'plugins-card-description', skill.description || ''),
            make('p', 'plugins-card-byline', skill.origin === 'plugin' ? 'From ' + skill.plugin : 'Personal skill'));
          if (skill.editable) {
            item.append(button('Delete skill', 'btn quiet small', async () => {
              if (!window.confirm('Delete ' + skill.name + '?')) return;
              try {
                await json(API + '/skills/' + encodeURIComponent(skill.id), {method: 'DELETE'});
                await load();
              } catch (error) { setStatus(error.message, 'error'); }
            }));
          }
          return item;
        }));
      }
    }
    function setStatus(message, kind) {
      status.textContent = message || '';
      status.className = 'plugins-status' + (kind ? ' is-' + kind : '');
    }
    function openDetails(name) {
      selected = name;
      pendingReview = null;
      render();
    }
    function render() {
      updateTabState();
      status.textContent = '';
      catalogContent.replaceChildren();
      detailContent.replaceChildren();
      detailContent.hidden = true;
      if (activeTab === 'installed') {
        renderInstalled();
        return;
      }
      if (!data.catalog) {
        catalogContent.append(make('p', 'plugins-placeholder', 'Loading the catalog…'));
        return;
      }
      const allEntries = data.catalog.entries || [];
      renderCategories(allEntries);
      renderCategories(allEntries);
      const entries = filteredEntries();
      const selectedEntry = selected && allEntries.find(entry => entry.name === selected);
      if (selectedEntry) {
        renderDetail(selectedEntry);
        return;
      }
      const featured = entries.filter(entry => entry.featured === true);
      const featuredNames = new Set(featured.map(entry => entry.name));
      const recent = sort.value === 'recent' ? [] : entries
        .filter(entry => !featuredNames.has(entry.name) && entry.added_at)
        .sort((a, b) => clean(b.added_at).localeCompare(clean(a.added_at)))
        .slice(0, 3);
      const recentNames = new Set(recent.map(entry => entry.name));
      const explore = entries.filter(entry => !featuredNames.has(entry.name) && !recentNames.has(entry.name));
      if (search.value.trim() || activeCategory !== 'all') {
        section('Results', entries.length + ' matching extensions', entries);
      } else {
        section('Featured', 'Curated tools picked by the Kova team.', featured);
        section('Recently added', 'New additions to the catalog.', recent);
        section('Explore', 'Everything else in the catalog.', explore);
      }
      if (!entries.length) catalogContent.append(make('div', 'plugins-empty',
        'No plugins found for “' + search.value.trim() + '”. Try another search or category.'));
      if (data.catalog.warning) setStatus(data.catalog.warning, 'warning');
    }
    async function load() {
      const current = ++requestVersion;
      if (loading) return;
      loading = true;
      if (activeTab === 'discover' && !data.catalog) render();
      try {
        const values = await Promise.all([
          json(API + '/catalog'),
          json(API + '/plugins'),
          json(API + '/skills'),
        ]);
        if (current !== requestVersion) return;
        data = {catalog: values[0], plugins: values[1], skills: values[2]};
        render();
      } catch (error) {
        if (current === requestVersion) setStatus(error.message, 'error');
      } finally {
        loading = false;
        reload.disabled = false;
      }
    }
    function openWorkspace(tab) {
      if (!opened) {
        lastFocused = document.activeElement;
        previousHidden = new Map([...main.children]
          .filter(child => child !== root)
          .map(child => [child, child.hidden]));
      }
      opened = true;
      activeTab = tab === 'installed' ? 'installed' : 'discover';
      selected = null;
      pendingReview = null;
      for (const child of [...main.children]) {
        if (child !== root) child.hidden = true;
      }
      root.hidden = false;
      document.body.classList.add('plugins-workspace-open');
      render();
      void load();
      sidebar.querySelector('[data-workbench-action="plugins"]')?.setAttribute('aria-current', 'page');
      root.focus();
    }
    function closeWorkspace() {
      if (!opened) return;
      opened = false;
      root.hidden = true;
      for (const [child, wasHidden] of previousHidden) child.hidden = wasHidden;
      previousHidden.clear();
      document.body.classList.remove('plugins-workspace-open');
      sidebar.querySelector('[data-workbench-action="plugins"]')?.removeAttribute('aria-current');
    }
    function ensureNav() {
      let nav = document.getElementById('workbench-nav');
      if (!nav && searchAnchor) {
        nav = make('nav', 'workbench-nav');
        nav.id = 'workbench-nav';
        nav.setAttribute('aria-label', 'Workspace');
        searchAnchor.insertAdjacentElement('afterend', nav);
      }
      if (!nav) return;
      if (!sidebar.querySelector('.workbench-history-label') && document.getElementById('chat-list')) {
        const label = make('p', 'workbench-sidebar-label workbench-history-label', 'Your chats');
        document.getElementById('chat-list').insertAdjacentElement('beforebegin', label);
      }
      nav.replaceChildren();
      nav.append(make('p', 'workbench-sidebar-label', 'Workspace'));
      for (const [action, title, glyph] of [
        ['chat', 'Chat', 'message-square'],
        ['images', 'Images', 'image'],
        ['bots', 'Bots', 'brain'],
        ['plugins', 'Plugins', 'puzzle'],
        ['models', 'Models', 'settings'],
      ]) {
        const item = button(title, 'workbench-nav-row', () => {
          if (action === 'plugins') openWorkspace('discover');
          else {
            closeWorkspace();
            if (action === 'chat') document.getElementById('new-chat')?.click();
            else if (action === 'bots') {
              document.getElementById('app-switch')?.click();
              document.querySelector('#app-menu [data-app="bots"]')?.click();
            } else {
              const target = {images: 'open-images-workspace', models: 'open-model-settings'}[action];
              if (target) document.getElementById(target)?.click();
            }
          }
        });
        item.dataset.workbenchAction = action;
        item.append(make('span', 'icon i-' + glyph));
        nav.append(item);
      }
    }

    ensureNav();
    const discoverLauncher = document.getElementById('open-marketplace');
    const installedLauncher = document.getElementById('open-extensions');
    if (discoverLauncher) discoverLauncher.onclick = () => openWorkspace('discover');
    if (installedLauncher) installedLauncher.onclick = () => openWorkspace('installed');
    search.addEventListener('input', () => { if (!selected) render(); });
    sort.addEventListener('change', render);
    tabs.addEventListener('keydown', event => {
      if (!['ArrowLeft', 'ArrowRight'].includes(event.key)) return;
      event.preventDefault();
      const keys = Object.keys(tabButtons);
      const index = keys.indexOf(activeTab);
      const next = keys[(index + (event.key === 'ArrowRight' ? 1 : -1) + keys.length) % keys.length];
      tabButtons[next].click();
      tabButtons[next].focus();
    });
    const workspaceNav = document.getElementById('workbench-nav');
    workspaceNav?.addEventListener('click', event => {
      const item = event.target.closest('[data-workbench-action]');
      if (item && item.dataset.workbenchAction !== 'plugins') closeWorkspace();
    }, true);
    document.getElementById('new-chat')?.addEventListener('click', closeWorkspace);
    document.getElementById('chat-list')?.addEventListener('click', closeWorkspace);

    return {openWorkspace, closeWorkspace, root};
  }

  let controller;
  const initialise = () => {
    if (!controller) controller = start();
    return controller;
  };
  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', initialise, {once: true});
  } else initialise();

  window.KovaPlugins = {
    open(tab = 'discover') { initialise()?.openWorkspace(tab); },
    close() { controller?.closeWorkspace(); },
  };
})();