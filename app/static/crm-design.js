(() => {
  const targets = {
    accent: '.btn-primary, .btn-success, .crm-ai-launch',
    title: '.page-title, .section-title, .objects-title, .dashboard-title',
    header: '.app-topbar, .objects-topbar, .mobile-shell-topbar',
    sidebar: '.app-sidebar, .mobile-bottom-nav, .mobile-bottom-nav-root',
    surface: '.content-card, .apartment-card, .object-card, .dashboard-handover-item, .table',
  };
  const keys = ['page', ...Object.keys(targets), 'radius'];

  const buttonSelector = 'button, input[type="submit"], input[type="button"], a.btn, a[role="button"], a.object-action';
  const root = document.documentElement.dataset.demoRoot || '';
  const defaultLogo = root + '/static/brand-logo.png';
  let activeDesign = {};

  function logoUrl(filename, fallback = defaultLogo) {
    return /^[a-f0-9]{64}\.webp$/.test(filename || '') ? root + '/crm-design-assets/' + filename : fallback;
  }

  function buttonKey(button) {
    const action = button.getAttribute('href') || button.form?.getAttribute('action') || '';
    const path = new URL(action || location.pathname, location.href).pathname.replace(/\/\d+(?=\/|$)/g, '/:id');
    const label = button.getAttribute('aria-label') || button.title || button.value || button.textContent;
    const signature = [location.pathname.replace(/\/\d+(?=\/|$)/g, '/:id'), path, button.name,
      label.trim().replace(/\s+/g, ' ')].join('|');
    let hash = 2166136261;
    for (const character of signature) hash = Math.imul(hash ^ character.charCodeAt(0), 16777619);
    return (hash >>> 0).toString(16).padStart(8, '0');
  }

  function buttonStyle(value) {
    if (value === 'stock') return {};
    return typeof value === 'string' ? {color: value} : value || {};
  }

  function paintButton(node, prefix, style) {
    const color = style.color;
    node.style.setProperty(prefix, color);
    node.style.setProperty(prefix + '-ink', style.ink || readableInk(color));
    node.style.setProperty(prefix + '-shade', (style.shade ?? 14) + '%');
    node.style.setProperty(prefix + '-opacity', (style.opacity ?? 100) + '%');
    node.style.setProperty(prefix + '-glow', (style.glow ?? 0) + '%');
  }

  function logoFor(design, slot) {
    const header = ['news', 'tab'].includes(slot) ? design.logos?.header : undefined;
    return design.logos?.[slot] || header || design.logo;
  }

  function applyElements() {
    for (const logo of document.querySelectorAll('img[data-crm-logo]')) {
      const src = logoUrl(logoFor(activeDesign, logo.dataset.crmLogo), logo.dataset.defaultLogo);
      if (logo.getAttribute('src') !== src) logo.src = src;
    }
    const favicon = document.querySelector('[data-crm-tab-logo]');
    if (favicon) {
      const filename = logoFor(activeDesign, 'tab');
      const src = filename ? logoUrl(filename) + '?format=favicon&v=3' : favicon.dataset.defaultLogo;
      favicon.type = 'image/png';
      favicon.sizes.value = filename ? '64x64' : 'any';
      if (favicon.getAttribute('href') !== src) favicon.href = src;
    }
    const buttons = activeDesign.buttons || {};
    const selector = Object.keys(buttons).length ? buttonSelector : '[data-crm-design-button], [data-crm-design-button-stock]';
    for (const button of document.querySelectorAll(selector)) {
      if (button.closest('[data-crm-design-editor]')) continue;
      const setting = buttons[buttonKey(button)];
      button.toggleAttribute('data-crm-design-button-stock', setting === 'stock');
      const style = buttonStyle(setting);
      const customized = Object.keys(style).length > 0;
      button.toggleAttribute('data-crm-design-button', customized);
      if (customized) {
        paintButton(button, '--crm-design-button', {
          color: activeDesign.accent || '#68a71a', ...activeDesign.accent_effects, ...style,
        });
      }

    }
  }

  function readableInk(hex) {
    const [red, green, blue] = hex.slice(1).match(/../g).map(pair => parseInt(pair, 16) / 255)
      .map(value => value <= .04045 ? value / 12.92 : ((value + .055) / 1.055) ** 2.4);
    return .2126 * red + .7152 * green + .0722 * blue > .179 ? '#111' : '#fff';
  }

  function apply(design) {
    activeDesign = design;
    for (const key of keys) {
      const value = design[key];
      const isColor = typeof value === 'string' && /^#[a-f0-9]{6}$/i.test(value);
      const isRadius = key === 'radius' && Number.isInteger(value) && value >= 0 && value <= 36;
      const name = '--crm-design-' + key;
      document.body.toggleAttribute('data-crm-design-' + key, isColor || isRadius);
      if (isColor) {
        document.body.style.setProperty(name, value);
        document.body.style.setProperty(name + '-ink', readableInk(value));
      } else {
        document.body.style.removeProperty(name + '-ink');
        if (isRadius) document.body.style.setProperty(name, value + 'px');
        else document.body.style.removeProperty(name);
      }
    }
    if (design.accent || design.accent_effects) {
      document.body.setAttribute('data-crm-design-accent', '');
      paintButton(document.body, '--crm-design-accent', {color: design.accent || '#68a71a', ...design.accent_effects});
    }
    applyElements();
  }

  apply(JSON.parse(document.body.dataset.crmDesign || '{}'));

  new MutationObserver(records => {
    if ((activeDesign.logo || Object.keys(activeDesign.logos || {}).length || Object.keys(activeDesign.buttons || {}).length) &&
        records.some(record => [...record.addedNodes].some(node => node.nodeType === 1))) applyElements();
  }).observe(document.body, {childList: true, subtree: true});

  if (document.body.hasAttribute('data-crm-design-preview') && window.parent !== window) {
    let hovered;
    const pick = target => {
      const logo = target.closest('[data-crm-logo]');
      if (logo) return ['logo', logo];
      const button = target.closest(buttonSelector);
      if (button) return ['button', button];
      for (const [key, selector] of Object.entries(targets)) {
        const node = target.closest(selector);
        if (node) return [key, node];
      }
      return ['page', target.closest('main') || document.body];
    };
    document.addEventListener('pointerover', event => {
      const [, node] = pick(event.target);
      if (node === hovered) return;
      hovered?.removeAttribute('data-design-hover');
      node.setAttribute('data-design-hover', '');
      hovered = node;
    });
    document.addEventListener('click', event => {
      const [key, node] = pick(event.target);
      event.preventDefault();
      event.stopImmediatePropagation();
      const item = key === 'button' ? buttonKey(node) : undefined;
      const label = key === 'button' ? (node.getAttribute('aria-label') || node.title || node.value || node.textContent).trim() : node.dataset.crmLogo;
      window.parent.postMessage({type: 'crm-design-select', key, item, label}, location.origin);
    }, true);
    document.addEventListener('submit', event => event.preventDefault(), true);
    window.addEventListener('message', event => {
      if (event.origin === location.origin && event.source === window.parent && event.data?.type === 'crm-design-draft') {
        apply(event.data.design);
      }
    });
    return;
  }

  function startEditor() {
    const editor = document.querySelector('[data-crm-design-editor]');
    if (!editor) return;
    const shell = editor.closest('[data-constructor-shell]');
    const frame = editor.querySelector('[data-design-frame]');
    const dialog = editor.querySelector('[data-design-dialog]');
    const status = editor.querySelector('[data-design-status]');
    const expand = editor.querySelector('[data-design-expand]');
    const publish = editor.querySelector('[data-design-publish]');
    const reset = editor.querySelector('[data-design-reset]');
    const fields = [...editor.querySelectorAll('[data-design-field]')];
    let design = JSON.parse(editor.dataset.draft);
    let published = JSON.parse(editor.dataset.publishedDesign);
    let comparing = false;
    const compare = editor.querySelector('[data-design-compare]');
    let active;
    let selectedButton;
    let uploading = false;
    const logoSlot = editor.querySelector('[data-design-logo-slot]');
    let timer;
    let pending = Promise.resolve();
    let dirty = false;

    function sendPreview() {
      frame.contentWindow?.postMessage({type: 'crm-design-draft', design: comparing ? published : design}, location.origin);
    }

    function setComparison(enabled) {
      comparing = enabled;
      compare.setAttribute('aria-pressed', String(enabled));
      compare.textContent = enabled ? 'Вернуться к черновику' : 'Показать опубликованный дизайн';
      sendPreview();
    }

    compare.addEventListener('click', () => setComparison(!comparing));
    const viewports = [...editor.querySelectorAll('[data-design-viewport]')];
    const pagePicker = editor.querySelector('[data-design-page]');
    let device = 'desktop';
    function loadPreview() {
      const url = new URL(pagePicker.value, location.origin);
      url.searchParams.set('_crm_design_device', device);
      if (frame.getAttribute('src') !== url.pathname + url.search) frame.src = url.pathname + url.search;
    }
    for (const button of viewports) button.addEventListener('click', () => {
      device = button.dataset.designViewport;
      frame.classList.toggle('is-phone-preview', device === 'phone');
      loadPreview();
      for (const item of viewports) item.setAttribute('aria-pressed', String(item === button));
    });

    function previewLogoSlot() {
      const slot = logoSlot.value;
      const filename = logoFor(design, slot);
      logoSlot.closest('[data-design-field]').querySelector('img').src = logoUrl(filename);
    }
    logoSlot.addEventListener('change', previewLogoSlot);

    function currentButtonStyle(key) {
      if (key === 'button') return {
        color: design.accent || '#68a71a', ...design.accent_effects, ...buttonStyle(design.buttons?.[selectedButton]),
      };
      return {color: design.accent || '#68a71a', ...design.accent_effects};
    }

    function refreshButtonFields(key) {
      const style = currentButtonStyle(key);
      const saved = key === 'button' ? buttonStyle(design.buttons?.[selectedButton]) : design.accent_effects;
      for (const resetField of active.querySelectorAll('[data-reset-button-style]')) {
        const prop = resetField.dataset.resetButtonStyle;
        resetField.disabled = (key === 'accent' && prop === 'color' ? design.accent : saved?.[prop]) === undefined;
      }
      const inherit = active.querySelector('[data-design-inherit-button]');
      if (inherit) inherit.disabled = !Object.hasOwn(design.buttons || {}, selectedButton);
      dialog.querySelector('[data-design-default]').textContent = 'Вернуть исходный вид';
      for (const field of active.querySelectorAll('[data-button-style]')) {
        const prop = field.dataset.buttonStyle;
        field.value = style[prop] ?? (prop === 'ink' ? readableInk(style.color) : field.dataset.default);
        const output = active.querySelector('[data-button-output="' + prop + '"]');
        if (output) output.textContent = field.value + '%';
      }
    }

    function setButtonEffect(key, prop, value) {
      if (key === 'button') {
        const next = {...buttonStyle(design.buttons?.[selectedButton])};
        if (value === undefined) delete next[prop];
        else next[prop] = value;
        design.buttons = {...design.buttons};
        if (Object.keys(next).length) design.buttons[selectedButton] = next;
        else delete design.buttons[selectedButton];
      } else if (prop === 'color') {
        if (value === undefined) delete design.accent;
        else design.accent = value;
      } else {
        const next = {...design.accent_effects};
        if (value === undefined) delete next[prop];
        else next[prop] = value;
        if (Object.keys(next).length) design.accent_effects = next;
        else delete design.accent_effects;
      }
    }

    function show(key, item = selectedButton, buttonLabel) {
      if (key === 'button' && !/^[a-f0-9]{8}$/.test(item || '')) return;
      selectedButton = key === 'button' ? item : undefined;
      active = fields.find(field => field.dataset.designField === key);
      if (!active) return;
      if (comparing) setComparison(false);
      for (const field of fields) field.hidden = field !== active;
      const label = active.querySelector('span').textContent;
      dialog.querySelector('[data-design-default]').textContent = 'По умолчанию';
      dialog.querySelector('[data-design-title]').textContent = buttonLabel && key === 'button'
        ? 'Оформление кнопки «' + buttonLabel.slice(0, 100) + '»' : label;
      const input = active.querySelector('input');
      if (key === 'logo') {
        input.value = '';
        if ([...logoSlot.options].some(option => option.value === buttonLabel)) logoSlot.value = buttonLabel;
        previewLogoSlot();
      } else if (key === 'button' || key === 'accent') {
        refreshButtonFields(key);
      } else {
        input.value = design[key] ?? input.dataset.default;
      }
      if (!dialog.open) dialog.showModal();
      input.focus();
    }

    function request(action) {
      const snapshot = structuredClone(design);
      pending = pending.catch(() => {}).then(async () => {
        const response = await fetch(editor.dataset.url, {
          method: 'POST', credentials: 'same-origin',
          headers: {'Content-Type': 'application/json', 'X-CSRFToken': editor.dataset.csrf},
          body: JSON.stringify({action, design: snapshot}),
        });
        if (!response.ok) throw new Error('Не удалось сохранить изменения');
        return response.json();
      });
      return pending;
    }

    function save() {
      clearTimeout(timer);
      if (!dirty) return;
      dirty = false;
      request('draft').then(() => { status.textContent = 'Черновик сохранён'; })
        .catch(error => { dirty = true; status.textContent = error.message; });
    }

    function change() {
      if (comparing) setComparison(false);
      else sendPreview();
      dirty = true;
      status.textContent = 'Сохраняем черновик…';
      clearTimeout(timer);
      timer = setTimeout(save, 350);
    }

    editor.addEventListener('click', event => {
      const button = event.target.closest('[data-design-key]');
      if (button) {
        button.closest('details').open = false;
        show(button.dataset.designKey, undefined, button.dataset.designLogoTarget);
      }
      const resetField = event.target.closest('[data-reset-button-style]');
      if (resetField && active) {
        const key = active.dataset.designField;
        setButtonEffect(key, resetField.dataset.resetButtonStyle, undefined);
        refreshButtonFields(key);
        change();
      }
      if (event.target.closest('[data-design-inherit-button]') && selectedButton) {
        delete design.buttons?.[selectedButton];
        refreshButtonFields('button');
        change();
      }
      if (event.target.closest('[data-design-close]')) dialog.close();
    });
    dialog.addEventListener('input', event => {
      const field = event.target.closest('[data-design-field]');
      if (!field || event.target.type === 'file' || event.target === logoSlot) return;
      const key = field.dataset.designField;
      const prop = event.target.dataset.buttonStyle;
      if (prop) {
        setButtonEffect(key, prop, event.target.type === 'range' ? Number(event.target.value) : event.target.value);
        refreshButtonFields(key);
      } else {
        design[field.dataset.designField] = event.target.type === 'range' ? Number(event.target.value) : event.target.value;
      }
      change();
    });
    dialog.addEventListener('change', async event => {
      if (event.target.type !== 'file' || !event.target.files[0] || uploading) return;
      uploading = true;
      publish.disabled = reset.disabled = true;
      const upload = event.target;
      const slot = logoSlot.value;
      upload.disabled = true;
      const data = new FormData();
      data.set('action', 'upload_logo');
      data.set('logo', upload.files[0]);
      try {
        const response = await fetch(editor.dataset.url, {
          method: 'POST', body: data, headers: {'X-CSRFToken': editor.dataset.csrf},
        });
        const result = await response.json();
        if (!response.ok) throw new Error(result.message || 'Не удалось загрузить логотип');
        if (slot === 'default') design.logo = result.logo;
        else design.logos = {...design.logos, [slot]: result.logo};
        previewLogoSlot();
        change();
      } catch (error) {
        status.textContent = error.message;
        window.showCrmNotice?.(error.message, 'danger');
      } finally {
        upload.disabled = false;
        publish.disabled = reset.disabled = false;
        uploading = false;
      }
    });
    dialog.addEventListener('close', save);
    editor.querySelector('[data-design-default]').addEventListener('click', () => {
      if (!active) return;
      const key = active.dataset.designField;
      if (key === 'button') design.buttons = {...design.buttons, [selectedButton]: 'stock'};
      else if (key === 'accent') {
        delete design.accent;
        delete design.accent_effects;
      }
      else if (key === 'logo' && logoSlot.value !== 'default') delete design.logos?.[logoSlot.value];
      else delete design[key];
      show(key);
      change();
    });
    editor.querySelector('[data-design-stock]').addEventListener('click', () => {
      design = {};
      change();
    });
    pagePicker.addEventListener('change', loadPreview);
    frame.addEventListener('load', sendPreview);
    window.addEventListener('message', event => {
      if (event.origin === location.origin && event.source === frame.contentWindow && event.data?.type === 'crm-design-select') {
        show(event.data.key, event.data.item, event.data.label);
      }
    });
    function setExpanded(enabled) {
      shell.close();
      editor.classList.toggle('is-expanded', enabled);
      if (enabled) shell.showModal();
      else {
        shell.show();
        expand.focus({preventScroll: true});
      }
      expand.textContent = enabled ? 'Вернуться к настройкам' : 'Открыть конструктор';
      expand.setAttribute('aria-pressed', String(enabled));
    }
    expand.addEventListener('click', () => setExpanded(!editor.classList.contains('is-expanded')));
    shell.addEventListener('cancel', event => {
      if (event.target !== shell) return;
      event.preventDefault();
      setExpanded(false);
    });
    for (const [button, action] of [[publish, 'publish'], [reset, 'reset']]) {
      button.addEventListener('click', async () => {
        if (action === 'reset' && !(await window.crmShowConfirm?.({title: 'Сбросить черновик?', message: 'Будет восстановлен опубликованный дизайн.', okText: 'Сбросить'}))) return;
        clearTimeout(timer);
        publish.disabled = reset.disabled = true;
        try {
          const result = await request(action);
          design = result.design;
          published = result.design;
          dirty = false;
          sendPreview();
          apply(design);
          if (action === 'publish' && navigator.serviceWorker) {
            const logos = Object.fromEntries(
              Object.entries({default: design.logo, ...design.logos})
                .filter(([, filename]) => filename)
                .map(([slot, filename]) => [slot, logoUrl(filename)]),
            );
            navigator.serviceWorker.ready.then(registration => {
              registration.active?.postMessage({type: 'crm-offline-logos', logos});
            });
          }
          status.textContent = action === 'publish' ? 'Дизайн опубликован' : 'Черновик сброшен';
        } catch (error) {
          status.textContent = error.message;
        } finally {
          publish.disabled = reset.disabled = false;
        }
      });
    }
    sendPreview();
  }

  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', startEditor);
  else startEditor();
})();
