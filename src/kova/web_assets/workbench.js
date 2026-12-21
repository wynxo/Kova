/* Optional Workbench shell. The regular app stays unchanged unless the URL opts in. */
(() => {
  'use strict';
  try {
    const params = new URLSearchParams(window.location.search);
    if (params.get('layout') === 'workbench') {
      document.documentElement.dataset.shell = 'workbench';
    }
  } catch (_) {
    // Older embedded webviews keep the normal shell.
  }
})();
