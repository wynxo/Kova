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
    const aspectGroup = node('div', 'images-aspects');
    aspectGroup.setAttribute('role', 'group');
    aspectGroup.setAttribute('aria-label', 'Image aspect ratio');
    let selectedAspect = 'square';
    const aspectButtons = {};
    for (const [key, label] of [['square', 'Square'], ['portrait', 'Portrait'], ['landscape', 'Landscape']]) {
      const item = button(label, 'images-aspect', () => {
        selectedAspect = key;
        syncDraw();
      });
      item.setAttribute('aria-pressed', String(key === selectedAspect));
      aspectButtons[key] = item;
      aspectGroup.append(item);
    }
    const controls = node('div', 'images-draw-controls');
    const sizeLabel = node('label', 'images-size-label', 'Resolution');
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
    draw.append(drawHead, prompt, aspectGroup, controls, advanced, progress);

    const editingSettings = node('section', 'images-edit-settings');
    const editingSettingsHead = node('div', 'images-section-head');
    editingSettingsHead.append(node('h3', '', 'Markup-guided editing'));
    const editingHelp = node('p', 'images-muted',
      'Enable this only when the configured image server supports GPT Image markup edits. The original image stays unchanged.');
    const editingControls = node('div', 'images-edit-settings-controls');
    const editingEnabledLabel = node('label', 'images-edit-toggle');
    const editingEnabled = node('input');
    editingEnabled.type = 'checkbox';
    editingEnabled.setAttribute('aria-label', 'Enable markup-guided image editing');
    editingEnabledLabel.append(editingEnabled, node('span', '', 'Enable editing'));
    const editModelLabel = node('label', 'images-size-label', 'Edit model');
    const editModel = node('select', 'images-size');
    for (const [value, label] of [
      ['gpt-image-2.6-sunburst', 'GPT Image 2.6 · Sunburst (detail)'],
      ['gpt-image-2.6-flare', 'GPT Image 2.6 · Flare (fast iterations)'],
    ]) {
      const option = node('option', '', label);
      option.value = value;
      editModel.append(option);
    }
    editModelLabel.append(editModel);
    const saveEditSettings = button('Save edit settings', 'btn quiet small', () => void saveEditingSettings());
    editingControls.append(editingEnabledLabel, editModelLabel, saveEditSettings);
    editingSettings.append(editingSettingsHead, editingHelp, editingControls);

    const editor = node('section', 'images-editor');
    editor.hidden = true;
    const editorHead = node('div', 'images-section-head');
    editorHead.append(node('h3', '', 'Mark an area to edit'));
    const closeEditor = button('Close', 'btn quiet small', () => closeImageEditor());
    editorHead.append(closeEditor);
    const editorInstructions = node('p', 'images-muted',
      'Draw a circle or sketch over the part you want changed. The marks are a separate transparent layer; your original stays untouched.');
    const editorStage = node('div', 'images-editor-stage');
    const editorImage = node('img', 'images-editor-image');
    editorImage.alt = 'Original image being edited';
    const editorCanvas = node('canvas', 'images-editor-canvas');
    editorCanvas.setAttribute('aria-label', 'Annotation canvas. Draw over the area you want to change.');
    editorStage.append(editorImage, editorCanvas);
    const editorTools = node('div', 'images-editor-tools');
    const toolLabel = node('label', 'images-size-label', 'Marking tool');
    const markTool = node('select', 'images-size');
    for (const [value, label] of [['pen', 'Draw'], ['circle', 'Circle']]) {
      const option = node('option', '', label);
      option.value = value;
      markTool.append(option);
    }
    toolLabel.append(markTool);
    const undoMarks = button('Undo', 'btn quiet small', () => {
      strokes.pop();
      repaintMarks();
    });
    const clearMarks = button('Clear marks', 'btn quiet small', () => {
      strokes = [];
      repaintMarks();
    });
    editorTools.append(toolLabel, undoMarks, clearMarks);
    const editPrompt = node('textarea', 'images-prompt images-edit-prompt');
    editPrompt.rows = 3;
    editPrompt.maxLength = 2000;
    editPrompt.placeholder = 'Describe what to remove or add, and what should stay unchanged…';
    editPrompt.setAttribute('aria-label', 'Image edit instruction');
    const editActions = node('div', 'images-editor-actions');
    const applyEdit = button('Apply edit', 'btn primary', () => void submitImageEdit());
    editActions.append(applyEdit);
    editor.append(editorHead, editorInstructions, editorStage, editorTools, editPrompt, editActions);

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

    root.append(heading, notice, draw, editingSettings, editor, modelsSection, gallerySection);

    let status = null;
    let gallery = [];
    let busy = false;
    let installController = null;
    let closed = false;
    let loadVersion = 0;
    let editingSource = null;
    let strokes = [];
    let activeStroke = null;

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

    function aspectFor(sizeValue) {
      const match = /^(\d+)x(\d+)$/.exec(sizeValue || '');
      if (!match) return null;
      const width = Number(match[1]), height = Number(match[2]);
      return width === height ? 'square' : width < height ? 'portrait' : 'landscape';
    }

    function syncDraw() {
      const usesLocalModel = backendUsesLocalModel();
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
      const activeModel = status && status.models && status.models.find(item => item.id === status.active);
      const sizes = usesLocalModel ? (activeModel && activeModel.sizes || []) : SERVER_SIZES;
      const available = [...new Set(sizes)];
      if (!available.some(value => aspectFor(value) === selectedAspect)) {
        const previousAspect = aspectFor(size.value);
        selectedAspect = previousAspect && available.some(value => aspectFor(value) === previousAspect)
          ? previousAspect : (available.length ? aspectFor(available[0]) : 'square');
      }
      for (const [key, item] of Object.entries(aspectButtons)) {
        const hasSizes = available.some(value => aspectFor(value) === key);
        item.disabled = !hasSizes || busy;
        item.setAttribute('aria-pressed', String(key === selectedAspect));
      }
      const previousSize = size.value;
      size.replaceChildren();
      const choices = available.filter(value => aspectFor(value) === selectedAspect);
      for (const value of choices) {
        const option = node('option', '', value.replace('x', ' × '));
        option.value = value;
        size.append(option);
      }
      if (choices.includes(previousSize)) size.value = previousSize;
      else if (choices.length) size.value = choices[0];
      size.disabled = busy || !status || !status.engine || !status.engine.ready || choices.length === 0;
      generate.textContent = busy ? 'Working…' : 'Generate';

      const backend = status && status.backend;
      const configured = Boolean(status && status.engine && status.engine.source === 'server');
      editingSettings.hidden = !configured;
      if (configured && backend) {
        editingEnabled.checked = Boolean(backend.editing_enabled);
        const chosen = backend.edit_model;
        editModel.value = ['gpt-image-2.6-sunburst', 'gpt-image-2.6-flare'].includes(chosen)
          ? chosen : 'gpt-image-2.6-sunburst';
        saveEditSettings.disabled = busy;
        editingHelp.textContent = backend.remote
          ? 'The original image, transparent marks, and your instruction will be sent to this remote endpoint. Only enable this for a trusted server.'
          : 'The original image, transparent marks, and your instruction are sent to the configured loopback server on this computer.';
      }
      const canEdit = backendSupports('image_editing', false);
      editor.hidden = !editingSource;
      if (!canEdit && editingSource) closeImageEditor();
    }

    prompt.addEventListener('input', syncDraw);
    size.addEventListener('change', () => { selectedAspect = aspectFor(size.value) || selectedAspect; syncDraw(); });

    function renderModels() {
      modelsGrid.replaceChildren();
      const rows = status && status.models || [];
      modelsNote.textContent = !backendUsesLocalModel()
        ? 'The selected backend does not use these local image models.'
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
        if (backendSupports('image_editing', false)) {
          actions.append(button('Edit', 'btn quiet small', () => beginImageEdit(image)));
        }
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

    function saveEditingSettings() {
      if (!status || !status.engine || status.engine.source !== 'server') return;
      saveEditSettings.disabled = true;
      void json(API + '/settings', {
        method: 'PATCH',
        body: JSON.stringify({enabled: editingEnabled.checked, model: editModel.value}),
      }).then(result => {
        if (closed) return;
        status.backend = result.backend;
        syncDraw();
        renderGallery();
        setNotice(result.backend.capabilities.image_editing
          ? 'Markup-guided editing is enabled for ' + result.backend.edit_model + '.'
          : 'Markup-guided editing is off.', 'success');
      }).catch(error => {
        if (!closed) setNotice(error.message, 'error');
      }).finally(() => {
        saveEditSettings.disabled = false;
      });
    }

    function repaintMarks() {
      const context = editorCanvas.getContext('2d');
      if (!context || !editorCanvas.width || !editorCanvas.height) return;
      context.clearRect(0, 0, editorCanvas.width, editorCanvas.height);
      const color = getComputedStyle(root).getPropertyValue('--status-danger').trim() || 'currentColor';
      context.strokeStyle = color;
      context.lineWidth = Math.max(5, Math.min(editorCanvas.width, editorCanvas.height) * 0.008);
      context.lineCap = 'round';
      context.lineJoin = 'round';
      for (const stroke of strokes) {
        if (!stroke.points.length) continue;
        context.beginPath();
        if (stroke.tool === 'circle' && stroke.points.length > 1) {
          const first = stroke.points[0], last = stroke.points[stroke.points.length - 1];
          const left = Math.min(first.x, last.x), top = Math.min(first.y, last.y);
          const width = Math.abs(last.x - first.x), height = Math.abs(last.y - first.y);
          context.ellipse(left + width / 2, top + height / 2,
            Math.max(width / 2, 1), Math.max(height / 2, 1), 0, 0, Math.PI * 2);
        } else {
          context.moveTo(stroke.points[0].x, stroke.points[0].y);
          for (const point of stroke.points.slice(1)) context.lineTo(point.x, point.y);
          if (stroke.points.length === 1) context.lineTo(stroke.points[0].x + 1, stroke.points[0].y + 1);
        }
        context.stroke();
      }
      if (activeStroke) {
        strokes.push(activeStroke);
        repaintMarksWithoutActive();
        strokes.pop();
      }
      applyEdit.disabled = busy || !editingSource || strokes.length === 0;
      undoMarks.disabled = strokes.length === 0 || busy;
      clearMarks.disabled = strokes.length === 0 || busy;
    }

    function repaintMarksWithoutActive() {
      const context = editorCanvas.getContext('2d');
      if (!context) return;
      const stroke = strokes[strokes.length - 1];
      if (!stroke || stroke.points.length < 2) return;
      context.beginPath();
      if (stroke.tool === 'circle') {
        const first = stroke.points[0], last = stroke.points[stroke.points.length - 1];
        const left = Math.min(first.x, last.x), top = Math.min(first.y, last.y);
        const width = Math.abs(last.x - first.x), height = Math.abs(last.y - first.y);
        context.ellipse(left + width / 2, top + height / 2,
          Math.max(width / 2, 1), Math.max(height / 2, 1), 0, 0, Math.PI * 2);
      } else {
        context.moveTo(stroke.points[0].x, stroke.points[0].y);
        for (const point of stroke.points.slice(1)) context.lineTo(point.x, point.y);
      }
      context.stroke();
    }

    function pointOnCanvas(event) {
      const rect = editorCanvas.getBoundingClientRect();
      if (!rect.width || !rect.height) return null;
      return {
        x: Math.max(0, Math.min(editorCanvas.width, (event.clientX - rect.left) * editorCanvas.width / rect.width)),
        y: Math.max(0, Math.min(editorCanvas.height, (event.clientY - rect.top) * editorCanvas.height / rect.height)),
      };
    }

    editorCanvas.addEventListener('pointerdown', event => {
      if (busy || !editingSource || !editorCanvas.width) return;
      const point = pointOnCanvas(event);
      if (!point) return;
      event.preventDefault();
      editorCanvas.setPointerCapture(event.pointerId);
      activeStroke = {tool: markTool.value, points: [point]};
    });
    editorCanvas.addEventListener('pointermove', event => {
      if (!activeStroke) return;
      const point = pointOnCanvas(event);
      if (!point) return;
      event.preventDefault();
      activeStroke.points.push(point);
      const context = editorCanvas.getContext('2d');
      if (context) {
        context.clearRect(0, 0, editorCanvas.width, editorCanvas.height);
        const color = getComputedStyle(root).getPropertyValue('--status-danger').trim() || 'currentColor';
        context.strokeStyle = color;
        context.lineWidth = Math.max(5, Math.min(editorCanvas.width, editorCanvas.height) * 0.008);
        context.lineCap = 'round';
        context.lineJoin = 'round';
        repaintMarks();
      }
    });
    function finishMark(event) {
      if (!activeStroke) return;
      const point = pointOnCanvas(event);
      if (point) activeStroke.points.push(point);
      strokes.push(activeStroke);
      activeStroke = null;
      repaintMarks();
    }
    editorCanvas.addEventListener('pointerup', finishMark);
    editorCanvas.addEventListener('pointercancel', finishMark);
    editorCanvas.addEventListener('lostpointercapture', () => {
      if (activeStroke) {
        strokes.push(activeStroke);
        activeStroke = null;
        repaintMarks();
      }
    });

    function beginImageEdit(image) {
      if (!backendSupports('image_editing', false)) {
        setNotice('Enable a supported markup-edit model in Images settings before editing.', 'warning');
        return;
      }
      editingSource = image;
      strokes = [];
      activeStroke = null;
      editPrompt.value = '';
      applyEdit.disabled = true;
      editor.hidden = false;
      editorImage.onload = () => {
        const width = editorImage.naturalWidth, height = editorImage.naturalHeight;
        if (!width || !height || width * height > 16_777_216) {
          closeImageEditor();
          setNotice('This image exceeds the selected edit model’s 16.7 megapixel limit.', 'error');
          return;
        }
        editorStage.style.aspectRatio = width + ' / ' + height;
        editorCanvas.width = width;
        editorCanvas.height = height;
        repaintMarks();
      };
      editorImage.onerror = () => {
        closeImageEditor();
        setNotice('The original image could not be loaded from the local gallery.', 'error');
      };
      editorImage.src = API + '/files/' + encodeURIComponent(image.name);
      editor.scrollIntoView({block: 'nearest', behavior: 'smooth'});
    }

    function closeImageEditor() {
      editingSource = null;
      strokes = [];
      activeStroke = null;
      editor.hidden = true;
      editorImage.removeAttribute('src');
      editorCanvas.width = 0;
      editorCanvas.height = 0;
      editorStage.style.removeProperty('aspect-ratio');
      applyEdit.disabled = true;
    }

    async function submitImageEdit() {
      if (!editingSource || busy || strokes.length === 0) return;
      const instruction = editPrompt.value.trim();
      if (!instruction) {
        setNotice('Describe what should change inside the marked area and what should stay the same.', 'error');
        editPrompt.focus();
        return;
      }
      if (instruction.length > 2000) {
        setNotice('Keep the edit instruction under 2000 characters.', 'error');
        return;
      }
      const sourceName = editingSource.name;
      busy = true;
      syncDraw();
      applyEdit.disabled = true;
      applyEdit.textContent = 'Preparing…';
      try {
        const markupBlob = await new Promise(resolve => editorCanvas.toBlob(resolve, 'image/png'));
        if (!markupBlob) throw new Error('Kova could not encode the transparent annotation layer.');
        if (closed) return;
        const form = new FormData();
        form.append('source', sourceName);
        form.append('prompt', instruction);
        form.append('markup', markupBlob, 'markup.png');
        applyEdit.textContent = 'Editing…';
        setNotice('Sending the original image, transparent markup, and instruction to the configured image edit backend.', backendIsRemote() ? 'warning' : '');
        const row = await json(API + '/edit', {method: 'POST', body: form});
        if (closed) return;
        gallery = [row, ...gallery.filter(item => item.name !== row.name)];
        closeImageEditor();
        renderGallery();
        setNotice('Edited image saved as a new gallery item. The original was kept unchanged.', 'success');
      } catch (error) {
        if (!closed) setNotice(error.message, 'error');
      } finally {
        busy = false;
        applyEdit.textContent = 'Apply edit';
        if (!closed) {
          syncDraw();
          repaintMarks();
        }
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
        ? 'Sending this prompt to the selected remote image backend, which may be on another computer. The generated file is saved in your local gallery.'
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