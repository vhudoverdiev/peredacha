importScripts('/static/worker-offline-store.js?v=1');
const STATIC_CACHE = 'peredacha-static-v376-mobile-demo';
const LOGO_CACHE = 'peredacha-published-logos-v1';
const LOGO_PATH = /^\/crm-design-assets\/[a-f0-9]{64}\.webp$/;
const OFFLINE_LOADING_LOGO = '/static/brand-logo.png';
const OFFLINE_TAB_ICON = '/static/favicon.ico?v=v610-akvilon-original';
const STATIC_ASSETS = [
  '/static/site.webmanifest',
  '/static/brand-logo.png',
  '/static/apple-touch-icon.png',
  '/static/favicon.ico?v=v610-akvilon-original',
  '/static/favicon-32x32.png?v=v610-akvilon-original',
  '/static/apple-splash.png',
  '/static/apple-splash-1290x2796.png',
  '/static/apple-splash-1320x2868.png',
  '/static/vendor/bootstrap/bootstrap.min.css?v=5.3.3',
  '/static/vendor/bootstrap/bootstrap-icons.min.css?v=1.11.3',
  '/static/vendor/bootstrap/bootstrap.bundle.min.js?v=5.3.3',
  '/static/vendor/bootstrap/fonts/bootstrap-icons.woff2?dd67030699838ea613ee6dbda90effa6',
  '/static/vendor/bootstrap/fonts/bootstrap-icons.woff?dd67030699838ea613ee6dbda90effa6',
  '/static/style.css?v=v822-mobile-demo',
  '/static/workflows.css?v=32-mobile-shortcuts',
  '/static/mobile-only.css?v=v102-mobile-chrome',
  '/static/desktop-only.css?v=v81-guarantee-label-wrap',
  '/static/worker-offline-store.js?v=1',
  '/static/worker-offline.js?v=5',
  '/static/script.js?v=v739-developer-navigation',
  '/static/navigation-state.js?v=4',
  '/static/page-navigation.js?v=11',
  '/static/form-csrf.js?v=2',
  '/static/remark-suggestions.js?v=5-point-numbering',
  '/static/time-entry.js?v=3',
  '/static/remark-suggestions.css?v=3',
  '/static/developer-news.css?v=22',
  '/static/developer-news.js?v=4',
];

const STATIC_NETWORK_TIMEOUT_MS = 6000;

