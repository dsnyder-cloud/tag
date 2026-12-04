(() => {
  'use strict';
  const $ = (id) => document.getElementById(id);
  const state = { library: null, filter: 'all', sort: localStorage.getItem('tag-sort') === 'added' ? 'added' : 'title', media: 'movie', query: '', loading: false, rows: new Map(), pending: new Set(), dialog: 0 };
  let toastTimer;
  const icons = {
    empty: '<svg viewBox="0 0 24 24" aria-hidden="true"><rect x="3" y="5" width="18" height="14" rx="2"/><path d="m6 15 4-4 3 3 2-2 3 3M7.5 8.5h.01"/></svg>',
    check: '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="m5 12 4 4L19 6"/></svg>',
    circle: '<svg viewBox="0 0 24 24" aria-hidden="true"><circle cx="12" cy="12" r="8"/><path d="M12 8v5m0 3h.01"/></svg>',
    clock: '<svg viewBox="0 0 24 24" aria-hidden="true"><circle cx="12" cy="12" r="8"/><path d="M12 7v5l3 2"/></svg>'
  };
  function node(tag, className, text) {
    const el = document.createElement(tag);
    if (className) el.className = className;
    if (text !== undefined) el.textContent = text;
    return el;
  }
  function toast(message, error = false) {
    clearTimeout(toastTimer);
    $('toast').textContent = message;
    $('toast').classList.toggle('error', error);
    $('toast').hidden = false;
    toastTimer = setTimeout(() => { $('toast').hidden = true; }, error ? 7000 : 4500);
  }
  async function api(path, data) {
    const options = { headers: { Accept: 'application/json' }, cache: 'no-store' };
    if (data !== undefined) Object.assign(options, { method: 'POST', headers: { ...options.headers, 'Content-Type': 'application/json', 'X-Tag-Request': '1' }, body: JSON.stringify(data) });
    const controller = new AbortController();
    options.signal = controller.signal;
    const timeout = setTimeout(() => controller.abort(), 65000);
    try {
      const response = await fetch(path, options);
      const result = await response.json().catch(() => ({}));
      if (!response.ok) throw new Error(result.error || `The request could not be completed (${response.status}).`);
      return result;
    } catch (error) {
      if (error.name === 'AbortError') throw new Error('The request took too long. Please try again.');
      if (error instanceof TypeError) throw new Error('Cannot reach Tag. Check your connection and try again.');
      throw error;
    } finally { clearTimeout(timeout); }
  }
  function dateValue(value) {
    if (!value) return null;
    const date = new Date(typeof value === 'number' && value < 100000000000 ? value * 1000 : value);
    return Number.isNaN(date.getTime()) ? null : date;
  }
  function relativeTime(value) {
    const date = dateValue(value);
    if (!date) return 'Waiting for first scan';
    const seconds = Math.max(0, Math.floor((Date.now() - date.getTime()) / 1000));
    if (seconds < 60) return 'Last scanned just now';
    const minutes = Math.floor(seconds / 60);
    if (minutes < 60) return `Last scanned ${minutes} min ago`;
    return `Last scanned at ${date.toLocaleTimeString([], { hour: 'numeric', minute: '2-digit' })}`;
  }
  // What "Missing items" looks for. Movies: NFO, clear logo, poster, fanart. Shows also: banner,
  // season posters, episode pictures and episode NFOs (counted by the scan).
  function missingArt(movie) {
    const missing = [];
    if (!movie.has_nfo) missing.push('NFO');
    if (!movie.has_logo) missing.push('clear logo');
    if (!movie.has_poster) missing.push('poster');
    if (!movie.has_fanart) missing.push('fanart');
    if (movie.media_type === 'tv') {
      if (!movie.has_banner) missing.push('banner');
      const seasons = Number(movie.missing_season_posters) || 0, thumbs = Number(movie.missing_thumbs) || 0;
      if (seasons) missing.push(`${seasons} season poster${seasons === 1 ? '' : 's'}`);
      if (thumbs) missing.push(`${thumbs} episode picture${thumbs === 1 ? '' : 's'}`);
      const nfos = Number(movie.missing_episode_nfos) || 0;
      if (nfos) missing.push(`${nfos} episode NFO${nfos === 1 ? '' : 's'}`);
    }
    return missing;
  }
  function createRow(movie) {
    const row = node('tr'); row.dataset.id = movie.id;
    const previewCell = node('td', 'logo-cell');
    const preview = node('div', `logo-preview${movie.has_logo ? '' : ' no-logo'}`);
    if (movie.has_logo) {
      const img = node('img'); img.alt = `${movie.title} clear logo`; img.loading = 'lazy';
      img.src = `/api/movies/${encodeURIComponent(movie.id)}/logo?v=${encodeURIComponent(movie.logo_version || 'current')}`;
      img.addEventListener('error', () => { preview.classList.add('no-logo'); preview.innerHTML = icons.empty; preview.title = 'The logo preview could not be loaded.'; });
      preview.append(img);
    } else { preview.innerHTML = icons.empty; preview.setAttribute('aria-label', 'No clear logo'); }
    previewCell.append(preview);
    const fanartCell = node('td', 'fanart-cell');
    const thumb = node('button', `fanart-thumb${movie.has_fanart ? '' : ' no-fanart'}`); thumb.type = 'button'; thumb.dataset.action = 'thumb';
    thumb.setAttribute('aria-label', `Fanart for ${movie.title}${movie.fanart_size ? `, ${movie.fanart_size[0]} × ${movie.fanart_size[1]}` : ''}. Choose fanart`);
    if (movie.has_fanart) {
      const img = node('img'); img.alt = ''; img.loading = 'lazy'; img.decoding = 'async';
      img.src = `/api/movies/${encodeURIComponent(movie.id)}/fanart-thumb?v=${encodeURIComponent(movie.fanart_version || 'current')}`;
      img.addEventListener('error', () => { thumb.classList.add('no-fanart'); thumb.innerHTML = icons.empty; });
      thumb.append(img);
    } else thumb.innerHTML = icons.empty;
    thumb.addEventListener('click', () => openArt(movie, 'fanart'));
    fanartCell.append(thumb);
    const posterCell = node('td', 'poster-cell');
    const poster = node('button', `poster-thumb${movie.has_poster ? '' : ' no-poster'}`); poster.type = 'button'; poster.dataset.action = 'poster-thumb';
    poster.setAttribute('aria-label', `Poster for ${movie.title}. Choose a poster`);
    if (movie.has_poster) {
      const img = node('img'); img.alt = ''; img.loading = 'lazy'; img.decoding = 'async';
      img.src = `${artUrl(movie, 'poster', {}, 'art-thumb')}&v=${encodeURIComponent(movie.poster_version || 'current')}`;
      img.addEventListener('error', () => { poster.classList.add('no-poster'); poster.innerHTML = icons.empty; });
      poster.append(img);
    } else poster.innerHTML = icons.empty;
    poster.addEventListener('click', () => openArt(movie, 'poster'));
    posterCell.append(poster);
    const titleCell = node('td', 'movie-cell');
    const title = node('div', 'movie-title', movie.title || 'Untitled movie');
    if (movie.year) title.append(node('span', 'movie-year', String(movie.year)));
    titleCell.append(title);
    if (movie.folder) {
      const folder = String(movie.folder).replace(/^\/?(?:volume\d+\/)?Media\/(?:Movies|TV Shows)\/?/i, '') || movie.folder;
      titleCell.append(node('div', 'movie-folder', folder));
    }
    const added = dateValue(movie.added);
    if (added) titleCell.append(node('div', 'movie-added', `Added ${added.toLocaleDateString([], { day: 'numeric', month: 'short', year: 'numeric' })}`));
    // Only what needs the owner: a match to choose or a problem. Routine work just shows as "Getting…".
    if (movie.message && ['needs_match', 'error'].includes(movie.status)) titleCell.append(node('div', 'movie-message', movie.message));
    titleCell.append(fanartLine(movie));
    const missing = missingArt(movie);
    const statusKey = movie.status || (movie.has_logo ? 'present' : 'missing');
    const working = state.pending.has(movie.id) || ['queued', 'fetching'].includes(statusKey) || movie.filling;
    if (working && missing.length) titleCell.append(node('div', 'movie-working', 'Getting missing items…'));
    else if (missing.length) titleCell.append(node('div', 'movie-missing', `Missing: ${missing.join(', ')}`));
    if (movie.fill_message && missing.length && !working) titleCell.append(node('div', 'movie-message', movie.fill_message));
    const actions = node('td', 'row-actions');
    const tools = node('div', 'row-tools');
    const tool = (label, action, aria, open) => {
      const item = node('button', 'button small quiet', label); item.type = 'button'; item.dataset.action = action;
      item.setAttribute('aria-label', `${aria} for ${movie.title}`); item.addEventListener('click', open); tools.append(item);
    };
    tool('Logo', 'logo', 'Choose a clear logo', () => statusKey === 'needs_match' ? openMatches(movie) : openLogos(movie));
    tool('Poster', 'poster', 'Choose a poster', () => openArt(movie, 'poster'));
    tool('Fanart', 'fanart', 'Choose fanart', () => openArt(movie, 'fanart'));
    tool('Info', 'nfo', 'Edit the NFO', () => openNfo(movie, { level: 'title', label: movie.title }));
    if (movie.media_type === 'tv') tool('Seasons', 'seasons', 'Seasons and episodes', () => openSeasons(movie));
    actions.append(tools);
    if (statusKey !== 'needs_match' && !working) {
      const match = node('button', 'match-link', 'Change match'); match.type = 'button'; match.dataset.action = 'match';
      match.setAttribute('aria-label', `Change title match for ${movie.title}`);
      match.addEventListener('click', () => openMatches(movie)); actions.append(match);
    }
    row.append(previewCell, posterCell, fanartCell, titleCell, actions); return row;
  }
  function sizeLabel(width, height) {
    if (!width || !height) return 'Size unknown';
    const tier = width >= 3840 || height >= 2160 ? ' · 4K' : width >= 2560 || height >= 1440 ? ' · 1440p' : width >= 1920 || height >= 1080 ? ' · 1080p' : '';
    return `${width} × ${height}${tier}`;
  }
  function fanartLine(movie) {
    const line = node('div', 'movie-fanart');
    const size = movie.fanart_size;
    if (!movie.has_fanart) { line.textContent = 'No fanart'; line.classList.add('none'); }
    else {
      line.textContent = size ? `Fanart ${sizeLabel(size[0], size[1])}` : 'Fanart';
      if (size && (size[0] >= 3840 || size[1] >= 2160)) line.classList.add('high');
    }
    return line;
  }
  const fanartFilters = [['all', 'All sizes'], ['hd', '1080p and up'], ['uhd', '4K only']];
  function passesFilter(candidate, filter) {
    if (filter === 'uhd') return candidate.width >= 3840 || candidate.height >= 2160;
    if (filter === 'hd') return candidate.width >= 1920 || candidate.height >= 1080;
    return true;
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
  // Pictures: every kind (poster, fanart, banner, season poster/banner, episode thumbnail) uses one picker.
  const artKinds = {
    poster: { label: 'Poster', file: 'poster.jpg', shape: 'tall', where: 'in the folder' },
    fanart: { label: 'Fanart', file: 'fanart.jpg', shape: 'wide', where: 'in the folder' },
    banner: { label: 'Banner', file: 'banner.jpg', shape: 'banner', where: 'in the show folder' },
    'season-poster': { label: 'Season poster', shape: 'tall', where: 'in the show folder' },
    'season-banner': { label: 'Season banner', shape: 'banner', where: 'in the show folder' },
    thumb: { label: 'Episode thumbnail', shape: 'wide', where: 'beside the episode' }
  };
  function artQuery(kind, ctx = {}) {
    const query = new URLSearchParams({ kind });
    if (ctx.season !== undefined && ctx.season !== null) query.set('season', String(ctx.season));
    if (ctx.episode) query.set('episode', ctx.episode);
    return query.toString();
  }
  function artUrl(item, kind, ctx = {}, route = 'art') { return `/api/movies/${encodeURIComponent(item.id)}/${route}?${artQuery(kind, ctx)}`; }
  function pictureButton(item, kind, ctx, has, version, label, open) {
    const button = node('button', `picture ${artKinds[kind].shape}${has ? '' : ' empty'}`); button.type = 'button';
    button.setAttribute('aria-label', label);
    if (has) {
      const img = node('img'); img.alt = ''; img.loading = 'lazy'; img.decoding = 'async';
      img.src = `${artUrl(item, kind, ctx, 'art-thumb')}&v=${encodeURIComponent(version || 'current')}`;
      img.addEventListener('error', () => { button.classList.add('empty'); button.innerHTML = icons.empty; });
      button.append(img);
    } else button.innerHTML = icons.empty;
    button.addEventListener('click', open); return button;
  }
  function afterSave(ctx, message) {
    toast(message);
    if (ctx.back) ctx.back(); else { $('picker').close(); }
    refresh();
  }
  async function uploadArt(item, kind, ctx, file, button) {
    $('dialog-error').hidden = true;
    button.disabled = true; const label = button.textContent; button.textContent = 'Uploading…';
    try {
      const body = await toJpeg(file);
      if (body.size > 40 * 1024 * 1024) throw new Error('The image must be smaller than 40 MB.');
      const response = await fetch(artUrl(item, kind, ctx, 'art-upload'), { method: 'POST', headers: { 'Content-Type': 'image/jpeg', 'X-Tag-Request': '1', Accept: 'application/json' }, body, cache: 'no-store' });
      const result = await response.json().catch(() => ({}));
      if (!response.ok) throw new Error(result.error || `The upload could not be completed (${response.status}).`);
      afterSave(ctx, `${artKinds[kind].label} saved for ${ctx.label || item.title} (${sizeLabel(result.width, result.height)}).`);
    } catch (error) {
      showDialogError(error instanceof TypeError ? 'Cannot reach Tag. Check your connection and try again.' : error.message);
    } finally { button.disabled = false; button.textContent = label; }
  }
  async function useArt(item, kind, ctx, candidate, button) {
    $('dialog-error').hidden = true;
    button.disabled = true; button.textContent = 'Saving…';
    try {
      const result = await api(`/api/movies/${encodeURIComponent(item.id)}/art`, { kind, candidate_id: candidate.id, season: ctx.season ?? null, episode: ctx.episode || null });
      afterSave(ctx, `${artKinds[kind].label} saved for ${ctx.label || item.title} (${result.width} × ${result.height}).`);
    } catch (error) { showDialogError(error.message); }
    finally { button.disabled = false; button.textContent = 'Use this'; }
  }
  async function openArt(item, kind, ctx = {}) {
    const token = ++state.dialog;
    const spec = artKinds[kind];
    const label = ctx.label || item.title;
    $('dialog-error').hidden = true;
    $('dialog-eyebrow').textContent = spec.label.toUpperCase();
    $('dialog-title').textContent = `${spec.label} for ${label}`;
    const from = kind === 'thumb' ? 'TMDB and TheTVDB' : spec.shape === 'banner' ? 'fanart.tv and TheTVDB' : item.media_type === 'tv' ? 'fanart.tv, TMDB and TheTVDB' : 'fanart.tv and TMDB';
    const size = (width, height) => spec.shape === 'wide' ? sizeLabel(width, height) : width && height ? `${width} × ${height}` : 'Size unknown';
    $('dialog-description').textContent = `From ${from}. The one you choose, or an image you upload, replaces the current picture ${spec.where}. Earlier versions are kept in Tag’s backups.`;
    const loading = node('div', 'dialog-loading', `Finding ${spec.label.toLowerCase()} options…`);
    $('dialog-content').replaceChildren(...(ctx.back ? [backButton(ctx)] : []), loading);
    if (!$('picker').open) $('picker').showModal();
    let result;
    try { result = await api(`${artUrl(item, kind, ctx, 'art-options')}`); }
    catch (error) { if (token !== state.dialog || !$('picker').open) return; result = { candidates: [], sources: {} }; showDialogError(error.message); }
    if (token !== state.dialog || !$('picker').open) return;
    const content = node('div', `fanart-dialog art-${spec.shape}`);
    if (ctx.back) content.append(backButton(ctx));
    const current = node('div', 'fanart-current');
    const fileName = result.file || spec.file || 'the picture';
    if (result.current) {
      const frame = node('div', 'fanart-image'); const img = node('img'); img.alt = `Current ${spec.label.toLowerCase()} for ${label}`;
      img.src = `${artUrl(item, kind, ctx)}&v=${encodeURIComponent(ctx.version || item[`${kind}_version`] || Date.now())}`; frame.append(img);
      const text = node('div'); text.append(node('strong', '', `Current ${fileName}`), node('small', '', size(result.current[0], result.current[1])));
      current.append(frame, text);
    } else current.append(node('div', 'fanart-none', `There is no ${fileName} yet.`));
    const toolbar = node('div', 'fanart-toolbar');
    const filters = node('div', 'filter-group'); filters.setAttribute('role', 'group'); filters.setAttribute('aria-label', 'Picture size');
    const upload = node('button', 'button small secondary', 'Upload your own'); upload.type = 'button';
    const input = node('input'); input.type = 'file'; input.accept = 'image/jpeg,image/png,image/webp'; input.hidden = true;
    input.addEventListener('change', () => { if (input.files[0]) uploadArt(item, kind, ctx, input.files[0], upload); input.value = ''; });
    upload.addEventListener('click', () => input.click());
    toolbar.append(spec.shape === 'wide' && kind === 'fanart' ? filters : node('span'), upload, input);
    const sources = node('p', 'fanart-sources');
    sources.textContent = Object.entries(result.sources || {}).map(([name, info]) => info.error ? `${name}: ${info.error}` : `${name}: ${info.count} found`).join(' · ');
    const grid = node('div', `candidate-grid art-grid ${spec.shape}`);
    const hosts = ['assets.fanart.tv', 'image.tmdb.org', 'artworks.thetvdb.com'];
    const candidates = (result.candidates || []).filter(candidate => { try { const url = new URL(candidate.preview); return url.protocol === 'https:' && hosts.includes(url.hostname); } catch { return false; } });
    const draw = () => {
      const filter = kind === 'fanart' ? (localStorage.getItem('tag-fanart-filter') || 'all') : 'all';
      if (kind === 'fanart') filters.replaceChildren(...fanartFilters.map(([key, text]) => {
        const button = node('button', `filter${key === filter ? ' active' : ''}`, text); button.type = 'button'; button.setAttribute('aria-pressed', String(key === filter));
        button.append(node('span', '', String(candidates.filter(candidate => passesFilter(candidate, key)).length)));
        button.addEventListener('click', () => { localStorage.setItem('tag-fanart-filter', key); draw(); }); return button;
      }));
      const shown = candidates.filter(candidate => passesFilter(candidate, filter));
      if (!shown.length) {
        grid.replaceChildren(node('div', 'dialog-empty', candidates.length ? 'Nothing at this size. Choose another size above or upload your own.' : `No ${spec.label.toLowerCase()} was found online. You can upload your own.`));
        return;
      }
      grid.replaceChildren(...shown.map(candidate => {
        const card = node('article', 'candidate');
        const frame = node('div', 'fanart-image'); const img = node('img'); img.src = candidate.preview; img.loading = 'lazy'; img.alt = `${label} ${spec.label.toLowerCase()} from ${candidate.source}`; frame.append(img);
        if (spec.shape === 'wide' && (candidate.width >= 3840 || candidate.height >= 2160)) frame.append(node('span', 'fanart-badge', '4K'));
        const info = node('div', 'candidate-info'); const details = node('div');
        details.append(node('strong', '', size(candidate.width, candidate.height)));
        const extra = [candidate.source];
        if (candidate.source === 'TMDB') extra.push(`${candidate.likes} votes`); else if (candidate.source === 'fanart.tv') extra.push(`${candidate.likes} likes`);
        if (candidate.lang) extra.push(language(candidate.lang));
        details.append(node('small', '', extra.join(' · ')));
        const use = node('button', 'button small secondary', 'Use this'); use.type = 'button';
        use.addEventListener('click', () => useArt(item, kind, ctx, candidate, use));
        info.append(details, use); card.append(frame, info); return card;
      }));
    };
    draw();
    content.append(current, toolbar, sources, grid);
    $('dialog-content').replaceChildren(content);
  }
  function backButton(ctx) {
    const back = node('button', 'back-link', `← ${ctx.backLabel || 'Back'}`); back.type = 'button';
    back.addEventListener('click', () => ctx.back()); return back;
  }
  // Seasons and episodes of a show: their pictures and NFOs.
  async function openSeasons(show) {
    const token = ++state.dialog;
    $('dialog-error').hidden = true;
    $('dialog-eyebrow').textContent = 'SEASONS & EPISODES';
    $('dialog-title').textContent = show.title;
    $('dialog-description').textContent = 'Season posters and banners are files in the show folder. Episode thumbnails and NFOs sit beside each episode. Click a picture to change it.';
    $('dialog-content').replaceChildren(node('div', 'dialog-loading', 'Reading seasons…'));
    if (!$('picker').open) $('picker').showModal();
    let result;
    try { result = await api(`/api/movies/${encodeURIComponent(show.id)}/seasons`); }
    catch (error) { if (token === state.dialog) { $('dialog-content').replaceChildren(); showDialogError(error.message); } return; }
    if (token !== state.dialog || !$('picker').open) return;
    const back = { back: () => openSeasons(show), backLabel: 'All seasons' };
    const view = node('div', 'seasons');
    const showRow = node('div', 'show-tools');
    showRow.append(node('strong', '', 'Show'));
    for (const [kind, text] of [['poster', 'Poster'], ['fanart', 'Fanart'], ['banner', 'Banner']]) {
      const button = node('button', 'button small quiet', text); button.type = 'button';
      button.addEventListener('click', () => openArt(show, kind, { ...back, label: show.title, version: show[`${kind}_version`] })); showRow.append(button);
    }
    const info = node('button', 'button small quiet', 'Show info'); info.type = 'button';
    info.addEventListener('click', () => openNfo(show, { level: 'title', label: show.title, ...back })); showRow.append(info);
    const grid = node('div', 'season-grid');
    for (const season of result.seasons || []) {
      const ctx = { ...back, season: season.season, label: `${show.title} · ${season.label}` };
      const card = node('article', 'season-card');
      card.append(pictureButton(show, 'season-poster', ctx, season.has_poster, season.poster_version, `${season.label} poster. Choose a poster`, () => openArt(show, 'season-poster', { ...ctx, version: season.poster_version })));
      card.append(pictureButton(show, 'season-banner', ctx, season.has_banner, season.banner_version, `${season.label} banner. Choose a banner`, () => openArt(show, 'season-banner', { ...ctx, version: season.banner_version })));
      const text = node('div', 'season-text');
      text.append(node('strong', '', season.label), node('small', '', `${season.episodes} ${season.episodes === 1 ? 'episode' : 'episodes'}`));
      const buttons = node('div', 'season-buttons');
      const episodes = node('button', 'button small secondary', 'Episodes'); episodes.type = 'button'; episodes.disabled = !season.episodes;
      episodes.addEventListener('click', () => openEpisodes(show, season));
      const nfo = node('button', 'button small quiet', season.has_nfo ? 'Info' : 'Add info'); nfo.type = 'button';
      if (!season.folder) { nfo.disabled = true; nfo.title = 'This season has no folder for a season.nfo.'; }
      nfo.addEventListener('click', () => openNfo(show, { level: 'season', ...ctx }));
      buttons.append(episodes, nfo); card.append(text, buttons); grid.append(card);
    }
    if (!(result.seasons || []).length) grid.append(node('div', 'dialog-empty', 'No season folders were found in this show’s folder.'));
    view.append(showRow, grid);
    $('dialog-content').replaceChildren(view);
  }
  async function openEpisodes(show, season) {
    const token = ++state.dialog;
    $('dialog-error').hidden = true;
    $('dialog-eyebrow').textContent = 'EPISODES';
    $('dialog-title').textContent = `${show.title} · ${season.label}`;
    $('dialog-description').textContent = 'Each episode’s thumbnail (…-thumb.jpg) and NFO sit beside its video file.';
    $('dialog-content').replaceChildren(node('div', 'dialog-loading', 'Reading episodes…'));
    let result;
    try { result = await api(`/api/movies/${encodeURIComponent(show.id)}/episodes?season=${encodeURIComponent(season.season)}`); }
    catch (error) { if (token === state.dialog) { $('dialog-content').replaceChildren(backButton({ back: () => openSeasons(show), backLabel: 'All seasons' })); showDialogError(error.message); } return; }
    if (token !== state.dialog || !$('picker').open) return;
    const back = { back: () => openEpisodes(show, season), backLabel: season.label };
    const list = node('div', 'episode-list');
    for (const episode of result.episodes || []) {
      const code = episode.episode !== null && episode.episode !== undefined ? `E${String(episode.episode).padStart(2, '0')}` : 'Episode';
      const ctx = { ...back, episode: episode.path, label: `${show.title} · ${code} ${episode.title}`, version: episode.thumb_version };
      const row = node('div', 'episode-row');
      row.append(pictureButton(show, 'thumb', ctx, episode.has_thumb, episode.thumb_version, `${code} thumbnail. Choose a thumbnail`, () => openArt(show, 'thumb', ctx)));
      const text = node('div', 'episode-text');
      const title = node('strong', '', episode.title); title.prepend(node('span', 'episode-code', code));
      text.append(title, node('small', '', [episode.aired, episode.file].filter(Boolean).join(' · ')));
      const nfo = node('button', 'button small quiet', episode.has_nfo ? 'Info' : 'Add info'); nfo.type = 'button';
      nfo.addEventListener('click', () => openNfo(show, { level: 'episode', ...ctx }));
      row.append(text, nfo); list.append(row);
    }
    if (!(result.episodes || []).length) list.append(node('div', 'dialog-empty', 'This season has no episode files.'));
    $('dialog-content').replaceChildren(backButton({ back: () => openSeasons(show), backLabel: 'All seasons' }), list);
  }
  // NFO editor: the common Kodi fields as a form, or the whole file as XML.
  const nfoLabels = {
    title: 'Title', originaltitle: 'Original title', sorttitle: 'Sort title', year: 'Year', premiered: 'Premiered', tagline: 'Tagline', plot: 'Plot',
    runtime: 'Runtime (minutes)', mpaa: 'Rating', status: 'Status', 'genre[]': 'Genres', 'studio[]': 'Studios / network', 'country[]': 'Countries',
    'director[]': 'Directors', 'credits[]': 'Writers', 'tag[]': 'Tags', 'uniqueid:tmdb': 'TMDB ID', 'uniqueid:imdb': 'IMDb ID', 'uniqueid:tvdb': 'TheTVDB ID',
    season: 'Season', episode: 'Episode', aired: 'Aired', seasonnumber: 'Season number'
  };
  const nfoHints = { premiered: 'YYYY-MM-DD', aired: 'YYYY-MM-DD', year: 'YYYY', 'uniqueid:imdb': 'tt0000000' };
  async function openNfo(item, ctx = {}, file) {
    const token = ++state.dialog;
    const label = ctx.label || item.title;
    const where = { level: ctx.level || 'title' };
    if (ctx.season !== undefined && ctx.season !== null) where.season = String(ctx.season);
    if (ctx.episode) where.episode = ctx.episode;
    if (file) where.file = file;
    $('dialog-error').hidden = true;
    $('dialog-eyebrow').textContent = 'NFO';
    $('dialog-title').textContent = `Info for ${label}`;
    $('dialog-description').textContent = 'Saving replaces the NFO file (the old one is kept in Tag’s backups), or creates it if there is none. Parts of the NFO not shown here, like actors and file details, are kept.';
    $('dialog-content').replaceChildren(node('div', 'dialog-loading', 'Reading the NFO…'));
    if (!$('picker').open) $('picker').showModal();
    let nfo;
    try { nfo = await api(`/api/movies/${encodeURIComponent(item.id)}/nfo?${new URLSearchParams(where)}`); }
    catch (error) { if (token === state.dialog) { $('dialog-content').replaceChildren(...(ctx.back ? [backButton(ctx)] : [])); showDialogError(error.message); } return; }
    if (token !== state.dialog || !$('picker').open) return;
    const view = node('form', 'nfo-editor'); view.noValidate = true;
    if (ctx.back) view.append(backButton(ctx));
    const head = node('div', 'nfo-head');
    if (nfo.files.length > 1) {
      const files = node('div', 'filter-group'); files.setAttribute('role', 'group'); files.setAttribute('aria-label', 'NFO file');
      for (const name of nfo.files) {
        const choice = node('button', `filter${name === nfo.file ? ' active' : ''}`, name); choice.type = 'button'; choice.setAttribute('aria-pressed', String(name === nfo.file));
        choice.addEventListener('click', () => { if (name !== nfo.file) openNfo(item, ctx, name); }); files.append(choice);
      }
      head.append(files);
    }
    head.append(node('p', 'nfo-status', nfo.exists ? `Editing ${nfo.file}` : `There is no ${nfo.file} yet. Saving creates it.`));
    view.append(head);
    const grid = node('div', 'nfo-grid');
    const inputs = new Map();
    const initial = {};
    for (const name of nfo.field_names) {
      const value = nfo.fields[name];
      const text = Array.isArray(value) ? value.join(', ') : (value || '');
      initial[name] = text;
      const field = node('label', `nfo-field${name === 'plot' ? ' wide' : ''}${name.endsWith('[]') ? ' list' : ''}`);
      field.append(node('span', '', nfoLabels[name] || name));
      const input = node(name === 'plot' ? 'textarea' : 'input');
      if (name === 'plot') input.rows = 6; else input.type = 'text';
      input.value = text; input.autocomplete = 'off'; input.spellcheck = name === 'plot' || name === 'tagline' || name === 'title';
      if (nfoHints[name]) input.placeholder = nfoHints[name];
      if (name.endsWith('[]')) input.placeholder = 'Separate with commas';
      field.append(input); grid.append(field); inputs.set(name, input);
    }
    const xml = node('textarea', 'nfo-xml'); xml.value = nfo.xml || `<?xml version="1.0" encoding="UTF-8" standalone="yes" ?>\n<${nfo.root}>\n</${nfo.root}>\n`; xml.rows = 22; xml.spellcheck = false;
    xml.setAttribute('aria-label', `${nfo.file} as XML`); xml.hidden = true;
    const actions = node('div', 'nfo-actions');
    const lookup = node('button', 'button small secondary', `Fill from ${nfo.lookup}`); lookup.type = 'button';
    const mode = node('button', 'button small quiet', 'Edit XML'); mode.type = 'button';
    const save = node('button', 'button primary', 'Save'); save.type = 'submit';
    const note = node('span', 'nfo-note');
    actions.append(lookup, mode, note, save);
    let raw = !nfo.editable;
    const setMode = () => {
      grid.hidden = raw; xml.hidden = !raw; lookup.hidden = raw; mode.textContent = raw ? 'Edit fields' : 'Edit XML';
      mode.disabled = !nfo.editable && raw;
      if (!nfo.editable) note.textContent = 'This NFO can only be edited as XML.';
    };
    mode.addEventListener('click', () => { raw = !raw; setMode(); });
    lookup.addEventListener('click', async () => {
      $('dialog-error').hidden = true; lookup.disabled = true; lookup.textContent = 'Looking up…';
      try {
        const found = await api(`/api/movies/${encodeURIComponent(item.id)}/nfo-lookup?${new URLSearchParams({ level: where.level, ...(where.season ? { season: where.season } : {}), ...(where.episode ? { episode: where.episode } : {}) })}`);
        let filled = 0;
        for (const [name, value] of Object.entries(found.fields || {})) {
          const input = inputs.get(name); const text = Array.isArray(value) ? value.join(', ') : (value ?? '');
          if (input && String(text).trim()) { input.value = text; filled++; }
        }
        note.textContent = filled ? `Filled ${filled} fields from ${found.source}. Check them, then Save.` : `${found.source} had nothing to add.`;
      } catch (error) { showDialogError(error.message); }
      finally { lookup.disabled = false; lookup.textContent = `Fill from ${nfo.lookup}`; }
    });
    view.addEventListener('submit', async event => {
      event.preventDefault();
      $('dialog-error').hidden = true;
      const body = { ...where };
      if (raw) body.xml = xml.value;
      else {
        body.fields = {};
        for (const [name, input] of inputs) {
          if (input.value.trim() === initial[name].trim()) continue;
          body.fields[name] = name.endsWith('[]') ? input.value.split(',').map(value => value.trim()).filter(Boolean) : input.value.trim();
        }
        if (!Object.keys(body.fields).length && nfo.exists) { note.textContent = 'Nothing has changed.'; return; }
      }
      save.disabled = true; save.textContent = 'Saving…';
      try {
        const result = await api(`/api/movies/${encodeURIComponent(item.id)}/nfo`, body);
        if (ctx.back) { toast(`Saved ${result.file}.`); ctx.back(); refresh(); }
        else { $('picker').close(); toast(`Saved ${result.file} for ${label}.`); refresh(); }
      } catch (error) { showDialogError(error.message); }
      finally { save.disabled = false; save.textContent = 'Save'; }
    });
    view.append(grid, xml, actions);
    $('dialog-content').replaceChildren(view);
    setMode();
  }
  // Settings: folders to watch (and whether they hold movies or shows), scan frequency, provider keys.
  const scanChoices = [[60, 'Every minute'], [300, 'Every 5 minutes'], [900, 'Every 15 minutes'], [1800, 'Every 30 minutes'], [3600, 'Every hour'], [21600, 'Every 6 hours'], [86400, 'Once a day']];
  const keyNames = [['fanart', 'fanart.tv', 'https://fanart.tv/get-an-api-key/'], ['tmdb', 'TMDB', 'https://www.themoviedb.org/settings/api'], ['tvdb', 'TheTVDB', 'https://thetvdb.com/api-information']];
  async function openSettings() {
    const token = ++state.dialog;
    $('dialog-error').hidden = true;
    $('dialog-eyebrow').textContent = 'SETTINGS';
    $('dialog-title').textContent = 'Settings';
    $('dialog-description').textContent = 'Which folders Tag watches, how often it looks for changes, and the keys it uses to find artwork and information.';
    $('dialog-content').replaceChildren(node('div', 'dialog-loading', 'Reading settings…'));
    if (!$('picker').open) $('picker').showModal();
    let settings;
    try { settings = await api('/api/settings'); }
    catch (error) { if (token === state.dialog) { $('dialog-content').replaceChildren(); showDialogError(error.message); } return; }
    if (token !== state.dialog || !$('picker').open) return;
    const libraries = settings.libraries.map(entry => ({ path: entry.path, type: entry.type, available: entry.available }));
    const form = node('form', 'settings'); form.noValidate = true;
    // Folders
    const folders = node('section', 'settings-section');
    folders.append(node('h3', '', 'Folders to watch'));
    const list = node('div', 'library-list');
    const browser = node('div', 'folder-browser'); browser.hidden = true;
    const drawLibraries = () => {
      list.replaceChildren(...libraries.map((entry, index) => {
        const row = node('div', 'library-row');
        const text = node('div', 'library-path'); text.append(node('strong', '', entry.path));
        if (entry.available === false) text.append(node('small', 'warning', 'This folder is missing'));
        const type = node('div', 'filter-group'); type.setAttribute('role', 'group'); type.setAttribute('aria-label', `What ${entry.path} holds`);
        for (const [value, label] of [['movie', 'Movies'], ['tv', 'TV Shows']]) {
          const choice = node('button', `filter${entry.type === value ? ' active' : ''}`, label); choice.type = 'button'; choice.setAttribute('aria-pressed', String(entry.type === value));
          choice.addEventListener('click', () => { entry.type = value; drawLibraries(); }); type.append(choice);
        }
        const remove = node('button', 'button small quiet', 'Remove'); remove.type = 'button'; remove.disabled = libraries.length === 1;
        remove.setAttribute('aria-label', `Stop watching ${entry.path}`);
        remove.addEventListener('click', () => { libraries.splice(index, 1); drawLibraries(); });
        row.append(text, type, remove); return row;
      }));
    };
    const browse = async path => {
      browser.hidden = false;
      browser.replaceChildren(node('div', 'dialog-loading', 'Reading folders…'));
      try {
        const result = await api(`/api/folders${path ? `?${new URLSearchParams({ path })}` : ''}`);
        const top = node('div', 'browser-top');
        const up = node('button', 'button small quiet', '↑ Up'); up.type = 'button'; up.disabled = !result.parent;
        up.addEventListener('click', () => browse(result.parent));
        const here = node('strong', '', result.path);
        const add = node('button', 'button small secondary', 'Watch this folder'); add.type = 'button';
        add.disabled = result.path === settings.media_base || libraries.some(entry => entry.path === result.path);
        add.addEventListener('click', () => { libraries.push({ path: result.path, type: /tv|show|series/i.test(result.path) ? 'tv' : 'movie', available: true }); browser.hidden = true; drawLibraries(); });
        const close = node('button', 'button small quiet', 'Done'); close.type = 'button'; close.addEventListener('click', () => { browser.hidden = true; });
        top.append(up, here, add, close);
        const items = node('div', 'browser-list');
        for (const folder of result.folders) {
          const open = node('button', 'browser-folder', folder.name); open.type = 'button';
          open.addEventListener('click', () => browse(folder.path)); items.append(open);
        }
        if (!result.folders.length) items.append(node('p', 'nfo-note', 'No folders inside this one.'));
        browser.replaceChildren(top, items);
      } catch (error) { browser.replaceChildren(node('p', 'warning', error.message)); }
    };
    const addFolder = node('button', 'button small secondary', 'Add a folder'); addFolder.type = 'button';
    addFolder.addEventListener('click', () => browse());
    folders.append(list, addFolder, browser);
    drawLibraries();
    // Scan frequency
    const scan = node('section', 'settings-section');
    scan.append(node('h3', '', 'Look for changes'));
    const select = node('select', 'settings-select'); select.setAttribute('aria-label', 'How often Tag scans the folders');
    const choices = scanChoices.some(([seconds]) => seconds === settings.scan_seconds) ? scanChoices : [[settings.scan_seconds, `Every ${settings.scan_seconds} seconds`], ...scanChoices];
    for (const [seconds, label] of choices) { const option = node('option', '', label); option.value = String(seconds); option.selected = seconds === settings.scan_seconds; select.append(option); }
    scan.append(select, node('p', 'nfo-note', 'Rescan folders on the main page checks at once.'));
    const fill = node('section', 'settings-section');
    fill.append(node('h3', '', 'Fill in missing items'));
    let autoFill = settings.auto_fill !== false;
    const autoGroup = node('div', 'filter-group'); autoGroup.setAttribute('role', 'group'); autoGroup.setAttribute('aria-label', 'Fill in missing items automatically');
    const drawAuto = () => autoGroup.replaceChildren(...[[true, 'Automatically'], [false, 'Off']].map(([value, label]) => {
      const choice = node('button', `filter${autoFill === value ? ' active' : ''}`, label); choice.type = 'button'; choice.setAttribute('aria-pressed', String(autoFill === value));
      choice.addEventListener('click', () => { autoFill = value; drawAuto(); }); return choice;
    }));
    drawAuto();
    autoGroup.classList.add('fit');
    fill.append(autoGroup, node('p', 'nfo-note', 'Tag gets NFOs, clear logos, posters, fanart, banners, season posters and episode pictures that are missing, as new movies and episodes arrive. It never replaces a file that is already there.'));
    // Keys
    const keys = node('section', 'settings-section');
    keys.append(node('h3', '', 'API keys'));
    const keyInputs = new Map(); const cleared = new Set();
    for (const [name, label, link] of keyNames) {
      const status = settings.keys[name];
      const row = node('label', 'key-row');
      const title = node('span', 'key-label'); title.append(node('strong', '', label));
      const state_ = node('small', '', status.saved ? 'Saved in Tag' : status.file ? 'Using the key file' : 'Not set');
      title.append(state_);
      const input = node('input'); input.type = 'password'; input.autocomplete = 'off'; input.spellcheck = false;
      input.placeholder = status.saved || status.file ? 'Paste a new key to change it' : 'Paste your key';
      const get = node('a', 'key-link', 'Get a key'); get.href = link; get.target = '_blank'; get.rel = 'noreferrer';
      row.append(title, input, get);
      if (status.saved) {
        const remove = node('button', 'button small quiet', 'Remove'); remove.type = 'button';
        remove.addEventListener('click', () => { cleared.add(name); input.value = ''; state_.textContent = status.file ? 'Will use the key file' : 'Will be removed'; remove.disabled = true; });
        row.append(remove);
      }
      keyInputs.set(name, input); keys.append(row);
    }
    const checks = node('p', 'nfo-note');
    keys.append(checks);
    const actions = node('div', 'nfo-actions');
    const check = node('button', 'button small secondary', 'Check keys'); check.type = 'button';
    check.addEventListener('click', async () => {
      check.disabled = true; checks.textContent = 'Checking…';
      try {
        const result = await api('/api/settings/check', {});
        checks.textContent = keyNames.map(([name, label]) => `${label}: ${result.keys[name].message}`).join(' · ');
      } catch (error) { checks.textContent = error.message; }
      finally { check.disabled = false; }
    });
    const save = node('button', 'button primary', 'Save settings'); save.type = 'submit';
    actions.append(check, node('span', 'nfo-note'), save);
    form.addEventListener('submit', async event => {
      event.preventDefault();
      $('dialog-error').hidden = true;
      const body = { libraries: libraries.map(({ path, type }) => ({ path, type })), scan_seconds: Number(select.value), auto_fill: autoFill, keys: {} };
      for (const [name, input] of keyInputs) { if (input.value.trim()) body.keys[name] = input.value.trim(); else if (cleared.has(name)) body.keys[name] = null; }
      save.disabled = true; save.textContent = 'Saving…';
      try { await api('/api/settings', body); $('picker').close(); toast('Settings saved. Tag is rescanning your folders.'); setTimeout(refresh, 1500); }
      catch (error) { showDialogError(error.message); }
      finally { save.disabled = false; save.textContent = 'Save settings'; }
    });
    form.append(folders, scan, fill, keys, actions);
    $('dialog-content').replaceChildren(form);
  }
  // Upgrade walkthrough: titles with the smallest fanart first; only titles where a larger
  // image exists are shown. Options for the next titles are fetched ahead so Next is quick.
  const pixels = size => size ? size[0] * size[1] : 0;
  async function startUpgrade() {
    const token = ++state.dialog;
    const titles = (state.library?.movies || []).filter(movie => (movie.media_type || 'movie') === state.media)
      .sort((a, b) => pixels(a.fanart_size) - pixels(b.fanart_size) || (a.title || '').localeCompare(b.title || ''));
    const run = { index: -1, upgraded: 0, skipped: 0, best: 0, failed: 0, cache: new Map() };
    const isTV = state.media === 'tv';
    const options = id => {
      if (!run.cache.has(id)) run.cache.set(id, api(`/api/movies/${encodeURIComponent(id)}/fanart-options`).catch(error => ({ error: error.message })));
      return run.cache.get(id);
    };
    const prefetch = from => titles.slice(from, from + 3).forEach(movie => options(movie.id));
    const live = () => token === state.dialog && $('picker').open;
    $('dialog-error').hidden = true;
    $('dialog-eyebrow').textContent = isTV ? 'UPGRADE TV FANART' : 'UPGRADE MOVIE FANART';
    $('dialog-description').textContent = 'Smallest fanart first. Titles that already have the largest available image are skipped. Press Enter to use the selected image, or → to skip.';
    if (!$('picker').open) $('picker').showModal();
    const finish = () => {
      $('dialog-title').textContent = 'All done';
      $('dialog-content').replaceChildren(node('div', 'dialog-empty', [`Upgraded: ${run.upgraded}`, `Skipped: ${run.skipped}`, `Already the largest available: ${run.best}`, ...(run.failed ? [`Could not be checked: ${run.failed}`] : [])].join(' · ')));
    };
    const next = async () => {
      $('dialog-error').hidden = true;
      while (++run.index < titles.length) {
        if (!live()) return;
        const movie = titles[run.index];
        $('dialog-title').textContent = 'Finding the next upgrade…';
        $('dialog-content').replaceChildren(node('div', 'dialog-loading', `Checking ${movie.title} (${run.index + 1} of ${titles.length})…`));
        prefetch(run.index + 1);
        const result = await options(movie.id);
        if (!live()) return;
        if (result.error) { run.failed++; continue; }
        const current = result.current || movie.fanart_size;
        const larger = (result.candidates || []).filter(candidate => candidate.width * candidate.height > pixels(current));
        if (!larger.length) { run.best++; continue; }
        return show(movie, current, larger);
      }
      if (live()) finish();
    };
    const show = (movie, current, larger) => {
      let selected = larger[0];
      $('dialog-title').textContent = `${movie.title}${movie.year ? ` (${movie.year})` : ''}`;
      const view = node('div', 'upgrade');
      const progress = node('p', 'upgrade-progress', `${run.index + 1} of ${titles.length} · ${larger.length} larger ${larger.length === 1 ? 'image' : 'images'} found`);
      const compare = node('div', 'upgrade-compare');
      const panel = (label, size, image) => {
        const box = node('div', 'upgrade-panel'); const frame = node('div', 'fanart-image');
        if (image) { const img = node('img'); img.src = image; img.alt = label; frame.append(img); } else frame.append(node('span', 'upgrade-none', 'No fanart.jpg'));
        const caption = node('div', 'upgrade-caption'); caption.append(node('strong', '', label), node('small', '', size));
        box.append(frame, caption); return { box, frame, caption };
      };
      const before = panel('Current', current ? sizeLabel(current[0], current[1]) : 'None', movie.has_fanart ? `/api/movies/${encodeURIComponent(movie.id)}/fanart?v=${encodeURIComponent(movie.fanart_version || 'current')}` : '');
      const after = panel('Upgrade', '', '');
      const drawSelected = () => {
        const img = node('img'); img.src = selected.preview; img.alt = `${movie.title} fanart from ${selected.source}`;
        after.frame.replaceChildren(img);
        if (selected.width >= 3840 || selected.height >= 2160) after.frame.append(node('span', 'fanart-badge', '4K'));
        after.caption.replaceChildren(node('strong', '', 'Upgrade'), node('small', '', `${sizeLabel(selected.width, selected.height)} · ${selected.source}`));
        strip.querySelectorAll('button').forEach(button => button.classList.toggle('active', button.dataset.id === selected.id));
      };
      compare.append(before.box, after.box);
      const strip = node('div', 'upgrade-strip');
      for (const candidate of larger.slice(0, 12)) {
        const choice = node('button', 'upgrade-thumb'); choice.type = 'button'; choice.dataset.id = candidate.id;
        choice.setAttribute('aria-label', `${sizeLabel(candidate.width, candidate.height)} from ${candidate.source}`);
        const img = node('img'); img.src = candidate.preview; img.alt = ''; img.loading = 'lazy'; choice.append(img, node('small', '', `${candidate.width}×${candidate.height}`));
        choice.addEventListener('click', () => { selected = candidate; drawSelected(); use.focus(); });
        strip.append(choice);
      }
      const actions = node('div', 'upgrade-actions');
      const skip = node('button', 'button secondary', 'Skip →'); skip.type = 'button';
      const use = node('button', 'button primary', 'Use this and next'); use.type = 'button';
      skip.addEventListener('click', () => { run.skipped++; next(); });
      use.addEventListener('click', async () => {
        use.disabled = skip.disabled = true; use.textContent = 'Saving…';
        try {
          await api(`/api/movies/${encodeURIComponent(movie.id)}/fanart`, { candidate_id: selected.id });
          run.upgraded++; toast(`Fanart saved for ${movie.title} (${sizeLabel(selected.width, selected.height)}).`); refresh(); next();
        } catch (error) { showDialogError(error.message); use.disabled = skip.disabled = false; use.textContent = 'Use this and next'; }
      });
      actions.append(skip, use);
      view.append(progress, compare, strip, actions);
      $('dialog-content').replaceChildren(view);
      drawSelected(); use.focus();
      view.addEventListener('keydown', event => {
        if (event.key === 'ArrowRight' && !skip.disabled) { event.preventDefault(); skip.click(); }
      });
    };
    next();
  }
  function render() {
    const library = state.library;
    if (!library) return;
    const movies = (library.movies || library.items || []).filter(movie => (movie.media_type || 'movie') === state.media);
    const isTV = state.media === 'tv';
    const plural = isTV ? 'shows' : 'movies';
    $('library-eyebrow').textContent = isTV ? 'YOUR TV LIBRARY' : 'YOUR MOVIE LIBRARY';
    $('page-title').textContent = isTV ? 'Every show, complete.' : 'Every movie, complete.';
    $('total-label').textContent = isTV ? 'TV shows in your library' : 'Movies in your library';
    $('filter-all-label').textContent = isTV ? 'All shows' : 'All movies';
    $('title-heading').textContent = isTV ? 'TV SHOW' : 'MOVIE';
    $('search').placeholder = isTV ? 'Find a show…' : 'Find a movie…';
    const query = state.query.toLocaleLowerCase();
    const visible = movies.filter(movie => (state.filter !== 'missing' || missingArt(movie).length > 0) && (!query || `${movie.title} ${movie.year || ''} ${movie.folder || ''}`.toLocaleLowerCase().includes(query)));
    const byTitle = (a, b) => (a.title || '').localeCompare(b.title || '', undefined, { sensitivity: 'base', numeric: true });
    visible.sort(state.sort === 'added' ? (a, b) => (Number(b.added) || 0) - (Number(a.added) || 0) || byTitle(a, b) : byTitle);
    const list = $('movie-list');
    const active = document.activeElement;
    const focusId = active?.closest('tr')?.dataset.id;
    const focusAction = active?.dataset.action;
    const retained = new Set();
    visible.forEach((movie, index) => {
      retained.add(String(movie.id));
      const signature = JSON.stringify([movie, state.pending.has(movie.id)]);
      let record = state.rows.get(String(movie.id));
      if (!record || record.signature !== signature) {
        const row = createRow(movie);
        if (record?.node.isConnected) record.node.replaceWith(row);
        record = { node: row, signature }; state.rows.set(String(movie.id), record);
      }
      if (list.children[index] !== record.node) list.insertBefore(record.node, list.children[index] || null);
    });
    for (const child of [...list.children]) if (!retained.has(child.dataset.id)) child.remove();
    const currentIds = new Set(movies.map(movie => String(movie.id)));
    for (const id of state.rows.keys()) if (!currentIds.has(id)) state.rows.delete(id);
    if (focusId && focusAction && document.activeElement !== active && retained.has(focusId)) {
      state.rows.get(focusId)?.node.querySelector(`[data-action="${focusAction}"]`)?.focus({ preventScroll: true });
    }
    $('empty').hidden = visible.length > 0;
    if (!visible.length) {
      if (query) { $('empty-title').textContent = isTV ? 'No shows found' : 'No movies found'; $('empty-description').textContent = 'Try a different title or clear your search.'; }
      else if (state.filter === 'missing' && movies.length) { $('empty-title').textContent = isTV ? 'Every show is complete' : 'Every movie is complete'; $('empty-description').textContent = isTV ? 'Every show has its NFOs, clear logo, poster, fanart, banner, season posters and episode pictures.' : 'Every movie has its NFO, clear logo, poster and fanart.'; }
      else { $('empty-title').textContent = 'Your library starts here'; $('empty-description').textContent = `Add a ${isTV ? 'show' : 'movie'} folder to ${isTV ? '/Media/TV Shows' : '/Media/Movies'}. Tag will find it automatically.`; }
    }
    $('visible-count').textContent = query || state.filter === 'missing' ? `${visible.length} of ${movies.length} ${plural}` : `${movies.length} ${movies.length === 1 ? (isTV ? 'show' : 'movie') : plural}`;
    const total = movies.length;
    const missing = movies.filter(movie => missingArt(movie).length).length;
    $('count-total').textContent = total; $('count-present').textContent = total - missing; $('count-missing').textContent = missing;
    $('filter-all-count').textContent = total; $('filter-missing-count').textContent = missing;
    $('fetch-missing').disabled = missing === 0 || state.pending.has('all');
    $('upgrade-label').textContent = isTV ? 'Upgrade TV fanart' : 'Upgrade movie fanart';
    $('upgrade-fanart').disabled = total === 0;
    const monitor = library.monitor || {};
    const health = monitor.health || {};
    for (const type of ['movie', 'tv']) setLight(type, (health[type] || {}).state || 'checking', (health[type] || {}).message || 'Checking…');
    $('scan-time').textContent = relativeTime(monitor.last_scan);
    $('version').textContent = library.version ? `· ${library.version}` : '';
    if (monitor.error) { $('error-banner').textContent = monitor.error; $('error-banner').hidden = false; }
  }
  // Green = every watched folder of that type scanned cleanly; red = a folder is missing,
  // unreadable or not set; grey = not scanned yet. The reason is the light's tooltip.
  function setLight(type, lightState, message) {
    const light = document.querySelector(`[data-light="${type}"]`);
    if (!light) return;
    light.className = `light ${lightState}`;
    light.title = message;
    const word = lightState === 'ok' ? 'working' : lightState === 'error' ? 'not working' : 'checking';
    light.setAttribute('aria-label', word);
    const button = light.closest('button');
    button.title = message;
    button.setAttribute('aria-label', `${type === 'tv' ? 'TV Shows' : 'Movies'}, ${word}. ${message}`);
  }
  async function refresh() {
    if (state.loading) return;
    state.loading = true;
    try {
      state.library = await api('/api/library');
      $('error-banner').hidden = true; render();
    } catch (error) {
      $('error-banner').textContent = error.message; $('error-banner').hidden = false;
      for (const type of ['movie', 'tv']) setLight(type, 'error', 'Tag can’t be reached right now.');
      if (!state.library) { $('empty-title').textContent = 'Your library is unavailable'; $('empty-description').textContent = 'Tag will reconnect automatically when its server is reachable.'; }
    } finally { state.loading = false; }
  }
  async function fetchMovie(movie, candidateId) {
    if (state.pending.has(movie.id)) return;
    state.pending.add(movie.id); render();
    try {
      const body = { replace: !!movie.has_logo };
      if (candidateId !== undefined) body.candidate_id = candidateId;
      await api(`/api/movies/${encodeURIComponent(movie.id)}/fetch`, body);
      toast(`Logo fetch queued for ${movie.title}.`);
      if ($('picker').open) $('picker').close();
    } catch (error) {
      if ($('picker').open) showDialogError(error.message); else toast(error.message, true);
    } finally { state.pending.delete(movie.id); await refresh(); }
  }
  function beginDialog(movie, kind) {
    const token = ++state.dialog;
    $('dialog-error').hidden = true;
    $('dialog-eyebrow').textContent = kind === 'logos' ? 'CLEAR LOGO' : movie.media_type === 'tv' ? 'TV SHOW MATCH' : 'MOVIE MATCH';
    $('dialog-title').textContent = kind === 'logos' ? `Choose a logo for ${movie.title}` : `Match ${movie.title}`;
    $('dialog-description').textContent = kind === 'logos' ? 'English logos come first, followed by language-free artwork. The best available option is marked. Replaced logos are kept in your backup history.' : `Choose the ${movie.media_type === 'tv' ? 'show' : 'movie'} this folder belongs to. ${movie.has_logo ? 'The match is remembered. Your current logo stays in place until you choose Replace.' : 'This match is remembered, and Tag will fetch its clear logo.'}`;
    $('dialog-content').replaceChildren(node('div', 'dialog-loading', kind === 'logos' ? 'Finding available logos…' : 'Finding matching titles…'));
    if (!$('picker').open) $('picker').showModal();
    return token;
  }
  function showDialogError(message) { $('dialog-error').textContent = message; $('dialog-error').hidden = false; }
  function language(code) {
    if (!code || code === '00') return 'Language-free';
    try { return new Intl.DisplayNames(['en'], { type: 'language' }).of(code) || code; } catch { return code; }
  }
  async function openLogos(movie) {
    const token = beginDialog(movie, 'logos');
    try {
      const result = await api(`/api/movies/${encodeURIComponent(movie.id)}/candidates`);
      if (token !== state.dialog || !$('picker').open) return;
      const candidates = result.candidates || [];
      if (!candidates.length) {
        $('dialog-content').replaceChildren(node('div', 'dialog-empty', 'No clear logos are available for this title on fanart.tv yet. Your current logo will stay in place.'));
        return;
      }
      const grid = node('div', 'candidate-grid');
      for (const candidate of candidates) {
        let url; try { url = new URL(candidate.url); } catch { continue; }
        if (url.protocol !== 'https:' || url.hostname !== 'assets.fanart.tv') continue;
        const card = node('article', `candidate${candidate.recommended ? ' recommended' : ''}`);
        const preview = node('div', 'candidate-image');
        const img = node('img'); img.src = url.href; img.alt = `${movie.title} · ${language(candidate.lang)}`; img.loading = 'lazy'; preview.append(img); card.append(preview);
        if (candidate.recommended) card.append(node('div', 'recommended-label', 'Recommended'));
        const info = node('div', 'candidate-info'); const details = node('div'); details.append(node('strong', '', language(candidate.lang)));
        const size = candidate.width && candidate.height ? `${candidate.width} × ${candidate.height}` : ['hdmovielogo', 'hdtvlogo'].includes(candidate.kind) ? 'HD logo' : 'Standard logo';
        details.append(node('small', '', `${size} · ${Number(candidate.likes) || 0} likes`));
        const use = node('button', 'button small secondary', 'Use logo'); use.type = 'button';
        use.addEventListener('click', async () => { use.disabled = true; use.textContent = 'Queuing…'; await fetchMovie(movie, candidate.id); use.disabled = false; use.textContent = 'Use logo'; });
        info.append(details, use); card.append(info); grid.append(card);
      }
      $('dialog-content').replaceChildren(grid);
    } catch (error) {
      if (token !== state.dialog || !$('picker').open) return;
      $('dialog-content').replaceChildren(); showDialogError(error.message);
    }
  }
  async function applyMatch(movie, tmdbId, button) {
    if (!/^\d+$/.test(String(tmdbId)) || Number(tmdbId) < 1) { showDialogError(`Enter a valid numeric ${movie.media_type === 'tv' ? 'TVDB show' : 'TMDB movie'} ID.`); return; }
    if (button) button.disabled = true;
    try {
      await api(`/api/movies/${encodeURIComponent(movie.id)}/match`, { [movie.media_type === 'tv' ? 'tvdb_id' : 'tmdb_id']: Number(tmdbId) });
      $('picker').close(); toast(`Match saved for ${movie.title}.`); await refresh();
    } catch (error) { showDialogError(error.message); } finally { if (button) button.disabled = false; }
  }
  function manualMatch(movie) {
    const form = node('form', 'manual-match');
    const isTV = movie.media_type === 'tv';
    const idLabel = isTV ? 'TVDB show ID' : 'TMDB movie ID';
    const label = node('label', '', 'Have the exact title?'); label.htmlFor = 'tmdb-id';
    const fields = node('div'); const input = node('input'); input.id = 'tmdb-id'; input.inputMode = 'numeric'; input.pattern = '[0-9]+'; input.required = true; input.placeholder = idLabel; input.autocomplete = 'off'; input.setAttribute('aria-label', idLabel);
    const submit = node('button', 'button secondary', 'Save match'); submit.type = 'submit';
    fields.append(input, submit);
    const hint = node('p', '', isTV ? 'Find the series ID on its page at ' : 'The ID is the number in the movie’s page address on ');
    const link = node('a', '', isTV ? 'TheTVDB' : 'The Movie Database'); link.href = isTV ? 'https://thetvdb.com/' : 'https://www.themoviedb.org/search/movie?query=' + encodeURIComponent(movie.title); link.target = '_blank'; link.rel = 'noreferrer'; hint.append(link, document.createTextNode('.'));
    form.append(label, fields, hint); form.addEventListener('submit', event => { event.preventDefault(); applyMatch(movie, input.value.trim(), submit); }); return form;
  }
  async function openMatches(movie) {
    const token = beginDialog(movie, 'matches');
    let matches = [], errorMessage = '';
    try { const result = await api(`/api/movies/${encodeURIComponent(movie.id)}/matches`); matches = result.matches || []; }
    catch (error) { errorMessage = error.message; }
    if (token !== state.dialog || !$('picker').open) return;
    const content = node('div');
    if (matches.length) {
      const list = node('div', 'match-list');
      for (const match of matches) {
        const item = node('div', 'match-choice'); const detail = node('div'); detail.append(node('strong', '', match.title || 'Untitled movie'), node('small', '', match.year ? String(match.year) : 'Release year unknown'));
        const select = node('button', 'button small secondary', 'Select'); select.type = 'button'; select.addEventListener('click', () => applyMatch(movie, movie.media_type === 'tv' ? match.tvdb_id : match.tmdb_id, select)); item.append(detail, select); list.append(item);
      }
      content.append(list);
    } else content.append(node('div', 'dialog-empty', errorMessage || `No matching titles were found. You can use an exact ${movie.media_type === 'tv' ? 'TVDB' : 'TMDB'} ID below.`));
    content.append(manualMatch(movie)); $('dialog-content').replaceChildren(content);
  }
  document.querySelectorAll('[data-media]').forEach(button => button.addEventListener('click', () => {
    state.media = button.dataset.media;
    document.querySelectorAll('[data-media]').forEach(tab => { const selected = tab === button; tab.classList.toggle('active', selected); tab.setAttribute('aria-pressed', String(selected)); });
    render();
  }));
  $('search').addEventListener('input', event => { state.query = event.target.value.trim(); render(); });
  const showSort = () => document.querySelectorAll('[data-sort]').forEach(button => { const selected = button.dataset.sort === state.sort; button.classList.toggle('active', selected); button.setAttribute('aria-pressed', String(selected)); });
  document.querySelectorAll('[data-sort]').forEach(button => button.addEventListener('click', () => { state.sort = button.dataset.sort; localStorage.setItem('tag-sort', state.sort); showSort(); render(); }));
  showSort();
  $('open-settings').addEventListener('click', openSettings);
  document.querySelectorAll('[data-filter]').forEach(button => button.addEventListener('click', () => {
    state.filter = button.dataset.filter;
    document.querySelectorAll('[data-filter]').forEach(filter => { const selected = filter === button; filter.classList.toggle('active', selected); filter.setAttribute('aria-pressed', String(selected)); });
    render();
  }));
  $('scan').addEventListener('click', async () => {
    const button = $('scan'); button.disabled = true; button.classList.add('spinning');
    try { await api('/api/scan', {}); await refresh(); toast('Movie and TV folders rescanned.'); }
    catch (error) { toast(error.message, true); }
    finally { button.disabled = false; button.classList.remove('spinning'); }
  });
  $('fetch-missing').addEventListener('click', async () => {
    state.pending.add('all'); render();
    try {
      const result = await api('/api/fill-missing', { media_type: state.media });
      const titles = Number(result.titles) || 0;
      toast(titles ? `Getting missing items for ${titles} ${titles === 1 ? 'title' : 'titles'} now. Tag keeps working in the background.` : 'Nothing to get right now. Titles may still be arriving or need a match.');
      await refresh();
    }
    catch (error) { toast(error.message, true); }
    finally { state.pending.delete('all'); render(); }
  });
  $('upgrade-fanart').addEventListener('click', startUpgrade);
  $('dialog-close').addEventListener('click', () => $('picker').close());
  $('picker').addEventListener('close', () => { state.dialog++; });
  $('picker').addEventListener('click', event => {
    if (event.target !== $('picker')) return;
    const rect = $('picker').getBoundingClientRect();
    if (event.clientX < rect.left || event.clientX > rect.right || event.clientY < rect.top || event.clientY > rect.bottom) $('picker').close();
  });
  document.addEventListener('keydown', event => {
    if (event.key === '/' && !$('picker').open && !['INPUT', 'TEXTAREA'].includes(document.activeElement?.tagName)) { event.preventDefault(); $('search').focus(); }
  });
  document.addEventListener('visibilitychange', () => { if (!document.hidden) refresh(); });
  refresh(); setInterval(() => { if (!document.hidden) refresh(); }, 5000);
})();
