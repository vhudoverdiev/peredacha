(() => {
  const pageSelector = '.apartments-page';
  const formSelector = '[data-apartment-export-selection]';
  const checkboxSelector = '[data-apartment-export-checkbox]';

  let storageKey;
  let selecting = false;
  let selected = new Set();

  function refresh() {
    const form = document.querySelector(formSelector);
    if (!form) return;
    const key = 'apartment-remark-export:' + form.dataset.apartmentExportSelection;
    if (key !== storageKey) {
      storageKey = key;
      selecting = false;
      selected = new Set();
      try {
        const saved = sessionStorage.getItem(key);
        selecting = saved !== null;
        selected = new Set((saved || '').split(',').filter(id => /^[1-9]\d*$/.test(id)));
      } catch {
        // Keep the selection in memory when storage is unavailable.
      }
    }

    const page = form.closest(pageSelector);
    const toggle = page.querySelector('[data-apartment-selection-toggle]');
    toggle.disabled = false;
    page.classList.toggle('is-selecting-remarks-export', selecting);
    toggle.setAttribute('aria-expanded', String(selecting));
    form.hidden = !selecting;
    for (const checkbox of page.querySelectorAll(checkboxSelector)) {
      if (checkbox.closest('[data-ajax-pagination-spare]')) continue;
      checkbox.closest('[data-apartment-selection-label]').hidden = !selecting;
      checkbox.disabled = !selecting;
      checkbox.checked = selected.has(checkbox.value);
    }
    form.elements.apartment_ids.value = [...selected].join(',');
    form.querySelector('[data-apartment-selection-count]').textContent = selected.size;
    form.querySelector('[data-apartment-selection-clear]').disabled = !selected.size;
    form.querySelector('[type="submit"]').disabled = !selected.size;
  }

  function save() {
    try {
      if (selecting) sessionStorage.setItem(storageKey, [...selected].join(','));
      else sessionStorage.removeItem(storageKey);
    } catch {
      // The current page can still submit the selection.
    }
    refresh();
  }

  document.addEventListener('click', event => {
    if (!selecting) return;
    const card = event.target.closest('.apartments-page .apartment-card');
    const checkbox = card?.querySelector(checkboxSelector);
    if (!checkbox || checkbox.disabled || card.closest('[data-ajax-pagination-spare]')) return;
    if (event.target.closest('[data-apartment-selection-label]')) return;
    event.preventDefault();
    event.stopPropagation();
    checkbox.click();
  }, true);

  document.addEventListener('change', event => {
    if (!selecting || !event.target.matches(checkboxSelector)) return;
    const {value, checked} = event.target;
    if (checked) selected.add(value);
    else selected.delete(value);
    save();
  });
  document.addEventListener('click', event => {
    const toggle = event.target.closest('[data-apartment-selection-toggle]');
    const cancel = event.target.closest('[data-apartment-selection-cancel]');
    const clear = event.target.closest('[data-apartment-selection-clear]');
    if (!toggle && !cancel && !clear) return;
    if (toggle) selecting = !selecting;
    if (cancel) selecting = false;
    if (!selecting || clear) selected.clear();
    save();
    if (cancel) cancel.closest(pageSelector).querySelector('[data-apartment-selection-toggle]').focus();
    if (toggle && selecting) toggle.closest(pageSelector).querySelector(checkboxSelector)?.focus();
  });
  document.addEventListener('crm:ajax-pagination-updated', refresh);
  window.addEventListener('pageshow', event => {
    if (event.persisted) storageKey = undefined;
    refresh();
  });
  refresh();
})();
