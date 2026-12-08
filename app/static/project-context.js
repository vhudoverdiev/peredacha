(() => {
  'use strict';
  const projectId = () => new URL(location.href).searchParams.get('_project') || document.body.dataset.navigationProject;
  const scopedUrl = value => {
    const url = new URL(value, location.href);
    if (url.origin === location.origin && /^\/(?:objects(?:\/order)?|settings\/(?:landing(?:\/.*)?|demo)|developer\/updates(?:\/.*)?)\/?$/.test(url.pathname)) {
      url.searchParams.delete('_project');
      return url;
    }
    const id = projectId();
    if (id && id !== '0' && url.origin === location.origin && !url.searchParams.has('_project')
        && !/^\/(?:static\/|objects\/\d+\/open(?:$|\/)|login(?:$|\/)|logout(?:$|\/))/.test(url.pathname)) {
      url.searchParams.set('_project', id);
    }
    return url;
  };
  // Pin old bookmarks too, before another tab can change the session fallback.
  const pinned = scopedUrl(location.href);
  if (pinned.href !== location.href) history.replaceState(history.state, '', pinned);
  const originalFetch = window.fetch;
  window.fetch = (input, options) => {
    const url = scopedUrl(input instanceof Request ? input.url : input);
    if (input instanceof Request) {
      return originalFetch(url.href === input.url ? input : new Request(url, input), options);
    }
    return originalFetch(url.href, options);
  };
  document.addEventListener('click', event => {
    const link = event.target.closest('a[href]');
    if (link && !link.hasAttribute('download')) link.href = scopedUrl(link.href).href;
  }, true);
  document.addEventListener('submit', event => {
    const form = event.target;
    if (!(form instanceof HTMLFormElement)) return;
    // A control named "action" shadows the HTMLFormElement.action property.
    const url = scopedUrl(form.getAttribute('action') || location.href);
    if (url.origin !== location.origin) return;
    form.setAttribute('action', url.href);
    const id = url.searchParams.get('_project');
    if (id && !form.querySelector('[name="_project"]')) {
      const field = document.createElement('input');
      field.type = 'hidden';field.name = '_project';field.value = id;form.append(field);
    }
  }, true);
})();
