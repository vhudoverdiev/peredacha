(() => {
  const form = document.getElementById('landing-content-form');
  const frame = document.querySelector('[data-landing-frame]');
  if (!form || !frame) return;

  const viewport = document.querySelector('[data-landing-viewport]');
  const status = document.querySelector('[data-landing-draft-status]');
  const textFields = [...form.querySelectorAll('[data-landing-text]')];
  const colorFields = [...form.querySelectorAll('[data-landing-color]')];
  const imageFields = [...form.querySelectorAll('[data-landing-image]')];
  const deviceButtons = [...document.querySelectorAll('[data-landing-device]')];
  const panelButtons = [...document.querySelectorAll('[data-landing-panel-button]')];
  const constructor = document.querySelector('[data-landing-constructor]');
  const shell = constructor.closest('[data-constructor-shell]');
  const sectionSelect = constructor.querySelector('[data-landing-section-select]');
  const inspector = constructor.querySelector('[data-landing-inspector]');
  const inspectorTitle = form.querySelector('[data-landing-inspector-title]');
  const expand = constructor.querySelector('[data-landing-expand]');
  const sections = [...form.querySelectorAll('[data-landing-section]')];
  const reset = document.querySelector('[data-landing-reset]');
  const activation = document.querySelector('[data-landing-activation]');
  const versionButtons = [...document.querySelectorAll('[data-landing-preview-version]')];
  let device = 'desktop';
  let previewVersion = 'custom';
  let timer;
  let pending;
  let revision = 0;
  let savedRevision = 0;
  let submitting = false;
  let previewFrame;
  let frameObserver;

  function draft() {
    const values = new FormData(form);
    const text = {};
    const images = {};
    for (const field of textFields) {
      const value = field.value.trim();
      if (value !== field.dataset.default) text[field.name] = value;
    }
    for (const field of imageFields) {
      const key = field.dataset.landingImage;
      const file = field.files[0];
      if (file && /^image\/(png|jpeg|webp)$/.test(file.type) && file.size <= 4 * 1024 * 1024) images[key] = file;
      else if (values.get('reset_' + key) !== '1' && field.dataset.savedImage) images[key] = field.dataset.savedImage;
    }
    const accent_overrides = {};
    for (const field of colorFields) {
      const key = field.dataset.landingColor;
      if (values.get('override_' + key) === '1') accent_overrides[key] = field.value;
    }
    const button_effects = {};
    for (const group of form.querySelectorAll('[data-landing-button-effects]')) {
      const key = group.dataset.landingButtonEffects;
      const style = {};
      if (values.get('custom_ink_' + key) === '1') style.ink = values.get('ink_' + key);
      if (values.get('font_' + key)) style.font = values.get('font_' + key);
      for (const level of ['shade', 'opacity', 'glow']) {
        const value = values.get(level + '_' + key);
        if (/^[0-9]{1,3}$/.test(value) && Number(value) <= 100) style[level] = Number(value);
      }
      button_effects[key] = style;
    }
    return {
      text, images, accent_overrides, button_effects, theme: values.get('theme'),
      destinations: Object.fromEntries([...values].filter(([key, value]) => key.startsWith('destination_') && value === 'demo')
        .map(([key, value]) => [key.slice('destination_'.length), value])),
      hidden: values.getAll('hidden'),
      show_feature_descriptions: values.get('show_feature_descriptions') === '1',
    };
  }

  function render() {
    frame.contentWindow?.renderLandingDraft?.(previewVersion === 'stock' ? {} : draft());
    frame.contentWindow?.enableLandingSelection?.(previewVersion === 'custom');
    schedulePreviewSize();
  }

  function schedulePreviewSize() {
    cancelAnimationFrame(previewFrame);
    previewFrame = requestAnimationFrame(sizePreview);
  }

  function sizePreview() {
    const phone = device === 'phone';
    const width = phone ? 390 : 1280;
    const visibleWidth = viewport.clientWidth - (phone ? 16 : 0);
    const visibleHeight = viewport.clientHeight - (phone ? 16 : 0);
    if (!visibleWidth || !visibleHeight) return;
    frame.style.width = width + 'px';
    const height = phone
      ? Math.max(844, frame.contentDocument?.querySelector('.page-shell')?.offsetHeight || 0)
      : visibleHeight / Math.min(1, visibleWidth / width);
    const scale = Math.min(1, visibleWidth / width, visibleHeight / height);
    frame.style.height = height + 'px';
    const layoutWidth = Number.parseFloat(window.getComputedStyle(viewport).width);
    const hostZoom = viewport.getBoundingClientRect().width / layoutWidth || 1;
    const frameScale = scale * hostZoom;
    frame.style.zoom = String(1 / hostZoom);
    frame.style.transform = 'translateX(-' + (width * frameScale / 2) + 'px) scale(' + frameScale + ')';
  }

  function saveDraft({keepalive = false} = {}) {
    clearTimeout(timer);
    if (submitting || pending || revision === savedRevision) return pending;
    const savingRevision = revision;
    const fields = new FormData(form);
    const uploads = imageFields.map(field => [field, field.files[0], fields.get('reset_' + field.name)]);
    fields.set('intent', 'draft');
    status.textContent = 'Сохраняем черновик…';
    pending = fetch(form.action, {
      method: 'POST', body: fields, credentials: 'same-origin',
      headers: {'Accept': 'application/json', 'X-Requested-With': 'XMLHttpRequest'},
      keepalive: keepalive && uploads.every(([, file]) => !file),
    }).then(async response => {
      const result = await response.json();
      if (!response.ok) throw new Error(result.errors?.join(' ') || 'Не удалось сохранить черновик.');
      savedRevision = savingRevision;
      for (const [field, file, resetValue] of uploads) {
        const container = field.parentElement;
        const resetOption = container.querySelector('[data-landing-image-reset]');
        const resetInput = resetOption.querySelector('input');
        field.dataset.savedImage = result.images[field.name] || '';
        if (file && field.files[0] === file) field.value = '';
        if (resetValue === '1' && resetInput.checked) resetInput.checked = false;
        resetOption.hidden = !field.dataset.savedImage;
        if (field.dataset.savedImage) container.querySelector('img').src = field.dataset.savedImage;
        else container.querySelector('img').src = container.querySelector('img').dataset.defaultSrc;
      }
      status.textContent = 'Черновик сохранён';
      render();
    }).catch(error => {
      status.textContent = error instanceof SyntaxError ? 'Не удалось сохранить черновик.' : error.message;
    }).finally(() => {
      pending = null;
      if (revision !== savingRevision) saveDraft();
    });
    return pending;
  }

  function queueSave() {
    revision += 1;
    reset.hidden = false;
    render();
    clearTimeout(timer);
    timer = setTimeout(saveDraft, 400);
  }

  function showPanels(keys, title) {
    inspectorTitle.textContent = title;
    for (const panel of form.querySelectorAll('[data-landing-panel]')) panel.hidden = !keys.includes(panel.dataset.landingPanel);
    if (!inspector.open) inspector.showModal();
    inspector.scrollTop = 0;
  }

  function showOptions(attribute, key) {
    for (const item of form.querySelectorAll('[' + attribute + ']')) {
      item.hidden = Boolean(key && item.getAttribute(attribute) !== key);
    }
  }

  function selectElement(key, kind) {
    const field = textFields.find(item => item.name === key);
    const section = kind === 'block' ? sections.find(item => item.dataset.landingSection === key)
      : field?.closest('[data-landing-section]');
    const accent = colorFields.find(item => item.dataset.landingColor === key);
    if (kind === 'image') {
      showOptions('data-landing-image-option', key);
      showPanels(['images'], 'Изображение');
    } else if (section || accent) {
      for (const item of sections) item.hidden = item !== section;
      showOptions('data-landing-text-option', kind === 'text' ? key : '');
      showOptions('data-landing-accent-option', key);
      const panels = section ? ['text'] : [];
      if (accent) panels.push('accent');
      const title = field?.parentElement.querySelector('.form-label').textContent
        || section?.dataset.landingSectionTitle || accent?.getAttribute('aria-label');
      showPanels(panels, key === 'tablet_glow' ? 'Изменить подсветку за планшетом' : title);
      if (section) sectionSelect.value = section.dataset.landingSection;
      else if (key === 'tablet_glow') sectionSelect.value = key;
    } else if (kind === 'block') {
      showPanels(['visibility'], 'Видимость');
    }
  }

  function setExpanded(enabled) {
    if (constructor.classList.contains('is-expanded') === enabled) return;
    shell.close();
    constructor.classList.toggle('is-expanded', enabled);
    if (enabled) shell.showModal();
    else {
      shell.show();
      expand.focus({preventScroll: true});
    }
    expand.textContent = enabled ? 'Вернуться к настройкам' : 'Открыть конструктор';
    expand.setAttribute('aria-pressed', String(enabled));
    if (enabled) versionButtons.find(button => button.dataset.landingPreviewVersion === 'custom')?.click();
    schedulePreviewSize();
  }

  sectionSelect.addEventListener('change', () => {
    if (!sectionSelect.value) return;
    versionButtons.find(button => button.dataset.landingPreviewVersion === 'custom')?.click();
    const key = sectionSelect.value;
    selectElement(key, 'block');
    requestAnimationFrame(() => frame.contentWindow?.showLandingDraftSection?.(key));
  });
  for (const button of form.querySelectorAll('[data-landing-inspector-close]')) {
    button.addEventListener('click', () => inspector.close());
  }
  inspector.addEventListener('close', () => {
    sectionSelect.value = '';
    saveDraft();
    frame.contentWindow?.clearLandingSelection?.();
  });
  expand.addEventListener('click', () => setExpanded(!constructor.classList.contains('is-expanded')));
  shell.addEventListener('cancel', event => {
    if (event.target !== shell) return;
    event.preventDefault();
    setExpanded(false);
  });
  reset.addEventListener('click', async () => {
    if (!(await window.crmShowConfirm?.({title: 'Сбросить черновик?', message: 'Черновик своей версии вернётся к исходному оформлению. Версия на сайте останется прежней до публикации.', okText: 'Сбросить'}))) return;
    submitting = true;
    clearTimeout(timer);
    await pending;
    const resetForm = document.createElement('form');
    resetForm.method = 'post';
    resetForm.action = form.action;
    for (const [name, value] of [['csrf_token', form.elements.csrf_token.value], ['intent', 'reset']]) {
      const field = document.createElement('input');
      field.type = 'hidden';
      field.name = name;
      field.value = value;
      resetForm.append(field);
    }
    document.body.append(resetForm);
    resetForm.submit();
  });
  form.addEventListener('submit', async event => {
    if (submitting) return;
    event.preventDefault();
    submitting = true;
    clearTimeout(timer);
    await pending;
    HTMLFormElement.prototype.submit.call(form);
  });
  activation?.addEventListener('submit', async event => {
    if (submitting) return;
    if (revision === savedRevision && !pending) return;
    event.preventDefault();
    clearTimeout(timer);
    await pending;
    await saveDraft();
    if (revision !== savedRevision) return;
    submitting = true;
    activation.requestSubmit(event.submitter);
  });
  for (const button of panelButtons) button.addEventListener('click', () => {
    button.closest('details').open = false;
    showOptions('data-landing-image-option', '');
    showPanels([button.dataset.landingPanelButton], button.textContent);
  });
  for (const button of deviceButtons) button.addEventListener('click', () => {
    device = button.dataset.landingDevice;
    for (const item of deviceButtons) item.setAttribute('aria-pressed', String(item === button));
    viewport.classList.toggle('is-phone-preview', device === 'phone');
    frame.contentWindow?.setLandingPhonePreview?.(device === 'phone');
    if (device === 'phone') {
      frame.contentWindow?.scrollTo(0, 0);
      viewport.closest('.landing-preview-panel')?.scrollIntoView({block: 'center', behavior: 'instant'});
    }
    schedulePreviewSize();
  });
  for (const button of versionButtons) button.addEventListener('click', () => {
    button.closest('details').open = false;
    previewVersion = button.dataset.landingPreviewVersion;
    if (previewVersion === 'stock' && inspector.open) inspector.close();
    for (const item of versionButtons) item.setAttribute('aria-pressed', String(item === button));
    render();
  });
  form.addEventListener('input', event => {
    const field = event.target;
    if (field.matches('[data-landing-color]')) {
      form.elements['override_' + field.dataset.landingColor].checked = true;
      queueSave();
    } else if (field.name.startsWith('ink_')) {
      form.elements['custom_' + field.name].checked = true;
      queueSave();
    } else if (field.matches('[data-landing-text]') || field.closest('[data-landing-button-effects]')) queueSave();
  });
  form.addEventListener('change', event => {
    if (event.target.matches('[data-landing-text]')) return;
    if (event.target.matches('[data-landing-color]')) {
      form.elements['override_' + event.target.dataset.landingColor].checked = true;
    }
    if (event.target.matches('[data-landing-destination]')) {
      const field = form.elements[event.target.dataset.landingDestination];
      if (field.value === field.dataset.default || field.value === 'Перейти в демо-доступ') {
        field.value = event.target.value === 'demo' ? 'Перейти в демо-доступ' : field.dataset.default;
      }
    }
    if (event.target.name) {
      queueSave();
      if (event.target.type === 'file') saveDraft();
    }
  });
  for (const button of form.querySelectorAll('[data-landing-reset-button]')) {
    button.addEventListener('click', () => {
      const group = button.closest('[data-landing-button-effects]');
      const key = group.dataset.landingButtonEffects;
      form.elements['override_' + key].checked = false;
      const color = form.elements['color_' + key];
      color.value = color.dataset.default;
      for (const field of group.querySelectorAll('input, select')) {
        if (field.type === 'checkbox') field.checked = false;
        else field.value = field.type === 'color' ? '#ffffff' : '';
      }
      queueSave();
    });
  }
  form.addEventListener('focusout', () => saveDraft());
  window.addEventListener('pagehide', () => saveDraft({keepalive: true}));
  document.addEventListener('visibilitychange', () => {
    if (document.visibilityState === 'hidden') saveDraft({keepalive: true});
  });
  frame.addEventListener('load', () => {
    frameObserver?.disconnect();
    frame.contentWindow?.setLandingEditHandlers?.(selectElement, () => setExpanded(false));
    frame.contentWindow?.setLandingPhonePreview?.(device === 'phone');
    const page = frame.contentDocument?.querySelector('.page-shell');
    if (page) {
      frameObserver = new ResizeObserver(() => {
        if (frame.isConnected) schedulePreviewSize();
        else frameObserver.disconnect();
      });
      frameObserver.observe(page);
    }
    render();
  });
  const observer = new ResizeObserver(() => {
    if (viewport.isConnected) schedulePreviewSize();
    else observer.disconnect();
  });
  observer.observe(viewport);
  render();
})();
