(() => {
  'use strict';
  // Tag 1.7.0. One page, one dialog. Every place in Tag has its own address (?item=…&season=…&panel=…), so the
  // browser's Back goes up one level, Forward reopens it, and reloading comes back to the same place.
  const $ = (id) => document.getElementById(id);
  const picker = $('picker');
  const loadViews = () => { try { return JSON.parse(sessionStorage.getItem('tag-views')) || {}; } catch { return {}; } };
  const savedViews = loadViews();
  const state = {
    library: null, media: 'movie', sort: localStorage.getItem('tag-sort') === 'added' ? 'added' : 'title',
    views: { movie: { q: '', filter: 'all', ...(savedViews.movie || {}) }, tv: { q: '', filter: 'all', ...(savedViews.tv || {}) } },
    rows: new Map(), pending: new Set(), saving: new Map(), dialog: 0, route: { media: 'movie' }, guard: null, offline: false, pendingFocus: null,
    // 1.13.0: the server sends one page of the list (search, filter and sort done there); more come as you scroll.
    known: new Map(), shown: { movie: 0, tv: 0 }
  };
  const PAGE = 100;
  let toastTimer, closingByCode = false, resolveReady;
  const ready = new Promise(resolve => { resolveReady = resolve; });
  const icons = {
    empty: '<svg viewBox="0 0 24 24" aria-hidden="true"><rect x="3" y="5" width="18" height="14" rx="2"/><path d="m6 15 4-4 3 3 2-2 3 3M7.5 8.5h.01"/></svg>',
    plus: '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M12 5v14M5 12h14"/></svg>'
  };
  const kinds = {
    logo: { label: 'Clear logo', noun: 'clear logo', add: 'Add clear logo', replace: 'Replace clear logo', file: 'clearlogo.png' },
    poster: { label: 'Poster', noun: 'poster', add: 'Add poster', replace: 'Replace poster', file: 'poster.jpg', shape: 'tall' },
    fanart: { label: 'Background (fanart)', noun: 'background', add: 'Choose background', replace: 'Replace background', file: 'fanart.jpg', shape: 'wide' },
    banner: { label: 'Banner', noun: 'banner', add: 'Add banner', replace: 'Replace banner', file: 'banner.jpg', shape: 'banner' },
    'season-poster': { label: 'Season poster', noun: 'season poster', add: 'Add season poster', replace: 'Replace season poster', shape: 'tall' },
    'season-banner': { label: 'Season banner', noun: 'season banner', add: 'Add season banner', replace: 'Replace season banner', shape: 'banner' },
    thumb: { label: 'Episode picture', noun: 'episode picture', add: 'Add episode picture', replace: 'Replace episode picture', shape: 'wide' },
    nfo: { label: 'Metadata (NFO)', noun: 'metadata', add: 'Add metadata', replace: 'Edit metadata' }
  };

  // ---------- small helpers ----------
  function node(tag, className, text) {
    const el = document.createElement(tag);
    if (className) el.className = className;
    if (text !== undefined) el.textContent = text;
    return el;
  }
  function button(label, className = 'button small secondary', onClick, focusKey) {
    const el = node('button', className, label); el.type = 'button';
    if (onClick) el.addEventListener('click', onClick);
    if (focusKey) el.dataset.focusKey = focusKey;
    return el;
  }
  function toast(message, error = false) {
    clearTimeout(toastTimer);
    $('toast').textContent = message;
    $('toast').classList.toggle('error', error);
    $('toast').hidden = false;
    toastTimer = setTimeout(() => { $('toast').hidden = true; }, error ? 8000 : 5000);
  }
  // conditional = { etag }: the server answers 304 (and this returns null) when what it would send hasn't changed since;
  // otherwise conditional.etag becomes the new answer's.
  async function api(path, data, conditional) {
    const options = { headers: { Accept: 'application/json', ...(conditional?.etag ? { 'If-None-Match': conditional.etag } : {}) }, cache: 'no-store' };
    if (data !== undefined) Object.assign(options, { method: 'POST', headers: { ...options.headers, 'Content-Type': 'application/json', 'X-Tag-Request': '1' }, body: JSON.stringify(data) });
    const controller = new AbortController();
    options.signal = controller.signal;
    const timeout = setTimeout(() => controller.abort(), 65000);
    try {
      const response = await fetch(path, options);
      if (conditional) { if (response.status === 304) return null; conditional.etag = response.headers.get('ETag'); }
      const result = await response.json().catch(() => ({}));
      if (!response.ok) { const error = new Error(result.error || `The request could not be completed (${response.status}).`); error.status = response.status; error.data = result; throw error; }
      return result;
    } catch (error) {
      if (error.name === 'AbortError') throw new Error('The request took too long. Please try again.');
      if (error instanceof TypeError) throw new Error('Cannot reach Tag. Check your connection and try again.');
      throw error;
    } finally { clearTimeout(timeout); }
  }
  const itemPath = (item, route) => `/api/movies/${encodeURIComponent(item.id)}/${route}`;
  function placeQuery(params = {}) {
    const query = new URLSearchParams();
    for (const [key, value] of Object.entries(params)) if (value !== undefined && value !== null && value !== '') query.set(key, String(value));
    return query.toString();
  }
  function artUrl(item, kind, where = {}, route = 'art') { return `${itemPath(item, route)}?${placeQuery({ kind, season: where.season, episode: where.episode })}`; }
  function dateValue(value) {
    if (!value) return null;
    const date = new Date(typeof value === 'number' && value < 100000000000 ? value * 1000 : value);
    return Number.isNaN(date.getTime()) ? null : date;
  }
  const shortDate = date => date.toLocaleDateString([], { day: 'numeric', month: 'short', year: 'numeric' });
  const dateTime = date => date.toLocaleString([], { day: 'numeric', month: 'short', year: 'numeric', hour: 'numeric', minute: '2-digit' });
  function relativeTime(value) {
    const date = dateValue(value);
    if (!date) return 'Waiting for the first scan';
    const seconds = Math.max(0, Math.floor((Date.now() - date.getTime()) / 1000));
    if (seconds < 60) return 'Last scanned just now';
    const minutes = Math.floor(seconds / 60);
    if (minutes < 60) return `Last scanned ${minutes} min ago`;
    return `Last scanned at ${date.toLocaleTimeString([], { hour: 'numeric', minute: '2-digit' })}`;
  }
  function sizeLabel(width, height) {
    if (!width || !height) return 'Size unknown';
    const tier = width >= 3840 || height >= 2160 ? ' · 4K' : width >= 2560 || height >= 1440 ? ' · 1440p' : width >= 1920 || height >= 1080 ? ' · 1080p' : '';
    return `${width} × ${height}${tier}`;
  }
  const plural = (count, one, many = `${one}s`) => `${count} ${count === 1 ? one : many}`;
  const nouns = media => media === 'tv' ? ['show', 'shows'] : ['movie', 'movies'];
  const titleCount = (count, media = state.media) => plural(count, ...nouns(media));
  const hasOwnYear = item => !!item.year && String(item.title || '').trim().endsWith(`(${item.year})`);
  const yearTitle = item => `${item.title || 'Untitled'}${item.year && !hasOwnYear(item) ? ` (${item.year})` : ''}`;
  function language(code) {
    if (!code || code === '00') return 'Language-free';
    try { return new Intl.DisplayNames(['en'], { type: 'language' }).of(code) || code; } catch { return code; }
  }
  async function toJpeg(file) {
    if (file.type === 'image/jpeg') return file;
    if (!file.type.startsWith('image/')) throw new Error('Choose an image file.');
    let bitmap;
    try { bitmap = await createImageBitmap(file); } catch { throw new Error('This image could not be read. Try a JPEG or PNG.'); }
    const canvas = document.createElement('canvas'); canvas.width = bitmap.width; canvas.height = bitmap.height;
    canvas.getContext('2d').drawImage(bitmap, 0, 0); bitmap.close?.();
    const blob = await new Promise(resolve => canvas.toBlob(resolve, 'image/jpeg', 0.95));
    if (!blob) throw new Error('This image could not be converted to JPEG.');
    return blob;
  }

  // ---------- what a title needs ----------
  const missingOf = item => item.missing || [];
  const isWorking = item => !!item.working || state.pending.has(item.id);
  // A picture being saved in the background (1.9.2): its place shows the new picture under a moving "Saving" layer.
  const savingKey = (id, kind, season, episode) => [id, kind, episode ? '' : season ?? '', episode || ''].join('|');
  const savingOf = item => [...state.saving.keys()].filter(key => key.startsWith(`${item.id}|`));
  function markSaving(el, key) {
    el.dataset.savingKey = key;
    const preview = state.saving.get(key);
    if (preview === undefined) return el;
    el.classList.add('is-saving'); el.setAttribute('aria-busy', 'true');
    el.replaceChildren();
    if (preview) { const img = node('img'); img.alt = ''; img.src = preview; el.append(img); }
    const layer = node('span', 'saving-layer'); layer.append(node('span', 'saving-spinner'), node('span', 'saving-text', 'Saving…'));
    el.append(layer);
    return el;
  }
  // Saves never wait for each other, except two for the same place: those run in order, so the last choice is the one kept.
  const saveChains = new Map();
  function queueSave(key, preview, run) {
    state.saving.set(key, preview || '');
    const chain = saveChains.get(key) || { tail: Promise.resolve(), count: 0 };
    chain.count++;
    const job = chain.tail.catch(() => {}).then(run);
    chain.tail = job; saveChains.set(key, chain);
    const settle = ok => { if (--chain.count === 0) { saveChains.delete(key); finishSaving(key, ok); } };
    job.then(() => settle(true), () => settle(false));
    return job;
  }
  // Done: the layer goes, the new picture stays. Failed: the places are drawn again from the files as they are.
  function finishSaving(key, ok) {
    state.saving.delete(key);
    const places = [...document.querySelectorAll('[data-saving-key]')].filter(el => el.dataset.savingKey === key);
    if (ok) for (const el of places) { el.classList.remove('is-saving'); el.removeAttribute('aria-busy'); el.querySelector('.saving-layer')?.remove(); el.classList.remove(...[...el.classList].filter(name => /^no-|^empty$|^missing$/.test(name))); }
    // A title or season page that is open shows the new state (Missing → size) once the library has caught up.
    if (!places.some(el => picker.contains(el))) return;
    const route = state.route;
    (async () => { await refreshing; await refresh(); if (picker.open && state.route === route && !route.panel) navigate(route, { replace: true, force: true }); })();
  }
  const needsPerson = item => ['needs_match', 'error'].includes(item.status) || (missingOf(item).length > 0 && ['needs_match', 'failed'].includes(item.fill_outcome));
  function missingRoute(item, kind) {
    if (kind === 'logo') return item.status === 'needs_match' ? { item: item.id, panel: 'match' } : { item: item.id, panel: 'logo' };
    if (['poster', 'fanart', 'banner'].includes(kind)) return { item: item.id, panel: 'art', kind };
    if (kind === 'nfo') return { item: item.id, panel: 'nfo', level: 'title' };
    return { item: item.id };
  }
  function missingLabel(missing) {
    if (['season-poster', 'thumb', 'episode-nfo'].includes(missing.kind)) return `Add ${missing.label} →`;
    return kinds[missing.kind]?.add || `Add ${missing.label}`;
  }

  // ---------- addresses ----------
  const ROUTE_KEYS = ['media', 'q', 'filter', 'item', 'season', 'episode', 'panel', 'kind', 'level', 'file', 'browse'];
  function parseRoute() {
    const params = new URLSearchParams(location.search);
    const route = {};
    for (const key of ROUTE_KEYS) if (params.has(key)) route[key] = params.get(key);
    route.media = route.media === 'tv' ? 'tv' : 'movie';
    if (route.season !== undefined) { const season = Number(route.season); if (Number.isInteger(season) && season >= 0) route.season = season; else delete route.season; }
    if (route.item && !/^[a-f0-9]{24}$/.test(route.item)) delete route.item;
    return route;
  }
  function routeUrl(route) {
    const params = new URLSearchParams();
    for (const key of ROUTE_KEYS) {
      const value = route[key];
      if (value === undefined || value === null || value === '' || (key === 'media' && value === 'movie') || (key === 'filter' && value === 'all')) continue;
      params.set(key, String(value));
    }
    const text = params.toString();
    return text ? `/?${text}` : '/';
  }
  const libraryRoute = (media = state.media) => ({ media, q: state.views[media].q, filter: state.views[media].filter });
  const inDialog = route => !!(route.item || route.panel);
  function parentRoute(route) {
    const library = libraryRoute(route.media);
    if (!route.item) return library;
    const title = { ...library, item: route.item };
    if (route.panel) return route.season !== undefined && (route.episode || ['season-poster', 'season-banner'].includes(route.kind) || route.level === 'season') ? { ...title, season: route.season } : title;
    return route.season !== undefined ? title : library;
  }
  // The element that opened a place carries its key, so coming back puts focus (and the scroll) on it again.
  function keyOf(route) {
    if (!route || !inDialog(route)) return null;
    if (route.panel === 'settings' || route.panel === 'upgrade') return route.panel;
    if (!route.panel) return route.season !== undefined ? `season:${route.season}` : 'item';
    return [route.panel, route.kind || route.level || '', route.season ?? '', route.episode || ''].join(':');
  }
  function go(target, options = {}) { return navigate({ ...libraryRoute(target.media || state.media), media: target.media || state.media, ...target }, options); }
  async function navigate(route, { replace = false, force = false } = {}) {
    if (!force && !(await leaveAllowed())) return;
    state.guard = null;
    const url = routeUrl(route);
    const current = history.state || {};
    const depth = inDialog(route) ? (replace ? (current.depth || 1) : (inDialog(state.route) ? (current.depth || 1) + 1 : 1)) : 0;
    const entry = { tag: 1, depth, from: replace ? current.from : location.pathname + location.search };
    if (replace) history.replaceState(entry, '', url); else history.pushState(entry, '', url);
    apply(route);
  }
  async function goUp(route = state.route) {
    if (!(await leaveAllowed())) return;
    state.guard = null;
    const parent = parentRoute(route);
    if (history.state?.from === routeUrl(parent)) history.back();
    else navigate(parent, { replace: true, force: true });
  }
  // After a save: back to wherever this was opened from (the list, the title, the season), where the result shows.
  function returnToOrigin(route) {
    state.guard = null;
    if (history.state?.from && history.state.from !== location.pathname + location.search) history.back();
    else navigate(parentRoute(route), { replace: true, force: true });
  }
  async function closeToLibrary() {
    if (!(await leaveAllowed())) return;
    state.guard = null;
    const depth = history.state?.depth || 0;
    if (depth > 0 && history.state?.from) history.go(-depth);
    else navigate(libraryRoute(), { replace: true, force: true });
  }
  window.addEventListener('popstate', () => {
    state.guard?.persist?.();  // a draft left by Back/Forward is kept and offered again when its editor reopens
    state.guard = null;
    apply(parseRoute());
  });
  window.addEventListener('pagehide', () => state.guard?.persist?.());
  function apply(route) {
    const from = state.route;
    state.route = route;
    state.media = route.media;
    const view = state.views[route.media];
    // A library address says what is searched and filtered; a dialog address keeps whatever was there.
    if (!inDialog(route) || route.q !== undefined) view.q = route.q || '';
    if (!inDialog(route) || route.filter !== undefined) view.filter = ['attention', 'person'].includes(route.filter) ? route.filter : 'all';
    sessionStorage.setItem('tag-views', JSON.stringify(state.views));
    syncControls();
    render();
    viewChanged();
    if (inDialog(route)) openRoute(route, from);
    else {
      if (picker.open) { closingByCode = true; picker.close(); closingByCode = false; }
      restoreLibraryFocus(from);
    }
  }
  function restoreLibraryFocus(from) {
    if (!from || !inDialog(from)) return;
    if (from.panel === 'settings') { $('open-settings').focus(); return; }
    if (from.panel === 'upgrade') { $('maintenance').open = true; $('upgrade-fanart').focus(); return; }
    if (!state.library) { state.pendingFocus = from; return; }
    const list = $('movie-list');
    const target = list.querySelector(`[data-focus-key="${CSS.escape(`${from.item}|${keyOf(from)}`)}"]`) || list.querySelector(`[data-focus-key="${CSS.escape(`${from.item}|item`)}"]`);
    if (target) { target.focus({ preventScroll: true }); target.closest('tr')?.scrollIntoView({ block: 'center' }); }
  }
  function focusIn(container, key) {
    const target = key && container.querySelector(`[data-focus-key="${CSS.escape(key)}"]`);
    if (target) { target.focus({ preventScroll: true }); target.scrollIntoView({ block: 'nearest' }); }
    else $('dialog-title').focus({ preventScroll: true });
  }

  // ---------- leaving with unsaved changes ----------
  // An editor sets state.guard = { dirty(), discard(), persist(), what }. Close, Escape, the backdrop, Back links and
  // switching files ask first, inside the dialog (no browser pop-ups). Browser Back/Forward and reloading keep the draft.
  function leaveAllowed() {
    const guard = state.guard;
    if (!guard || !guard.dirty()) return Promise.resolve(true);
    return new Promise(resolve => {
      const bar = $('dialog-guard');
      const keep = button('Keep editing', 'button small primary', () => { bar.hidden = true; resolve(false); guard.focus?.(); });
      const discard = button('Discard changes', 'button small quiet', () => { bar.hidden = true; guard.discard(); state.guard = null; resolve(true); });
      bar.replaceChildren(node('p', '', `You have unsaved changes to ${guard.what}.`), keep, discard);
      bar.hidden = false; keep.focus();
    });
  }

  // ---------- library page ----------
  function syncControls() {
    const isTV = state.media === 'tv';
    const view = state.views[state.media];
    document.querySelectorAll('[data-media]').forEach(tab => { const selected = tab.dataset.media === state.media; tab.classList.toggle('active', selected); tab.setAttribute('aria-pressed', String(selected)); });
    document.querySelectorAll('[data-filter]').forEach(filter => { const selected = filter.dataset.filter === view.filter; filter.classList.toggle('active', selected); filter.setAttribute('aria-pressed', String(selected)); });
    document.querySelectorAll('[data-sort]').forEach(sort => { const selected = sort.dataset.sort === state.sort; sort.classList.toggle('active', selected); sort.setAttribute('aria-pressed', String(selected)); });
    if ($('search').value !== view.q) $('search').value = view.q;
    $('search').placeholder = isTV ? 'Find a show…' : 'Find a movie…';
    $('search').setAttribute('aria-label', isTV ? 'Find a show' : 'Find a movie');
    $('clear-search').hidden = !view.q;
    document.title = `${isTV ? 'TV Shows' : 'Movies'} · Tag`;
  }
  function setView(changes, replace = true) {
    Object.assign(state.views[state.media], changes);
    navigate(libraryRoute(), { replace, force: true });
  }
  // What the list should show now, as the server is asked for it.
  function viewQuery(media = state.media) {
    const view = state.views[media];
    return { media, q: view.q, filter: view.filter, sort: state.sort };
  }
  const viewKey = query => JSON.stringify([query.media, query.q, query.filter, query.sort]);
  // The page in hand is for the list on screen (and not for another search, filter, sort or library).
  const pageCurrent = () => !!state.library?.asked && state.library.asked === viewKey(viewQuery());
  const pageMedia = () => state.library?.media === state.media;
  // The titles in hand for this library, already searched, filtered and sorted by the server.
  function visibleItems() { return pageMedia() ? (state.library.movies || []) : []; }
  function statsOf() {
    return pageMedia() && state.library.stats ? state.library.stats : { all: 0, attention: 0, person: 0, working: 0, missing_items: 0, fill: { titles: 0, assets: {} } };
  }
  function thumbButton(item, kind, has, version, route) {
    const info = kinds[kind];
    const el = node('button', `${kind}-thumb${has ? '' : ` no-${kind}`}`); el.type = 'button';
    el.dataset.focusKey = `${item.id}|${keyOf({ ...route, media: state.media })}`;
    el.setAttribute('aria-label', `${has ? info.replace : info.add} for ${item.title}`);
    el.title = has ? info.replace : info.add;
    if (has) {
      const img = node('img'); img.alt = ''; img.loading = 'lazy'; img.decoding = 'async';
      img.src = kind === 'fanart' ? `${itemPath(item, 'fanart-thumb')}?v=${encodeURIComponent(version || 'current')}` : `${artUrl(item, kind, {}, 'art-thumb')}&v=${encodeURIComponent(version || 'current')}`;
      img.addEventListener('error', () => { el.classList.add(`no-${kind}`); el.innerHTML = icons.empty; });
      el.append(img);
    } else el.innerHTML = icons.plus;
    el.addEventListener('click', () => go(route));
    return markSaving(el, savingKey(item.id, kind));
  }
  function createRow(item) {
    const row = node('tr'); row.dataset.id = item.id;
    const working = isWorking(item);
    const missing = missingOf(item);
    const logoCell = node('td', 'logo-cell');
    const logo = node('button', `logo-preview${item.has_logo ? '' : ' no-logo'}`); logo.type = 'button';
    const logoRoute = missingRoute(item, 'logo');
    logo.dataset.focusKey = `${item.id}|${keyOf({ ...logoRoute, media: state.media })}`;
    logo.setAttribute('aria-label', `${item.has_logo ? kinds.logo.replace : kinds.logo.add} for ${item.title}`);
    if (item.has_logo) {
      const img = node('img'); img.alt = ''; img.loading = 'lazy';
      img.src = `${itemPath(item, 'logo')}?v=${encodeURIComponent(item.logo_version || 'current')}`;
      img.addEventListener('error', () => { logo.classList.add('no-logo'); logo.innerHTML = icons.empty; });
      logo.append(img);
    } else logo.innerHTML = icons.plus;
    logo.addEventListener('click', () => go(logoRoute));
    logoCell.append(logo);
    const posterCell = node('td', 'poster-cell'); posterCell.append(thumbButton(item, 'poster', item.has_poster, item.poster_version, { item: item.id, panel: 'art', kind: 'poster' }));
    const fanartCell = node('td', 'fanart-cell'); fanartCell.append(thumbButton(item, 'fanart', item.has_fanart, item.fanart_version, { item: item.id, panel: 'art', kind: 'fanart' }));
    const titleCell = node('td', 'movie-cell');
    const title = button('', 'title-button', () => go({ item: item.id }), `${item.id}|item`);
    title.append(node('span', 'movie-title', item.title || 'Untitled'));
    if (item.year && !hasOwnYear(item)) title.append(node('span', 'movie-year', String(item.year)));
    title.setAttribute('aria-label', `Open ${yearTitle(item)}`);
    titleCell.append(title);
    if (item.folder) titleCell.append(node('div', 'movie-folder', item.folder));
    const added = dateValue(item.added);
    const facts = [added ? `Added ${shortDate(added)}` : '', item.has_fanart && item.fanart_size ? `Background ${sizeLabel(...item.fanart_size)}` : ''].filter(Boolean);
    if (facts.length) titleCell.append(node('div', 'movie-added', facts.join(' · ')));
    if (item.status === 'needs_match') titleCell.append(node('div', 'movie-message', 'Tag isn’t sure which title this folder is. Choose the match to continue.'));
    else if (item.status === 'error' && item.message) titleCell.append(node('div', 'movie-message', item.message));
    if (working && missing.length) titleCell.append(node('div', 'movie-working', `Tag is getting: ${missing.map(m => m.label).join(', ')}…`));
    else if (missing.length) {
      const chips = node('div', 'missing-actions');
      chips.append(node('span', 'missing-label', 'Missing:'));
      for (const entry of missing) {
        const route = missingRoute(item, entry.kind);
        const chip = button(missingLabel(entry), 'chip', () => go(route), `${item.id}|${keyOf({ ...route, media: state.media })}`);
        chip.setAttribute('aria-label', `${missingLabel(entry).replace(' →', '')} for ${item.title}`);
        chips.append(chip);
      }
      titleCell.append(chips);
      if (item.fill_message && !working && item.status !== 'needs_match') titleCell.append(node('div', 'movie-note', item.fill_message));
    } else if (!needsPerson(item)) titleCell.append(node('div', 'movie-complete', 'Complete'));
    const actions = node('td', 'row-actions');
    if (item.status === 'needs_match') actions.append(button('Choose match', 'button small primary', () => go({ item: item.id, panel: 'match' }), `${item.id}|match::`));
    actions.append(button('Details', 'button small quiet', () => go({ item: item.id }), `${item.id}|details`));
    actions.lastChild.setAttribute('aria-label', `Details for ${yearTitle(item)}`);
    row.append(logoCell, posterCell, fanartCell, titleCell, actions);
    return row;
  }
  function render() {
    const library = state.library;
    const isTV = state.media === 'tv';
    const [one, many] = nouns(state.media);
    $('page-title').textContent = isTV ? 'TV Shows' : 'Movies';
    $('title-heading').textContent = isTV ? 'TV SHOW' : 'MOVIE';
    $('upgrade-label').textContent = isTV ? 'Upgrade show backgrounds' : 'Upgrade movie backgrounds';
    if (!library) return;
    const view = state.views[state.media];
    const stats = statsOf();
    const visible = visibleItems();
    const total = pageMedia() ? (library.total ?? visible.length) : 0;
    const waiting = !pageCurrent() && !state.offline;  // a new search, filter, sort or library is on its way
    $('movie-list').closest('.table-wrap').classList.toggle('is-loading', waiting);
    if (waiting && !pageMedia()) { $('summary').textContent = 'Opening your library…'; $('movie-list').replaceChildren(); $('empty').hidden = true; $('bulk-bar').hidden = true; $('load-more').hidden = true; $('visible-count').textContent = 'Loading…'; return; }
    // Summary: titles and items are counted separately and named.
    const summary = $('summary');
    summary.replaceChildren();
    const libraries = state.library ? librariesOf(state.media) : [];
    const down = libraries.filter(entry => !entry.available || entry.error).map(entry => folderName(entry.path));
    const downText = down.length ? `${down.join(' and ')} ${down.length === 1 ? 'isn’t' : 'aren’t'} available` : '';
    if (!stats.all) summary.textContent = state.offline ? 'Tag can’t be reached right now.' : down.length ? `${downText}, so no ${many} are listed.` : state.library && !libraries.length ? `No folder is set for ${state.media === 'tv' ? 'TV Shows' : 'Movies'}.` : `No ${many} yet.`;
    else if (!stats.attention) { const all = stats.all === 1 ? `The 1 ${one}${down.length ? ' listed' : ''} is complete` : `All ${titleCount(stats.all)}${down.length ? ' listed' : ''} are complete`; summary.textContent = down.length ? `${all} · ${downText}.` : `${all}.`; }
    else {
      const link = button(`${titleCount(stats.attention)} ${stats.attention === 1 ? 'needs' : 'need'} attention`, 'link-button', () => setView({ filter: 'attention' }, false));
      summary.append(link, document.createTextNode(` · ${plural(stats.missing_items, 'missing item')} · ${titleCount(stats.all)} in all${down.length ? ` · ${downText}` : ''}`));
    }
    const automation = $('automation');
    automation.replaceChildren();
    const parts = [];
    if (library.automatic) parts.push(stats.working ? `Automatic filling is on. Tag is working on ${titleCount(stats.working)} now.` : 'Automatic filling is on. Tag gets missing items as titles arrive.');
    else parts.push(stats.working ? `Automatic filling is off. Tag is getting what you asked for (${titleCount(stats.working)}).` : 'Automatic filling is off. Use Fill missing items when you want them.');
    automation.append(document.createTextNode(parts.join(' ')));
    if (stats.person) {
      automation.append(document.createTextNode(' '));
      automation.append(button(`${titleCount(stats.person)} ${stats.person === 1 ? 'needs' : 'need'} you`, 'link-button warn', () => setView({ filter: 'person' }, false)));
      automation.append(document.createTextNode(' (a match to choose or a problem to fix).'));
    }
    $('filter-all-label').textContent = isTV ? 'All shows' : 'All movies';
    $('filter-all-count').textContent = stats.all;
    $('filter-attention-count').textContent = stats.attention;
    $('filter-person-count').textContent = stats.person;
    document.querySelector('[data-filter="person"]').hidden = !stats.person && view.filter !== 'person';
    // Rows
    const list = $('movie-list');
    const active = document.activeElement;
    const focusKey = list.contains(active) ? active?.dataset.focusKey : null;
    const retained = new Set();
    visible.forEach((item, index) => {
      retained.add(String(item.id));
      const signature = JSON.stringify([item, state.pending.has(item.id), state.media, savingOf(item)]);
      let record = state.rows.get(String(item.id));
      if (!record || record.signature !== signature) {
        const row = createRow(item);
        if (record?.node.isConnected) record.node.replaceWith(row);
        record = { node: row, signature }; state.rows.set(String(item.id), record);
      }
      if (list.children[index] !== record.node) list.insertBefore(record.node, list.children[index] || null);
    });
    for (const child of [...list.children]) if (!retained.has(child.dataset.id)) child.remove();
    for (const id of state.rows.keys()) if (!retained.has(id)) state.rows.delete(id);
    if (focusKey && document.activeElement !== active) list.querySelector(`[data-focus-key="${CSS.escape(focusKey)}"]`)?.focus({ preventScroll: true });
    renderBulk(stats, total);
    renderEmpty(stats, total);
    const listed = total !== stats.all ? `${total} of ${titleCount(stats.all)}` : titleCount(stats.all);
    $('visible-count').textContent = visible.length < total ? `Showing ${visible.length} of ${listed}` : total !== stats.all ? `Showing ${listed}` : listed;
    const more = $('load-more');
    more.hidden = waiting || visible.length >= total;
    if (!more.hidden) $('load-more-button').textContent = `Show ${Math.min(PAGE, total - visible.length)} more`;
    $('upgrade-fanart').disabled = stats.all === 0;
    $('upgrade-label').textContent = `Upgrade backgrounds for all ${titleCount(stats.all)}`;
    const monitor = library.monitor || {};
    const health = monitor.health || {};
    if (!state.offline) for (const type of ['movie', 'tv']) setLight(type, (health[type] || {}).state || 'checking', (health[type] || {}).message || 'Checking…');
    $('scan-time').textContent = relativeTime(monitor.last_scan);
    $('version').textContent = library.version ? `· ${library.version}` : '';
    renderBanner();
    renderActivity();
    if (state.pendingFocus) { const from = state.pendingFocus; state.pendingFocus = null; restoreLibraryFocus(from); }
  }
  // Counted by the server over every title of the search or filter, not only the ones loaded so far.
  function renderBulk(stats, total) {
    const all = { length: stats.fill.titles };  // titles Tag can fill, in the library and in these results
    const shown = { length: (stats.results || stats.fill).titles };
    const narrowed = total !== stats.all;
    const bar = $('bulk-bar');
    bar.hidden = !all.length;
    if (!all.length) return;
    const scoped = $('fill-scoped'), whole = $('fill-all');
    const counts = (narrowed && stats.results ? stats.results : stats.fill).assets;
    const what = Object.entries(counts).map(([kind, count]) => assetText(kind, count)).join(', ');
    if (narrowed && shown.length) {
      $('bulk-text').textContent = `Missing in ${shown.length === 1 ? 'this result' : `these ${shown.length} results`}: ${what}.`;
      scoped.textContent = `Fill missing items for ${plural(shown.length, 'result')}`;
      scoped.hidden = false;
      whole.textContent = `Fill all ${titleCount(all.length)}`;
      whole.hidden = false;
    } else {
      $('bulk-text').textContent = narrowed ? `Nothing listed here is missing anything Tag can get. ${titleCount(all.length)} elsewhere ${all.length === 1 ? 'is' : 'are'}.` : `Missing: ${what}.`;
      scoped.hidden = true;
      whole.textContent = `Fill missing items for all ${titleCount(all.length)}`;
      whole.hidden = false;
      whole.className = `button small ${narrowed ? 'secondary' : 'primary'}`;
    }
    if (narrowed && shown.length) whole.className = 'button small secondary';
    scoped.disabled = whole.disabled = state.pending.has('fill');
  }
  function assetText(kind, count) {
    const names = { nfo: ['NFO', 'NFOs'], logo: ['clear logo', 'clear logos'], poster: ['poster', 'posters'], fanart: ['background', 'backgrounds'], banner: ['banner', 'banners'],
      'season-poster': ['season poster', 'season posters'], thumb: ['episode picture', 'episode pictures'], 'episode-nfo': ['episode NFO', 'episode NFOs'] };
    return plural(count, ...(names[kind] || [kind, `${kind}s`]));
  }
  function librariesOf(media) { return (state.library?.monitor?.libraries || []).filter(entry => entry.type === media); }
  const folderName = path => String(path).split('/').filter(Boolean).pop() || path;
  function renderEmpty(stats, total) {
    const isTV = state.media === 'tv';
    const [one, many] = nouns(state.media);
    const view = state.views[state.media];
    const empty = $('empty'), actions = $('empty-actions');
    empty.hidden = total > 0;
    actions.replaceChildren();
    if (total) return;
    const set = (title, text, ...buttons) => { $('empty-title').textContent = title; $('empty-description').textContent = text; actions.append(...buttons); };
    const settings = (label = 'Open Settings', browse = false) => button(label, 'button small secondary', () => go({ panel: 'settings', ...(browse ? { browse: state.media } : {}) }));
    const retry = () => button('Retry scan', 'button small primary', rescan);
    if (stats.all) {
      if (view.q) set(`No ${many} match “${view.q}”`, view.filter !== 'all' ? `Only ${view.filter === 'attention' ? 'titles that need attention' : 'titles that need you'} are listed. Try another title, or clear the search.` : 'Check the spelling, or clear the search to see everything.',
        button('Clear search', 'button small primary', () => setView({ q: '' })), ...(view.filter !== 'all' ? [button(`Show all ${many}`, 'button small secondary', () => setView({ q: '', filter: 'all' }))] : []));
      else if (view.filter === 'attention') set(`Every ${one} is complete`, isTV ? 'Every show has its NFOs, clear logo, poster, background, banner, season posters and episode pictures.' : 'Every movie has its NFO, clear logo, poster and background.', button(`Show all ${many}`, 'button small primary', () => setView({ filter: 'all' })));
      else set(`Nothing needs you`, 'No matches to choose and no problems to fix.', button(`Show all ${many}`, 'button small primary', () => setView({ filter: 'all' })));
      return;
    }
    if (state.offline) { set('Tag can’t be reached', 'Check that the Tag server is running. This page reconnects by itself.', button('Try again', 'button small primary', refresh)); return; }
    const libraries = librariesOf(state.media);
    const label = isTV ? 'TV Shows' : 'Movies';
    if (!libraries.length) { set(`No folder is set for ${label}`, `Choose the folder that holds your ${many}, and Tag will look after them.`, settings('Choose folder', true)); return; }
    const down = libraries.filter(entry => !entry.available || entry.error);
    if (down.length) {
      const first = down[0];
      set(state.library.monitor.configured ? `${folderName(first.path)} isn’t available` : `Choose where your ${many} are`,
        state.library.monitor.configured ? `Tag can’t open ${first.path}. Check that the drive or share is connected and Tag may read it, then retry — or choose another folder.`
          : `Tag looked in ${first.path}, but it isn’t there. Choose the folder that holds your ${many}.`,
        retry(), settings('Choose folder', true));
      return;
    }
    if (libraries.some(entry => !entry.scanned)) { set(`Checking ${libraries.map(entry => folderName(entry.path)).join(' and ')}…`, 'Tag is reading your folders.'); return; }
    set(`No ${many} in ${libraries.map(entry => folderName(entry.path)).join(' or ')} yet`,
      `Put each ${one} in its own folder inside ${libraries.map(entry => entry.path).join(' or ')}. Tag finds new ones by itself.`, retry(), settings());
  }
  function renderBanner() {
    const monitor = state.library?.monitor || {};
    const banner = $('error-banner');
    const problems = (monitor.libraries || []).filter(entry => entry.error);
    if (state.offline) {
      $('error-text').textContent = 'Tag can’t be reached right now. What you see is from the last time it answered; this page reconnects by itself.';
      $('error-actions').replaceChildren(button('Try again', 'button small secondary', refresh));
      banner.hidden = false; return;
    }
    if (!problems.length || !statsOf().all) { banner.hidden = true; return; }
    $('error-text').textContent = problems.map(entry => `${entry.type === 'tv' ? 'TV Shows' : 'Movies'}: ${entry.error}`).join(' ');
    $('error-actions').replaceChildren(button('Retry scan', 'button small secondary', rescan), button('Open Settings', 'button small quiet', () => go({ panel: 'settings' })));
    banner.hidden = false;
  }
  // The latest Fill missing items request stays on the page with where each title stands, until dismissed.
  const activityStates = [['working', 'Working'], ['filled', 'Filled'], ['match', 'Waiting for a match'], ['unavailable', 'Not available yet'], ['failed', 'Failed']];
  function renderActivity() {
    const section = $('activity');
    const dismissed = new Set(JSON.parse(localStorage.getItem('tag-dismissed') || '[]'));
    const batch = (state.library?.activity || []).find(entry => (!entry.media_type || entry.media_type === state.media) && !dismissed.has(entry.id));
    if (!batch || !batch.titles.length) { section.hidden = true; return; }
    const open = section.querySelector('details')?.open || false;
    const when = dateValue(batch.created);
    const scope = batch.scope === 'results' ? 'for search results' : batch.scope === 'title' ? `for ${batch.titles[0]?.title}` : 'for the whole library';
    const head = node('div', 'activity-head');
    head.append(node('strong', '', batch.done ? `Fill missing items ${scope}: finished` : `Filling missing items ${scope}…`),
      node('small', '', `${titleCount(batch.titles.length, batch.media_type || state.media)}${Object.keys(batch.assets || {}).length ? ` · asked for ${Object.entries(batch.assets).map(([k, c]) => assetText(k, c)).join(', ')}` : ''}${when ? ` · ${dateTime(when)}` : ''}`));
    const counts = node('p', 'activity-counts');
    for (const [key, label] of activityStates) if (batch.counts[key]) counts.append(node('span', `count ${key}`, `${label}: ${batch.counts[key]}`));
    const details = node('details');
    details.open = open;
    details.append(node('summary', '', 'Show each title'));
    const list = node('ul', 'activity-list');
    for (const entry of batch.titles) {
      const line = node('li', `state-${entry.state}`);
      line.append(button(entry.title || 'Untitled', 'link-button', () => go({ item: entry.id, media: batch.media_type || state.media })),
        node('span', 'state', activityStates.find(([key]) => key === entry.state)?.[1] || entry.state));
      if (entry.message && entry.state !== 'filled') line.append(node('small', '', entry.message));
      list.append(line);
    }
    details.append(list);
    const dismiss = button(batch.done ? 'Dismiss' : 'Hide', 'button small quiet', () => { dismissed.add(batch.id); localStorage.setItem('tag-dismissed', JSON.stringify([...dismissed].slice(-30))); renderActivity(); });
    dismiss.setAttribute('aria-label', 'Hide this fill request summary');
    head.append(dismiss);
    section.className = `activity${batch.done ? ' done' : ''}`;
    section.replaceChildren(head, counts, details);
    section.hidden = false;
  }
  function setLight(type, lightState, message) {
    const light = document.querySelector(`[data-light="${type}"]`);
    if (!light) return;
    light.className = `light ${lightState}`;
    light.title = message;
    const word = lightState === 'ok' ? 'folders connected' : lightState === 'error' ? 'needs attention' : 'checking';
    light.setAttribute('aria-label', word);
    const tab = light.closest('button');
    tab.title = message;
    tab.setAttribute('aria-label', `${type === 'tv' ? 'TV Shows' : 'Movies'}, ${word}. ${message}`);
  }
  let refreshing = null, again = false;
  function libraryUrl(query, extra = {}) { return `/api/library?${placeQuery({ ...query, ...extra })}`; }
  function remember(items) { for (const item of items || []) state.known.set(item.id, item); }
  // Asks for the first titles of the list on screen: one page, or as many as you have scrolled to. The open title
  // comes too, so its page is up to date even if it isn't loaded in the list.
  function refresh() {
    if (refreshing) { again = true; return refreshing; }
    refreshing = (async () => {
      try {
        const query = viewQuery();
        if (!state.shown[query.media]) state.shown[query.media] = PAGE;
        const url = libraryUrl(query, { limit: state.shown[query.media], include: state.route.item });
        // Every 5 seconds: the same page again is only a 304 from the server, and nothing is drawn again.
        const conditional = { etag: state.library?.url === url ? state.library.etag : null };
        const result = await api(url, undefined, conditional);
        if (result) {
          remember(result.movies); remember(result.extra);
          state.library = { ...result, asked: viewKey(query), url, etag: conditional.etag };
        }
        state.offline = false;
        render();
      } catch (error) {
        state.offline = true;
        for (const type of ['movie', 'tv']) setLight(type, 'error', 'Tag can’t be reached right now.');
        if (!state.library) state.library = { movies: [], monitor: {}, activity: [] };
        render();
      } finally {
        refreshing = null; resolveReady();
        // The search, filter or sort changed while this was on its way: ask for the list as it is now.
        if (again || (!state.offline && !pageCurrent())) { again = false; if (!state.offline) refresh(); }
        else if (!$('load-more').hidden && $('load-more').getBoundingClientRect().top < innerHeight + 800) showMore();  // still near the end
      }
    })();
    return refreshing;
  }
  // A new search, filter, sort or library starts again at the first page.
  function viewChanged() {
    const query = viewQuery();
    if (state.library && !pageCurrent()) { state.shown[query.media] = PAGE; refresh(); }
  }
  function showMore() {
    if (refreshing || !pageCurrent() || visibleItems().length >= (state.library.total || 0)) return;
    state.shown[state.media] = visibleItems().length + PAGE;
    refresh();
  }
  async function rescan() {
    const scan = $('scan'); scan.disabled = true; scan.classList.add('spinning');
    try {
      const result = await api('/api/scan', {});
      await refresh();
      const libraries = result.libraries || [];
      const failed = libraries.filter(entry => !entry.ok);
      const name = entry => entry.type === 'tv' ? 'TV Shows' : 'Movies';
      const fine = [...new Set(libraries.filter(entry => entry.ok).map(name))];
      if (!failed.length) toast(`${fine.join(' and ') || 'Folders'} rescanned.`);
      else toast(`${fine.length ? `${fine.join(' and ')} rescanned. ` : ''}${failed.map(entry => `${name(entry)}: ${entry.message}`).join(' ')}`, true);
    } catch (error) { toast(error.message, true); }
    finally { scan.disabled = false; scan.classList.remove('spinning'); }
  }
  async function fillMissing(ids, scope) {
    if (state.pending.has('fill')) return;
    state.pending.add('fill'); render();
    try {
      const result = await api('/api/fill-missing', { media_type: state.media, ids, scope });
      const titles = Number(result.titles) || 0;
      if (!titles) toast('Nothing to get right now: these titles are complete or Tag is already working on them.');
      else {
        const asked = Object.entries(result.assets || {}).map(([kind, count]) => assetText(kind, count)).join(', ');
        toast(`Asked for ${asked || 'missing items'} for ${titleCount(titles)}. Progress is shown above the list.`);
        const dismissed = JSON.parse(localStorage.getItem('tag-dismissed') || '[]').filter(id => id !== result.batch);
        localStorage.setItem('tag-dismissed', JSON.stringify(dismissed));
      }
      await refresh();
    } catch (error) { toast(error.message, true); }
    finally { state.pending.delete('fill'); render(); }
  }

  // ---------- dialog places ----------
  function beginView(route, eyebrow, title, description) {
    const token = ++state.dialog;
    $('dialog-error').hidden = true;
    $('dialog-guard').hidden = true;
    $('dialog-eyebrow').textContent = eyebrow;
    $('dialog-title').textContent = title;
    $('dialog-description').textContent = description || '';
    $('dialog-description').hidden = !description;
    const content = $('dialog-content');
    content.replaceChildren(...(route.item || route.panel ? [backLink(route)] : []), node('div', 'dialog-loading', 'Loading…'));
    if (!picker.open) picker.showModal();
    return token;
  }
  const live = token => token === state.dialog && picker.open;
  function showDialogError(message, token) { if (token !== undefined && !live(token)) return; $('dialog-error').textContent = message; $('dialog-error').hidden = false; }
  function backLink(route) {
    const parent = parentRoute(route);
    let label = 'Back to the library';
    const item = parent.item && findItem(parent.item);
    if (parent.item && parent.season !== undefined) label = `Back to ${parent.season === 0 ? 'Specials' : `Season ${parent.season}`}`;
    else if (item) label = `Back to ${item.title}`;
    const link = button(`← ${label}`, 'back-link', () => goUp(route));
    return link;
  }
  function finishView(route, token, ...children) {
    if (!live(token)) return false;
    $('dialog-content').replaceChildren(backLink(route), ...children);
    return true;
  }
  const findItem = id => state.known.get(id);
  async function openRoute(route, from) {
    await ready;
    const focusKey = from && inDialog(from) && routeUrl(parentRoute(from)) === routeUrl(route) ? keyOf(from) : null;
    if (route.panel === 'settings') return openSettings(route);
    if (route.panel === 'upgrade') return startUpgrade(route);
    let item = findItem(route.item);
    if (!item && route.item) {  // an address for a title that isn't in the list loaded so far
      try { remember((await api(libraryUrl({ media: route.media }, { limit: 1, include: route.item }))).extra); } catch {}
      if (state.route !== route) return;
      item = findItem(route.item);
    }
    if (!item) {
      const token = beginView(route, 'NOT FOUND', 'This title isn’t in the library', 'It may have been moved, renamed or removed. Rescanning the folders updates the list.');
      finishView(route, token, button('Back to the library', 'button small primary', closeToLibrary));
      return;
    }
    if (item.media_type !== route.media) { navigate({ ...route, media: item.media_type }, { replace: true, force: true }); return; }
    const views = { logo: openLogos, match: openMatches, art: openArt, nfo: openNfo, history: openHistory };
    if (route.panel && views[route.panel]) return views[route.panel](item, route, focusKey);
    if (route.season !== undefined) return openSeason(item, route, focusKey);
    return openDetails(item, route, focusKey);
  }
  function assetCard(item, route, { kind, has, image, size, note, actionRoute, historyRoute, extra, where = {} }) {
    const info = kinds[kind];
    const card = node('article', `asset-card${has ? '' : ' missing'}`);
    const frame = node('div', `asset-image shape-${info.shape || (kind === 'logo' ? 'logo' : 'text')}`);
    if (image && has) { const img = node('img'); img.alt = `Current ${info.noun}`; img.src = image; img.loading = 'lazy'; frame.append(img); }
    else if (kind === 'nfo') frame.append(node('span', 'asset-placeholder', has ? 'NFO' : 'No NFO yet'));
    else frame.append(node('span', 'asset-placeholder', 'Missing'));
    if (kind !== 'nfo' && kind !== 'logo') markSaving(frame, savingKey(item.id, kind, where.season, where.episode));
    const text = node('div', 'asset-text');
    text.append(node('strong', '', info.label), node('small', '', note || (has ? (size || 'In place') : 'Missing')));
    const actions = node('div', 'asset-actions');
    if (actionRoute) actions.append(button(has ? info.replace : info.add, `button small ${has ? 'secondary' : 'primary'}`, () => go(actionRoute), keyOf({ ...actionRoute, media: route.media })));
    if (extra) actions.append(extra);
    if (historyRoute) actions.append(button('Earlier versions', 'button small quiet', () => go(historyRoute), keyOf({ ...historyRoute, media: route.media })));
    card.append(frame, text, actions);
    return card;
  }
  async function openDetails(item, route, focusKey) {
    const isTV = item.media_type === 'tv';
    const token = beginView(route, isTV ? 'TV SHOW' : 'MOVIE', yearTitle(item), '');
    const head = node('div', 'details-head');
    head.append(node('p', 'details-folder', item.folder));
    const match = item.movie_id ? `${isTV ? 'TheTVDB' : 'TMDB'} ${item.movie_id}${item.match_source ? ` · from ${{ nfo: 'its NFO', folder: 'the folder name', manual: 'your choice', radarr: 'Radarr', sonarr: 'Sonarr' }[item.match_source] || item.match_source}` : ''}` : 'Not matched yet';
    const matchLine = node('p', 'details-match', `Matched to ${match}. `);
    matchLine.append(button(item.status === 'needs_match' ? 'Choose the match' : 'Change match', 'link-button', () => go({ item: item.id, panel: 'match' }), 'match::'));
    head.append(matchLine);
    const missing = missingOf(item);
    if (item.status === 'needs_match') head.append(node('p', 'notice', 'Tag isn’t sure which title this folder is, so it can’t get anything for it yet. Choose the match first.'));
    else if (item.status === 'error' && item.message) head.append(node('p', 'notice error', item.message));
    if (isWorking(item) && missing.length) head.append(node('p', 'details-working', `Tag is getting: ${missing.map(m => m.label).join(', ')}.`));
    else if (missing.length) {
      const fill = node('div', 'details-fill');
      fill.append(node('p', '', `Missing: ${missing.map(m => m.label).join(', ')}.${item.fill_message ? ` ${item.fill_message}` : ''}`));
      const fillOne = button(`Fill missing items for this ${isTV ? 'show' : 'movie'}`, 'button small primary', async () => {
        fillOne.disabled = true;
        try {
          const result = await api('/api/fill-missing', { media_type: item.media_type, ids: [item.id], scope: 'title' });
          toast(result.titles ? `Tag is getting the missing items for ${item.title}. Progress is shown above the list.` : `Nothing to get for ${item.title} right now.`);
          await refresh();
          if (live(token)) openDetails(findItem(item.id) || item, route, 'fill');
        } catch (error) { showDialogError(error.message, token); fillOne.disabled = false; }
      });
      fillOne.dataset.focusKey = 'fill';
      fill.append(fillOne);
      head.append(fill);
    } else head.append(node('p', 'details-complete', 'Nothing is missing.'));
    const grid = node('div', 'asset-grid');
    const art = (kind, has, version) => assetCard(item, route, {
      kind, has, image: has ? `${kind === 'fanart' ? `${itemPath(item, 'fanart-thumb')}?` : `${artUrl(item, kind, {}, 'art-thumb')}&`}v=${encodeURIComponent(version || 'current')}` : '',
      size: kind === 'fanart' && item.fanart_size ? sizeLabel(...item.fanart_size) : '', actionRoute: { item: item.id, panel: 'art', kind }, historyRoute: { item: item.id, panel: 'history', kind }
    });
    grid.append(assetCard(item, route, { kind: 'logo', has: item.has_logo, image: item.has_logo ? `${itemPath(item, 'logo')}?v=${encodeURIComponent(item.logo_version || 'current')}` : '',
      actionRoute: item.status === 'needs_match' ? null : { item: item.id, panel: 'logo' }, historyRoute: { item: item.id, panel: 'history', kind: 'logo' },
      note: item.status === 'needs_match' ? 'Choose the match first' : '' }));
    grid.append(art('poster', item.has_poster, item.poster_version), art('fanart', item.has_fanart, item.fanart_version));
    if (isTV) grid.append(art('banner', item.has_banner, item.banner_version));
    grid.append(assetCard(item, route, { kind: 'nfo', has: item.has_nfo, note: item.has_nfo ? (isTV ? 'tvshow.nfo' : 'Title, plot, IDs and more') : 'No NFO yet',
      actionRoute: { item: item.id, panel: 'nfo', level: 'title' }, historyRoute: { item: item.id, panel: 'history', kind: 'nfo', level: 'title' } }));
    const children = [head, grid];
    if (!isTV) { if (finishView(route, token, ...children)) focusIn($('dialog-content'), focusKey); return; }
    const seasons = node('section', 'season-list');
    seasons.append(node('h3', '', 'Seasons'), node('div', 'dialog-loading', 'Reading seasons…'));
    if (!finishView(route, token, ...children, seasons)) return;
    let result;
    try { result = await api(itemPath(item, 'seasons')); }
    catch (error) { if (live(token)) seasons.replaceChildren(node('h3', '', 'Seasons'), node('p', 'notice error', error.message)); return; }
    if (!live(token)) return;
    const list = node('div', 'season-rows');
    for (const season of result.seasons || []) {
      const needs = [];
      if (!season.has_poster && season.episodes) needs.push('season poster');
      if (season.missing_thumbs) needs.push(plural(season.missing_thumbs, 'episode picture'));
      if (season.missing_nfos) needs.push(plural(season.missing_nfos, 'episode NFO'));
      const row = node('div', `season-row${needs.length ? ' needs' : ''}`);
      const pic = node('div', 'season-thumb');
      if (season.has_poster) { const img = node('img'); img.alt = ''; img.loading = 'lazy'; img.src = `${artUrl(item, 'season-poster', { season: season.season }, 'art-thumb')}&v=${encodeURIComponent(season.poster_version)}`; pic.append(img); }
      markSaving(pic, savingKey(item.id, 'season-poster', season.season));
      const text = node('div', 'season-text');
      text.append(node('strong', '', season.label), node('small', '', `${plural(season.episodes, 'episode')} · ${needs.length ? `Missing: ${needs.join(', ')}` : 'Complete'}`));
      const open = button(`Open ${season.label}`, `button small ${needs.length ? 'primary' : 'secondary'}`, () => go({ item: item.id, season: season.season }), `season:${season.season}`);
      row.append(pic, text, open); list.append(row);
    }
    if (!(result.seasons || []).length) list.append(node('div', 'dialog-empty', 'No season folders or episodes were found in this show’s folder.'));
    seasons.replaceChildren(node('h3', '', 'Seasons'), list);
    focusIn($('dialog-content'), focusKey);
  }
  async function openSeason(show, route, focusKey) {
    const label = route.season === 0 ? 'Specials' : `Season ${route.season}`;
    const token = beginView(route, 'SEASON', `${show.title} · ${label}`, '');
    let seasons, episodes;
    try { [seasons, episodes] = await Promise.all([api(itemPath(show, 'seasons')), api(`${itemPath(show, 'episodes')}?season=${encodeURIComponent(route.season)}`)]); }
    catch (error) { if (finishView(route, token)) showDialogError(error.message, token); return; }
    if (!live(token)) return;
    const season = (seasons.seasons || []).find(entry => entry.season === route.season) || { season: route.season, label, has_poster: false, has_banner: false };
    const where = { season: route.season };
    const grid = node('div', 'asset-grid season-assets');
    for (const kind of ['season-poster', 'season-banner']) {
      const key = kind.split('-')[1];
      const has = season[`has_${key}`], version = season[`${key}_version`];
      grid.append(assetCard(show, route, { kind, has, where, image: has ? `${artUrl(show, kind, where, 'art-thumb')}&v=${encodeURIComponent(version)}` : '',
        actionRoute: { item: show.id, season: route.season, panel: 'art', kind }, historyRoute: { item: show.id, season: route.season, panel: 'history', kind } }));
    }
    grid.append(assetCard(show, route, { kind: 'nfo', has: season.has_nfo, note: season.folder ? (season.has_nfo ? 'season.nfo' : 'No season.nfo yet') : 'This season has no folder, so it can’t have a season.nfo',
      actionRoute: season.folder ? { item: show.id, season: route.season, panel: 'nfo', level: 'season' } : null,
      historyRoute: season.folder ? { item: show.id, season: route.season, panel: 'history', kind: 'nfo', level: 'season' } : null }));
    const list = node('div', 'episode-list');
    list.append(node('h3', '', 'Episodes'));
    for (const episode of episodes.episodes || []) {
      const code = episode.episode !== null && episode.episode !== undefined ? `E${String(episode.episode).padStart(2, '0')}` : 'Episode';
      const artRoute = { item: show.id, season: route.season, panel: 'art', kind: 'thumb', episode: episode.path };
      const nfoRoute = { item: show.id, season: route.season, panel: 'nfo', level: 'episode', episode: episode.path };
      const needs = [!episode.has_thumb && 'picture', !episode.has_nfo && 'NFO'].filter(Boolean);
      const row = node('div', `episode-row${needs.length ? ' needs' : ''}`);
      const thumb = node('button', `episode-thumb${episode.has_thumb ? '' : ' empty'}`); thumb.type = 'button';
      thumb.dataset.focusKey = `thumbimg:${episode.path}`;
      thumb.setAttribute('aria-label', `${episode.has_thumb ? kinds.thumb.replace : kinds.thumb.add} for ${code} ${episode.title}`);
      if (episode.has_thumb) { const img = node('img'); img.alt = ''; img.loading = 'lazy'; img.src = `${artUrl(show, 'thumb', { episode: episode.path }, 'art-thumb')}&v=${encodeURIComponent(episode.thumb_version)}`; thumb.append(img); }
      else { thumb.innerHTML = icons.plus; thumb.append(node('span', '', 'Add episode picture')); }
      thumb.addEventListener('click', () => go(artRoute));
      markSaving(thumb, savingKey(show.id, 'thumb', undefined, episode.path));
      const text = node('div', 'episode-text');
      const title = node('strong', '', episode.title); title.prepend(node('span', 'episode-code', code));
      text.append(title, node('small', '', [episode.aired, episode.intro && `Intro ${episode.intro}`, episode.credits && `Credits ${episode.credits}`, needs.length ? `Missing: ${needs.join(' and ')}` : 'Complete'].filter(Boolean).join(' · ')), node('small', 'episode-file', episode.file));
      const actions = node('div', 'episode-actions');
      actions.append(button(episode.has_thumb ? 'Replace picture' : kinds.thumb.add, `button small ${episode.has_thumb ? 'quiet' : 'primary'}`, () => go(artRoute), keyOf({ ...artRoute, media: route.media })),
        button(episode.has_nfo ? 'Edit info' : 'Add info', `button small ${episode.has_nfo ? 'quiet' : 'primary'}`, () => go(nfoRoute), keyOf({ ...nfoRoute, media: route.media })));
      actions.children[0].setAttribute('aria-label', `${episode.has_thumb ? 'Replace picture' : 'Add episode picture'} for ${code} ${episode.title}`);
      actions.children[1].setAttribute('aria-label', `${episode.has_nfo ? 'Edit info' : 'Add info'} for ${code} ${episode.title}`);
      row.append(thumb, text, actions); list.append(row);
    }
    if (!(episodes.episodes || []).length) list.append(node('div', 'dialog-empty', 'This season has no episode files.'));
    if (finishView(route, token, grid, list)) focusIn($('dialog-content'), focusKey);
  }
  function placeLabel(item, route) {
    if (route.episode) return `${item.title} · ${route.episode.split('/').pop()}`;
    if (route.season !== undefined && (route.level === 'season' || String(route.kind || '').startsWith('season'))) return `${item.title} · ${route.season === 0 ? 'Specials' : `Season ${route.season}`}`;
    return item.title;
  }

  // ---------- pictures: compare, preview larger, confirm ----------
  async function openArt(item, route) {
    const kind = route.kind;
    const info = kinds[kind];
    if (!info || kind === 'nfo' || kind === 'logo') { navigate(parentRoute(route), { replace: true, force: true }); return; }
    const where = { season: route.season, episode: route.episode };
    const label = placeLabel(item, route);
    const token = beginView(route, info.label.toUpperCase(), `${info.label} for ${label}`, '');
    const load = async refreshOptions => {
      if (!live(token)) return;
      $('dialog-error').hidden = true;
      $('dialog-content').replaceChildren(backLink(route), node('div', 'dialog-loading', `Finding ${info.noun} choices…`));
      let result;
      try { result = await api(`${artUrl(item, kind, where, 'art-options')}${refreshOptions ? '&refresh=1' : ''}`); }
      catch (error) { if (!live(token)) return; result = { candidates: [], sources: {}, failed: true, complete: false }; showDialogError(error.message, token); }
      if (!live(token)) return;
      const has = !!result.current;
      const currentSrc = has ? `${artUrl(item, kind, where)}&v=${encodeURIComponent(Date.now())}` : '';
      const fileName = result.file || info.file || `the ${info.noun}`;
      const compare = node('section', 'compare'); compare.hidden = true;
      const intro = node('div', 'art-current');
      const frame = node('div', `art-frame shape-${info.shape}`);
      if (has) { const img = node('img'); img.alt = `Current ${info.noun}`; img.src = currentSrc; frame.append(img); } else frame.append(node('span', 'asset-placeholder', 'Missing'));
      markSaving(frame, savingKey(item.id, kind, route.season, route.episode));  // an earlier choice still being saved
      const text = node('div');
      text.append(node('strong', '', has ? `Current ${fileName}` : `There is no ${fileName} yet`),
        node('small', '', has ? sizeLabel(result.current[0], result.current[1]) : 'Choose one below or upload your own.'),
        node('small', '', `Saved ${info.shape === 'wide' && kind === 'thumb' ? 'beside the episode' : 'in the folder'}. ${has ? 'The current one is kept in Earlier versions.' : ''}`));
      if (has) text.append(button('View larger', 'link-button', () => lightbox(currentSrc, `Current ${info.noun}`)));
      intro.append(frame, text);
      const choose = (src, sizeText, source, save) => {
        compare.replaceChildren();
        const panes = node('div', `compare-panes shape-${info.shape}`);
        const pane = (title, image, caption) => {
          const box = node('figure', 'compare-pane');
          const fr = node('div', `art-frame shape-${info.shape}`);
          if (image) { const img = node('img'); img.alt = title; img.src = image; fr.append(img); } else fr.append(node('span', 'asset-placeholder', 'None'));
          const cap = node('figcaption'); cap.append(node('strong', '', title), node('small', '', caption));
          if (image) cap.append(button('View larger', 'link-button', () => lightbox(image, title)));
          box.append(fr, cap); return box;
        };
        panes.append(pane('Current', currentSrc, has ? sizeLabel(result.current[0], result.current[1]) : 'Nothing yet'), pane('New', src, `${sizeText}${source ? ` · ${source}` : ''}`));
        const confirm = button(`${has ? info.replace : info.add.replace(/^Choose/, 'Use this')}${has ? '' : ''}`, 'button primary', async () => {
          // Save closes at once; the download and the write finish in the background and report in a toast.
          confirm.disabled = cancel.disabled = true;
          const saving = queueSave(savingKey(item.id, kind, route.season, route.episode), src, save);
          returnToOrigin(route);
          render();
          try {
            const saved = await saving;
            toast(`${info.label} ${has ? 'replaced' : 'added'} for ${label}${saved?.width ? ` (${sizeLabel(saved.width, saved.height)})` : ''}.${has ? ' The old one is in Earlier versions.' : ''}`);
          } catch (error) {
            toast(`The ${info.noun} for ${label} wasn’t saved. ${error.message}`, true);
          } finally {
            await refreshing;  // a list fetched before the save finished would show the old picture
            refresh();
          }
        });
        const cancel = button('Choose another', 'button secondary', () => { compare.hidden = true; grid.hidden = false; toolbar.hidden = false; });
        const bar = node('div', 'compare-actions'); bar.append(cancel, confirm);
        compare.append(node('h3', '', has ? `Replace the current ${info.noun} with this one?` : `Add this ${info.noun}?`), panes, bar);
        compare.hidden = false; grid.hidden = true; toolbar.hidden = true;
        confirm.focus();
      };
      const toolbar = node('div', 'art-toolbar');
      const upload = button('Upload your own…', 'button small secondary');
      const input = node('input'); input.type = 'file'; input.accept = 'image/jpeg,image/png,image/webp'; input.hidden = true;
      input.addEventListener('change', async () => {
        const file = input.files[0]; input.value = '';
        if (!file) return;
        try {
          const body = await toJpeg(file);
          if (body.size > 40 * 1024 * 1024) throw new Error('The image must be smaller than 40 MB.');
          const url = URL.createObjectURL(body);
          const dims = await new Promise(resolve => { const img = new Image(); img.onload = () => resolve([img.naturalWidth, img.naturalHeight]); img.onerror = () => resolve([0, 0]); img.src = url; });
          choose(url, sizeLabel(...dims), 'your upload', async () => {
            const response = await fetch(artUrl(item, kind, where, 'art-upload'), { method: 'POST', headers: { 'Content-Type': 'image/jpeg', 'X-Tag-Request': '1', Accept: 'application/json' }, body, cache: 'no-store' });
            const saved = await response.json().catch(() => ({}));
            if (!response.ok) { const error = new Error(saved.error || `The upload could not be completed (${response.status}).`); error.status = response.status; throw error; }
            return saved;
          });
        } catch (error) { showDialogError(error instanceof TypeError ? 'Cannot reach Tag. Check your connection and try again.' : error.message, token); }
      });
      upload.addEventListener('click', () => input.click());
      const filters = node('div', 'filter-group'); filters.setAttribute('role', 'group'); filters.setAttribute('aria-label', 'Picture size');
      toolbar.append(kind === 'fanart' ? filters : node('span'), upload, input);
      // Provider coverage: a provider that didn't answer is never presented as "nothing found".
      const sources = node('p', 'art-sources');
      const entries = Object.entries(result.sources || {});
      sources.append(document.createTextNode(entries.map(([name, s]) => s.state === 'failed' ? `${name}: couldn’t be reached` : s.state === 'none' ? `${name}: none` : `${name}: ${s.count} found`).join(' · ')));
      if (result.failed || !result.complete) sources.append(document.createTextNode(' '), button('Try again', 'link-button', () => load(true)));
      const hosts = ['assets.fanart.tv', 'image.tmdb.org', 'artworks.thetvdb.com'];
      const candidates = (result.candidates || []).filter(candidate => { try { const url = new URL(candidate.preview); return url.protocol === 'https:' && hosts.includes(url.hostname); } catch { return false; } });
      const grid = node('div', `candidate-grid art-grid ${info.shape}`);
      const passes = (candidate, filter) => filter === 'uhd' ? candidate.width >= 3840 || candidate.height >= 2160 : filter === 'hd' ? candidate.width >= 1920 || candidate.height >= 1080 : true;
      const draw = () => {
        const filter = kind === 'fanart' ? (localStorage.getItem('tag-fanart-filter') || 'all') : 'all';
        if (kind === 'fanart') filters.replaceChildren(...[['all', 'All sizes'], ['hd', '1080p and up'], ['uhd', '4K only']].map(([key, text]) => {
          const choice = node('button', `filter${key === filter ? ' active' : ''}`, text); choice.type = 'button'; choice.setAttribute('aria-pressed', String(key === filter));
          choice.append(node('span', '', String(candidates.filter(candidate => passes(candidate, key)).length)));
          choice.addEventListener('click', () => { localStorage.setItem('tag-fanart-filter', key); draw(); }); return choice;
        }));
        const shown = candidates.filter(candidate => passes(candidate, filter));
        if (!shown.length) {
          const message = candidates.length ? 'Nothing at this size. Choose another size above, or upload your own.'
            : result.failed ? `Tag couldn’t reach ${entries.map(([name]) => name).join(' or ')}, so it can’t show choices right now. Try again in a moment, or upload your own.`
              : !result.complete ? `No ${info.noun} was found, but not every source answered. Try again, or upload your own.`
                : `No ${info.noun} was found online for this title. You can upload your own.`;
          grid.replaceChildren(node('div', 'dialog-empty', message)); return;
        }
        grid.replaceChildren(...shown.map(candidate => {
          const card = node('article', 'candidate');
          const fr = node('div', `art-frame shape-${info.shape}`); const img = node('img'); img.src = candidate.preview; img.loading = 'lazy'; img.alt = `${info.label} from ${candidate.source}`; fr.append(img);
          if (info.shape === 'wide' && (candidate.width >= 3840 || candidate.height >= 2160)) fr.append(node('span', 'fanart-badge', '4K'));
          const details = node('div', 'candidate-info'); const textBox = node('div');
          const sizeText = info.shape === 'wide' ? sizeLabel(candidate.width, candidate.height) : candidate.width && candidate.height ? `${candidate.width} × ${candidate.height}` : 'Size unknown';
          const extra = [candidate.source];
          if (candidate.source === 'TMDB') extra.push(`${candidate.likes} votes`); else if (candidate.source === 'fanart.tv') extra.push(`${candidate.likes} likes`);
          if (candidate.lang) extra.push(language(candidate.lang));
          textBox.append(node('strong', '', sizeText), node('small', '', extra.join(' · ')));
          const pick = button('Compare', 'button small secondary', () => choose(candidate.url && candidate.preview ? candidate.preview : candidate.url, sizeText, candidate.source,
            () => api(itemPath(item, 'art'), { kind, candidate_id: candidate.id, season: route.season ?? null, episode: route.episode || null, identity: result.identity })));
          pick.setAttribute('aria-label', `Compare ${sizeText} ${info.noun} from ${candidate.source} with the current one`);
          details.append(textBox, pick); card.append(fr, details); return card;
        }));
      };
      draw();
      if (!live(token)) return;
      $('dialog-content').replaceChildren(backLink(route), intro, compare, toolbar, sources, grid);
      $('dialog-title').focus({ preventScroll: true });
    };
    load(false);
  }
  function lightbox(src, alt) {
    const overlay = node('div', 'lightbox'); overlay.setAttribute('role', 'group'); overlay.setAttribute('aria-label', `${alt}, larger`);
    const img = node('img'); img.src = src; img.alt = alt;
    const close = button('Close the larger view', 'button small secondary', () => { overlay.remove(); opener?.focus(); });
    const opener = document.activeElement;
    overlay.append(img, close);
    overlay.addEventListener('click', event => { if (event.target === overlay) close.click(); });
    overlay.addEventListener('keydown', event => { if (event.key === 'Escape') { event.preventDefault(); event.stopPropagation(); close.click(); } });
    picker.append(overlay); close.focus();
  }

  // ---------- clear logos ----------
  async function openLogos(item, route) {
    const token = beginView(route, 'CLEAR LOGO', `Clear logo for ${item.title}`, 'English logos first, then language-free ones. The best one is marked Recommended.');
    let result;
    try { result = await api(itemPath(item, 'candidates')); }
    catch (error) {
      if (!finishView(route, token)) return;
      showDialogError(error.message, token);
      if (error.status === 422) $('dialog-content').append(button('Choose the match', 'button small primary', () => navigate({ ...route, panel: 'match' }, { replace: true, force: true })));
      return;
    }
    if (!live(token)) return;
    const has = item.has_logo;
    const currentSrc = has ? `${itemPath(item, 'logo')}?v=${encodeURIComponent(item.logo_version || 'current')}` : '';
    const intro = node('div', 'art-current');
    const frame = node('div', 'art-frame shape-logo');
    if (has) { const img = node('img'); img.alt = 'Current clear logo'; img.src = currentSrc; frame.append(img); } else frame.append(node('span', 'asset-placeholder', 'Missing'));
    const text = node('div'); text.append(node('strong', '', has ? 'Current clearlogo.png' : 'There is no clearlogo.png yet'), node('small', '', has ? 'Kept in Earlier versions if you replace it.' : 'Choose one below.'));
    intro.append(frame, text);
    const compare = node('section', 'compare'); compare.hidden = true;
    const grid = node('div', 'candidate-grid');
    const candidates = (result.candidates || []).filter(candidate => { try { const url = new URL(candidate.url); return url.protocol === 'https:' && url.hostname === 'assets.fanart.tv'; } catch { return false; } });
    if (!candidates.length) grid.append(node('div', 'dialog-empty', `fanart.tv has no clear logos for this title yet.${has ? ' Your current logo stays in place.' : ' Tag checks again later.'}`));
    for (const candidate of candidates) {
      const card = node('article', `candidate${candidate.recommended ? ' recommended' : ''}`);
      const preview = node('div', 'candidate-image'); const img = node('img'); img.src = candidate.url; img.alt = `${item.title} clear logo, ${language(candidate.lang)}`; img.loading = 'lazy'; preview.append(img);
      card.append(preview);
      if (candidate.recommended) card.append(node('div', 'recommended-label', 'Recommended'));
      const info = node('div', 'candidate-info'); const details = node('div');
      const size = candidate.width && candidate.height ? `${candidate.width} × ${candidate.height}` : ['hdmovielogo', 'hdtvlogo'].includes(candidate.kind) ? 'HD logo' : 'Standard logo';
      details.append(node('strong', '', language(candidate.lang)), node('small', '', `${size} · ${Number(candidate.likes) || 0} likes`));
      const pick = button('Compare', 'button small secondary', () => {
        compare.replaceChildren();
        const panes = node('div', 'compare-panes shape-logo');
        for (const [title, src, caption] of [['Current', currentSrc, has ? 'clearlogo.png' : 'Nothing yet'], ['New', candidate.url, `${language(candidate.lang)} · ${size}`]]) {
          const box = node('figure', 'compare-pane'); const fr = node('div', 'art-frame shape-logo');
          if (src) { const im = node('img'); im.src = src; im.alt = title; fr.append(im); } else fr.append(node('span', 'asset-placeholder', 'None'));
          const cap = node('figcaption'); cap.append(node('strong', '', title), node('small', '', caption)); box.append(fr, cap); panes.append(box);
        }
        const confirm = button(has ? kinds.logo.replace : kinds.logo.add, 'button primary', async () => {
          confirm.disabled = true; confirm.textContent = 'Saving…';
          try {
            await api(itemPath(item, 'fetch'), { replace: !!has, candidate_id: candidate.id });
            toast(`Tag is saving the clear logo for ${item.title}.${has ? ' The old one is kept in Earlier versions.' : ''}`);
            refresh();
            if (live(token)) returnToOrigin(route);
          } catch (error) { showDialogError(error.message, token); if (live(token)) { confirm.disabled = false; confirm.textContent = has ? kinds.logo.replace : kinds.logo.add; } }
        });
        const back = button('Choose another', 'button secondary', () => { compare.hidden = true; grid.hidden = false; });
        const bar = node('div', 'compare-actions'); bar.append(back, confirm);
        compare.append(node('h3', '', has ? 'Replace the current clear logo with this one?' : 'Add this clear logo?'), panes, bar);
        compare.hidden = false; grid.hidden = true; confirm.focus();
      });
      pick.setAttribute('aria-label', `Compare the ${language(candidate.lang)} logo with the current one`);
      info.append(details, pick); card.append(info); grid.append(card);
    }
    finishView(route, token, intro, compare, grid);
    $('dialog-title').focus({ preventScroll: true });
  }

  // ---------- match ----------
  async function openMatches(item, route) {
    const isTV = item.media_type === 'tv';
    const token = beginView(route, isTV ? 'TV SHOW MATCH' : 'MOVIE MATCH', `Which ${isTV ? 'show' : 'movie'} is ${item.title}?`,
      `Tag uses the match to find artwork and information. ${item.has_logo ? 'Your current files stay in place.' : 'After you choose, Tag gets the missing items.'}`);
    let matches = [], errorMessage = '';
    try { matches = (await api(itemPath(item, 'matches'))).matches || []; } catch (error) { errorMessage = error.message; }
    if (!live(token)) return;
    const content = node('div');
    const apply = async (id, control) => {
      if (!/^\d+$/.test(String(id)) || Number(id) < 1) { showDialogError(`Enter a valid numeric ${isTV ? 'TheTVDB show' : 'TMDB movie'} ID.`, token); return; }
      control.disabled = true;
      try {
        await api(itemPath(item, 'match'), { [isTV ? 'tvdb_id' : 'tmdb_id']: Number(id) });
        toast(`Match saved for ${item.title}.`);
        await refresh();
        if (live(token)) returnToOrigin(route);
      } catch (error) { showDialogError(error.message, token); } finally { control.disabled = false; }
    };
    if (matches.length) {
      const list = node('div', 'match-list');
      for (const match of matches) {
        const row = node('div', 'match-choice'); const detail = node('div');
        detail.append(node('strong', '', match.title || 'Untitled'), node('small', '', match.year ? String(match.year) : 'Year unknown'));
        const select = button('This one', 'button small secondary'); select.addEventListener('click', () => apply(isTV ? match.tvdb_id : match.tmdb_id, select));
        select.setAttribute('aria-label', `Match to ${match.title}${match.year ? ` (${match.year})` : ''}`);
        row.append(detail, select); list.append(row);
      }
      content.append(list);
    } else content.append(node('div', 'dialog-empty', errorMessage || `No matching titles were found. Enter its ${isTV ? 'TheTVDB' : 'TMDB'} ID below.`));
    const form = node('form', 'manual-match');
    const idLabel = isTV ? 'TheTVDB show ID' : 'TMDB movie ID';
    const labelEl = node('label', '', `Know the exact title? Enter its ${idLabel}`); labelEl.htmlFor = 'tmdb-id';
    const fields = node('div'); const input = node('input'); input.id = 'tmdb-id'; input.inputMode = 'numeric'; input.placeholder = idLabel; input.autocomplete = 'off';
    const submit = node('button', 'button secondary', 'Save match'); submit.type = 'submit';
    fields.append(input, submit);
    const hint = node('p', '', isTV ? 'Find the series ID on its page at ' : 'The ID is the number in the movie’s page address on ');
    const link = node('a', '', isTV ? 'TheTVDB' : 'The Movie Database'); link.href = isTV ? 'https://thetvdb.com/' : `https://www.themoviedb.org/search/movie?query=${encodeURIComponent(item.title)}`; link.target = '_blank'; link.rel = 'noreferrer';
    hint.append(link, document.createTextNode('.'));
    form.append(labelEl, fields, hint);
    form.addEventListener('submit', event => { event.preventDefault(); apply(input.value.trim(), submit); });
    content.append(form);
    finishView(route, token, content);
    $('dialog-title').focus({ preventScroll: true });
  }

  // ---------- earlier versions ----------
  async function openHistory(item, route) {
    const kind = route.kind;
    const info = kinds[kind];
    if (!info) { navigate(parentRoute(route), { replace: true, force: true }); return; }
    const label = placeLabel(item, route);
    const token = beginView(route, 'EARLIER VERSIONS', `Earlier ${info.noun} versions for ${label}`, 'Each time a file is replaced, Tag keeps the previous version. Restoring one keeps the version it replaces, too.');
    const where = { kind, season: route.season, episode: route.episode, level: route.level };
    let result;
    try { result = await api(`${itemPath(item, 'backups')}?${placeQuery(where)}`); }
    catch (error) { if (finishView(route, token)) showDialogError(error.message, token); return; }
    if (!live(token)) return;
    const list = node('div', 'version-list');
    if (!result.versions.length) list.append(node('div', 'dialog-empty', `No earlier versions of ${result.file} are kept yet. One is kept each time it is replaced.`));
    for (const version of result.versions) {
      const saved = dateValue(version.saved);
      const row = node('div', 'version-row');
      const src = `${itemPath(item, 'backup')}?${placeQuery({ ...where, name: version.name })}`;
      if (kind !== 'nfo') { const fr = node('div', `art-frame shape-${info.shape || 'logo'}`); const img = node('img'); img.src = src; img.alt = `${info.label} from ${saved ? dateTime(saved) : 'earlier'}`; img.loading = 'lazy'; fr.append(img); row.append(fr); }
      const text = node('div', 'version-text');
      text.append(node('strong', '', saved ? `Replaced ${dateTime(saved)}` : version.name), node('small', '', [version.size ? `${version.size[0]} × ${version.size[1]}` : '', `${Math.max(1, Math.round(version.bytes / 1024))} KB`].filter(Boolean).join(' · ')));
      const actions = node('div', 'version-actions');
      if (kind === 'nfo') actions.append(button('Show', 'button small quiet', async event => {
        const control = event.currentTarget;
        try { const response = await fetch(src, { cache: 'no-store' }); const textContent = await response.text(); const pre = node('pre', 'nfo-preview', textContent); row.append(pre); control.remove(); }
        catch { showDialogError('That version could not be shown.', token); }
      }));
      else actions.append(button('View larger', 'button small quiet', () => lightbox(src, `${info.label} from ${saved ? dateTime(saved) : 'earlier'}`)));
      const restore = button('Restore this version', 'button small secondary', () => {
        const confirmBar = node('div', 'confirm-bar');
        confirmBar.append(node('p', '', `Put this ${info.noun} back as ${result.file}?${result.current ? ` The current ${result.file} is kept as an earlier version.` : ''}`));
        const yes = button('Restore', 'button small primary', async () => {
          yes.disabled = true; yes.textContent = 'Restoring…';
          try {
            await api(itemPath(item, 'restore'), { ...where, name: version.name });
            toast(`Restored ${result.file} for ${label}.`);
            await refresh();
            if (live(token)) returnToOrigin(route);
          } catch (error) { showDialogError(error.message, token); if (live(token)) { yes.disabled = false; yes.textContent = 'Restore'; } }
        });
        const no = button('Cancel', 'button small quiet', () => { confirmBar.remove(); restore.hidden = false; restore.focus(); });
        confirmBar.append(no, yes); restore.hidden = true; row.append(confirmBar); yes.focus();
      });
      actions.append(restore);
      row.append(text, actions); list.append(row);
    }
    finishView(route, token, list);
    $('dialog-title').focus({ preventScroll: true });
  }

  // ---------- NFO editor: one draft, shown as fields or as XML ----------
  const nfoLabels = {
    title: 'Title', originaltitle: 'Original title', sorttitle: 'Sort title', year: 'Year', premiered: 'Premiered', tagline: 'Tagline', plot: 'Plot',
    runtime: 'Runtime (minutes)', mpaa: 'Rating', status: 'Status', 'genre[]': 'Genres', 'studio[]': 'Studios / network', 'country[]': 'Countries',
    'director[]': 'Directors', 'credits[]': 'Writers', 'tag[]': 'Tags', 'uniqueid:tmdb': 'TMDB ID', 'uniqueid:imdb': 'IMDb ID', 'uniqueid:tvdb': 'TheTVDB ID',
    season: 'Season', episode: 'Episode', aired: 'Aired', seasonnumber: 'Season number'
  };
  const nfoHints = { premiered: 'YYYY-MM-DD', aired: 'YYYY-MM-DD', year: 'YYYY', 'uniqueid:imdb': 'tt0000000' };
  const asText = value => Array.isArray(value) ? value.join(', ') : (value ?? '');
  async function openNfo(item, route) {
    const level = route.level || 'title';
    const where = { level, season: route.season, episode: route.episode, file: route.file };
    const label = placeLabel(item, route);
    const token = beginView(route, 'METADATA', `Info for ${label}`, 'Saving replaces the NFO (the old one is kept in Earlier versions) or creates it. Parts not shown here, such as actors and file details, are kept.');
    let nfo;
    try { nfo = await api(`${itemPath(item, 'nfo')}?${placeQuery(where)}`); }
    catch (error) { if (finishView(route, token)) showDialogError(error.message, token); return; }
    if (!live(token)) return;
    const storeKey = `tag-draft:${item.id}:${level}:${route.season ?? ''}:${route.episode || ''}:${nfo.file}`;
    const original = nfo.xml || `<?xml version="1.0" encoding="UTF-8" standalone="yes" ?>\n<${nfo.root}>\n</${nfo.root}>\n`;
    // The draft: xml is the XML both views agree on; base holds the fields parsed from it.
    const draft = { xml: original, base: { ...nfo.fields }, editable: nfo.editable, raw: !nfo.editable, revision: nfo.revision };
    const view = node('form', 'nfo-editor'); view.noValidate = true;
    const head = node('div', 'nfo-head');
    if (nfo.files.length > 1) {
      const files = node('div', 'filter-group'); files.setAttribute('role', 'group'); files.setAttribute('aria-label', 'NFO file');
      for (const name of nfo.files) {
        const choice = node('button', `filter${name === nfo.file ? ' active' : ''}`, name); choice.type = 'button'; choice.setAttribute('aria-pressed', String(name === nfo.file));
        choice.addEventListener('click', () => { if (name !== nfo.file) navigate({ ...route, file: name }, { replace: true }); }); files.append(choice);
      }
      head.append(files);
    }
    const status = node('p', 'nfo-status', nfo.exists ? `Editing ${nfo.file}` : `There is no ${nfo.file} yet. Saving creates it.`);
    const restored = node('div', 'notice'); restored.hidden = true;
    head.append(status, restored);
    const grid = node('div', 'nfo-grid');
    const inputs = new Map();
    for (const name of nfo.field_names) {
      const field = node('label', `nfo-field${name === 'plot' ? ' wide' : ''}${name.endsWith('[]') ? ' list' : ''}`);
      field.append(node('span', '', nfoLabels[name] || name));
      const input = node(name === 'plot' ? 'textarea' : 'input');
      if (name === 'plot') input.rows = 6; else input.type = 'text';
      input.value = asText(nfo.fields[name]); input.autocomplete = 'off'; input.spellcheck = ['plot', 'tagline', 'title'].includes(name);
      if (nfoHints[name]) input.placeholder = nfoHints[name];
      if (name.endsWith('[]')) input.placeholder = 'Separate with commas';
      field.append(input); grid.append(field); inputs.set(name, input);
    }
    const xml = node('textarea', 'nfo-xml'); xml.value = original; xml.rows = 22; xml.spellcheck = false;
    xml.setAttribute('aria-label', `${nfo.file} as XML`);
    const actions = node('div', 'nfo-actions');
    const lookup = button(`Fill from ${nfo.lookup}`, 'button small secondary');
    const mode = node('div', 'filter-group'); mode.setAttribute('role', 'group'); mode.setAttribute('aria-label', 'Edit as');
    const fieldsMode = node('button', 'filter', 'Fields'); fieldsMode.type = 'button';
    const xmlMode = node('button', 'filter', 'XML'); xmlMode.type = 'button';
    mode.append(fieldsMode, xmlMode);
    const note = node('span', 'nfo-note'); note.setAttribute('aria-live', 'polite');
    const dirtyNote = node('span', 'dirty-note', 'Unsaved changes'); dirtyNote.hidden = true;
    const save = node('button', 'button primary', 'Save'); save.type = 'submit';
    actions.append(mode, lookup, note, dirtyNote, save);
    const changedFields = () => {
      const changed = {};
      for (const [name, input] of inputs) {
        if (input.value.trim() === asText(draft.base[name]).trim()) continue;
        changed[name] = name.endsWith('[]') ? input.value.split(',').map(value => value.trim()).filter(Boolean) : input.value.trim();
      }
      return changed;
    };
    const dirty = () => draft.raw ? xml.value !== original : (draft.xml !== original || Object.keys(changedFields()).length > 0);
    const setFields = fields => { for (const [name, input] of inputs) input.value = asText(fields[name]); };
    const showMode = () => {
      grid.hidden = draft.raw; xml.hidden = !draft.raw; lookup.hidden = draft.raw;
      fieldsMode.classList.toggle('active', !draft.raw); fieldsMode.setAttribute('aria-pressed', String(!draft.raw));
      xmlMode.classList.toggle('active', draft.raw); xmlMode.setAttribute('aria-pressed', String(draft.raw));
      fieldsMode.disabled = !draft.editable && draft.raw && xml.value === draft.xml;
    };
    const preview = body => api(itemPath(item, 'nfo-preview'), { ...where, file: nfo.file, ...body });
    const markDirty = () => { dirtyNote.hidden = !dirty(); persistSoon(); };
    let persistTimer;
    const persist = () => {
      clearTimeout(persistTimer);
      if (!dirty()) { sessionStorage.removeItem(storeKey); return; }
      sessionStorage.setItem(storeKey, JSON.stringify({ raw: draft.raw, xml: draft.raw ? xml.value : draft.xml, fields: draft.raw ? {} : changedFields(), base: draft.base, revision: draft.revision, at: Date.now() }));
    };
    const persistSoon = () => { clearTimeout(persistTimer); persistTimer = setTimeout(persist, 400); };
    // Switching views carries the draft over; XML the form can't show stays as XML, with the reason.
    fieldsMode.addEventListener('click', async () => {
      if (!draft.raw) return;
      $('dialog-error').hidden = true;
      if (xml.value === draft.xml && draft.editable) { draft.raw = false; showMode(); return; }
      fieldsMode.disabled = true;
      try {
        const result = await preview({ xml: xml.value });
        if (!live(token)) return;
        if (!result.editable) { note.textContent = `This XML can’t be shown as fields (${result.problem}) Your text is kept; fix it here or save it as it is.`; return; }
        draft.xml = xml.value; draft.base = { ...result.fields }; draft.editable = true; draft.raw = false;
        setFields(result.fields); note.textContent = ''; showMode(); markDirty();
      } catch (error) { showDialogError(error.message, token); }
      finally { if (live(token)) showMode(); }
    });
    xmlMode.addEventListener('click', async () => {
      if (draft.raw) return;
      $('dialog-error').hidden = true;
      const changed = changedFields();
      if (Object.keys(changed).length) {
        xmlMode.disabled = true;
        try {
          const result = await preview({ xml: draft.xml, fields: changed });
          if (!live(token)) return;
          draft.xml = result.xml; draft.base = { ...result.fields };
          setFields(result.fields);
        } catch (error) { showDialogError(error.message, token); return; }
        finally { xmlMode.disabled = false; }
      }
      xml.value = draft.xml; draft.raw = true; note.textContent = ''; showMode(); markDirty();
    });
    for (const input of inputs.values()) input.addEventListener('input', markDirty);
    xml.addEventListener('input', markDirty);
    lookup.addEventListener('click', async () => {
      $('dialog-error').hidden = true; lookup.disabled = true; lookup.textContent = 'Looking up…';
      try {
        const found = await api(`${itemPath(item, 'nfo-lookup')}?${placeQuery({ level, season: route.season, episode: route.episode })}`);
        if (!live(token)) return;
        let filled = 0;
        for (const [name, value] of Object.entries(found.fields || {})) { const input = inputs.get(name); const text = asText(value); if (input && String(text).trim()) { input.value = text; filled++; } }
        note.textContent = filled ? `Filled ${filled} fields from ${found.source}. Check them, then Save.` : `${found.source} had nothing to add.`;
        markDirty();
      } catch (error) { showDialogError(error.message, token); }
      finally { lookup.disabled = false; lookup.textContent = `Fill from ${nfo.lookup}`; }
    });
    const body = () => draft.raw ? { xml: xml.value } : { xml: draft.xml, fields: changedFields() };
    const doSave = async (payload, revision) => {
      save.disabled = true; save.textContent = 'Saving…';
      try {
        const result = await api(itemPath(item, 'nfo'), { ...where, file: nfo.file, ...payload, revision });
        sessionStorage.removeItem(storeKey);
        if (state.guard?.owner === token) state.guard = null;
        toast(`Saved ${result.file} for ${label}.${nfo.exists ? ' The previous version is in Earlier versions.' : ''}`);
        refresh();
        if (live(token)) returnToOrigin(route);  // a late answer never closes another dialog
      } catch (error) {
        if (!live(token)) { toast(`${nfo.file} for ${label} was not saved: ${error.message}`, true); return; }
        if (error.status === 409 && error.data?.conflict) return conflict(error.message);
        showDialogError(error.message, token);
      } finally { if (live(token)) { save.disabled = false; save.textContent = 'Save'; } }
    };
    const conflict = message => {
      const box = $('dialog-error');
      box.replaceChildren(node('p', '', message));
      const mine = button(draft.raw ? 'Save mine over it' : 'Apply my changes to the newer file', 'button small primary', async () => {
        try {
          const latest = await api(`${itemPath(item, 'nfo')}?${placeQuery({ ...where, file: nfo.file })}`);
          box.hidden = true;
          if (draft.raw) await doSave({ xml: xml.value }, latest.revision);
          else await doSave({ xml: latest.xml || draft.xml, fields: changedFields() }, latest.revision);
        } catch (error) { showDialogError(error.message, token); }
      });
      const theirs = button('Load the newer file (discard mine)', 'button small quiet', () => { sessionStorage.removeItem(storeKey); state.guard = null; openNfo(item, route); });
      box.append(mine, theirs); box.hidden = false; mine.focus();
    };
    view.addEventListener('submit', event => {
      event.preventDefault();
      $('dialog-error').hidden = true;
      if (!dirty() && nfo.exists) { note.textContent = 'Nothing has changed.'; return; }
      doSave(body(), draft.revision);
    });
    view.append(head, grid, xml, actions);
    if (!finishView(route, token, view)) return;
    // A draft left by Back, Forward or a reload comes back.
    try {
      const saved = JSON.parse(sessionStorage.getItem(storeKey) || 'null');
      if (saved) {
        const restore = () => {
          draft.raw = saved.raw; draft.base = saved.base || draft.base;
          if (saved.raw) xml.value = saved.xml; else { draft.xml = saved.xml; setFields({ ...draft.base, ...saved.fields }); }
          restored.hidden = true; showMode(); markDirty();
        };
        const discard = button('Discard them', 'button small quiet', () => { sessionStorage.removeItem(storeKey); openNfo(item, route); });
        if (saved.revision === nfo.revision) {
          restore();
          restored.replaceChildren(node('span', '', 'Your unsaved changes from before are back. '), discard); restored.hidden = false;
        } else {
          restored.replaceChildren(node('span', '', `You had unsaved changes here, but ${nfo.file} has changed since. `),
            button('Bring my changes back', 'button small secondary', () => { restore(); draft.revision = nfo.revision; }), discard);
          restored.hidden = false;
        }
      }
    } catch { sessionStorage.removeItem(storeKey); }
    showMode();
    markDirty();
    state.guard = { owner: token, what: nfo.file, dirty: () => live(token) && dirty(), discard: () => { clearTimeout(persistTimer); sessionStorage.removeItem(storeKey); }, persist, focus: () => (draft.raw ? xml : inputs.get('title') || xml).focus() };
    $('dialog-title').focus({ preventScroll: true });
  }

  // ---------- Settings ----------
  const scanChoices = [[60, 'Every minute'], [300, 'Every 5 minutes'], [900, 'Every 15 minutes'], [1800, 'Every 30 minutes'], [3600, 'Every hour'], [21600, 'Every 6 hours'], [86400, 'Once a day']];
  const keyNames = [['fanart', 'fanart.tv', 'https://fanart.tv/get-an-api-key/'], ['tmdb', 'TMDB', 'https://www.themoviedb.org/settings/api'], ['tvdb', 'TheTVDB', 'https://thetvdb.com/api-information']];
  async function openSettings(route) {
    const token = beginView(route, 'SETTINGS', 'Settings', 'Which folders Tag watches, how often it looks, whether it fills in missing items by itself, and the keys it uses.');
    let settings;
    try { settings = await api('/api/settings'); }
    catch (error) { if (finishView(route, token)) showDialogError(error.message, token); return; }
    if (!live(token)) return;
    const libraries = settings.libraries.map(entry => ({ path: entry.path, type: entry.type, available: entry.available }));
    const artKinds = [['logo', 'Clear logos'], ['poster', 'Posters'], ['fanart', 'Backgrounds'], ['banner', 'Banners'], ['season-poster', 'Season posters'], ['season-banner', 'Season banners'], ['thumb', 'Episode pictures']];
    const initial = JSON.stringify([libraries.map(({ path, type }) => [path, type]), settings.scan_seconds, settings.auto_fill !== false, settings.intros !== false, settings.details !== false, artKinds.map(([kind]) => (settings.artwork || {})[kind] !== false)]);
    const form = node('form', 'settings'); form.noValidate = true;
    const folders = node('section', 'settings-section');
    folders.append(node('h3', '', 'Folders to watch'));
    const list = node('div', 'library-list');
    const browser = node('div', 'folder-browser'); browser.hidden = true;
    const drawLibraries = () => {
      list.replaceChildren(...libraries.map((entry, index) => {
        const row = node('div', `library-row${entry.available === false ? ' missing' : ''}`);
        const text = node('div', 'library-path'); text.append(node('strong', '', entry.path));
        if (entry.available === false) text.append(node('small', 'warning', 'Tag can’t open this folder. Reconnect it, or remove it and choose another.'));
        const type = node('div', 'filter-group'); type.setAttribute('role', 'group'); type.setAttribute('aria-label', `What ${entry.path} holds`);
        for (const [value, text_] of [['movie', 'Movies'], ['tv', 'TV Shows']]) {
          const choice = node('button', `filter${entry.type === value ? ' active' : ''}`, text_); choice.type = 'button'; choice.setAttribute('aria-pressed', String(entry.type === value));
          choice.addEventListener('click', () => { entry.type = value; drawLibraries(); changed(); }); type.append(choice);
        }
        const remove = button('Remove', 'button small quiet', () => { libraries.splice(index, 1); drawLibraries(); changed(); });
        remove.disabled = libraries.length === 1; remove.setAttribute('aria-label', `Stop watching ${entry.path}`);
        row.append(text, type, remove); return row;
      }));
    };
    const browse = async path => {
      browser.hidden = false;
      browser.replaceChildren(node('div', 'dialog-loading', 'Reading folders…'));
      try {
        const result = await api(`/api/folders${path ? `?${new URLSearchParams({ path })}` : ''}`);
        if (!live(token)) return;
        const top = node('div', 'browser-top');
        const up = button('↑ Up', 'button small quiet', () => browse(result.parent)); up.disabled = !result.parent;
        const add = button('Watch this folder', 'button small primary', () => {
          libraries.push({ path: result.path, type: route.browse === 'tv' || route.browse === 'movie' ? route.browse : /\b(tv|shows?|series)\b/i.test(folderName(result.path)) ? 'tv' : 'movie', available: true });
          browser.hidden = true; drawLibraries(); changed(); addFolder.focus();
        });
        add.disabled = result.path === settings.media_base || libraries.some(entry => entry.path === result.path);
        const done = button('Done', 'button small quiet', () => { browser.hidden = true; addFolder.focus(); });
        top.append(up, node('strong', '', result.path), add, done);
        const items = node('div', 'browser-list');
        for (const folder of result.folders) items.append(button(folder.name, 'browser-folder', () => browse(folder.path)));
        if (!result.folders.length) items.append(node('p', 'nfo-note', 'No folders inside this one.'));
        browser.replaceChildren(top, items);
        (items.querySelector('button') || add).focus();
      } catch (error) { browser.replaceChildren(node('p', 'warning', error.message)); }
    };
    const addFolder = button('Add a folder…', 'button small secondary', () => browse());
    addFolder.dataset.focusKey = 'browse';
    folders.append(list, addFolder, browser);
    drawLibraries();
    const scan = node('section', 'settings-section');
    scan.append(node('h3', '', 'Look for changes'));
    const select = node('select', 'settings-select'); select.setAttribute('aria-label', 'How often Tag looks for changes');
    const choices = scanChoices.some(([seconds]) => seconds === settings.scan_seconds) ? scanChoices : [[settings.scan_seconds, `Every ${settings.scan_seconds} seconds`], ...scanChoices];
    for (const [seconds, text] of choices) { const option = node('option', '', text); option.value = String(seconds); option.selected = seconds === settings.scan_seconds; select.append(option); }
    select.addEventListener('change', () => changed());
    scan.append(select, node('p', 'nfo-note', 'Library maintenance › Rescan all folders on the main page checks at once.'));
    const fill = node('section', 'settings-section');
    fill.append(node('h3', '', 'Fill in missing items'));
    let autoFill = settings.auto_fill !== false;
    const autoGroup = node('div', 'filter-group fit'); autoGroup.setAttribute('role', 'group'); autoGroup.setAttribute('aria-label', 'Fill in missing items');
    const drawAuto = () => autoGroup.replaceChildren(...[[true, 'Automatically'], [false, 'Only when I ask']].map(([value, text]) => {
      const choice = node('button', `filter${autoFill === value ? ' active' : ''}`, text); choice.type = 'button'; choice.setAttribute('aria-pressed', String(autoFill === value));
      choice.addEventListener('click', () => { autoFill = value; drawAuto(); changed(); }); return choice;
    }));
    drawAuto();
    fill.append(autoGroup, node('p', 'nfo-note', 'Tag gets missing NFOs and the artwork chosen below. It never replaces a file that is already there. “Only when I ask” waits for Fill missing items.'));
    const look = node('section', 'settings-section');
    look.append(node('h3', '', 'Appearance'));
    const lookGroup = node('div', 'filter-group fit'); lookGroup.setAttribute('role', 'group'); lookGroup.setAttribute('aria-label', 'Appearance');
    const drawLook = () => lookGroup.replaceChildren(...[['system', 'Same as this device'], ['light', 'Light'], ['dark', 'Dark']].map(([value, text]) => {
      const choice = node('button', `filter${window.tagTheme.get() === value ? ' active' : ''}`, text); choice.type = 'button'; choice.setAttribute('aria-pressed', String(window.tagTheme.get() === value));
      choice.addEventListener('click', () => { window.tagTheme.set(value); drawLook(); }); return choice;
    }));
    drawLook();
    look.append(lookGroup, node('p', 'nfo-note', 'Changes at once and is remembered in this browser only.'));
    const art = node('section', 'settings-section');
    art.append(node('h3', '', 'Artwork'));
    const artOn = Object.fromEntries(artKinds.map(([kind]) => [kind, (settings.artwork || {})[kind] !== false]));
    const artList = node('div', 'art-choices');
    for (const [kind, label] of artKinds) {
      const row = node('div', 'art-choice'); row.append(node('span', '', label));
      const group = node('div', 'filter-group'); group.setAttribute('role', 'group'); group.setAttribute('aria-label', label);
      const draw = () => group.replaceChildren(...[[true, 'Get'], [false, 'Off']].map(([value, text]) => {
        const choice = node('button', `filter${artOn[kind] === value ? ' active' : ''}`, text); choice.type = 'button'; choice.setAttribute('aria-pressed', String(artOn[kind] === value));
        choice.addEventListener('click', () => { artOn[kind] = value; draw(); changed(); }); return choice;
      }));
      draw(); row.append(group); artList.append(row);
    }
    art.append(artList, node('p', 'nfo-note', 'A kind that is off is not fetched and not counted as missing. Files already in your folders stay, and you can still choose one yourself on a title’s page.'));
    // 1.15.0: remove the files of kinds that are switched off (saved settings only). Each one is copied to Earlier versions first.
    const savedOff = artKinds.filter(([kind]) => (settings.artwork || {})[kind] === false);
    const cleanup = node('div', 'art-cleanup');
    const megabytes = bytes => bytes >= 1073741824 ? `${(bytes / 1073741824).toLocaleString(undefined, { maximumFractionDigits: 1 })} GB` : bytes >= 1048576 ? `${(bytes / 1048576).toLocaleString(undefined, { maximumFractionDigits: bytes >= 104857600 ? 0 : 1 })} MB` : `${Math.max(1, Math.round(bytes / 1024)).toLocaleString()} KB`;
    const files = count => `${count.toLocaleString()} ${count === 1 ? 'file' : 'files'}`;
    const cleanupNote = text => node('p', 'nfo-note', text);
    const watchCleanup = async () => {
      for (;;) {
        let job, kept;
        try { const answer = await api('/api/cleanup?counts=0'); job = answer.job || {}; kept = answer.kept; } catch (error) { cleanup.replaceChildren(cleanupNote(error.message)); return; }
        if (!live(token)) return;
        if (!job.running) {
          const failed = job.failed ? ` ${files(job.failed)} couldn’t be removed and are still in place.` : '';
          cleanup.replaceChildren(cleanupNote(`Removed ${files(job.removed || 0)} (${megabytes(job.bytes || 0)}). A copy of each is in Earlier versions on its title’s page.${failed}`));
          drawKept(kept); refresh(); return;
        }
        cleanup.replaceChildren(cleanupNote(`Removing… ${(job.removed || 0).toLocaleString()} files so far (${(job.done || 0).toLocaleString()} of ${(job.titles || 0).toLocaleString()} titles looked at). You can close Settings; Tag carries on.`));
        await new Promise(resolve => setTimeout(resolve, 1500));
      }
    };
    const drawCleanup = async () => {
      cleanup.replaceChildren(cleanupNote('Counting…'));
      let found;
      try { found = await api('/api/cleanup'); } catch (error) { cleanup.replaceChildren(cleanupNote(error.message)); return; }
      if (!live(token)) return;
      if ((found.job || {}).running) return watchCleanup();
      const rows = savedOff.filter(([kind]) => (found.kinds[kind] || {}).files);
      if (!rows.length) { cleanup.replaceChildren(cleanupNote('Nothing to remove: your folders have no files of the kinds that are off.')); return; }
      const picked = Object.fromEntries(rows.map(([kind]) => [kind, true]));
      const list = node('div', 'art-choices');
      const go = node('button', 'button small secondary', ''); go.type = 'button';
      const total = () => rows.filter(([kind]) => picked[kind]).reduce((sum, [kind]) => sum + found.kinds[kind].files, 0);
      const label = () => { go.textContent = `Remove ${files(total())}…`; go.disabled = !total(); };
      for (const [kind, text] of rows) {
        const row = node('label', 'art-choice art-remove'); const box = node('input'); box.type = 'checkbox'; box.checked = true;
        box.addEventListener('change', () => { picked[kind] = box.checked; label(); });
        const name = node('span', '', text); const lead = node('span', 'art-remove-name'); lead.append(box, name);
        row.append(lead, node('span', 'art-remove-count', `${files(found.kinds[kind].files)} · ${megabytes(found.kinds[kind].bytes)}`));
        list.append(row);
      }
      label();
      const ask = node('div', 'art-confirm'); ask.hidden = true;
      go.addEventListener('click', () => {
        const yes = node('button', 'button small primary', `Remove ${files(total())}`); yes.type = 'button';
        const no = node('button', 'button small quiet', 'Keep them'); no.type = 'button';
        no.addEventListener('click', () => { ask.hidden = true; go.hidden = false; go.focus(); });
        yes.addEventListener('click', async () => {
          yes.disabled = true;
          try { await api('/api/cleanup', { kinds: rows.filter(([kind]) => picked[kind]).map(([kind]) => kind) }); }
          catch (error) { cleanup.replaceChildren(cleanupNote(error.message)); return; }
          watchCleanup();
        });
        ask.replaceChildren(node('span', '', `Remove ${files(total())} from your movie and show folders?`), yes, no);
        ask.hidden = false; go.hidden = true; yes.focus();
      });
      cleanup.replaceChildren(list, go, ask, cleanupNote('Only files with the names Tag uses are removed. A copy of each is kept in Earlier versions on its title’s page, so any of them can be put back.'));
    };
    // 1.16.0: the kept copies can be deleted for good, after one question on the page.
    const keptBox = node('div', 'art-cleanup art-kept');
    const keptNote = node('p', 'nfo-note');
    const drawKept = (kept, said) => {
      keptNote.textContent = said || (kept && kept.files ? `Kept copies (Earlier versions of replaced and removed files): ${files(kept.files)}, ${megabytes(kept.bytes)} on the NAS.` : 'Kept copies (Earlier versions): none.');
      keptBox.replaceChildren(keptNote);
      if (!kept || !kept.files) return;
      const open = node('button', 'button small secondary', 'Delete kept copies…'); open.type = 'button';
      const ask = node('div', 'art-confirm'); ask.hidden = true;
      open.addEventListener('click', () => {
        const yes = node('button', 'button small primary', `Delete ${files(kept.files)} for good`); yes.type = 'button';
        const no = node('button', 'button small quiet', 'Keep them'); no.type = 'button';
        no.addEventListener('click', () => { ask.hidden = true; open.hidden = false; open.focus(); });
        yes.addEventListener('click', async () => {
          yes.disabled = true;
          let done;
          try { done = await api('/api/kept/delete', { confirm: true }); } catch (error) { drawKept(kept, error.message); return; }
          if (!live(token)) return;
          const left = done.failed ? ` ${files(done.failed)} couldn’t be deleted.` : '';
          drawKept(done.kept, `Deleted ${files(done.deleted)} (${megabytes(done.bytes)}).${left}` + (done.kept.files ? ` ${files(done.kept.files)} still kept.` : ''));
        });
        ask.replaceChildren(node('span', '', `Delete all ${files(kept.files)} (${megabytes(kept.bytes)})? Earlier versions can’t be put back after this. Nothing in your movie and show folders changes.`), yes, no);
        ask.hidden = false; open.hidden = true; yes.focus();
      });
      keptBox.append(open, ask);
    };
    drawKept(settings.kept);
    if (savedOff.length) {
      const start = node('button', 'button small secondary', 'Remove artwork that is switched off…'); start.type = 'button';
      start.addEventListener('click', () => {
        if (artKinds.some(([kind]) => artOn[kind] !== ((settings.artwork || {})[kind] !== false))) { cleanup.replaceChildren(start, cleanupNote('Save your settings first, then open Settings again.')); return; }
        drawCleanup();
      });
      cleanup.append(start);
      art.append(node('h4', 'art-cleanup-title', 'Clean up'), cleanup);
    }
    art.append(keptBox);
    const details = node('section', 'settings-section');
    details.append(node('h3', '', 'Complete existing NFOs'));
    let detailsOn = settings.details !== false;
    const detailsGroup = node('div', 'filter-group fit'); detailsGroup.setAttribute('role', 'group'); detailsGroup.setAttribute('aria-label', 'Complete existing NFOs');
    const drawDetails = () => detailsGroup.replaceChildren(...[[true, 'Add missing details'], [false, 'Off']].map(([value, text]) => {
      const choice = node('button', `filter${detailsOn === value ? ' active' : ''}`, text); choice.type = 'button'; choice.setAttribute('aria-pressed', String(detailsOn === value));
      choice.addEventListener('click', () => { detailsOn = value; drawDetails(); changed(); }); return choice;
    }));
    drawDetails();
    const completed = settings.details_counts || {};
    details.append(detailsGroup, node('p', 'nfo-note', `Adds the cast, ratings, directors, writers and other details an NFO lacks. Nothing already in the file is changed, and the old file is kept in Earlier versions. Works while missing items are filled in automatically, and needs a TMDB key. Ratings are IMDb’s where it has one, otherwise TMDB’s.${completed.files ? ` ${completed.files.toLocaleString()} NFOs completed so far${completed.titles_waiting ? `; ${completed.titles_waiting.toLocaleString()} titles still to check` : ''}.` : ''}`));
    const intros = node('section', 'settings-section');
    intros.append(node('h3', '', 'TV intros and credits'));
    let introsOn = settings.intros !== false;
    const introGroup = node('div', 'filter-group fit'); introGroup.setAttribute('role', 'group'); introGroup.setAttribute('aria-label', 'TV intros and credits');
    const drawIntros = () => introGroup.replaceChildren(...[[true, 'Mark intros and credits'], [false, 'Off']].map(([value, text]) => {
      const choice = node('button', `filter${introsOn === value ? ' active' : ''}`, text); choice.type = 'button'; choice.setAttribute('aria-pressed', String(introsOn === value));
      choice.addEventListener('click', () => { introsOn = value; drawIntros(); changed(); }); return choice;
    }));
    drawIntros();
    const counts = settings.intro_counts || {};
    const plural = (n, one, many) => `${n.toLocaleString()} ${n === 1 ? one : many}`;
    const tally = [counts.marked ? `${plural(counts.marked, 'episode', 'episodes')} marked (${counts.databases.toLocaleString()} from intro databases, ${counts.listening.toLocaleString()} by listening)` : 'No episodes marked yet',
      counts.none ? `${plural(counts.none, 'episode', 'episodes')} with no intro found yet` : '',
      counts.credits_marked ? `credits found in ${plural(counts.credits_marked, 'episode', 'episodes')} (${counts.credits_databases.toLocaleString()} from intro databases, ${counts.credits_listening.toLocaleString()} by listening)` : ''].filter(Boolean).join(' · ');
    intros.append(introGroup,
      node('p', 'nfo-note', `Tag saves each TV episode's intro and where its credits start in an .edl file beside it, so players that read .edl files can skip them. Credits are only marked when Tag is sure. ${settings.listening ? 'Tag listens for the theme and closing music the episodes of a season share; when that can’t tell, it asks' : 'Times come from'} the free intro databases TheIntroDB and IntroDB. It never replaces an .edl file that is already there.`),
      node('p', 'nfo-note', [tally, counts.activity].filter(Boolean).join(' · ')));
    const keys = node('section', 'settings-section');
    keys.append(node('h3', '', 'API keys'));
    const keyInputs = new Map(); const cleared = new Set(); const keyResults = new Map();
    for (const [name, text, link] of keyNames) {
      const status = settings.keys[name];
      const row = node('div', 'key-row');
      const title = node('label', 'key-label'); title.append(node('strong', '', text));
      const stateLine = node('small', '', status.saved ? 'Saved in Tag' : status.file ? 'Using the key file' : 'Not set');
      title.append(stateLine);
      const input = node('input'); input.type = 'password'; input.autocomplete = 'off'; input.spellcheck = false; input.id = `key-${name}`; title.htmlFor = input.id;
      input.placeholder = status.saved || status.file ? 'Paste a new key to change it' : 'Paste your key';
      input.addEventListener('input', () => { keyResults.get(name).textContent = ''; changed(); });
      const get = node('a', 'key-link', 'Get a key'); get.href = link; get.target = '_blank'; get.rel = 'noreferrer';
      const result = node('span', 'key-result'); result.setAttribute('aria-live', 'polite'); keyResults.set(name, result);
      row.append(title, input, get);
      if (status.saved) {
        const remove = button('Remove', 'button small quiet', () => { cleared.add(name); input.value = ''; stateLine.textContent = status.file ? 'Will use the key file after saving' : 'Will be removed when you save'; remove.disabled = true; changed(); });
        row.append(remove);
      }
      row.append(result);
      keyInputs.set(name, input); keys.append(row);
    }
    const draftKeys = () => {
      const result = {};
      for (const [name, input] of keyInputs) { if (input.value.trim()) result[name] = input.value.trim(); else if (cleared.has(name)) result[name] = null; }
      return result;
    };
    const check = button('Check these keys', 'button small secondary', async () => {
      check.disabled = true;
      for (const result of keyResults.values()) result.textContent = 'Checking…';
      try {
        const result = await api('/api/settings/check', { keys: draftKeys() });
        if (!live(token)) return;
        for (const [name] of keyNames) {
          const answer = result.keys[name]; const out = keyResults.get(name);
          out.textContent = `${answer.ok ? '✓' : '✕'} ${answer.message}${answer.checked === 'draft' ? ' (the key typed here, not saved yet)' : ''}`;
          out.className = `key-result ${answer.ok ? 'ok' : 'bad'}`;
        }
      } catch (error) { for (const out of keyResults.values()) out.textContent = ''; showDialogError(error.message, token); }
      finally { check.disabled = false; }
    });
    keys.append(node('p', 'nfo-note', 'Check these keys tries the keys as they are shown here, typed or saved, without saving anything.'), check);
    const actions = node('div', 'nfo-actions');
    const pending = node('span', 'dirty-note', 'Unsaved changes'); pending.hidden = true;
    const save = node('button', 'button primary', 'Save settings'); save.type = 'submit';
    actions.append(pending, save);
    const isDirty = () => JSON.stringify([libraries.map(({ path, type }) => [path, type]), Number(select.value), autoFill, introsOn, detailsOn, artKinds.map(([kind]) => artOn[kind])]) !== initial || Object.keys(draftKeys()).length > 0;
    const changed = () => { pending.hidden = !isDirty(); };
    form.addEventListener('submit', async event => {
      event.preventDefault();
      $('dialog-error').hidden = true;
      const body = { libraries: libraries.map(({ path, type }) => ({ path, type })), scan_seconds: Number(select.value), auto_fill: autoFill, artwork: artOn, intros: introsOn, details: detailsOn, keys: draftKeys() };
      save.disabled = true; save.textContent = 'Saving…';
      try {
        await api('/api/settings', body);
        if (state.guard?.owner === token) state.guard = null;
        toast('Settings saved. Tag is rescanning your folders.');
        setTimeout(refresh, 1500);
        if (live(token)) closeToLibrary();
      } catch (error) { showDialogError(error.message, token); }
      finally { if (live(token)) { save.disabled = false; save.textContent = 'Save settings'; } }
    });
    form.append(folders, scan, fill, art, details, intros, keys, look, actions);
    if (!finishView(route, token, form)) return;
    state.guard = { owner: token, what: 'Settings', dirty: () => live(token) && isDirty(), discard: () => {}, persist: () => {}, focus: () => save.focus() };
    if (route.browse) browse(); else $('dialog-title').focus({ preventScroll: true });
  }

  // ---------- Upgrade backgrounds walkthrough (whole library) ----------
  const pixels = size => size ? size[0] * size[1] : 0;
  async function startUpgrade(route, only, previous) {
    const token = beginView(route, state.media === 'tv' ? 'UPGRADE SHOW BACKGROUNDS' : 'UPGRADE MOVIE BACKGROUNDS', 'Finding the next upgrade…',
      'Smallest backgrounds first. A title is skipped only when every source answered and nothing larger exists. Enter uses the selected image, → skips.');
    let every = only;
    if (!every) {
      try { every = (await api(libraryUrl({ media: state.media }, { limit: 'all' }))).movies; }
      catch (error) { showDialogError(error.message, token); return; }
      if (!live(token)) return;
    }
    const titles = every.slice().sort((a, b) => pixels(a.fanart_size) - pixels(b.fanart_size) || (a.title || '').localeCompare(b.title || ''));
    const run = { index: -1, upgraded: 0, skipped: 0, best: 0, none: 0, incomplete: [], failed: [], cache: new Map(), ...(previous || {}) };
    run.index = -1; run.incomplete = []; run.failed = []; run.cache = new Map();
    const refreshOptions = !!only;
    const options = id => {
      if (!run.cache.has(id)) run.cache.set(id, api(`/api/movies/${encodeURIComponent(id)}/fanart-options${refreshOptions ? '?refresh=1' : ''}`).catch(error => ({ error: error.message })));
      return run.cache.get(id);
    };
    const prefetch = from => titles.slice(from, from + 3).forEach(item => options(item.id));
    const content = $('dialog-content');
    const finish = () => {
      $('dialog-title').textContent = 'Finished';
      const lines = node('ul', 'upgrade-summary');
      for (const [count, text] of [[run.upgraded, 'upgraded'], [run.skipped, 'skipped by you'], [run.best, 'already have the largest background available'], [run.none, 'have no background online at all'],
        [run.incomplete.length, 'couldn’t be checked fully because a source didn’t answer'], [run.failed.length, 'couldn’t be checked: the lookup failed']]) if (count) lines.append(node('li', '', `${titleCount(count)} ${text}`));
      if (!lines.children.length) lines.append(node('li', '', 'There was nothing to check.'));
      const retryTitles = [...run.incomplete, ...run.failed];
      const actions = node('div', 'compare-actions');
      if (retryTitles.length) actions.append(button(`Check the ${titleCount(retryTitles.length)} again`, 'button primary', () => startUpgrade(route, retryTitles, { upgraded: run.upgraded, skipped: run.skipped, best: run.best, none: run.none })));
      actions.append(button('Back to the library', 'button secondary', closeToLibrary));
      content.replaceChildren(backLink(route), lines, actions);
      $('dialog-title').focus({ preventScroll: true });
    };
    const next = async () => {
      $('dialog-error').hidden = true;
      while (++run.index < titles.length) {
        if (!live(token)) return;
        const item = titles[run.index];
        $('dialog-title').textContent = 'Finding the next upgrade…';
        content.replaceChildren(backLink(route), node('div', 'dialog-loading', `Checking ${item.title} (${run.index + 1} of ${titles.length})…`));
        prefetch(run.index + 1);
        const result = await options(item.id);
        if (!live(token)) return;
        if (result.error || result.failed) { run.failed.push(item); continue; }
        const current = result.current || item.fanart_size;
        const larger = (result.candidates || []).filter(candidate => candidate.width * candidate.height > pixels(current));
        if (larger.length) return show(item, current, larger);
        if (!result.complete) run.incomplete.push(item);
        else if (!(result.candidates || []).length && !current) run.none++;
        else run.best++;
      }
      if (live(token)) finish();
    };
    const show = (item, current, larger) => {
      let selected = larger[0];
      $('dialog-title').textContent = yearTitle(item);
      const view = node('div', 'upgrade');
      const progress = node('p', 'upgrade-progress', `${run.index + 1} of ${titles.length} · ${plural(larger.length, 'larger image')} found`);
      const compare = node('div', 'compare-panes shape-wide');
      const panel = (label, size, image) => {
        const box = node('figure', 'compare-pane'); const frame = node('div', 'art-frame shape-wide');
        if (image) { const img = node('img'); img.src = image; img.alt = label; frame.append(img); } else frame.append(node('span', 'asset-placeholder', 'No fanart.jpg'));
        const caption = node('figcaption'); caption.append(node('strong', '', label), node('small', '', size));
        box.append(frame, caption); return { box, frame, caption };
      };
      const before = panel('Current', current ? sizeLabel(current[0], current[1]) : 'None', item.has_fanart ? `/api/movies/${encodeURIComponent(item.id)}/fanart?v=${encodeURIComponent(item.fanart_version || 'current')}` : '');
      const after = panel('Upgrade', '', '');
      const strip = node('div', 'upgrade-strip');
      const drawSelected = () => {
        const img = node('img'); img.src = selected.preview; img.alt = `${item.title} background from ${selected.source}`;
        after.frame.replaceChildren(img);
        if (selected.width >= 3840 || selected.height >= 2160) after.frame.append(node('span', 'fanart-badge', '4K'));
        after.caption.replaceChildren(node('strong', '', 'Upgrade'), node('small', '', `${sizeLabel(selected.width, selected.height)} · ${selected.source}`), button('View larger', 'link-button', () => lightbox(selected.preview, 'Upgrade')));
        strip.querySelectorAll('button').forEach(choice => { const active = choice.dataset.id === selected.id; choice.classList.toggle('active', active); choice.setAttribute('aria-pressed', String(active)); });
      };
      compare.append(before.box, after.box);
      for (const candidate of larger.slice(0, 12)) {
        const choice = node('button', 'upgrade-thumb'); choice.type = 'button'; choice.dataset.id = candidate.id;
        choice.setAttribute('aria-label', `${sizeLabel(candidate.width, candidate.height)} from ${candidate.source}`);
        const img = node('img'); img.src = candidate.preview; img.alt = ''; img.loading = 'lazy'; choice.append(img, node('small', '', `${candidate.width}×${candidate.height}`));
        choice.addEventListener('click', () => { selected = candidate; drawSelected(); use.focus(); });
        strip.append(choice);
      }
      const actions = node('div', 'compare-actions');
      const skip = button('Skip →', 'button secondary', () => { run.skipped++; next(); });
      const use = button('Replace background and continue', 'button primary', async () => {
        // Moves on at once; the download and the write finish in the background and report in a toast.
        use.disabled = skip.disabled = true;
        const chosen = selected, saving = queueSave(savingKey(item.id, 'fanart'), chosen.preview, () => api(`/api/movies/${encodeURIComponent(item.id)}/fanart`, { candidate_id: chosen.id }));
        run.upgraded++;
        if (live(token)) next();
        try {
          await saving;
          toast(`Background replaced for ${item.title} (${sizeLabel(chosen.width, chosen.height)}). The old one is in Earlier versions.`);
        } catch (error) {
          run.upgraded--; toast(`The background for ${item.title} wasn’t saved. ${error.message}`, true);
        } finally { await refreshing; refresh(); }
      });
      actions.append(skip, use);
      view.append(progress, compare, strip, actions);
      content.replaceChildren(backLink(route), view);
      drawSelected(); use.focus();
      view.addEventListener('keydown', event => { if (event.key === 'ArrowRight' && !skip.disabled && event.target.tagName !== 'INPUT') { event.preventDefault(); skip.click(); } });
    };
    next();
  }

  // ---------- events ----------
  document.querySelectorAll('[data-media]').forEach(tab => tab.addEventListener('click', () => {
    if (tab.dataset.media === state.media) return;
    navigate(libraryRoute(tab.dataset.media));  // each library keeps its own search and filter
  }));
  let searchTimer;
  $('search').addEventListener('input', event => {
    state.views[state.media].q = event.target.value.trim();
    clearTimeout(searchTimer);
    $('clear-search').hidden = !event.target.value;
    searchTimer = setTimeout(() => navigate(libraryRoute(), { replace: true, force: true }), 300);
  });
  $('search').addEventListener('keydown', event => { if (event.key === 'Escape' && event.target.value) { event.preventDefault(); setView({ q: '' }); } });
  $('clear-search').addEventListener('click', () => { setView({ q: '' }); $('search').focus(); });
  document.querySelectorAll('[data-sort]').forEach(sort => sort.addEventListener('click', () => { state.sort = sort.dataset.sort; localStorage.setItem('tag-sort', state.sort); syncControls(); render(); viewChanged(); }));
  document.querySelectorAll('[data-filter]').forEach(filter => filter.addEventListener('click', () => setView({ filter: filter.dataset.filter })));
  $('open-settings').addEventListener('click', () => go({ panel: 'settings' }));
  $('scan').addEventListener('click', rescan);
  $('fill-scoped').addEventListener('click', () => fillMissing(statsOf().results?.ids || [], 'results'));
  $('load-more-button').addEventListener('click', showMore);
  // The next page loads by itself when the end of the list comes near.
  if ('IntersectionObserver' in window) new IntersectionObserver(entries => { if (entries.some(entry => entry.isIntersecting)) showMore(); }, { rootMargin: '800px 0px' }).observe($('load-more'));
  $('fill-all').addEventListener('click', () => fillMissing(null, 'all'));
  $('upgrade-fanart').addEventListener('click', () => go({ panel: 'upgrade' }));
  $('dialog-close').addEventListener('click', closeToLibrary);
  picker.addEventListener('cancel', event => { event.preventDefault(); if (!picker.querySelector('.lightbox')) closeToLibrary(); });
  picker.addEventListener('close', () => {
    state.dialog++;
    if (!closingByCode && inDialog(state.route)) navigate(libraryRoute(), { replace: true, force: true });
  });
  picker.addEventListener('click', event => {
    if (event.target !== picker) return;
    const rect = picker.getBoundingClientRect();
    if (event.clientX < rect.left || event.clientX > rect.right || event.clientY < rect.top || event.clientY > rect.bottom) closeToLibrary();
  });
  document.addEventListener('keydown', event => {
    if (event.key === '/' && !picker.open && !['INPUT', 'TEXTAREA', 'SELECT'].includes(document.activeElement?.tagName)) { event.preventDefault(); $('search').focus(); }
  });
  document.addEventListener('visibilitychange', () => { if (!document.hidden) refresh(); });
  const first = parseRoute();
  if (!inDialog(first) && !location.search) Object.assign(first, { q: state.views[first.media].q, filter: state.views[first.media].filter });
  history.replaceState({ tag: 1, depth: inDialog(first) ? (history.state?.depth || 0) : 0, from: history.state?.from }, '', routeUrl(first));
  apply(first);
  refresh();
  setInterval(() => { if (!document.hidden) refresh(); }, 5000);
})();