const MOBILE_OFFLINE_HTML = `<!doctype html>
<html lang="ru" class="loading">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width,initial-scale=1,maximum-scale=1,user-scalable=no,viewport-fit=cover">
  <meta name="theme-color" content="#f9fbf5">
  <title>Передача — нет интернета</title>
  <link rel="icon" href="${OFFLINE_TAB_ICON}">
  <style>
    :root { color-scheme: light; background: #f9fbf5; }
    * { box-sizing: border-box; }
    html, body {
      width: 100%; min-height: 100%; margin: 0; overflow: hidden;
      background: #f9fbf5;
      font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Arial, sans-serif;
      color: #172033;
    }
    .offline-screen {
      position: fixed; inset: 0; display: grid; place-items: center;
      width: 100vw; height: 100vh; height: 100lvh;
      padding: max(1.2rem, env(safe-area-inset-top)) 1.15rem max(1.2rem, env(safe-area-inset-bottom));
      background: #f9fbf5;
    }
    .offline-panel {
      position: absolute; left: 50%; top: 50vh; top: 50svh;
      width: min(calc(100% - 2.3rem), 25rem);
      transform: translate(-50%, -50%);
      transition: opacity .34s ease, transform .42s cubic-bezier(.2,.75,.24,1);
    }
    .offline-loader { display: grid; justify-items: center; }
    .mobile-standalone-boot-screen__orbit {
      position: relative; display: grid; width: 8rem; height: 8rem;
      min-width: 8rem; min-height: 8rem; max-width: 8rem; max-height: 8rem;
      place-items: center; flex: 0 0 8rem;
    }
    .mobile-standalone-boot-screen__ring,
    .mobile-standalone-boot-screen__glow {
      position: absolute; inset: 0; border-radius: 50%; pointer-events: none;
    }
    .mobile-standalone-boot-screen__ring { border: 2px solid transparent; }
    .mobile-standalone-boot-screen__ring--outer {
      border-top-color: rgba(141,214,44,.94); border-right-color: rgba(141,214,44,.2);
      animation: mobileStandaloneBootSpin 1.15s linear infinite;
    }
    .mobile-standalone-boot-screen__ring--inner {
      inset: .72rem; border-bottom-color: rgba(141,214,44,.88); border-left-color: rgba(141,214,44,.16);
      animation: mobileStandaloneBootSpin 1.55s linear infinite reverse;
    }
    .mobile-standalone-boot-screen__glow {
      inset: 1.65rem; background: radial-gradient(circle,rgba(141,214,44,.24),transparent 68%);
      animation: mobileStandaloneBootGlow 1.5s ease-in-out infinite alternate;
    }
    .mobile-standalone-boot-screen__mark {
      position: relative; z-index: 1; width: 5.15rem; height: 5.15rem;
      min-width: 5.15rem; min-height: 5.15rem; max-width: 5.15rem; max-height: 5.15rem;
      overflow: hidden; border-radius: 1.45rem;
      box-shadow: 0 0 0 1px rgba(141,214,44,.14), 0 20px 42px rgba(144,170,111,.2), 0 0 28px rgba(141,214,44,.14);
    }
    .mobile-standalone-boot-screen__mark img { display: block; width: 100%; height: 100%; object-fit: cover; }
    .offline-card {
      padding: 1.45rem; border: 1px solid rgba(207,222,195,.96); border-radius: 1.75rem;
      background: rgba(255,255,255,.96); box-shadow: 0 2rem 5.5rem rgba(31,45,61,.14);
    }
    .offline-icon {
      display: grid; width: 4.35rem; height: 4.35rem; margin-bottom: 1.2rem; place-items: center;
      border: 1px solid rgba(141,214,44,.28); border-radius: 1.35rem;
      background: #fff; color: #67a81c; box-shadow: 0 1rem 2.4rem rgba(103,168,28,.12);
    }
    .offline-icon svg { display: block; width: 2.1rem; height: 2.1rem; fill: none; stroke: currentColor; }
    h1 { margin: 0 0 .42rem; font-size: clamp(1.72rem,8vw,2.08rem); font-weight: 950; letter-spacing: -.045em; line-height: 1.05; }
    h2 { margin: 0 0 .72rem; color: #2c3828; font-size: 1.12rem; font-weight: 850; line-height: 1.2; }
    p { margin: 0; color: #687164; font-size: .95rem; line-height: 1.55; }
    .retry {
      display: inline-flex; width: 100%; min-height: 3.25rem; align-items: center; justify-content: center;
      gap: .55rem; margin-top: 1.25rem; padding: .75rem 1rem; overflow: visible;
      border: 1px solid #69a91f; border-radius: 1.05rem; background: #72b921; color: #fff;
      font: inherit; font-size: .98rem; font-weight: 900; line-height: 1;
      box-shadow: 0 .9rem 1.9rem rgba(105,170,31,.22);
    }
    .retry svg { display: block; width: 1.12rem; height: 1.12rem; flex: 0 0 1.12rem; overflow: visible; fill: none; stroke: currentColor; }
    .retry:disabled { cursor: wait; }
    html.loading .offline-card { opacity: 0; pointer-events: none; transform: translate(-50%,calc(-50% + 1rem)) scale(.97); }
    html.ready .offline-loader { opacity: 0; pointer-events: none; transform: translate(-50%,calc(-50% - .8rem)) scale(.97); }
    html.ready .offline-card { opacity: 1; transform: translate(-50%,-50%) scale(1); }
    @keyframes mobileStandaloneBootSpin { from { transform: rotate(0deg); } to { transform: rotate(360deg); } }
    @keyframes mobileStandaloneBootGlow { from { transform: scale(.92); opacity: .36; } to { transform: scale(1.08); opacity: .74; } }
  </style>
</head>
<body>
  <main class="offline-screen">
    <section class="offline-panel offline-loader" role="status" aria-label="Загрузка">
      <div class="mobile-standalone-boot-screen__orbit" aria-hidden="true">
        <span class="mobile-standalone-boot-screen__ring mobile-standalone-boot-screen__ring--outer"></span>
        <span class="mobile-standalone-boot-screen__ring mobile-standalone-boot-screen__ring--inner"></span>
        <span class="mobile-standalone-boot-screen__glow"></span>
        <div class="mobile-standalone-boot-screen__mark"><img src="${OFFLINE_LOADING_LOGO}" alt=""></div>
      </div>
    </section>
    <section class="offline-panel offline-card" aria-live="polite">
      <div class="offline-icon" aria-hidden="true"><svg viewBox="0 0 24 24" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M5 12.55a10.9 10.9 0 0 1 14.1 0"/><path d="M8.5 16a6.1 6.1 0 0 1 7 0"/><path d="M12 19.5h.01"/><path d="m3 3 18 18"/></svg></div>
      <h1>Упссс…</h1><h2>Нет интернета</h2>
      <p>Подключитесь к интернету и загрузите задачи для работы без сети.</p>
      <button class="retry" id="offlineRetryButton" type="button"><svg viewBox="-1 -1 26 26" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M20 6v5h-5"/><path d="M20 11a8 8 0 1 0 1.2 5.7"/></svg><span>Попробовать снова</span></button>
    </section>
  </main>
  <script>
    (() => {
      const root = document.documentElement;
      const retryButton = document.getElementById('offlineRetryButton');
      const description = document.querySelector('.offline-card p');
      const showCard = () => {
        root.classList.remove('loading', 'retrying');
        root.classList.add('ready');
        if (retryButton) retryButton.disabled = false;
      };
      const showLogo = () => {
        root.classList.remove('ready');
        root.classList.add('loading', 'retrying');
        if (retryButton) retryButton.disabled = true;
      };
      const showRetryProgress = () => {
        root.classList.remove('loading');
        root.classList.add('ready', 'retrying');
        if (retryButton) {
          retryButton.disabled = true;
          const label = retryButton.querySelector('span');
          if (label) label.textContent = 'Проверяем соединение…';
        }
        if (description) description.textContent = 'Проверяем подключение к интернету…';
      };
      const restoreRetryButton = () => {
        if (!retryButton) return;
        retryButton.disabled = false;
        const label = retryButton.querySelector('span');
        if (label) label.textContent = 'Попробовать снова';
      };
      const wait = milliseconds => new Promise(resolve => setTimeout(resolve, milliseconds));

      const retryOnline = async (initialLaunch = false) => {
        if (!retryButton || retryButton.disabled) return;
        if (initialLaunch) {
          showLogo();
        } else {
          showRetryProgress();
        }

        const controller = new AbortController();
        const timeout = setTimeout(() => controller.abort(), 30000);

        try {
          const probeUrl = new URL(location.href);
          probeUrl.searchParams.set('_crm_online_probe', Date.now().toString());
          const response = await fetch(probeUrl.toString(), {
            method: 'GET',
            credentials: 'include',
            cache: 'no-store',
            redirect: 'follow',
            headers: {
              'Accept': 'text/html',
              'X-CRM-Online-Probe': '1'
            },
            signal: controller.signal
          });
          if (!response.ok) throw new Error('CRM is not reachable');

          showLogo();
          await wait(520);
          const targetUrl = new URL(location.href);
          targetUrl.searchParams.delete('_crm_online_probe');
          targetUrl.searchParams.delete('_crm_launch_probe');
          targetUrl.searchParams.set('_crm_retry', Date.now().toString());
          location.replace(targetUrl.toString());
        } catch (error) {
          if (description) {
            description.textContent = navigator.onLine === false
              ? 'Соединение пока не восстановлено. Проверьте сеть и попробуйте снова.'
              : 'Сервер пока не отвечает. Попробуйте ещё раз позже.';
            document.querySelector('.offline-card h2').textContent = navigator.onLine === false ? 'Нет интернета' : 'Сервер временно недоступен';
          }
          showCard();
          restoreRetryButton();
        } finally {
          clearTimeout(timeout);
        }
      };

      retryButton?.addEventListener('click', () => retryOnline(false));
      if (location.search.includes('_crm_launch_probe=1')) {
        retryOnline(true);
      } else {
        setTimeout(showCard, 1150);
      }
    })();
  </script>
</body>
</html>`;

