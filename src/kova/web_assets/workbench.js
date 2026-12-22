/* Optional Workbench shell. The regular app stays unchanged unless the URL opts in. */
(() => {
  'use strict';
  let classic = false;
  try {
    classic = new URLSearchParams(window.location.search).get('layout') === 'classic';
  } catch (_) {
    // Older embedded webviews keep the Workbench shell.
  }
  if (classic) return;
  document.documentElement.dataset.shell = 'workbench';

  document.addEventListener('DOMContentLoaded', () => {
    const sidebar = document.getElementById('sidebar');
    const legacyMarketplace = document.getElementById('open-marketplace');
    if (legacyMarketplace) legacyMarketplace.hidden = true;
    const search = sidebar?.querySelector('.search');
    const chatList = document.getElementById('chat-list');
    if (!sidebar || !search || !chatList || document.getElementById('workbench-nav')) return;

    const nav = document.createElement('nav');
    nav.id = 'workbench-nav';
    nav.className = 'workbench-nav';
    nav.setAttribute('aria-label', 'Workspace');
    nav.innerHTML =
      '<p class="workbench-sidebar-label">Workspace</p>' +
      '<button type="button" class="workbench-nav-row" data-workbench-action="chat">' +
        '<span class="icon i-message-square" aria-hidden="true"></span><span>Chat</span></button>' +
      '<button type="button" class="workbench-nav-row" data-workbench-action="images">' +
        '<span class="icon i-folder" aria-hidden="true"></span><span>Images</span></button>' +
      '<button type="button" class="workbench-nav-row" data-workbench-action="bots">' +
        '<span class="icon i-brain" aria-hidden="true"></span><span>Bots</span></button>' +
      '<button type="button" class="workbench-nav-row" data-workbench-action="plugins">' +
        '<span class="icon i-puzzle" aria-hidden="true"></span><span>Plugins</span></button>' +
      '<button type="button" class="workbench-nav-row" data-workbench-action="models">' +
        '<span class="icon i-settings" aria-hidden="true"></span><span>Models</span></button>';
    search.insertAdjacentElement('afterend', nav);

    const historyLabel = document.createElement('p');
    historyLabel.className = 'workbench-sidebar-label workbench-history-label';
    historyLabel.textContent = 'Your chats';
    chatList.insertAdjacentElement('beforebegin', historyLabel);

    const botsButton = nav.querySelector('[data-workbench-action="bots"]');
    const syncBots = () => {
      if (document.body.classList.contains('app-bots')) {
        botsButton.setAttribute('aria-current', 'page');
      } else {
        botsButton.removeAttribute('aria-current');
      }
    };
    new MutationObserver(syncBots).observe(document.body, {
      attributes: true,
      attributeFilter: ['class'],
    });
    syncBots();

    nav.addEventListener('click', event => {
      const button = event.target.closest('[data-workbench-action]');
      if (!button) return;
      const action = button.dataset.workbenchAction;
      if (action === 'chat') {
        document.getElementById('new-chat')?.click();
        return;
      }
      if (action === 'bots') {
        document.getElementById('app-switch')?.click();
        document.querySelector('#app-menu [data-app="bots"]')?.click();
        return;
      }
      const target = {
        images: 'open-images-workspace',
        plugins: 'open-marketplace',
        models: 'open-model-settings',
      }[action];
      if (target) document.getElementById(target)?.click();
    });
  }, {once: true});
})();
