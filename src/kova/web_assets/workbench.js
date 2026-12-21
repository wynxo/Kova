/* Workbench is the default Kova shell. Add ?layout=classic to use the previous shell. */
(() => {
  'use strict';
  try {
    const params = new URLSearchParams(window.location.search);
    if (params.get('layout') === 'classic') return;
    document.documentElement.dataset.shell = 'workbench';
  } catch (_) {
    // Older embedded webviews keep the normal shell.
  }
})();