self.addEventListener('install', event => {
  event.waitUntil((async () => {
    const cache = await caches.open(STATIC_CACHE);
    await Promise.allSettled(STATIC_ASSETS.map(asset => cache.add(asset)));
    await self.skipWaiting();
  })());
});

self.addEventListener('activate', event => {
  event.waitUntil((async () => {
    await self.clients.claim();
  })());
});

self.addEventListener('fetch', event => {
  const { request } = event;
  const url = new URL(request.url);
  if (url.origin !== self.location.origin || /^\/[a-f0-9]{32}(?:\/|$)/.test(url.pathname)) return;
  if (url.pathname === '/logout' && request.method === 'POST') {
    event.respondWith(fetch(request).then(async response=>{if(response.ok)await clearWorkerSnapshots();return response;}));
    return;
  }
  if (request.method === 'POST' && /^\/login(?:\/|$)/.test(url.pathname)) {
    const result = fetch(request,{redirect:'follow'}).then(async response=>{await checkResponseAccount(response);return response.redirected?Response.redirect(response.url,303):response;});
    event.respondWith(result); return;
  }
  if (request.method !== 'GET') return;
  if (LOGO_PATH.test(url.pathname)) {
    event.respondWith(publishedLogo(request));
    return;
  }

  // File generation must bypass HTML navigation fallbacks.
  if (/\/(?:export|download)(?:\/|$)/.test(url.pathname)) return;

  // SPA transitions request HTML with fetch; they need the same saved shell as navigations.
  const workerHtmlRequest = !/^\/(?:login|logout|static|worker-offline)(?:\/|$)/.test(url.pathname) &&
    (request.headers.get('Accept') || '').includes('text/html');
  if (request.mode === 'navigate' || workerHtmlRequest) {
    const isHomescreenLaunch = url.searchParams.get('source') === 'homescreen';
    if (isHomescreenLaunch && self.navigator.onLine !== false && !url.searchParams.has('_crm_retry')) {
      const launchUrl = new URL(request.url);
      launchUrl.searchParams.set('_crm_launch_probe', '1');
      const launchHtml = MOBILE_OFFLINE_HTML.replace(
        '<script>',
        `<script>history.replaceState(null, '', ${JSON.stringify(launchUrl.pathname + launchUrl.search + launchUrl.hash)});`,
      );
      event.respondWith((async () => {
        const saved = await workerSnapshotResponse();
        if (saved) {

          return saved;
        }
        return new Response(await withOfflineLogos(launchHtml), {status:200,headers:{'Content-Type':'text/html; charset=utf-8','Cache-Control':'no-store'}});
      })());
      return;
    }
    event.respondWith(navigationNetworkFirst(request));
    return;
  }

  if (!url.pathname.startsWith('/static/')) return;
  event.respondWith(staticCacheFirst(request));
});

