// Declarative chat widgets (#496). Payloads are data, never executable markup.
// The first beta is opt-in and deliberately has no action/event capability.
(() => {
  'use strict';
  const KEY = 'kova.widgets.enabled';
  const MAX_BYTES = 16 * 1024;
  const enabled = () => {
    try { return window.localStorage?.getItem(KEY) === 'true'; }
    catch { return false; }
  };
  const escape = value => String(value).replace(/[&<>"']/g, ch =>
    ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[ch]));
  const string = (value, max = 500) =>
    typeof value === 'string' && value.trim().length > 0 && value.length <= max;
  const keys = (value, allowed) => value && typeof value === 'object' &&
    !Array.isArray(value) && Object.keys(value).every(key => allowed.includes(key));
  function render(source) {
    if (!enabled() || typeof source !== 'string' || source.length > MAX_BYTES) return null;
    let data;
    try { data = JSON.parse(source); } catch { return null; }
    if (!data || data.version !== 1 || !string(data.type, 32)) return null;
    if (data.type === 'card' || data.type === 'status') {
      if (!keys(data, ['version','type','title','text','status']) ||
          !string(data.title, 120) || (data.text !== undefined && !string(data.text)) ||
          (data.status !== undefined && !['info','success','warning','error','working'].includes(data.status))) return null;
      const status = data.status ? `<span class="kova-widget-status" data-status="${escape(data.status)}">${escape(data.status)}</span>` : '';
      return `<section class="kova-widget kova-widget-card" role="group" aria-label="${escape(data.title)}"><p class="kova-widget-heading"><strong>${escape(data.title)}</strong>${status}</p>${data.text ? `<p>${escape(data.text)}</p>` : ''}</section>`;
    }
    if (data.type === 'progress') {
      if (!keys(data, ['version','type','title','value','max','text']) ||
          !string(data.title, 120) || !Number.isSafeInteger(data.value) ||
          !Number.isSafeInteger(data.max) || data.max < 1 || data.max > 1000000 ||
          data.value < 0 || data.value > data.max ||
          (data.text !== undefined && !string(data.text))) return null;
      const percent = Math.round(data.value / data.max * 100);
      return `<section class="kova-widget kova-widget-progress" role="group" aria-label="${escape(data.title)}"><p class="kova-widget-heading"><strong>${escape(data.title)}</strong><span>${percent}%</span></p><div class="kova-widget-track" role="meter" aria-valuemin="0" aria-valuemax="${data.max}" aria-valuenow="${data.value}" aria-label="${escape(data.title)}"><span style="width:${percent}%"></span></div>${data.text ? `<p>${escape(data.text)}</p>` : ''}</section>`;
    }
    if (data.type === 'table') {
      if (!keys(data, ['version','type','title','columns','rows']) ||
          !string(data.title, 120) || !Array.isArray(data.columns) ||
          !Array.isArray(data.rows) || data.columns.length < 1 || data.columns.length > 8 ||
          data.rows.length > 20 || !data.columns.every(cell => string(cell, 80)) ||
          !data.rows.every(row => Array.isArray(row) && row.length === data.columns.length &&
            row.every(cell => typeof cell === 'string' && cell.length <= 300))) return null;
      const head = data.columns.map(cell => `<th scope="col">${escape(cell)}</th>`).join('');
      const rows = data.rows.map(row => `<tr>${row.map(cell => `<td>${escape(cell)}</td>`).join('')}</tr>`).join('');
      return `<section class="kova-widget kova-widget-table" role="group" aria-label="${escape(data.title)}"><p class="kova-widget-heading"><strong>${escape(data.title)}</strong></p><table><thead><tr>${head}</tr></thead><tbody>${rows}</tbody></table></section>`;
    }
    return null;
  }
  function setEnabled(value) {
    try { window.localStorage?.setItem(KEY, value ? 'true' : 'false'); } catch {}
    const button = document.getElementById('widgets-toggle');
    if (button) {
      button.textContent = value ? 'Disable widgets' : 'Enable widgets';
      button.setAttribute('aria-pressed', value ? 'true' : 'false');
    }
    return enabled();
  }
  function sync() {
    const button = document.getElementById('widgets-toggle');
    if (!button) return;
    button.textContent = enabled() ? 'Disable widgets' : 'Enable widgets';
    button.setAttribute('aria-pressed', enabled() ? 'true' : 'false');
    button.addEventListener('click', () => setEnabled(!enabled()));
  }
  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', sync, {once:true});
  else sync();
  window.KovaWidgets = {render, enabled, setEnabled};
})();
