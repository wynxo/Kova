/* Browser Images workspace. Uses the authenticated image routes; it owns no model state. */
(() => {
  'use strict';

  const API = '/images';
  const KEY = 'images-workspace';
  const SERVER_SIZES = ['1024x1024', '768x1024', '1024x768', '768x768', '512x512', '512x768', '768x512'];

  const node = (tag, className, text) => {
    const item = document.createElement(tag);
    if (className) item.className = className;
    if (text !== undefined) item.textContent = text;
    return item;
  };

  function button(label, className, action) {
    const item = node('button', className || 'btn quiet', label);
    item.type = 'button';
    item.addEventListener('click', action);
    return item;
  }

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
      throw new Error('Cannot reach Kova. Check that the local server is running.');
    }
    if (!response.ok) {
      let message = 'Request failed (' + response.status + ').';
      try {
        const body = await response.json();
        if (typeof body.detail === 'string') message = body.detail;
        else if (typeof body.message === 'string') message = body.message;
      } catch (_) {}
      if (response.status === 401) message = 'Your browser session expired. Reload Kova to reconnect.';
      throw new Error(message);
    }
    return response;
  }

  async function json(path, options) {
    return (await request(path, options)).json();
  }

  function parseEventFrame(frame) {
    let eventType = 'message';
    const data = [];
    for (const line of frame.split(/\r?\n/)) {
      if (line.startsWith('event:')) eventType = line.slice(6).trim();
      else if (line.startsWith('data:')) data.push(line.slice(5).trimStart());
    }
    if (!data.length) return null;
    const value = JSON.parse(data.join('\n'));
    return value && typeof value === 'object' ? Object.assign({}, value, {type: value.type || eventType}) : null;
  }

  function createWorkspace() {
    const root = node('div', 'images-workspace');
    const heading = node('header', 'images-workspace-head');
    const intro = node('div', 'images-workspace-intro');
    intro.append(node('h2', '', 'Images'), node('p', '', 'Generate pictures, manage local models, and revisit your gallery.'));
    const refresh = button('Refresh', 'btn quiet small', () => void load());
    heading.append(intro, refresh);

    const notice = node('div', 'images-workspace-notice');
    notice.setAttribute('role', 'status');
    notice.setAttribute('aria-live', 'polite');

    const draw = node('section', 'images-draw');
    const drawHead = node('div', 'images-section-head');
    drawHead.append(node('h3', '', 'Create an image'), node('span', 'images-backend-label', 'Checking backend…'));
    const prompt = node('textarea', 'images-prompt');
    prompt.rows = 3;
    prompt.maxLength = 2000;
    prompt.placeholder = 'Describe the picture you want to make…';
    prompt.setAttribute('aria-label', 'Image description');
    const advanced = node('details', 'images-advanced');
    const advancedSummary = node('summary', 'images-advanced-summary', 'Advanced settings');
    const advancedFields = node('div', 'images-advanced-fields');
    const negative = node('textarea', 'images-advanced-input images-negative');
    negative.rows = 2;
    negative.maxLength = 2000;
    negative.placeholder = 'Things to avoid (optional)';
    negative.setAttribute('aria-label', 'Negative prompt');
    const seed = node('input', 'images-advanced-input images-seed');
    seed.type = 'number';
    seed.min = '0';
    seed.max = '2147483647';
    seed.step = '1';
    seed.placeholder = 'Random';
    seed.setAttribute('aria-label', 'Seed');
    const steps = node('input', 'images-advanced-input images-steps');
    steps.type = 'number';
    steps.min = '1';
    steps.max = '60';
    steps.step = '1';
    steps.placeholder = 'Model default';
    steps.setAttribute('aria-label', 'Steps');
    const negativeLabel = node('label', 'images-advanced-field');
    negativeLabel.append(node('span', '', 'Negative prompt'), negative);
    const seedLabel = node('label', 'images-advanced-field');
    seedLabel.append(node('span', '', 'Seed'), seed);
    const stepsLabel = node('label', 'images-advanced-field');
    stepsLabel.append(node('span', '', 'Steps'), steps);
    advancedFields.append(negativeLabel, seedLabel, stepsLabel);
    advanced.append(advancedSummary, advancedFields);
    const controls = node('div', 'images-draw-controls');
    const sizeLabel = node('label', 'images-size-label', 'Size');
    const size = node('select', 'images-size');
    sizeLabel.append(size);
    const generate = button('Generate', 'btn primary', () => void generateImage());
    controls.append(sizeLabel, generate);
    const progress = node('div', 'images-progress');
    progress.hidden = true;
    progress.setAttribute('role', 'status');
    progress.setAttribute('aria-live', 'polite');
    const progressText = node('span', '', '');
    const progressTrack = node('div', 'images-progress-track');
    const progressFill = node('div', 'images-progress-fill');
    progressTrack.append(progressFill);
    const cancelInstall = button('Cancel download', 'btn quiet small', () => {
      if (installController) installController.abort();
    });
    cancelInstall.hidden = true;
    progress.append(progressText, progressTrack, cancelInstall);
    draw.append(drawHead, prompt, controls, advanced, progress);

    const modelsSection = node('section', 'images-models-section');
    const modelsHead = node('div', 'images-section-head');
    modelsHead.append(node('h3', '', 'Local models'));
    const modelsNote = node('p', 'images-muted', '');
    const modelsGrid = node('div', 'images-model-grid');
    modelsSection.append(modelsHead, modelsNote, modelsGrid);

    const gallerySection = node('section', 'images-gallery-section');
    const galleryHead = node('div', 'images-section-head');
    galleryHead.append(node('h3', '', 'Your gallery'));
    const galleryGrid = node('div', 'images-gallery-grid');
    const galleryEmpty = node('p', 'images-muted', 'No generated images yet.');
    gallerySection.append(galleryHead, galleryEmpty, galleryGrid);

    root.append(heading, notice, draw, modelsSection, gallerySection);

    let status = null;
    let gallery = [];
    let busy = false;
    let installController = null;
    let closed = false;
    let loadVersion = 0;

    function setNotice(message, kind) {
      notice.textContent = message || '';
      notice.className = 'images-workspace-notice' + (kind ? ' is-' + kind : '');
      notice.hidden = !message;
    }

    function serverBackend() {
      return status && status.engine && status.engine.source === 'server';
    }

    function backendUsesLocalModel() {
      const backend = status && status.backend;
      return backend && typeof backend.uses_local_model === 'boolean'
        ? backend.uses_local_model : !serverBackend();
    }

    function backendIsRemote() {
      const backend = status && status.backend;
      return backend && typeof backend.remote === 'boolean' ? backend.remote : serverBackend();
    }

    function backendSupports(capability, fallback) {
      const capabilities = status && status.backend && status.backend.capabilities;
      return capabilities && typeof capabilities[capability] === 'boolean'
        ? capabilities[capability] : fallback;
    }

    function drawAllowed() {
      return Boolean(status && status.engine && status.engine.ready &&
        (!backendUsesLocalModel() || status.active) && !busy);
    }

    function syncDraw() {
      const usesLocalModel = backendUsesLocalModel();
      const remote = backendIsRemote();
      const supportsSeed = backendSupports('seed', usesLocalModel);
      const supportsSteps = backendSupports('steps', usesLocalModel);
      const supportsNegative = backendSupports('negative_prompt', usesLocalModel);
      drawHead.querySelector('.images-backend-label').textContent =
        status && status.backend && status.backend.label || (serverBackend() ? 'Configured image server' : 'Local generation');
      seedLabel.hidden = !supportsSeed;
      stepsLabel.hidden = !supportsSteps;
      negativeLabel.hidden = !supportsNegative;
      advanced.hidden = !status || !(supportsSeed || supportsSteps || supportsNegative);
      generate.disabled = !drawAllowed() || !prompt.value.trim();
      size.replaceChildren();
      const activeModel = status && status.models && status.models.find(item => item.id === status.active);
      const sizes = usesLocalModel ? (activeModel && activeModel.sizes || []) : SERVER_SIZES;
      for (const value of [...new Set(sizes)]) {
        const option = node('option', '', value);
        option.value = value;
        size.append(option);
      }
      size.disabled = busy || !status || !status.engine || !status.engine.ready;
      generate.textContent = busy ? 'Working…' : 'Generate';
    }

    prompt.addEventListener('input', syncDraw);

    function renderModels() {
      modelsGrid.replaceChildren();
      const rows = status && status.models || [];
      modelsNote.textContent = !backendUsesLocalModel()
        ? 'The configured server is active. These local models are not used while the server override is configured.'
        : 'Choose a model that fits this computer. Downloads begin only after you press Install.';
      for (const model of rows) {
        const card = node('article', 'images-model-card');
        const top = node('div', 'images-model-card-top');
        top.append(node('h4', '', model.name));
        if (model.id === status.recommended) top.append(node('span', 'images-tag', 'Recommended'));
        if (model.id === status.active) top.append(node('span', 'images-tag is-active', 'Active'));
        const about = node('p', 'images-muted', model.about || '');
        const detail = node('div', 'images-model-detail');
        detail.append(
          node('span', '', model.installed ? 'Installed' : formatBytes(model.download_bytes) + ' download'),
          node('span', '', model.license || 'License not listed'),
          node('span', '', model.rating === 'fits-comfortably' ? 'Fits comfortably'
            : model.rating === 'fits-tightly' ? 'Fits tightly' : 'Too large')
        );
        const reason = node('p', 'images-model-reason', model.reason || '');
        const actions = node('div', 'images-model-actions');
        if (!backendUsesLocalModel()) {
          actions.append(node('span', 'images-muted', 'Not used by selected backend'));
        } else if (model.installed) {
          if (model.id !== status.active) {
            actions.append(button('Use model', 'btn quiet small', async () => {
              try {
                await json(API + '/active', {method: 'PUT', body: JSON.stringify({model: model.id})});
                await load();
              } catch (error) { setNotice(error.message, 'error'); }
            }));
          } else {
            actions.append(node('span', 'images-muted', 'Ready to draw'));
          }
          actions.append(button('Remove', 'btn quiet small', async () => {
            if (!window.confirm('Remove ' + model.name + ' and its local model files?')) return;
            try {
              await json(API + '/models/' + encodeURIComponent(model.id), {method: 'DELETE'});
              await load();
              setNotice(model.name + ' removed.', 'success');
            } catch (error) { setNotice(error.message, 'error'); }
          }));
        } else {
          const install = button('Install', 'btn quiet small', () => void installModel(model));
          install.disabled = model.rating === 'too-big' || busy;
          actions.append(install);
        }
        card.append(top, about, detail, reason, actions);
        modelsGrid.append(card);
      }
    }

    function renderGallery() {
      galleryGrid.replaceChildren();
      galleryEmpty.hidden = gallery.length > 0;
      for (const image of gallery) {
        const card = node('article', 'images-gallery-card');
        const link = node('a', 'images-gallery-link');
        const src = API + '/files/' + encodeURIComponent(image.name);
        link.href = src;
        link.target = '_blank';
        link.rel = 'noopener noreferrer';
        const img = node('img', 'images-gallery-image');
        img.src = src;
        img.alt = image.prompt || 'Generated image';
        img.loading = 'lazy';
        link.append(img);
        const info = node('div', 'images-gallery-info');
        info.append(node('p', 'images-gallery-prompt', image.prompt || image.name));
        const meta = [image.width && image.height ? image.width + ' × ' + image.height : '',
                      image.model || '', image.created || ''].filter(Boolean).join(' · ');
        info.append(node('p', 'images-muted', meta));
        const actions = node('div', 'images-gallery-actions');
        actions.append(button('Delete', 'btn quiet small', async () => {
          if (!window.confirm('Delete this generated image from the local gallery?')) return;
          try {
            await json(API + '/files/' + encodeURIComponent(image.name), {method: 'DELETE'});
            gallery = gallery.filter(row => row.name !== image.name);
            renderGallery();
          } catch (error) { setNotice(error.message, 'error'); }
        }));
        card.append(link, info, actions);
        galleryGrid.append(card);
      }
    }

    async function readSSE(response, onEvent) {
      if (!response.body || !response.body.getReader) {
        throw new Error('Streaming downloads are not available in this browser.');
      }
      const reader = response.body.getReader();
      const decoder = new TextDecoder();
      let pending = '';
      try {
        while (true) {
          const result = await reader.read();
          pending += decoder.decode(result.value || new Uint8Array(), {stream: !result.done});
          let boundary;
          while ((boundary = pending.search(/\r?\n\r?\n/)) !== -1) {
            const frame = pending.slice(0, boundary);
            const delimiter = pending.slice(boundary).match(/^\r?\n\r?\n/)[0];
            pending = pending.slice(boundary + delimiter.length);
            const event = parseEventFrame(frame);
            if (event) onEvent(event);
          }
          if (result.done) break;
        }
        if (pending.trim()) {
          const event = parseEventFrame(pending);
          if (event) onEvent(event);
        }
      } finally {
        reader.releaseLock();
      }
    }

    async function installModel(model) {
      if (busy || installController) return;
      if (model.rating === 'too-big') {
        setNotice(model.reason || 'This model does not fit the measured resources.', 'error');
        return;
      }
      busy = true;
      installController = new AbortController();
      progress.hidden = false;
      progressText.textContent = 'Preparing ' + model.name + '…';
      progressFill.style.width = '0%';
      cancelInstall.hidden = false;
      syncDraw();
      setNotice('Installing ' + model.name + '. The download is verified before Kova uses it.');
      try {
        const response = await request(API + '/models/' + encodeURIComponent(model.id) + '/install', {
          method: 'POST', signal: installController.signal,
        });
        let completed = 0;
        let total = model.download_bytes || 0;
        let failure = '';
        let finished = false;
        await readSSE(response, event => {
          if (event.type === 'progress') {
            completed = Number(event.completed) || completed;
            total = Number(event.total) || total;
            progressText.textContent = (event.message || 'Downloading') + ' · ' + formatBytes(completed) + ' of ' + formatBytes(total);
            progressFill.style.width = total > 0 ? Math.min(100, completed / total * 100) + '%' : '0%';
          } else if (event.type === 'error') {
            failure = event.message || 'The model could not be installed.';
          } else if (event.type === 'done' && event.model === model.id) {
            finished = true;
            progressText.textContent = 'Model installed and verified.';
            progressFill.style.width = '100%';
          }
        });
        if (failure) throw new Error(failure);
        if (!finished) throw new Error('The model download ended before Kova confirmed installation.');
        await load();
        setNotice(model.name + ' installed and verified.', 'success');
      } catch (error) {
        if (error.name === 'AbortError') setNotice('Model download cancelled. A later attempt can resume verified partial files.');
        else setNotice(error.message, 'error');
      } finally {
        busy = false;
        installController = null;
        progress.hidden = true;
        cancelInstall.hidden = true;
        syncDraw();
        if (!closed) await load();
      }
    }

    async function generateImage() {
      const text = prompt.value.trim();
      if (!text || !drawAllowed()) return;
      if (text.length > 2000) {
        setNotice('Keep the image description under 2000 characters.', 'error');
        return;
      }
      const payload = {prompt: text};
      if (size.value) payload.size = size.value;
      if (backendSupports('seed', backendUsesLocalModel())) {
        const seedText = seed.value.trim();
        if (seedText) {
          const value = Number(seedText);
          if (!Number.isInteger(value) || value < 0 || value > 2147483647) {
            setNotice('Seed must be a whole number from 0 to 2147483647.', 'error');
            return;
          }
          payload.seed = value;
        }
      }
      if (backendSupports('steps', backendUsesLocalModel())) {
        const stepsText = steps.value.trim();
        if (stepsText) {
          const value = Number(stepsText);
          if (!Number.isInteger(value) || value < 1 || value > 60) {
            setNotice('Steps must be a whole number from 1 to 60.', 'error');
            return;
          }
          payload.steps = value;
        }
      }
      if (backendSupports('negative_prompt', backendUsesLocalModel())) {
        const negativeText = negative.value.trim();
        if (negativeText.length > 2000) {
          setNotice('Keep the negative prompt under 2000 characters.', 'error');
          return;
        }
        if (negativeText) payload.negative = negativeText;
      }
      busy = true;
      syncDraw();
      progress.hidden = false;
      progress.setAttribute('aria-busy', 'true');
      progressTrack.hidden = true;
      cancelInstall.hidden = true;
      progressText.textContent = 'Generating image…';
      progressFill.style.width = '0%';
      setNotice(backendIsRemote()
        ? 'Sending this prompt to the selected remote image backend. The generated file is saved in your local gallery.'
        : backendUsesLocalModel()
          ? 'Generating locally on this computer. Prompts and pictures stay local.'
          : 'Sending this prompt to a configured loopback image backend. The generated file is saved locally.');
      try {
        const row = await json(API + '/generate', {
          method: 'POST',
          body: JSON.stringify(payload),
        });
        if (closed) return;
        gallery = [row, ...gallery.filter(item => item.name !== row.name)];
        renderGallery();
        setNotice('Image generated and saved to your local gallery.', 'success');
      } catch (error) {
        if (!closed) setNotice(error.message, 'error');
      } finally {
        busy = false;
        progress.setAttribute('aria-busy', 'false');
        progressTrack.hidden = false;
        progress.hidden = true;
        syncDraw();
        if (!closed) await loadStatus();
      }
    }



    async function loadStatus() {
      const version = ++loadVersion;
      try {
        const next = await json(API);
        if (closed || version !== loadVersion) return;
        status = next;
        renderModels();
        syncDraw();
      } catch (error) {
        if (!closed && version === loadVersion) setNotice(error.message, 'error');
      }
    }

    async function load() {
      const version = ++loadVersion;
      refresh.disabled = true;
      try {
        const values = await Promise.all([json(API), json(API + '/gallery')]);
        if (closed || version !== loadVersion) return;
        status = values[0];
        gallery = Array.isArray(values[1]) ? values[1] : [];
        renderModels();
        renderGallery();
        syncDraw();
        if (backendIsRemote()) setNotice('Prompts are sent to the selected remote image backend; generated files are saved in the local gallery.', 'warning');
        else if (backendUsesLocalModel() && status.engine && status.engine.ready) setNotice('Pictures are generated on this computer. Prompts and pictures stay local.');
        else if (status.engine && status.engine.ready) setNotice('The configured loopback image backend stays on this computer.');
        else setNotice(status.engine && status.engine.help || 'Set up an image backend to start drawing.', 'warning');
      } catch (error) {
        if (!closed && version === loadVersion) setNotice(error.message, 'error');
      } finally {
        refresh.disabled = false;
      }
    }

    function dispose() {
      closed = true;
      if (installController) installController.abort();
    }

    return {root, load, dispose};
  }

  function formatBytes(value) {
    const bytes = Math.max(0, Number(value) || 0);
    if (bytes < 1024 ** 3) return Math.round(bytes / 1024 ** 2) + ' MB';
    return (bytes / 1024 ** 3).toFixed(1) + ' GB';
  }

  function open() {
    if (!window.KovaPanel || typeof window.KovaPanel.open !== 'function') {
      window.KovaToast?.show?.('The Images panel is not available in this client.', {severity: 'error'});
      return;
    }
    const workspace = createWorkspace();
    window.KovaPanel.open({
      key: KEY,
      title: 'Images',
      node: workspace.root,
      onClose: workspace.dispose,
      onSelect: () => void workspace.load(),
    });
  }

  window.KovaImages = {open, parseEventFrame};
  const opener = document.getElementById('open-images-workspace');
  if (opener) opener.addEventListener('click', open);
})();