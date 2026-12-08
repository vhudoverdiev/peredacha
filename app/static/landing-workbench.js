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
  const sectionSelect = form.querySelector('[data-landing-section-select]');
  const sections = [...form.querySelectorAll('[data-landing-section]')];
  const reset = document.querySelector('[data-landing-reset]');
  let device = 'desktop';
  let timer;

  function draft() {
    const values = new FormData(form);
    const text = {};
    const colors = {};
    const images = {};
    for (const field of textFields) {
      const value = field.value.trim();
      if (value !== field.dataset.default) text[field.name] = value;
    }
    for (const field of colorFields) {
      if (field.value !== field.dataset.default) colors[field.dataset.landingColor] = field.value;
    }
    for (const field of imageFields) {
      const key = field.dataset.landingImage;
      const file = field.files[0];
      if (file && /^image\/(png|jpeg|webp)$/.test(file.type) && file.size <= 4 * 1024 * 1024) images[key] = file;
      else if (values.get('reset_' + key) !== '1' && field.dataset.published) images[key] = field.dataset.published;
    }
    return {
      text, colors, images,
      hidden: values.getAll('hidden'),
      show_feature_descriptions: values.get('show_feature_descriptions') === '1',
    };
  }

  const initial = JSON.stringify(draft());
  function render() {
    const content = draft();
    frame.contentWindow?.renderLandingDraft?.(content);
    const changed = form.hasAttribute('data-unsaved') || imageFields.some(field => field.files.length) || JSON.stringify(content) !== initial;
    const label = changed ? 'Есть неопубликованные изменения' : 'Опубликованная версия';
    if (status.textContent !== label) status.textContent = label;
    reset.hidden = !changed;

  }

  function sizePreview() {
    const width = device === 'phone' ? 390 : 1280;
    const scale = Math.min(1, viewport.clientWidth / width);
    if (!scale || !viewport.clientHeight) return;
    frame.style.width = width + 'px';
    frame.style.height = viewport.clientHeight / scale + 'px';
    // CRM's desktop zoom also affects the document inside a WebKit iframe.
    // Cancel it there while preserving the preview's visible dimensions.
    const layoutWidth = Number.parseFloat(window.getComputedStyle(viewport).width);
    const hostZoom = viewport.getBoundingClientRect().width / layoutWidth || 1;
    const frameScale = scale * hostZoom;
    frame.style.zoom = String(1 / hostZoom);
    frame.style.transform = 'translateX(-' + (width * frameScale / 2) + 'px) scale(' + frameScale + ')';
  }

  function showPanel(key) {
    for (const button of panelButtons) button.setAttribute('aria-pressed', String(button.dataset.landingPanelButton === key));
    for (const panel of form.querySelectorAll('[data-landing-panel]')) panel.hidden = panel.dataset.landingPanel !== key;
  }

  function revealSection() {
    render();
    frame.contentWindow?.showLandingDraftSection?.(sectionSelect.value);
  }

  sectionSelect.addEventListener('change', () => {
    const current = sections.find(section => section.dataset.landingSection === sectionSelect.value);
    if (!current) return;
    for (const section of sections) section.open = section === current;
    revealSection();
  });
  form.querySelector('[data-landing-jump]').addEventListener('click', revealSection);
  for (const section of sections) {
    section.querySelector('summary').addEventListener('click', () => {
      if (!section.open) {
        sectionSelect.value = section.dataset.landingSection;
        revealSection();
      }
    });
  }
  reset.addEventListener('click', () => {
    if (!window.confirm('Сбросить неопубликованные изменения лендинга?')) return;
    if (form.hasAttribute('data-unsaved')) {
      window.location.assign(form.action);
      return;
    }
    const activeSection = sectionSelect.value;
    form.reset();
    sectionSelect.value = activeSection;
    render();
  });
  form.addEventListener('invalid', event => {
    const panel = event.target.closest('[data-landing-panel]');
    if (panel) showPanel(panel.dataset.landingPanel);
    const section = event.target.closest('[data-landing-section]');
    if (section) section.open = true;
  }, true);
  for (const button of panelButtons) button.addEventListener('click', () => showPanel(button.dataset.landingPanelButton));
  for (const button of deviceButtons) button.addEventListener('click', () => {
    device = button.dataset.landingDevice;
    for (const item of deviceButtons) item.setAttribute('aria-pressed', String(item === button));
    sizePreview();
  });
  form.addEventListener('input', () => {
    clearTimeout(timer);
    timer = setTimeout(render, 80);
  });
  form.addEventListener('change', render);
  frame.addEventListener('load', render);
  const observer = new ResizeObserver(() => {
    if (viewport.isConnected) sizePreview();
    else observer.disconnect();
  });
  observer.observe(viewport);
  showPanel('text');
  sizePreview();
  render();
})();