async function fetchWithTimeout(request, timeoutMs) {
  const controller = new AbortController();
  const timeoutId = setTimeout(() => controller.abort(), timeoutMs);

  try {
    return await fetch(request, { signal: controller.signal });
  } finally {
    clearTimeout(timeoutId);
  }
}

async function navigationNetworkFirst(request) {
  const url = new URL(request.url);
  const eligible = !/^\/(?:login|logout)(?:\/|$)/.test(url.pathname) && !url.searchParams.has('fresh_account');
  const saved = eligible ? await workerSnapshotResponse() : null;
  if (saved && (['/', '/my-tasks'].includes(url.pathname) || self.navigator.onLine === false)) return saved;
  try {
    const response = saved ? await fetchWithTimeout(request, 2500) : await fetch(request,{redirect:'follow'});
    if (eligible && response.status >= 500) {
      const saved = await workerSnapshotResponse();
      if (saved) return saved;
    }
    await checkResponseAccount(response);
    return response.redirected?Response.redirect(response.url,303):response;
  } catch (error) {
    if (eligible) {
      const saved = await workerSnapshotResponse();
      if (saved) return saved;
    }
    const offline = self.navigator.onLine === false;
    const html = offline ? MOBILE_OFFLINE_HTML : MOBILE_OFFLINE_HTML
      .replace('Передача — нет интернета', 'Передача — сервер недоступен')
      .replace('<h2>Нет интернета</h2>', '<h2>Сервер временно недоступен</h2>')
      .replace('Подключитесь к интернету и загрузите задачи для работы без сети.', 'Подключитесь к интернету и загрузите задачи для работы без сети. Сервер пока недоступен.');
    return new Response(await withOfflineLogos(html), {
      status: 503,
      headers: {
        'Content-Type': 'text/html; charset=utf-8',
        'Cache-Control': 'no-store',
        'X-CRM-Mobile-Offline': offline ? '1' : '0',
      },
    });
  }
}

async function publishedLogo(request) {
  const cache = await caches.open(LOGO_CACHE);
  try {
    const response = await fetchWithTimeout(request, STATIC_NETWORK_TIMEOUT_MS);
    if (response.ok && response.headers.get('X-CRM-Published-Logo') === '1') {
      await cache.put(request, response.clone());
    }
    if (response.status < 500) return response;
    return await cache.match(request) || response;
  } catch (error) {
    const saved = await cache.match(request);
    if (saved) return saved;
    throw error;
  }
}

