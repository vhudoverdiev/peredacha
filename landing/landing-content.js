(() => {
  'use strict';

  const isPreview = location.pathname.startsWith('/settings/landing/preview/');
  const isLocal = ['localhost', '127.0.0.1'].includes(location.hostname);
  const isCurrentSite = ['crm-peredacha.ru', 'www.crm-peredacha.ru'].includes(location.hostname);
  const origins = isPreview || isCurrentSite ? [location.origin]
    : isLocal ? [location.origin, 'http://127.0.0.1:5080'] : ['https://lk-crm.akvilon.tech'];
  const root = document.documentElement;
  const textTargets = {
    page_title: 'title',
    brand_title: '.brand-title',
    brand_domain: '.brand-domain',
    header_button: '.header-link',
    hero_tag: '.hero-copy .eyebrow',
    hero_title: '.hero-copy h1',
    hero_lead: '.hero-lead',
    hero_button: '.hero-actions .button-primary',
    hero_trust: '.trust-line',
    modules_tag: '.modules-section .eyebrow',
    modules_title: '.modules-section .section-heading h2',
    founder_name: '.founder-identity strong',
    founder_role: '.founder-identity span',
    founder_tag: '.founder-tag',
    founder_quote: '.founder-quote-text',
    final_tag: '.founder-cta .eyebrow',
    final_title: '.founder-cta h2',
    final_body: '.founder-cta > p:not(.eyebrow)',
    final_button: '.founder-cta .button-primary',
  };
  const blockTargets = {
    hero_visual: '.hero-visual',
    tablet_glow: '.ambient--lime, .ambient--ring, .stage-ring',
    features: '.feature-grid',
    benefits: '.benefit-strip',
    modules: '.modules-section, .scroll-down',
    final: '.founder-section, .section-divider',
    founder: '.founder-card',
  };
  const imageTargets = {
    logo: '.brand-logo, .mobile-loading-logo',
    hero_image: '.tablet-screen img',
    portrait: '.founder-photo',
  };
  for (const [prefix, selector, count, heading] of [
    ['feature', '.feature-grid > .feature-item', 4, 'h2'],
    ['benefit', '.benefit-strip > .benefit-card', 4, 'h2'],
    ['module', '.module-grid > .module-card', 3, 'h3'],
  ]) {
    for (let index = 1; index <= count; index += 1) {
      const key = prefix + '_' + index;
      const card = selector + ':nth-child(' + index + ')';
      blockTargets[key] = card;
      textTargets[key + '_title'] = card + ' ' + heading;
      if (prefix !== 'benefit') textTargets[key + '_body'] = card + ' p';
    }
  }

  const textEditors = new Map();
  const displayedText = new Map();

  function textEditor(key) {
    if (key === 'page_description') {
      const description = document.querySelector('meta[name="description"]');
      const original = description?.content;
      return value => { if (description) description.content = value ?? original; };
    }
    const node = Object.hasOwn(textTargets, key) && document.querySelector(textTargets[key]);
    if (!node) return () => {};
    // Edit only the label inside a button, preserving its icon or arrow.
    const label = ['hero_trust', 'hero_button', 'final_button'].includes(key)
      ? Array.from(node.childNodes).find(child => child.nodeType === Node.TEXT_NODE && child.textContent.trim())
      : node;
    const original = label?.textContent;
    const brand = key === 'brand_title' ? document.querySelector('.brand') : null;
    const ariaLabel = brand?.getAttribute('aria-label');
    return value => {
      node.toggleAttribute('data-landing-edited', value !== undefined);
      if (label) label.textContent = value ?? original;
      if (brand) {
        if (value !== undefined || ariaLabel !== null) brand.setAttribute('aria-label', value === undefined ? ariaLabel : value || 'Главная');
        else brand.removeAttribute('aria-label');
      }
    };
  }

  const imageStates = new Map();
  function applyImage(key, selector, source, api, live) {
    let state = imageStates.get(key);
    if (!state && !source) return;
    if (!state) {
      const nodes = [...document.querySelectorAll(selector)].map(node => [node, node.getAttribute('src')]);
      const icons = key === 'logo' ? [...document.querySelectorAll('link[rel="icon"]')].map(node =>
        [node, node.getAttribute('href'), node.getAttribute('type'), node.getAttribute('sizes')]) : [];
      state = {nodes, icons};
      imageStates.set(key, state);
    }
    if (state.source === source) return;
    if (state.objectUrl) URL.revokeObjectURL(state.objectUrl);
    state.source = source;
    state.objectUrl = live && source && typeof source === 'object' ? URL.createObjectURL(source) : null;
    const path = typeof source === 'string' && /^\/landing-content\/assets\/[a-f0-9]{64}\.webp$/.test(source);
    const draftPath = live && typeof source === 'string' && /^\/settings\/landing\/draft-assets\/[a-f0-9]{64}\.webp$/.test(source);
    const url = state.objectUrl || (path || draftPath ? new URL(source, api).href : null);
    for (const [node, original] of state.nodes) node.setAttribute('src', url ?? original);
    const favicon = path ? url + '?format=favicon&v=2' : url;
    for (const [node, href, type, sizes] of state.icons) {
      node.setAttribute('href', favicon ?? href);
      for (const [attr, value] of [['type', path ? 'image/png' : (url ? null : type)], ['sizes', path ? '64x64' : (url ? null : sizes)]]) {
        if (value === null) node.removeAttribute(attr);
        else node.setAttribute(attr, value);
      }
    }
  }

  function applyAccentOverrides(overrides) {
    for (const key of ['hero_button', 'final_button', 'tablet_glow']) {
      const property = '--landing-' + key.replaceAll('_', '-');
      const value = overrides?.[key];
      const valid = typeof value === 'string' && /^#[a-f0-9]{6}$/i.test(value);
      root.toggleAttribute('data' + property.slice(1), valid);
      if (!valid) {
        root.style.removeProperty(property);
        root.style.removeProperty(property + '-ink');
        continue;
      }
      root.style.setProperty(property, value);
      if (key === 'tablet_glow') continue;
      const channels = value.slice(1).match(/../g).map(pair => parseInt(pair, 16) / 255)
        .map(channel => channel <= .04045 ? channel / 12.92 : ((channel + .055) / 1.055) ** 2.4);
      const luminance = .2126 * channels[0] + .7152 * channels[1] + .0722 * channels[2];
      root.style.setProperty(property + '-ink', luminance > .179 ? '#000' : '#fff');
    }
  }

  const buttonFonts = new Map([
    ['system', 'system-ui, sans-serif'],
    ['arial', 'Arial, sans-serif'],
    ['georgia', 'Georgia, serif'],
  ]);

  function applyButtonEffects(effects, theme) {
    const blue = theme === 'blue' || theme === 'neutral';
    const isLevel = value => Number.isInteger(value) && value >= 0 && value <= 100;
    for (const key of ['hero_button', 'final_button']) {
      const button = document.querySelector(textTargets[key]);
      if (!button) continue;
      const {ink, font, shade, opacity, glow} = effects[key] || {};
      const customColor = root.style.getPropertyValue('--landing-' + key.replaceAll('_', '-'));
      const base = customColor || (blue ? '#4278ac' : '#8fd52b');
      const defaultEnd = customColor || (blue ? '#2e5e91' : '#76bf19');
      let background = '';
      if (isLevel(shade) || isLevel(opacity)) {
        const end = isLevel(shade) ? `color-mix(in srgb, black ${shade}%, ${base})` : defaultEnd;
        const alpha = isLevel(opacity) ? opacity : 100;
        background = `linear-gradient(135deg, color-mix(in srgb, ${base} ${alpha}%, transparent), color-mix(in srgb, ${end} ${alpha}%, transparent))`;
      }
      button.style.background = background;
      button.style.color = typeof ink === 'string' && /^#[a-f0-9]{6}$/i.test(ink) ? ink : '';
      button.style.fontFamily = buttonFonts.get(font) || '';
      button.style.boxShadow = isLevel(glow)
        ? (glow ? `0 0 28px color-mix(in srgb, ${base} ${glow}%, transparent)` : 'none')
        : '';
    }
  }

  const buttonLinks = new Map();

  function applyDestinations(destinations, api, demoUrl) {
    for (const key of ['hero_button', 'final_button']) {
      const button = document.querySelector(textTargets[key]);
      if (!button) continue;
      if (!buttonLinks.has(key)) buttonLinks.set(key, new URL('/login', api).href);
      const demo = destinations[key] === 'demo';
      button.toggleAttribute('data-landing-demo-link', demo);
      button.href = demo ? (demoUrl || new URL('/landing-demo', api).href) : buttonLinks.get(key);
    }
  }

  function applyContent({ text = {}, theme = 'brand', accent_overrides = {}, button_effects = {}, destinations = {}, demo_url = '', hidden = [], images = {}, show_feature_descriptions = false }, api, live = false) {
    applyDestinations(destinations, api, demo_url);
    const labels = {...text};
    for (const key of ['hero_button', 'final_button']) {
      if (destinations[key] === 'demo' && !Object.hasOwn(labels, key)) labels[key] = 'Перейти в демо-доступ';
      if (destinations[key] !== 'demo' && !Object.hasOwn(labels, key)) labels[key] = key === 'hero_button' ? 'Перейти в кабинет' : 'Начать работать';
    }
    text = labels;
    root.toggleAttribute('data-landing-feature-descriptions', show_feature_descriptions === true);
    for (const key of new Set([...displayedText.keys(), ...Object.keys(text)])) {
      const value = Object.hasOwn(text, key) ? text[key] : undefined;
      if (displayedText.get(key) === value) continue;
      if (!textEditors.has(key)) textEditors.set(key, textEditor(key));
      textEditors.get(key)(value);
      if (value === undefined) displayedText.delete(key);
      else displayedText.set(key, value);
    }
    root.toggleAttribute('data-landing-blue', theme === 'blue' || theme === 'neutral');

    applyAccentOverrides(accent_overrides);
    applyButtonEffects(button_effects, theme);

    // Combine overlapping rules, including the scroll shortcut tied to the modules.
    const visibility = new Map();
    for (const [key, selector] of Object.entries(blockTargets)) {
      document.querySelectorAll(selector).forEach(node => {
        visibility.set(node, Boolean(visibility.get(node) || hidden.includes(key)));
      });
    }
    for (const [node, hide] of visibility) {
      node.toggleAttribute('hidden', hide);
      node.toggleAttribute('data-landing-block', hide);
    }
    for (const [key, selector] of Object.entries(imageTargets)) {
      applyImage(key, selector, images[key], api, live);
    }
    window.dispatchEvent(new Event('resize'));
  }

  async function loadContent() {
    for (const origin of origins) {
      const api = new URL('/landing-content.json', origin);
      try {
        const response = await fetch(api, {credentials: 'omit', cache: 'no-store', signal: AbortSignal.timeout?.(12000)});
        if (!response.ok || !response.headers.get('Content-Type')?.includes('application/json')) continue;
        applyContent(await response.json(), api);
        return;
      } catch {
        // The bundled HTML remains usable when the CRM cannot be reached.
      }
    }
  }

  if (isPreview && new URLSearchParams(location.search).get('live') === '1') {
    let onSelect;
    let onExit;
    let activeElement;
    const editable = new Map();
    for (const [kind, targets] of [['block', blockTargets], ['image', imageTargets], ['text', textTargets]]) {
      for (const [key, selector] of Object.entries(targets)) {
        if (selector === 'title' || key === 'tablet_glow') continue;
        for (const node of document.querySelectorAll(selector)) {
          editable.set(node, {key, kind});
          node.setAttribute('data-landing-editable', '');
        }
      }
    }
    const glow = document.querySelector('.ambient--lime');
    const glowButton = document.createElement('button');
    glowButton.type = 'button';
    glowButton.className = 'landing-edit-glow';
    glowButton.textContent = 'Подсветка';
    if (glow) {
      glow.after(glowButton);
      editable.set(glowButton, {key: 'tablet_glow', kind: 'block'});
      glowButton.setAttribute('data-landing-editable', '');
    }
    window.setLandingEditHandlers = (select, exit) => { onSelect = select; onExit = exit; };
    window.clearLandingSelection = () => {
      activeElement?.removeAttribute('data-landing-selected');
      activeElement = null;
    };
    window.enableLandingSelection = enabled => {
      if (root.hasAttribute('data-landing-editing') === enabled) return;
      root.toggleAttribute('data-landing-editing', enabled);
      if (!enabled) window.clearLandingSelection();
      for (const node of editable.keys()) {
        if (!node.matches('a, button')) node.tabIndex = enabled ? 0 : -1;
      }
    };
    function selectFromEvent(event) {
      if (!root.hasAttribute('data-landing-editing')) return;
      const node = event.target.closest('[data-landing-editable]');
      let target = editable.get(node);
      if (!target && event.type === 'click' && glow?.getClientRects().length) {
        const bounds = glow.getBoundingClientRect();
        if (event.clientX >= bounds.left && event.clientX <= bounds.right &&
            event.clientY >= bounds.top && event.clientY <= bounds.bottom) {
          target = editable.get(glowButton);
        }
      }
      if (!target) return;
      event.preventDefault();
      event.stopImmediatePropagation();
      window.clearLandingSelection();
      activeElement = node || glowButton;
      activeElement.setAttribute('data-landing-selected', '');
      onSelect?.(target.key, target.kind);
    }
    document.addEventListener('click', selectFromEvent, true);
    document.addEventListener('keydown', event => {
      if (event.key === 'Escape') onExit?.();
      if (event.key === 'Enter' || event.key === ' ') selectFromEvent(event);
    }, true);
    window.setLandingPhonePreview = enabled => root.toggleAttribute('data-landing-phone-preview', enabled);
    window.renderLandingDraft = draft => applyContent(draft, location.origin, true);
    window.showLandingDraftSection = key => {
      const selector = Object.hasOwn(blockTargets, key) ? blockTargets[key]
        : Object.hasOwn(textTargets, key) ? textTargets[key] : null;
      const target = selector && document.querySelector(selector);
      if (!target || !target.getClientRects().length) return;
      if (!root.hasAttribute('data-landing-phone-preview')) target.scrollIntoView({block: 'center', behavior: 'instant'});
      target.getAnimations().filter(animation => animation.id === 'landing-draft-focus')
        .forEach(animation => animation.cancel());
      const highlight = target.animate(
        [{outline: '3px solid var(--accent-strong)', outlineOffset: '4px'},
         {outline: '3px solid transparent', outlineOffset: '4px'}],
        {duration: window.matchMedia('(prefers-reduced-motion: reduce)').matches ? 1 : 1100},
      );
      highlight.id = 'landing-draft-focus';
    };
    // Keep the embedded preview in place, even when testing a call-to-action.
    function blockNavigation(event) {
      if (event.target.closest('a')) {
        event.preventDefault();
        event.stopImmediatePropagation();
      }
    }
    for (const type of ['click', 'auxclick', 'contextmenu']) document.addEventListener(type, blockNavigation, true);
  } else {
    document.addEventListener('click', event => {
      if (event.target.closest('a[data-landing-demo-link]')) event.stopImmediatePropagation();
    }, true);
    void loadContent();
    window.addEventListener('online', () => { void loadContent(); });
    window.addEventListener('pageshow', event => { if (event.persisted) void loadContent(); });
  }
})();
