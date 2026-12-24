(() => {
  let storageKey;
  let active = false;
  let target;
  let panel;

  function highlight() {
    const page = panel?.dataset.page;
    if (!panel || !active) return;
    const mobile = panel.dataset.mobile === '1';
    const find = selector => [...document.querySelectorAll(selector)].find(node => node.getClientRects().length);
    const preview = find('.task-recognition-preview-form');
    const wizard = find('#contractorWizard [data-contractor-step-panel]:not([hidden])');
    const avrModal = find('[data-avr-modal].show');
    const pages = JSON.parse(panel.dataset.pages);
    const aliases = {'main.apartment_detail': 'main.task_recognition', 'main.contractor_new': 'main.contractor_directory'};
    const index = pages.findIndex(([endpoint]) => endpoint === (aliases[page] || page));
    const nextPage = pages[index + 1]?.[1];
    const lessons = {
      'main.my_tasks': {
        title: 'Мои задачи',
        text: 'В карточке задачи видны помещение, замечание, срок и текущий статус.',
        target: find('[data-worker-task-card]') || find('.worker-day-head'),
      },
      'main.my_inspections': {
        title: 'Осмотры сегодня',
        text: 'На этой вкладке видно, на какое время и по каким помещениям запланированы осмотры.',
        target: find('[data-worker-inspection]') || find('.worker-day-head'),
      },
      'main.dashboard': {
        title: 'Главная',
        text: 'Здесь собрана сводка объекта. Внизу экрана находятся разделы, доступные вашей роли.',
        target: find('.dashboard-redesign-hero'),
      },
      'main.task_list': {
        title: 'Замечания',
        text: 'Откройте замечание, чтобы посмотреть помещение, описание и статус. Фильтры помогают найти нужные работы.',
        target: find('.remarks-page-head'),
      },
      'main.apartments': {
        title: 'Квартиры',
        text: 'Выберите квартиру в списке, чтобы посмотреть её карточку, замечания и сведения об осмотре.',
        target: find('.apartments-page'),
      },
      'main.task_recognition': {
        title: 'Распознавание актов',
        text: preview
          ? '«Проверка перед занесением» показывает квартиру и замечания, распознанные из учебного PDF. Кнопка «Сохранить» добавляет проверенные строки в карточку квартиры.'
          : '«PDF-акты» — поле для загрузки файлов. Кнопка «Распознать» извлекает из них квартиру и замечания.',
        target: preview || find('[data-demo-act-tools]'),
      },
      'main.apartment_detail': panel.dataset.result === 'recognition' ? {
        title: 'Замечания в карточке помещения',
        text: '«Все замечания по помещению» — список замечаний в карточке квартиры.',
        target: find('.apartment-remarks-card'),
      } : null,
      'main.contractor_directory': {
        title: 'Добавление подрядчика',
        text: '«Создать подрядчика» открывает форму с названием, пунктами ответственности и квартирами.',
        target: find('.contractor-directory-actions a[href*="/new"]'),
      },
      'main.contractor_new': {
        title: 'Добавление подрядчика',
        text: {
          '1': '«Наименование» — название подрядчика и его реквизиты.',
          '2': '«Пункты» — виды работ, за которые отвечает подрядчик.',
          '3': '«Квартиры» — помещения, в которых подрядчик отвечает за выбранные работы.',
        }[wizard?.dataset.contractorStepPanel] || 'Вкладки формы — «Наименование», «Пункты» и «Квартиры».',
        target: wizard?.querySelector('#contractorName, [data-contractor-list="points"], [data-contractor-list="apartments"]') || wizard,
      },
      'main.contractors_list': {
        title: 'Замечания и претензия',
        text: 'Фильтр «Сортировка по подрядчику» показывает его замечания. «Претензия Word» формирует документ по выбранному подрядчику.',
        target: document.querySelector('select[name="contractor_id"]')?.value
          ? find('button[name="format"][value="docx"]')
          : find('select[name="contractor_id"]')?.closest('.col-12'),
      },
      'main.avr': {
        title: 'Формирование АВР',
        text: avrModal
          ? 'Здесь показаны сведения из карточки помещения и текст акта. «Скачать АВР» выгружает документ в Word.'
          : '«Номер квартиры / коммерции» — выбор помещения. «Открыть данные» показывает форму акта, а «Скачать АВР» выгружает его в Word.',
        target: avrModal ? find('[data-avr-download]') : find('.avr-picker-row'),
      },
      'main.records': {
        title: 'Записи на осмотры',
        text: mobile ? 'Выберите дату, чтобы посмотреть расписание и свободное время на осмотр.'
          : '«Записать» рядом со свободным временем открывает форму записи на осмотр. «Скачать» выгружает расписание выбранного дня.',
        target: mobile ? find('.workflow-date-filter') || find('[data-ajax-pagination-sync="records-heading"]')
          : find('[data-slot-book]') || find('.workflow-date-filter'),
      },
      'main.work_report': {
        title: 'Отчёт по работам',
        text: '«Отчёт» показывает работы по неделям. «Скачать Excel (все)» выгружает общий отчёт, а «Скачать» рядом с неделей — отчёт за эту неделю.',
        target: find('.work-report-export-all-btn'),
      },
      'main.appeals': {
        title: 'Обращения',
        text: mobile ? 'Откройте карточку, чтобы посмотреть помещение, суть обращения и его статус.'
          : '«Создать обращение» открывает форму с помещением и описанием вопроса. В карточке обращения видны его детали и статус.',
        target: mobile ? find('.workflow-appeal-card') || find('[data-appeals-filter]')
          : find('a[href*="/appeals/new"]') || find('[data-appeals-filter]'),
      },
      'main.assignments': {
        title: 'Выдача задач',
        text: mobile ? 'Во вкладке «Выданные сотрудникам» можно посмотреть исполнителей, сроки и назначенные задачи.'
          : '«Кому выдать» и «Дата выполнения» — поля назначения. Во вкладке «Выданные сотрудникам» видны назначенные задачи.',
        target: mobile ? find('.assignment-subtabs') : find('.assignment-issue-panel') || find('.assignment-subtabs'),
      },
      'main.glass_measurements': {
        title: 'Замеры',
        text: mobile ? 'На вкладке «Заказано» можно посмотреть оформленные заказы, размеры и тип стеклопакета.'
          : '«Все» показывает замечания, «Заказать» — позиции для замера и оформления заказа, «Заказано» — оформленные заказы.',
        target: (mobile ? find('.glass-tab-ordered a') : find('.glass-tab-order a')) || find('.glass-page .page-title'),
      },
    };
    const lesson = index >= 0 ? lessons[page] : null;
    if (target !== lesson?.target) target?.removeAttribute('data-demo-tour-highlight');
    target = lesson?.target;
    panel.hidden = !lesson;
    if (!lesson) return;
    target?.setAttribute('data-demo-tour-highlight', '');
    const bounds = target?.getBoundingClientRect();
    if (bounds && (bounds.top < 0 || bounds.top > window.innerHeight - 80)) {
      target.scrollIntoView({block: 'start'});
    }
    panel.classList.toggle('demo-tour-left', Boolean(bounds && bounds.left > window.innerWidth / 2));
    const setText = (selector, value) => {
      const node = panel.querySelector(selector);
      if (node.textContent !== value) node.textContent = value;
    };
    setText('[data-demo-tour-progress]', `Шаг ${index + 1} из ${pages.length}`);
    setText('[data-demo-tour-title]', lesson.title);
    setText('[data-demo-tour-text]', lesson.text);
    const next = panel.querySelector('[data-demo-tour-next]');
    next.hidden = !nextPage;
    if (nextPage) {
      const url = new URL(nextPage, location.href);
      url.searchParams.set('tour', 'continue');
      next.href = url.href;
      setText('[data-demo-tour-next]', 'Далее');
    }
    panel.querySelector('[data-demo-tour-finish]').hidden = Boolean(nextPage);
    panel.querySelector('[data-demo-tour-focus]').hidden = !target;
  }

  function mount() {
    const current = document.querySelector('[data-demo-tour]');
    if (current === panel) return;
    target?.removeAttribute('data-demo-tour-highlight');
    target = null;
    panel = current;
    if (!panel) return;
    const nextKey = `crm-demo-tour:${panel.dataset.role}:${panel.dataset.mobile}`;
    if (storageKey !== nextKey) {
      storageKey = nextKey;
      active = false;
      try { active = sessionStorage.getItem(storageKey) === '1'; } catch {}
    }
    if (panel.dataset.start === '1') {
      active = true;
      try { sessionStorage.setItem(storageKey, '1'); } catch {}
    }
    highlight();
  }

  document.addEventListener('click', event => {
    const next = event.target.closest('[data-demo-tour-next]');
    if (next && event.button === 0 && !event.ctrlKey && !event.metaKey && !event.shiftKey && !event.altKey) {
      event.preventDefault();
      location.assign(next.href);
      return;
    }
    if (event.target.closest('[data-demo-tour-close], [data-demo-tour-finish]')) {
      active = false;
      const url = new URL(location.href);
      url.searchParams.delete('tour');
      history.replaceState(history.state, '', url);
      try { sessionStorage.removeItem(storageKey); } catch {}
      panel.hidden = true;
      target?.removeAttribute('data-demo-tour-highlight');
    }
    if (event.target.closest('[data-demo-tour-focus]')) {
      target?.scrollIntoView({block: 'center', behavior: 'smooth'});
    }
    if (event.target.closest('[data-contractor-next], [data-contractor-back], [data-contractor-step-tab]')) {
      requestAnimationFrame(highlight);
    }
  });
  document.addEventListener('change', event => {
    if (event.target.matches('select[name="contractor_id"]')) requestAnimationFrame(highlight);
  });
  for (const event of ['shown.bs.modal', 'hidden.bs.modal']) document.addEventListener(event, highlight);
  new MutationObserver(mount).observe(document.body, {childList: true, subtree: true});
  mount();
})();
