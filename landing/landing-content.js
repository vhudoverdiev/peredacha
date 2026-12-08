(() => {
  'use strict';

  const isPreview = location.pathname.startsWith('/settings/landing/preview/');
  const isLocal = ['localhost', '127.0.0.1'].includes(location.hostname);
  const origins = isPreview ? [location.origin]
    : isLocal ? ['http://127.0.0.1:5080', 'http://127.0.0.1:5000'] : ['https://lk-crm.akvilon.tech'];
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
  const colorVariables = {
    accent: '--accent',
    background: '--landing-custom-bg',
    ink: '--ink',
    button: '--landing-custom-button',
    button_text: '--landing-custom-button-text',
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
    const url = state.objectUrl || (path ? new URL(source, api).href : null);
    for (const [node, original] of state.nodes) node.setAttribute('src', url ?? original);
    for (const [node, href, type, sizes] of state.icons) {
      node.setAttribute('href', url ?? href);
      for (const [attr, value] of [['type', url ? 'image/webp' : type], ['sizes', url ? null : sizes]]) {
        if (value === null) node.removeAttribute(attr);
        else node.setAttribute(attr, value);
      }
    }
  }

  function applyContent({ text = {}, colors = {}, hidden = [], images = {}, show_feature_descriptions = false }, api, live = false) {
    root.toggleAttribute('data-landing-feature-descriptions', show_feature_descriptions === true);
    for (const key of new Set([...displayedText.keys(), ...Object.keys(text)])) {
      const value = Object.hasOwn(text, key) ? text[key] : undefined;
      if (displayedText.get(key) === value) continue;
      if (!textEditors.has(key)) textEditors.set(key, textEditor(key));
      textEditors.get(key)(value);
      if (value === undefined) displayedText.delete(key);
      else displayedText.set(key, value);
    }
    const validColor = value => /^#[0-9a-f]{6}$/i.test(value);
    function color(variable, value) {
      if (value) root.style.setProperty(variable, value);
      else root.style.removeProperty(variable);
    }
    for (const [key, property] of Object.entries(colorVariables)) {
      const value = validColor(colors[key]) ? colors[key] : null;
      color(property, value);
      root.toggleAttribute('data-landing-' + key.replace('_', '-'), Boolean(value));
    }
    color('--accent-soft', validColor(colors.accent) ? 'color-mix(in srgb, ' + colors.accent + ' 15%, white)' : null);
    color('--accent-strong', validColor(colors.accent) ? colors.accent : null);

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
        const response = await fetch(api, {credentials: 'omit', signal: AbortSignal.timeout?.(3500)});
        if (!response.ok) continue;
        applyContent(await response.json(), api);
        return;
      } catch {
        // The bundled HTML remains usable when the CRM cannot be reached.
      }
    }
  }

  if (isPreview && new URLSearchParams(location.search).get('live') === '1') {
    window.renderLandingDraft = draft => applyContent(draft, location.origin, true);
    window.showLandingDraftSection = key => {
      const selector = Object.hasOwn(blockTargets, key) ? blockTargets[key]
        : Object.hasOwn(textTargets, key) ? textTargets[key] : null;
      const target = selector && document.querySelector(selector);
      if (!target || !target.getClientRects().length) return;
      target.scrollIntoView({block: 'center', behavior: 'instant'});
      target.getAnimations().filter(animation => animation.id === 'landing-draft-focus')
        .forEach(animation => animation.cancel());
      const highlight = target.animate(
        [{outline: '3px solid #6caa2d', outlineOffset: '4px'},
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
    void loadContent();
  }
})();