async function saveOfflineLogos(logos) {
  const cache = await caches.open(LOGO_CACHE);
  const loading = logos.loading || logos.default || logos.header;
  const tab = logos.tab || logos.header || logos.default;
  await Promise.allSettled(Object.entries(logos).flatMap(([slot, path]) => {
    if (typeof path !== 'string' || !LOGO_PATH.test(path)) return [];
    const icon = slot === 'tab' || path === tab;
    const tasks = [publishedLogo(new Request(new URL(path, self.location.origin), {credentials: 'omit'}))];
    if (icon) tasks.push(publishedLogo(new Request(new URL(path + '?format=favicon&v=2', self.location.origin), {credentials: 'omit'})));
    return tasks;
  }));
  const metadata = JSON.stringify({loading, tab: tab ? tab + '?format=favicon&v=2' : undefined});
  await cache.put('/crm-offline-logo-settings', new Response(metadata));
}

async function withOfflineLogos(html) {
  try {
    const cache = await caches.open(LOGO_CACHE);
    const settings = await cache.match('/crm-offline-logo-settings');
    if (!settings) return html;
    const {loading, tab} = await settings.json();
    for (const [path, fallback] of [[loading, OFFLINE_LOADING_LOGO], [tab, OFFLINE_TAB_ICON]]) {
      if (!path) continue;
      const response = await cache.match(path);
      if (!response) continue;
      const mime = response.headers.get('Content-Type');
      if (mime !== 'image/png' && mime !== 'image/webp') continue;
      const bytes = new Uint8Array(await response.arrayBuffer());
      let binary = '';
      for (const byte of bytes) binary += String.fromCharCode(byte);
      html = html.replace(fallback, 'data:' + mime + ';base64,' + btoa(binary));
    }
  } catch (error) {}
  return html;
}

async function staticNetworkFirst(request) {
  const cache = await caches.open(STATIC_CACHE);
  try {
    const response = await fetchWithTimeout(request, STATIC_NETWORK_TIMEOUT_MS);
    if (response && response.ok) await cache.put(request, response.clone());
    return response;
  } catch (error) {
    const url = new URL(request.url);
    const ignoreSearch = !/\.(?:css|js)$/i.test(url.pathname);
    const cached = await cache.match(request, { ignoreSearch });
    if (cached) return cached;
    throw error;
  }
}

async function staticCacheFirst(request) {
  const cache = await caches.open(STATIC_CACHE);
  const options={ignoreSearch: !/\.(?:css|js)$/i.test(new URL(request.url).pathname)};
  const cached = await cache.match(request,options) || await caches.match(request,options);
  if (cached) return cached;

  const response = await fetchWithTimeout(request, STATIC_NETWORK_TIMEOUT_MS);
  if (response && response.ok) await cache.put(request, response.clone());
  return response;
}


// Tasks and queued operations live in IndexedDB; asset upgrades never remove them.
async function clearWorkerSnapshots() {
  const account = await CRMOfflineStore.active();
  if (account) await CRMOfflineStore.clear(account.id);
  // Remove obsolete HTML-only snapshots after explicit logout.
  await caches.delete('crm-private-worker-tasks-v1');
}
async function workerSnapshotResponse() {
  try {
    const account = await CRMOfflineStore.active();
    if (!account?.html) return null;
    const bootstrap = '<style>html body .mobile-standalone-boot-screen,html body .js-app-launch-loader,html body .js-success-loader,html body .mobile-dev-screen.site-page-loader,html body .viewport-transition-loader{display:none!important;pointer-events:none!important}</style><script>window.__CRM_WORKER_OFFLINE__=true;window.__CRM_OFFLINE_FALLBACK__=true;history.replaceState(null,"","/my-tasks");document.documentElement.classList.add("crm-offline-fallback","crm-loader-suppressed","mobile-standalone-boot-complete");<'+'/script>';
    const html = account.html.replace('<head>', '<head>'+bootstrap);
    return new Response(html,{status:200,headers:{'Content-Type':'text/html; charset=utf-8','Cache-Control':'no-store','X-CRM-Worker-Offline':'1','X-CRM-Offline-URL':'/my-tasks'}});
  } catch (_) { return null; }
}
self.addEventListener('message',event=>{
  if (event.data?.type === 'crm-offline-logos' && event.data.logos && typeof event.data.logos === 'object') {
    event.waitUntil(saveOfflineLogos(event.data.logos));
  }
  if(event.data?.type==='worker-explicit-logout')event.waitUntil(clearWorkerSnapshots());
});

async function checkResponseAccount(response) {
 const id=response.headers.get('X-CRM-Account');
 if(!id)return;
 const active=await CRMOfflineStore.active();
 if(active && active.id!==id)await CRMOfflineStore.put('meta',{key:'active',account:id});
}
