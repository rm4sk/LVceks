(() => {
  'use strict';

  const I18N = window.LVCEKS_I18N;
  const OCR = window.LVCEKS_OCR;

  const main = document.getElementById('main');
  const topActions = document.getElementById('top-actions');
  const toastEl = document.getElementById('toast');
  const settingsModalEl = document.getElementById('settings-modal');
  const brandLinkEl = document.getElementById('brand-link');

  const state = {
    receipts: [],
    owners: [{ id: 'me', name: '' }],
    jobs: [],
    notifiedJobs: new Set(),
    filterStore: '',
    filterOwner: '',
    route: null,
    loading: true,
    editor: null,
    editorKey: '',
    pendingImport: null,
    uploading: {},
    toastTimer: null,
    saving: false,
    signature: '',
    pollTimer: null,
    fastPollTimer: null,
    remoteNotice: false,
    exportMenuOpen: false,
    settingsOpen: false,
    lang: I18N.detectDefaultLang(),
    nameMode: window.localStorage.getItem('lvceks_name_mode') === 'original' ? 'original' : 'alias',
    ocrMode: window.localStorage.getItem('lvceks_ocr_mode') === 'server' ? 'server' : 'browser',
  };

  // -----------------------------------------------------------------------
  // i18n & formatting helpers
  // -----------------------------------------------------------------------

  function t(key, vars) {
    return I18N.t(state.lang, key, vars);
  }

  function pluralReceipts(n) {
    return I18N.pluralReceipts(state.lang, n);
  }

  function pluralItems(n) {
    return I18N.pluralItems(state.lang, n);
  }

  function moneyFmt() {
    return new Intl.NumberFormat(I18N.localeOf(state.lang), {
      minimumFractionDigits: 2,
      maximumFractionDigits: 2,
    });
  }

  function intFmt() {
    return new Intl.NumberFormat(I18N.localeOf(state.lang));
  }

  function esc(value) {
    return String(value ?? '').replace(/[&<>"']/g, (ch) => (
      { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[ch]
    ));
  }

  function formatMoney(value) {
    const n = Number(value);
    return moneyFmt().format(Number.isFinite(n) ? n : 0);
  }

  function formatInt(value) {
    const n = Math.round(Number(value) || 0);
    return intFmt().format(n);
  }

  function formatPriceInput(value) {
    const n = Number(value);
    const fixed = (Number.isFinite(n) ? n : 0).toFixed(2);
    return state.lang === 'en' ? fixed : fixed.replace('.', ',');
  }

  function formatDate(iso) {
    const raw = String(iso || '').slice(0, 10);
    const parts = raw.split('-');
    if (parts.length === 3 && parts[0].length === 4) {
      return `${parts[2]}.${parts[1]}.${parts[0]}`;
    }
    return raw || '—';
  }

  function todayIso() {
    const d = new Date();
    const pad = (n) => String(n).padStart(2, '0');
    return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}`;
  }

  // -----------------------------------------------------------------------
  // owners (dynamic, default single user "me")
  // -----------------------------------------------------------------------

  function hasMultipleOwners() {
    return state.owners.length > 1;
  }

  function normalizeOwnerId(value) {
    const id = String(value || 'me');
    if (state.owners.some((o) => o.id === id)) return id;
    return 'me';
  }

  function ownerIndex(ownerId) {
    const idx = state.owners.findIndex((o) => o.id === ownerId);
    return idx >= 0 ? idx : 0;
  }

  function ownerColorClass(ownerId) {
    return `owner-color-${ownerIndex(ownerId) % 5}`;
  }

  function ownerDisplayName(ownerId) {
    const found = state.owners.find((o) => o.id === ownerId);
    if (found && found.name) return found.name;
    if (ownerId === 'me' || !found) return t('defaultMe');
    return found.id;
  }

  function ownerBadge(ownerId) {
    const id = normalizeOwnerId(ownerId);
    return `<span class="owner-badge ${ownerColorClass(id)}">${esc(ownerDisplayName(id))}</span>`;
  }

  // -----------------------------------------------------------------------
  // item display (alias vs original, localized)
  // -----------------------------------------------------------------------

  function itemAlias(item) {
    if (item && item.aliases && item.aliases[state.lang]) {
      return item.aliases[state.lang];
    }
    return item?.short || item?.name || '';
  }

  function itemPrimaryLabel(item) {
    return state.nameMode === 'original' ? (item?.name || '') : itemAlias(item);
  }

  function itemTooltipLabel(item) {
    return state.nameMode === 'original' ? itemAlias(item) : (item?.name || '');
  }

  function receiptGoodsPrimary(receipt) {
    const sep = state.nameMode === 'original' ? ', ' : ' ';
    return (receipt.items || []).map((item) => itemPrimaryLabel(item)).join(sep);
  }

  function receiptGoodsTooltip(receipt) {
    const sep = state.nameMode === 'original' ? ' ' : ', ';
    return (receipt.items || []).map((item) => itemTooltipLabel(item)).join(sep);
  }

  function receiptWeight(receipt) {
    if (Number.isFinite(Number(receipt.totalWeight))) return Number(receipt.totalWeight);
    return (receipt.items || []).reduce((sum, item) => sum + (Number(item.weight) || 0), 0);
  }

  function receiptTotal(receipt) {
    if (Number.isFinite(Number(receipt.total))) return Number(receipt.total);
    return (receipt.items || []).reduce((sum, item) => sum + (Number(item.price) || 0), 0);
  }

  function findReceipt(id) {
    return state.receipts.find((receipt) => receipt.id === id) || null;
  }

  function visibleReceipts() {
    let list = [...state.receipts];
    list.sort((a, b) => {
      const ka = `${a.date || ''}|${a.createdAt || ''}|${a.id || ''}`;
      const kb = `${b.date || ''}|${b.createdAt || ''}|${b.id || ''}`;
      return kb.localeCompare(ka);
    });
    if (state.filterStore) {
      list = list.filter((receipt) => receipt.store === state.filterStore);
    }
    if (state.filterOwner && hasMultipleOwners()) {
      list = list.filter((receipt) => normalizeOwnerId(receipt.owner) === state.filterOwner);
    }
    return list;
  }

  function storeNames() {
    return [...new Set(state.receipts.map((receipt) => receipt.store).filter(Boolean))]
      .sort((a, b) => a.localeCompare(b, I18N.localeOf(state.lang)));
  }

  function totalsOf(receipts) {
    return receipts.reduce((acc, receipt) => {
      acc.count += 1;
      acc.items += (receipt.items || []).length;
      acc.weight += receiptWeight(receipt);
      acc.price = Math.round((acc.price + receiptTotal(receipt)) * 100) / 100;
      return acc;
    }, { count: 0, items: 0, weight: 0, price: 0 });
  }

  function totalsByOwner(receipts) {
    const result = {};
    for (const owner of state.owners) {
      result[owner.id] = { count: 0, price: 0 };
    }
    for (const receipt of receipts) {
      const id = normalizeOwnerId(receipt.owner);
      if (!result[id]) result[id] = { count: 0, price: 0 };
      result[id].count += 1;
      result[id].price = Math.round((result[id].price + receiptTotal(receipt)) * 100) / 100;
    }
    return result;
  }

  function setPageTitle(text) {
    document.documentElement.lang = state.lang;
    document.title = text ? `${text} — ${t('appName')}` : t('appName');
    if (brandLinkEl) brandLinkEl.setAttribute('aria-label', t('brandAria'));
  }

  function showToast(message, isError = false) {
    if (!toastEl) return;
    toastEl.textContent = message;
    toastEl.hidden = false;
    toastEl.classList.toggle('is-error', Boolean(isError));
    if (state.toastTimer) clearTimeout(state.toastTimer);
    state.toastTimer = setTimeout(() => {
      toastEl.hidden = true;
    }, 2800);
  }

  async function readError(response) {
    let message = `HTTP ${response.status}`;
    try {
      const data = await response.json();
      if (data && data.error) message = data.error;
    } catch (_) {
      /* ignore */
    }
    return message;
  }

  function stateSignature(owners, receipts, jobs) {
    return JSON.stringify({ owners: owners || [], receipts: receipts || [], jobs: jobs || [] });
  }

  function syncJobPolling() {
    const hasActive = (state.jobs || []).some(
      (j) => j.status === 'queued' || j.status === 'processing'
    );
    if (hasActive && !state.fastPollTimer) {
      state.fastPollTimer = setInterval(refreshState, 3500);
    } else if (!hasActive && state.fastPollTimer) {
      clearInterval(state.fastPollTimer);
      state.fastPollTimer = null;
    }
  }

  function notifyCompletedJobs(jobs) {
    for (const job of jobs || []) {
      if (job.status === 'done' && !state.notifiedJobs.has(job.id)) {
        state.notifiedJobs.add(job.id);
        showToast(t('autoSavedToast', {
          store: job.store || '—',
          price: formatMoney(job.total || 0),
        }));
      }
    }
  }

  function editorIsDirty() {
    return Boolean(state.editor && state.editor.dirty);
  }

  function newEditorId() {
    if (window.crypto?.getRandomValues) {
      const bytes = window.crypto.getRandomValues(new Uint8Array(8));
      return `r_${Array.from(bytes, (b) => b.toString(16).padStart(2, '0')).join('')}`;
    }
    return `r_${Date.now().toString(16)}${Math.random().toString(16).slice(2, 10)}`;
  }

  function setLang(lang) {
    const next = I18N.normalizeLang(lang);
    if (state.lang === next) return;
    state.lang = next;
    window.localStorage.setItem('lvceks_lang', next);
    render();
    if (state.settingsOpen) renderSettingsModal();
  }

  function setNameMode(mode) {
    const next = mode === 'original' ? 'original' : 'alias';
    if (state.nameMode === next) return;
    state.nameMode = next;
    window.localStorage.setItem('lvceks_name_mode', next);
    render();
    if (state.settingsOpen) renderSettingsModal();
  }

  function setOcrMode(mode) {
    const next = mode === 'server' ? 'server' : 'browser';
    if (state.ocrMode === next) return;
    state.ocrMode = next;
    window.localStorage.setItem('lvceks_ocr_mode', next);
    render();
    if (state.settingsOpen) renderSettingsModal();
  }

  async function refreshState() {
    if (state.loading || state.saving || document.hidden) return;
    try {
      const response = await fetch('/api/state', { cache: 'no-store' });
      if (!response.ok) return;
      const data = await response.json();
      const incomingReceipts = Array.isArray(data.receipts) ? data.receipts : [];
      const incomingOwners = Array.isArray(data.owners) && data.owners.length
        ? data.owners
        : [{ id: 'me', name: '' }];
      const incomingJobs = Array.isArray(data.jobs) ? data.jobs : [];
      const signature = stateSignature(incomingOwners, incomingReceipts, incomingJobs);
      if (signature === state.signature) {
        syncJobPolling();
        return;
      }

      const route = parseRoute();
      if (route.name === 'new' || route.name === 'edit') {
        state.jobs = incomingJobs;
        syncJobPolling();
        state.remoteNotice = true;
        if (route.name === 'edit' && state.editor) {
          const remote = incomingReceipts.find((receipt) => receipt.id === route.id);
          if (remote && remote.updatedAt !== state.editor.baseUpdatedAt) {
            state.editor.conflict = true;
            setImportStatus(t('remoteConflict'), true);
          }
        }
        return;
      }

      state.remoteNotice = false;
      state.owners = incomingOwners;
      state.receipts = incomingReceipts;
      state.jobs = incomingJobs;
      state.signature = signature;
      syncJobPolling();
      notifyCompletedJobs(incomingJobs);
      render();
      if (state.settingsOpen) renderSettingsModal();
    } catch (_) {
      /* next poll retries */
    }
  }

  // -----------------------------------------------------------------------
  // TSV editing
  // -----------------------------------------------------------------------

  function parseWeight(raw) {
    let s = String(raw ?? '').toLowerCase().replace(/\u00a0/g, ' ').replace(/\s+/g, '');
    if (!s) return NaN;
    let multiplier = 1;
    if (/(кг|kg)\.?$/.test(s)) {
      multiplier = 1000;
      s = s.replace(/(кг|kg)\.?$/, '');
    } else if (/(г|g)\.?$/.test(s)) {
      s = s.replace(/(г|g)\.?$/, '');
    }
    s = s.replace(',', '.');
    if (!/^-?\d+(\.\d+)?$/.test(s)) return NaN;
    return parseFloat(s) * multiplier;
  }

  function parsePrice(raw) {
    let s = String(raw ?? '').toLowerCase().replace(/\u00a0/g, '').replace(/\s+/g, '');
    s = s.replace(/€/g, '').replace(/eur/g, '').replace(',', '.');
    if (!/^-?\d+(\.\d+)?$/.test(s)) return NaN;
    return parseFloat(s);
  }

  function splitColumns(line) {
    if (line.includes('\t')) return line.split('\t');
    if (line.includes(';')) return line.split(';');
    if (line.includes('|')) return line.split('|');
    const spaced = line.trim().split(/\s{2,}/);
    if (spaced.length >= 3) return spaced;
    const tail = line.trim().match(/^(.*?)\s+(-?\d+(?:[.,]\d+)?)\s+(-?\d+(?:[.,]\d+)?)$/);
    if (tail) return [tail[1], tail[2], tail[3]];
    return [line];
  }

  function parseTsv(text) {
    const items = [];
    const errors = [];
    const lines = String(text || '').replace(/\r\n?/g, '\n').split('\n');
    let firstContent = true;

    for (let i = 0; i < lines.length; i += 1) {
      const line = lines[i];
      if (!line.trim()) continue;

      if (firstContent) {
        firstContent = false;
        const low = line.toLowerCase();
        const looksLikeHeader =
          (low.includes('товар') || low.includes('название') || low.includes('name') || low.includes('item') || low.includes('prece')) &&
          (low.includes('вес') || low.includes('weight') || low.includes('svars')) &&
          (low.includes('цена') || low.includes('price') || low.includes('cena'));
        if (looksLikeHeader) continue;
      }

      if (items.length >= 500) {
        errors.push(t('errTooManyItems'));
        break;
      }

      const parts = splitColumns(line).map((part) => part.trim());
      if (parts.length < 3 || parts.slice(-2).some((part) => !part)) {
        errors.push(t('errNeed3Cols', { line: i + 1 }));
        continue;
      }

      const name = parts.slice(0, -2).join(' ').replace(/\s+/g, ' ').trim();
      const weightRaw = parts[parts.length - 2].trim();
      const priceRaw = parts[parts.length - 1].trim();

      if (!name) {
        errors.push(t('errEmptyName', { line: i + 1 }));
        continue;
      }

      const weight = parseWeight(weightRaw);
      if (!Number.isFinite(weight) || weight < 0) {
        errors.push(t('errBadWeight', { line: i + 1, val: weightRaw }));
        continue;
      }

      const price = parsePrice(priceRaw);
      if (!Number.isFinite(price) || price < 0) {
        errors.push(t('errBadPrice', { line: i + 1, val: priceRaw }));
        continue;
      }

      items.push({
        name,
        weight: Math.round(weight),
        price: Math.round(price * 100) / 100,
      });
    }

    return { items, errors };
  }

  function buildTsvFromItems(items) {
    return (items || []).map((item) => [
      item.name,
      Math.round(Number(item.weight) || 0),
      formatPriceInput(item.price),
    ].join('\t')).join('\n');
  }

  // -----------------------------------------------------------------------
  // routing
  // -----------------------------------------------------------------------

  function decodeId(value) {
    try {
      return decodeURIComponent(value);
    } catch (_) {
      return value;
    }
  }

  function parseRoute() {
    const raw = location.hash.replace(/^#\/?/, '');
    const parts = raw.split('/').filter(Boolean);
    if (parts[0] === 'receipt' && parts[1]) {
      return { name: 'detail', id: decodeId(parts[1]), key: `detail:${parts[1]}` };
    }
    if (parts[0] === 'new') {
      return { name: 'new', key: 'new' };
    }
    if (parts[0] === 'edit' && parts[1]) {
      return { name: 'edit', id: decodeId(parts[1]), key: `edit:${parts[1]}` };
    }
    return { name: 'list', key: 'list' };
  }

  function openReceipt(id) {
    location.hash = `#/receipt/${encodeURIComponent(id)}`;
  }

  function render() {
    if (state.loading) return;
    state.exportMenuOpen = false;
    const route = parseRoute();
    const routeChanged = !state.route || state.route.key !== route.key;
    state.route = route;

    if (routeChanged) window.scrollTo(0, 0);

    if (route.name !== 'new' && route.name !== 'edit') {
      state.editor = null;
      state.editorKey = '';
    }

    if (state.filterStore && !state.receipts.some((receipt) => receipt.store === state.filterStore)) {
      state.filterStore = '';
    }
    if (state.filterOwner && !state.owners.some((o) => o.id === state.filterOwner)) {
      state.filterOwner = '';
    }

    renderTopbar(route);

    if (route.name === 'list') {
      renderList();
    } else if (route.name === 'detail') {
      renderDetail(route.id);
    } else if (route.name === 'new' || route.name === 'edit') {
      renderEditor(route);
    } else {
      renderList();
    }
  }

  // -----------------------------------------------------------------------
  // top bar
  // -----------------------------------------------------------------------

  function langSwitcherHtml() {
    return `
      <div class="lang-switch" role="group" aria-label="${esc(t('settingLang'))}">
        ${I18N.LANGS.map((code) => `
          <button type="button" class="lang-btn${state.lang === code ? ' is-active' : ''}" data-lang="${code}">${code.toUpperCase()}</button>
        `).join('')}
      </div>
    `;
  }

  function exportDropdownHtml(disabled) {
    return `
      <div class="dropdown" id="export-dropdown">
        <button type="button" class="btn" data-action="toggle-export" aria-haspopup="menu" aria-expanded="${state.exportMenuOpen ? 'true' : 'false'}" ${disabled ? 'disabled' : ''}>${esc(t('exportBtn'))} ▾</button>
        <div class="dropdown-menu" id="export-menu" role="menu" ${state.exportMenuOpen ? '' : 'hidden'}>
          <button type="button" class="dropdown-item" role="menuitem" data-action="export-xlsx">${esc(t('exportExcel'))}</button>
          <button type="button" class="dropdown-item" role="menuitem" data-action="export-csv">${esc(t('exportCsv'))}</button>
          <button type="button" class="dropdown-item" role="menuitem" data-action="export-json">${esc(t('exportJson'))}</button>
        </div>
      </div>
    `;
  }

  function settingsButtonHtml() {
    return `<button type="button" class="btn" data-action="open-settings">${esc(t('settings'))}</button>`;
  }

  function renderTopbar(route) {
    let html = '';
    if (route.name === 'detail') {
      const receipt = findReceipt(route.id);
      if (receipt) {
        html = `
          ${langSwitcherHtml()}
          ${settingsButtonHtml()}
          ${exportDropdownHtml(false)}
          <button type="button" class="btn btn-danger" data-action="delete">${esc(t('delete'))}</button>
          <button type="button" class="btn btn-primary" data-action="edit">${esc(t('edit'))}</button>
        `;
      } else {
        html = `
          ${langSwitcherHtml()}
          ${settingsButtonHtml()}
          <button type="button" class="btn" data-action="new">${esc(t('addReceipt'))}</button>
        `;
      }
    } else if (route.name === 'edit') {
      const receipt = findReceipt(route.id);
      if (receipt) {
        html = `
          ${langSwitcherHtml()}
          ${settingsButtonHtml()}
          <button type="button" class="btn" data-action="cancel">${esc(t('cancel'))}</button>
          <button type="button" class="btn btn-primary" data-action="save">${esc(t('save'))}</button>
        `;
      } else {
        html = `
          ${langSwitcherHtml()}
          ${settingsButtonHtml()}
          <button type="button" class="btn" data-action="new">${esc(t('addReceipt'))}</button>
        `;
      }
    } else if (route.name === 'new') {
      html = `
        ${langSwitcherHtml()}
        ${settingsButtonHtml()}
        <button type="button" class="btn" data-action="cancel">${esc(t('cancel'))}</button>
        <button type="button" class="btn btn-primary" data-action="save">${esc(t('save'))}</button>
      `;
    } else {
      const hasReceipts = state.receipts.length > 0;
      const visible = visibleReceipts();
      html = `
        ${langSwitcherHtml()}
        ${settingsButtonHtml()}
        ${exportDropdownHtml(!hasReceipts || !visible.length)}
        <button type="button" class="btn btn-primary" data-action="new">${esc(t('addManual'))}</button>
      `;
    }
    topActions.innerHTML = html;
  }

  // -----------------------------------------------------------------------
  // file recognition (Browser OCR vs Server OCR)
  // -----------------------------------------------------------------------

  function fileKind(file) {
    if (file.type === 'application/pdf' || /\.pdf$/i.test(file.name)) return 'pdf';
    if ((file.type && file.type.startsWith('image/')) || /\.(jpe?g|png|webp|gif|bmp|heic|heif)$/i.test(file.name)) return 'photo';
    return null;
  }

  function formatOcrProgress(stage, pct, page, totalPages) {
    if (stage === 'engine') return t('ocrLoadingEngine');
    if (stage === 'lang') return t('ocrLoadingLang');
    if (stage === 'preparing') return t('ocrPreparing');
    if (stage === 'parsing') return t('ocrParsing');
    if (totalPages && totalPages > 1) {
      return t('ocrPageProgress', { page, total: totalPages, pct: pct || 0 });
    }
    return t('ocrRunning', { pct: pct || 0 });
  }

  async function importFileViaActiveMode(file, kind, onStatus) {
    if (state.ocrMode === 'browser' && OCR) {
      if (kind === 'photo') {
        onStatus(t('ocrPreparing'));
        return OCR.recognizePhoto(file, (stage, pct) => {
          onStatus(formatOcrProgress(stage, pct));
        });
      }
      onStatus(t('readingPdf'));
      return OCR.recognizePdf(file, (stage, pct, page, total) => {
        onStatus(formatOcrProgress(stage, pct, page, total));
      });
    }

    // Server mode
    onStatus(kind === 'pdf' ? t('readingPdf') : t('readingPhotoServer'));
    const response = await fetch(kind === 'pdf' ? '/api/import/pdf' : '/api/import/photo', {
      method: 'POST',
      headers: {
        'Content-Type': file.type || 'application/octet-stream',
        'X-File-Name': encodeURIComponent(file.name || ''),
      },
      body: file,
    });
    const data = await response.json().catch(() => ({}));
    if (!response.ok) throw new Error(data.error || `HTTP ${response.status}`);
    return data;
  }

  // -----------------------------------------------------------------------
  // list
  // -----------------------------------------------------------------------

  function gridIcon() {
    return `<svg viewBox="0 0 24 24" width="16" height="16" fill="none" aria-hidden="true">
      <rect x="3.5" y="3.5" width="17" height="17" rx="1.5" stroke="currentColor" stroke-width="1.7"/>
      <path d="M3.5 9.5h17M9.5 3.5v17" stroke="currentColor" stroke-width="1.7"/>
    </svg>`;
  }

  function nameModeToggleHtml() {
    return `
      <div class="seg-control is-compact" role="group" aria-label="${esc(t('settingNames'))}">
        <button type="button" class="seg-btn${state.nameMode === 'alias' ? ' is-active' : ''}" data-name-mode="alias">${esc(t('namesAlias'))}</button>
        <button type="button" class="seg-btn${state.nameMode === 'original' ? ' is-active' : ''}" data-name-mode="original">${esc(t('namesOriginal'))}</button>
      </div>
    `;
  }

  function uploadTile(owner) {
    const multi = hasMultipleOwners();
    const title = multi ? ownerDisplayName(owner.id) : t('uploadTitle');
    const colorCls = ownerColorClass(owner.id);
    return `
      <div class="upload-tile ${colorCls}" id="upload-${esc(owner.id)}" data-owner="${esc(owner.id)}" role="button" tabindex="0"
           aria-label="${esc(title)}">
        <div class="upload-tile-head">
          <span class="upload-tile-title">${esc(title)}</span>
        </div>
        <div class="upload-tile-sub">${esc(t('uploadFormats'))}</div>
        <div class="upload-tile-action">${esc(t('chooseFile'))}</div>
        <div class="upload-tile-status" hidden></div>
      </div>
    `;
  }

  function uploadPanelHtml() {
    const ocrBadgeText = state.ocrMode === 'browser' ? t('ocrModeBadgeBrowser') : t('ocrModeBadgeServer');
    const inputs = state.owners
      .map((o) => `<input type="file" id="file-${esc(o.id)}" accept="image/*,application/pdf" hidden>`)
      .join('');
    return `
      <section class="upload-panel" aria-label="${esc(t('uploadTitle'))}">
        <div class="upload-head">
          <div class="upload-head-left">
            <div class="upload-title">${esc(t('uploadTitle'))}</div>
            <div class="upload-sub">${esc(t('uploadSub'))}</div>
          </div>
          <button type="button" class="ocr-pill" data-action="open-settings">${esc(ocrBadgeText)}</button>
        </div>
        <div class="upload-grid">${state.owners.map(uploadTile).join('')}</div>
        ${inputs}
      </section>
    `;
  }

  function setUploadStatus(ownerId, message, isError = false) {
    const tile = document.getElementById(`upload-${ownerId}`);
    if (!tile) return;
    const status = tile.querySelector('.upload-tile-status');
    if (status) {
      status.textContent = message;
      status.hidden = !message;
      status.classList.toggle('is-error', Boolean(isError));
    }
    const action = tile.querySelector('.upload-tile-action');
    if (action) action.textContent = state.uploading[ownerId] ? t('reading') : t('chooseFile');
    tile.classList.toggle('is-busy', Boolean(state.uploading[ownerId]));
  }

  function bindUploadPanel() {
    for (const owner of state.owners) {
      const ownerId = owner.id;
      const tile = document.getElementById(`upload-${ownerId}`);
      const input = document.getElementById(`file-${ownerId}`);
      if (!tile || !input) continue;

      tile.addEventListener('click', () => {
        if (state.uploading[ownerId]) return;
        input.click();
      });

      tile.addEventListener('keydown', (event) => {
        if (event.target !== tile) return;
        if (event.key === 'Enter' || event.key === ' ') {
          event.preventDefault();
          if (!state.uploading[ownerId]) input.click();
        }
      });

      input.addEventListener('change', () => {
        const file = input.files?.[0];
        input.value = '';
        if (file) uploadFromList(ownerId, file);
      });

      tile.addEventListener('dragover', (event) => {
        event.preventDefault();
        if (!state.uploading[ownerId]) tile.classList.add('is-dragover');
      });

      tile.addEventListener('dragleave', (event) => {
        if (!tile.contains(event.relatedTarget)) tile.classList.remove('is-dragover');
      });

      tile.addEventListener('drop', (event) => {
        event.preventDefault();
        tile.classList.remove('is-dragover');
        if (state.uploading[ownerId]) return;
        const file = event.dataTransfer?.files?.[0];
        if (file) uploadFromList(ownerId, file);
      });
    }
  }

  function jobsStripHtml() {
    const visible = (state.jobs || []).filter(
      (j) => j.status === 'queued' || j.status === 'processing' || j.status === 'error'
    );
    if (!visible.length) return '';
    const rows = visible.map((job) => {
      if (job.status === 'error') {
        return `
          <div class="job-row is-error">
            <span class="job-text">${esc(t('jobError', { name: job.filename || 'photo', error: job.error || '' }))}</span>
            <button type="button" class="btn btn-small" data-dismiss-job="${esc(job.id)}">${esc(t('dismissJob'))}</button>
          </div>
        `;
      }
      const key = job.status === 'processing' ? 'jobProcessing' : 'jobQueued';
      return `
        <div class="job-row">
          <span class="job-text">${esc(t(key, { name: job.filename || 'photo' }))}</span>
        </div>
      `;
    }).join('');
    return `<div class="jobs-strip">${rows}</div>`;
  }

  async function dismissJob(jobId) {
    try {
      await fetch(`/api/jobs/${encodeURIComponent(jobId)}`, { method: 'DELETE' });
    } catch (_) {
      /* ignore */
    }
    state.jobs = (state.jobs || []).filter((j) => j.id !== jobId);
    state.signature = stateSignature(state.owners, state.receipts, state.jobs);
    render();
  }

  async function uploadFromList(ownerId, file) {
    const target = normalizeOwnerId(ownerId);
    if (state.uploading[target]) return;

    const kind = fileKind(file);
    if (!kind) {
      setUploadStatus(target, t('unsupportedFile'), true);
      return;
    }
    if (file.size > 40 * 1024 * 1024) {
      setUploadStatus(target, t('fileTooLarge'), true);
      return;
    }

    state.uploading[target] = true;
    setUploadStatus(target, t('reading'));

    try {
      // Server mode: queue immediately in background on the miniPC and auto-save
      // so the user does not have to keep the browser tab open.
      if (state.ocrMode === 'server') {
        const response = await fetch('/api/import/queue', {
          method: 'POST',
          headers: {
            'Content-Type': file.type || 'application/octet-stream',
            'X-File-Name': encodeURIComponent(file.name || ''),
            'X-Owner-Id': encodeURIComponent(target),
            'X-File-Kind': kind,
          },
          body: file,
        });
        const payload = await response.json().catch(() => ({}));
        if (!response.ok) throw new Error(payload.error || `HTTP ${response.status}`);
        if (payload.job) {
          state.jobs = [payload.job, ...(state.jobs || []).filter((j) => j.id !== payload.job.id)];
          state.signature = stateSignature(state.owners, state.receipts, state.jobs);
          syncJobPolling();
        }
        showToast(t('queuedToast'));
        render();
        return;
      }

      // Browser mode: recognize locally then auto-save immediately too.
      const data = await importFileViaActiveMode(file, kind, (msg) => {
        setUploadStatus(target, msg);
      });
      if (!Array.isArray(data.items) || !data.items.length) throw new Error(t('noItemsFound'));

      const savePayload = {
        store: data.store || 'Lidl',
        date: data.date || todayIso(),
        owner: target,
        source: data.source || kind,
        items: data.items,
      };
      if (Array.isArray(data.warnings) && data.warnings.length) {
        savePayload.warnings = data.warnings;
      }
      const saveResp = await fetch('/api/receipts', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(savePayload),
      });
      const savedData = await saveResp.json().catch(() => ({}));
      if (!saveResp.ok) throw new Error(savedData.error || `HTTP ${saveResp.status}`);
      if (savedData.receipt) {
        state.receipts = [savedData.receipt, ...state.receipts.filter((r) => r.id !== savedData.receipt.id)];
        state.signature = stateSignature(state.owners, state.receipts, state.jobs);
        showToast(t('autoSavedToast', {
          store: savedData.receipt.store,
          price: formatMoney(receiptTotal(savedData.receipt)),
        }));
      }
      render();
    } catch (error) {
      setUploadStatus(target, `${t('failedPrefix')}${error.message}`, true);
      showToast(`${t('failedPrefix')}${error.message}`, true);
    } finally {
      state.uploading[target] = false;
      const tile = document.getElementById(`upload-${target}`);
      if (tile) {
        tile.classList.remove('is-busy');
        const action = tile.querySelector('.upload-tile-action');
        if (action) action.textContent = t('chooseFile');
      }
    }
  }

  function renderList() {
    if (!state.receipts.length) {
      renderEmptyList();
      return;
    }

    const multiOwners = hasMultipleOwners();
    const stores = storeNames();
    if (state.filterStore && !stores.includes(state.filterStore)) state.filterStore = '';

    const visible = visibleReceipts();
    const stats = totalsOf(visible);
    const allStats = totalsOf(state.receipts);
    const ownerTotals = totalsByOwner(state.receipts);
    const storePrefix = state.filterStore ? `${state.filterStore} · ` : '';
    const summary = `${storePrefix}${pluralReceipts(stats.count)} · ${pluralItems(stats.items)} · ${formatMoney(stats.price)} €`;

    const filterOptions = [
      `<option value=""${state.filterStore ? '' : ' selected'}>${esc(t('allStores'))}</option>`,
      ...stores.map((store) => `<option value="${esc(store)}"${store === state.filterStore ? ' selected' : ''}>${esc(store)}</option>`),
    ].join('');

    const ownerFilterHtml = multiOwners
      ? `
        <label class="mini-filter">${esc(t('filterUser'))}
          <select id="owner-filter">
            <option value=""${state.filterOwner ? '' : ' selected'}>${esc(t('allUsers'))}</option>
            ${state.owners.map((o) => `<option value="${esc(o.id)}"${state.filterOwner === o.id ? ' selected' : ''}>${esc(ownerDisplayName(o.id))}</option>`).join('')}
          </select>
        </label>
      `
      : '';

    const ownerChipsHtml = multiOwners
      ? `<div class="owner-totals">${state.owners.map((owner) => {
          const ot = ownerTotals[owner.id] || { count: 0, price: 0 };
          return `
            <span class="owner-total${state.filterOwner === owner.id ? ' is-active' : ''}">
              ${ownerBadge(owner.id)}
              <strong>${formatMoney(ot.price)} €</strong>
              <span class="owner-total-count">${esc(pluralReceipts(ot.count))}</span>
            </span>
          `;
        }).join('')}</div>`
      : '';

    const colSpanTotal = multiOwners ? 4 : 3;
    const colCount = multiOwners ? 5 : 4;

    const rows = visible.length
      ? visible.map((receipt) => {
        const goods = receiptGoodsPrimary(receipt) || '—';
        const tooltip = receiptGoodsTooltip(receipt);
        const warnHtml = Array.isArray(receipt.warnings) && receipt.warnings.length
          ? `<span class="review-badge" title="${esc(receipt.warnings.join(' '))}">${esc(t('needsReviewBadge'))}</span>`
          : '';
        return `
          <tr class="receipt-row" data-id="${esc(receipt.id)}" tabindex="0" title="${esc(t('openReceiptTitle'))}">
            <td class="store">${esc(receipt.store)}${warnHtml}</td>
            <td class="date">${formatDate(receipt.date)}</td>
            ${multiOwners ? `<td class="owner-cell">${ownerBadge(receipt.owner)}</td>` : ''}
            <td class="goods" title="${esc(tooltip)}">${esc(goods)}</td>
            <td class="num price">${formatMoney(receiptTotal(receipt))}</td>
          </tr>
        `;
      }).join('')
      : `<tr><td colspan="${colCount}" class="empty-row">${esc(t('noMatchingReceipts'))}</td></tr>`;

    main.innerHTML = `
      <div class="page-head">
        <div>
          <h1>${esc(t('allReceipts'))}</h1>
          <div class="page-sub">${esc(summary)}</div>
        </div>
        ${ownerChipsHtml}
      </div>

      ${uploadPanelHtml()}
      ${jobsStripHtml()}

      <section class="sheet">
        <div class="sheet-bar">
          <div class="sheet-tab">${gridIcon()}<span>${esc(t('sheetTab'))}</span><span class="caret">⌄</span></div>
          <div class="sheet-bar-right">
            <span class="sheet-note">${allStats.count ? esc(t('totalAll', { count: allStats.count, price: formatMoney(allStats.price) })) : ''}</span>
            ${nameModeToggleHtml()}
            ${ownerFilterHtml}
            <label class="mini-filter">${esc(t('filterStore'))}
              <select id="store-filter">${filterOptions}</select>
            </label>
          </div>
        </div>

        <div class="table-scroll">
          <table class="grid list-grid">
            <colgroup>
              <col style="width:130px">
              <col style="width:120px">
              ${multiOwners ? '<col style="width:92px">' : ''}
              <col>
              <col style="width:115px">
            </colgroup>
            <thead>
              <tr>
                <th>${esc(t('colStore'))}</th>
                <th>${esc(t('colDate'))}</th>
                ${multiOwners ? `<th>${esc(t('colUser'))}</th>` : ''}
                <th>${esc(t('colItems'))}</th>
                <th class="num">${esc(t('colPrice'))}</th>
              </tr>
            </thead>
            <tbody>${rows}</tbody>
            <tfoot>
              <tr>
                <td class="total-label" colspan="${colSpanTotal}">${esc(t('totalLabel'))}</td>
                <td class="num">${formatMoney(stats.price)}</td>
              </tr>
            </tfoot>
          </table>
        </div>

        <div class="sheet-foot">
          <span class="hint">${esc(state.nameMode === 'original' ? t('listHintOriginal') : t('listHintAlias'))}</span>
          <button type="button" class="link-btn" data-action="copy-summary" ${visible.length ? '' : 'disabled'}>${esc(t('copySheets'))}</button>
        </div>
      </section>
    `;

    bindUploadPanel();
    setPageTitle('');
  }

  function renderEmptyList() {
    main.innerHTML = `
      <div class="page-head">
        <div>
          <h1>${esc(t('allReceipts'))}</h1>
          <div class="page-sub">${esc(pluralReceipts(0))}</div>
        </div>
      </div>

      ${uploadPanelHtml()}
      ${jobsStripHtml()}

      <section class="empty">
        <div class="empty-title">${esc(t('emptyTitle'))}</div>
        <p>${esc(t('emptyBody'))}</p>
        <div class="empty-actions">
          <button type="button" class="btn" data-action="new">${esc(t('addManual'))}</button>
        </div>
      </section>
    `;
    bindUploadPanel();
    setPageTitle('');
  }

  // -----------------------------------------------------------------------
  // detail
  // -----------------------------------------------------------------------

  function renderDetail(id) {
    const receipt = findReceipt(id);
    if (!receipt) {
      renderMissingReceipt();
      return;
    }

    const items = receipt.items || [];
    const total = receiptTotal(receipt);
    const weight = receiptWeight(receipt);

    const rows = items.map((item, index) => `
      <tr>
        <td class="idx">${index + 1}</td>
        <td class="goods" title="${esc(itemTooltipLabel(item))}">${esc(itemPrimaryLabel(item))}</td>
        <td class="num">${formatInt(item.weight)}</td>
        <td class="num">${formatMoney(item.price)}</td>
      </tr>
    `).join('');

    const ownerPart = hasMultipleOwners() ? `${ownerBadge(receipt.owner)} ` : '';
    const detailWarningsHtml = Array.isArray(receipt.warnings) && receipt.warnings.length
      ? `<div class="detail-warnings"><ul>${receipt.warnings.map((w) => `<li>${esc(w)}</li>`).join('')}</ul></div>`
      : '';

    main.innerHTML = `
      <div class="breadcrumb"><a href="#/" data-action="cancel">← ${esc(t('backToReceipts'))}</a></div>

      <div class="receipt-head">
        <div>
          <h1>${esc(receipt.store)}</h1>
          <div class="page-sub">${ownerPart}${formatDate(receipt.date)} · ${esc(pluralItems(items.length))}</div>
        </div>
        <div class="receipt-total"><span>${esc(t('totalLabel'))}</span><strong>${formatMoney(total)} €</strong></div>
      </div>

      ${detailWarningsHtml}

      <section class="sheet">
        <div class="sheet-bar">
          <div class="sheet-tab">${gridIcon()}<span>${esc(t('itemsTab'))}</span></div>
          <div class="sheet-bar-right">
            <span class="sheet-note">${esc(pluralItems(items.length))}</span>
            ${nameModeToggleHtml()}
          </div>
        </div>

        <div class="table-scroll">
          <table class="grid items-grid">
            <colgroup>
              <col style="width:48px">
              <col>
              <col style="width:120px">
              <col style="width:120px">
            </colgroup>
            <thead>
              <tr>
                <th class="center">${esc(t('colIndex'))}</th>
                <th>${esc(t('colItem'))}</th>
                <th class="num">${esc(t('colWeight'))}</th>
                <th class="num">${esc(t('colPrice'))}</th>
              </tr>
            </thead>
            <tbody>${rows}</tbody>
            <tfoot>
              <tr>
                <td class="total-label" colspan="2">${esc(t('totalLabel'))}</td>
                <td class="num">${formatInt(weight)}</td>
                <td class="num">${formatMoney(total)}</td>
              </tr>
            </tfoot>
          </table>
        </div>

        <div class="sheet-foot">
          <span class="hint">${items.some((item) => Number(item.weight) === 0) ? esc(t('detailHintWeightZero')) : ''}${esc(state.nameMode === 'original' ? t('detailHintOriginal') : t('detailHintAlias'))}</span>
          <button type="button" class="link-btn" data-action="copy-items" ${items.length ? '' : 'disabled'}>${esc(t('copySheets'))}</button>
        </div>
      </section>
    `;

    setPageTitle(`${receipt.store} · ${formatDate(receipt.date)}`);
  }

  function renderMissingReceipt() {
    main.innerHTML = `
      <div class="empty">
        <div class="empty-title">${esc(t('notFoundTitle'))}</div>
        <p>${esc(t('notFoundBody'))}</p>
        <div class="empty-actions"><a class="btn" href="#/">${esc(t('toList'))}</a></div>
      </div>
    `;
    setPageTitle(t('notFoundTitle'));
  }

  // -----------------------------------------------------------------------
  // editor
  // -----------------------------------------------------------------------

  function renderEditor(route) {
    const isNew = route.name === 'new';
    const receipt = isNew ? null : findReceipt(route.id);
    if (!isNew && !receipt) {
      renderMissingReceipt();
      return;
    }

    const key = isNew ? 'new' : `edit:${receipt.id}`;
    if (state.editorKey !== key) {
      state.editorKey = key;
      const pending = isNew ? state.pendingImport : null;
      state.editor = {
        key,
        instance: `${Date.now()}-${Math.random().toString(36).slice(2)}`,
        id: receipt ? receipt.id : null,
        clientId: receipt ? null : newEditorId(),
        baseUpdatedAt: receipt ? (receipt.updatedAt || '') : '',
        owner: pending ? normalizeOwnerId(pending.owner) : (receipt ? normalizeOwnerId(receipt.owner) : 'me'),
        store: receipt ? receipt.store : 'Lidl',
        date: receipt ? receipt.date : todayIso(),
        tsv: receipt ? buildTsvFromItems(receipt.items) : '',
        source: receipt ? (receipt.source || 'manual') : 'manual',
        imported: false,
        rawText: '',
        warnings: [],
        status: '',
        statusError: false,
        busy: false,
        dirty: false,
        conflict: false,
      };
    }

    const editor = state.editor;
    const notices = (editor.warnings || []).map((warning) => `<div class="notice">${esc(warning)}</div>`).join('');
    const statusHidden = editor.status ? '' : 'hidden';
    const rawHidden = editor.rawText ? '' : 'hidden';
    const multiOwners = hasMultipleOwners();

    const ownerFieldHtml = multiOwners
      ? `
        <div class="owner-field">
          <span class="owner-field-label">${esc(t('ownerFieldLabel'))}</span>
          <div class="owner-toggle" role="radiogroup" aria-label="${esc(t('ownerFieldLabel'))}">
            ${state.owners.map((owner) => `
              <label class="owner-option ${ownerColorClass(owner.id)}">
                <input type="radio" name="owner" value="${esc(owner.id)}" ${editor.owner === owner.id ? 'checked' : ''}>
                <span>${esc(ownerDisplayName(owner.id))}</span>
              </label>
            `).join('')}
          </div>
        </div>
      `
      : '';

    const ocrBadgeText = state.ocrMode === 'browser' ? t('ocrModeBadgeBrowser') : t('ocrModeBadgeServer');

    main.innerHTML = `
      <div class="breadcrumb">
        <a href="${isNew ? '#/' : `#/receipt/${encodeURIComponent(receipt.id)}`}" data-action="cancel">← ${esc(isNew ? t('backToReceipts') : t('backToReceipt'))}</a>
      </div>

      <div class="page-head">
        <div>
          <h1>${esc(isNew ? t('newReceipt') : t('editReceipt'))}</h1>
          <div class="page-sub">${esc(isNew ? t('newReceiptSub') : t('editReceiptSub'))}</div>
        </div>
        <button type="button" class="ocr-pill" data-action="open-settings">${esc(ocrBadgeText)}</button>
      </div>

      <div class="editor-grid">
        <section class="card">
          <h2>${esc(t('importHeading'))}</h2>
          <div class="dropzone${editor.busy ? ' is-disabled' : ''}" id="dropzone" role="button" tabindex="0" aria-label="${esc(t('dropAria'))}">
            <div class="dz-title">${esc(t('dropTitle'))}</div>
            <div class="dz-sub">${esc(t('dropSub'))}</div>
            <button type="button" class="btn btn-small" id="pick-file" ${editor.busy ? 'disabled' : ''}>${esc(t('chooseFile'))}</button>
          </div>
          <input type="file" id="file-input" accept=".pdf,application/pdf,image/*" hidden>
          <div class="import-status${editor.statusError ? ' is-error' : ''}" id="import-status" role="status" ${statusHidden}>${esc(editor.status)}</div>
          <div class="notices" id="notices">${notices}</div>
          <details class="raw" id="raw-box" ${rawHidden}>
            <summary>${esc(t('rawTextSummary'))}</summary>
            <pre id="raw-text">${esc(editor.rawText)}</pre>
          </details>
        </section>

        <section class="card">
          <h2>${esc(t('receiptDataHeading'))}</h2>
          ${ownerFieldHtml}

          <div class="field-row">
            <label class="field">
              <span>${esc(t('storeLabel'))}</span>
              <input id="store" list="store-list" maxlength="60" autocomplete="off" value="${esc(editor.store)}">
              <datalist id="store-list">
                <option value="Lidl"></option>
                <option value="Maxima"></option>
                <option value="Rimi"></option>
              </datalist>
            </label>
            <label class="field">
              <span>${esc(t('dateLabel'))}</span>
              <input id="date" type="date" value="${esc(editor.date)}">
            </label>
          </div>

          <label class="field">
            <span>${esc(t('itemsLabel'))}</span>
            <textarea id="tsv" spellcheck="false" placeholder="${esc(t('tsvPlaceholder'))}">${esc(editor.tsv)}</textarea>
          </label>
          <div class="hint">${esc(t('editorHint'))}</div>

          <div class="parse-errors" id="parse-errors"></div>
          <div class="preview" id="preview"></div>
        </section>
      </div>

      <div class="editor-actions">
        <div class="editor-sum" id="editor-sum"></div>
        <div class="buttons">
          <button type="button" class="btn" data-action="cancel">${esc(t('cancel'))}</button>
          <button type="button" class="btn btn-primary" data-action="save">${esc(t('save'))}</button>
        </div>
      </div>
    `;

    setPageTitle(isNew ? t('newReceipt') : t('editReceipt'));
    bindDropzone();
    bindEditorDirty();
    refreshEditorPreview();

    if (isNew && state.pendingImport) {
      const pending = state.pendingImport;
      state.pendingImport = null;
      try {
        applyImportData(pending.data);
      } catch (error) {
        setImportStatus(`${t('failedPrefix')}${error.message}`, true);
      }
    }
  }

  function bindEditorDirty() {
    for (const id of ['store', 'date', 'tsv']) {
      const el = document.getElementById(id);
      if (el) {
        el.addEventListener('input', () => {
          if (!state.editor) return;
          state.editor.dirty = true;
          if (id === 'store') state.editor.store = el.value;
          if (id === 'date') state.editor.date = el.value;
          if (id === 'tsv') state.editor.tsv = el.value;
        });
      }
    }
    document.querySelectorAll('input[name="owner"]').forEach((radio) => {
      radio.addEventListener('change', () => {
        if (state.editor) {
          state.editor.owner = normalizeOwnerId(radio.value);
          state.editor.dirty = true;
        }
      });
    });
  }

  function bindDropzone() {
    const dz = document.getElementById('dropzone');
    const input = document.getElementById('file-input');
    const pick = document.getElementById('pick-file');
    if (!dz || !input) return;

    dz.addEventListener('click', (event) => {
      if (state.editor?.busy) return;
      if (event.target.closest('#pick-file')) return;
      input.click();
    });

    dz.addEventListener('keydown', (event) => {
      if (event.target !== dz) return;
      if (event.key === 'Enter' || event.key === ' ') {
        event.preventDefault();
        if (!state.editor?.busy) input.click();
      }
    });

    if (pick) {
      pick.addEventListener('click', (event) => {
        event.stopPropagation();
        if (!state.editor?.busy) input.click();
      });
    }

    dz.addEventListener('dragover', (event) => {
      event.preventDefault();
      if (!state.editor?.busy) dz.classList.add('is-dragover');
    });

    dz.addEventListener('dragleave', (event) => {
      if (!dz.contains(event.relatedTarget)) dz.classList.remove('is-dragover');
    });

    dz.addEventListener('drop', (event) => {
      event.preventDefault();
      dz.classList.remove('is-dragover');
      if (state.editor?.busy) return;
      const file = event.dataTransfer?.files?.[0];
      if (file) handleFile(file);
    });

    input.addEventListener('change', () => {
      const file = input.files?.[0];
      input.value = '';
      if (file) handleFile(file);
    });
  }

  function setImportStatus(text, isError = false) {
    if (state.editor) {
      state.editor.status = text;
      state.editor.statusError = isError;
    }
    const el = document.getElementById('import-status');
    if (!el) return;
    el.textContent = text;
    el.hidden = !text;
    el.classList.toggle('is-error', Boolean(isError));
  }

  function setImportBusy(busy) {
    if (state.editor) state.editor.busy = busy;
    const dz = document.getElementById('dropzone');
    const pick = document.getElementById('pick-file');
    if (dz) dz.classList.toggle('is-disabled', Boolean(busy));
    if (pick) pick.disabled = Boolean(busy);
  }

  function applyImportData(data) {
    if (!state.editor) return;
    const items = Array.isArray(data.items) ? data.items : [];
    if (!items.length) throw new Error(t('noItemsFound'));

    const storeVal = data.store || t('otherStore');
    const dateVal = data.date || todayIso();
    const tsvVal = buildTsvFromItems(items);

    const storeInput = document.getElementById('store');
    const dateInput = document.getElementById('date');
    const tsv = document.getElementById('tsv');
    if (storeInput) storeInput.value = storeVal;
    if (dateInput) dateInput.value = dateVal;
    if (tsv) tsv.value = tsvVal;

    state.editor.store = storeVal;
    state.editor.date = dateVal;
    state.editor.tsv = tsvVal;
    state.editor.source = data.source === 'pdf' ? 'pdf' : 'photo';
    state.editor.imported = true;
    state.editor.rawText = data.raw_text || '';
    state.editor.warnings = Array.isArray(data.warnings) ? data.warnings : [];
    state.editor.dirty = false;

    const notices = document.getElementById('notices');
    if (notices) {
      notices.innerHTML = state.editor.warnings
        .map((warning) => `<div class="notice">${esc(warning)}</div>`)
        .join('');
    }
    const rawBox = document.getElementById('raw-box');
    const rawText = document.getElementById('raw-text');
    if (rawText) rawText.textContent = state.editor.rawText;
    if (rawBox) rawBox.hidden = !state.editor.rawText;

    const viaEngine = data.engine === 'browser-tesseract'
      ? t('recognizedVia', { engine: t('engineBrowser') })
      : data.engine === 'glm-ocr'
        ? t('recognizedVia', { engine: 'GLM-OCR' })
        : '';
    setImportStatus(`${t('recognizedStatus', { items: pluralItems(items.length) })}${viaEngine}`);
    refreshEditorPreview();
  }

  async function handleFile(file) {
    if (!state.editor || state.editor.busy) return;
    const editorKey = state.editor.key;
    const editorInstance = state.editor.instance;
    const kind = fileKind(file);

    if (!kind) {
      setImportStatus(t('unsupportedFile'), true);
      return;
    }
    if (file.size > 40 * 1024 * 1024) {
      setImportStatus(t('fileTooLarge'), true);
      return;
    }

    setImportBusy(true);
    setImportStatus(t('reading'));

    try {
      const data = await importFileViaActiveMode(file, kind, (msg) => {
        if (state.editor && state.editor.key === editorKey && state.editor.instance === editorInstance) {
          setImportStatus(msg);
        }
      });
      if (!state.editor || state.editor.key !== editorKey || state.editor.instance !== editorInstance) return;
      applyImportData(data);
    } catch (error) {
      if (state.editor && state.editor.key === editorKey && state.editor.instance === editorInstance) {
        setImportStatus(`${t('failedPrefix')}${error.message}`, true);
      }
    } finally {
      if (state.editor && state.editor.key === editorKey && state.editor.instance === editorInstance) {
        setImportBusy(false);
      }
    }
  }

  function refreshEditorPreview() {
    const textarea = document.getElementById('tsv');
    const preview = document.getElementById('preview');
    const errorsEl = document.getElementById('parse-errors');
    const sumEl = document.getElementById('editor-sum');
    if (!textarea || !preview || !errorsEl || !sumEl) return;

    const { items, errors } = parseTsv(textarea.value);

    if (errors.length) {
      const shown = errors.slice(0, 20).map((error) => `<li>${esc(error)}</li>`).join('');
      const more = errors.length > 20 ? `<li>${esc(t('andMore', { count: errors.length - 20 }))}</li>` : '';
      errorsEl.innerHTML = `<div>${esc(t('checkLines'))}</div><ul>${shown}${more}</ul>`;
    } else {
      errorsEl.innerHTML = '';
    }

    if (items.length) {
      const rows = items.map((item, index) => `
        <tr>
          <td class="center">${index + 1}</td>
          <td>${esc(item.name)}</td>
          <td class="num">${formatInt(item.weight)}</td>
          <td class="num">${formatMoney(item.price)}</td>
        </tr>
      `).join('');
      const weight = items.reduce((sum, item) => sum + item.weight, 0);
      const total = Math.round(items.reduce((sum, item) => sum + item.price, 0) * 100) / 100;

      preview.innerHTML = `
        <table class="grid">
          <colgroup>
            <col style="width:42px">
            <col>
            <col style="width:96px">
            <col style="width:96px">
          </colgroup>
          <thead>
            <tr>
              <th class="center">${esc(t('colIndex'))}</th>
              <th>${esc(t('colItem'))}</th>
              <th class="num">${esc(t('colWeight'))}</th>
              <th class="num">${esc(t('colPrice'))}</th>
            </tr>
          </thead>
          <tbody>${rows}</tbody>
          <tfoot>
            <tr>
              <td class="total-label" colspan="2">${esc(t('totalLabel'))}</td>
              <td class="num">${formatInt(weight)}</td>
              <td class="num">${formatMoney(total)}</td>
            </tr>
          </tfoot>
        </table>
      `;
      sumEl.textContent = `${pluralItems(items.length)} · ${formatInt(weight)} ${t('weightUnit')} · ${formatMoney(total)} €`;
    } else {
      preview.innerHTML = `<div class="preview-empty">${esc(t('previewEmpty'))}</div>`;
      sumEl.textContent = t('zeroItems');
    }
  }

  function showEditorError(message) {
    const errorsEl = document.getElementById('parse-errors');
    if (errorsEl) errorsEl.innerHTML = `<div>${esc(message)}</div>`;
    const textarea = document.getElementById('tsv');
    if (textarea) textarea.focus();
  }

  async function saveEditor() {
    if (!state.editor || state.saving) return;
    const isNew = !state.editor.id;
    const storeInput = document.getElementById('store');
    const dateInput = document.getElementById('date');
    const textarea = document.getElementById('tsv');
    if (!storeInput || !dateInput || !textarea) return;

    const store = storeInput.value.trim();
    const date = dateInput.value;
    if (!store) {
      showEditorError(t('errSpecifyStore'));
      return;
    }
    if (!date) {
      showEditorError(t('errSpecifyDate'));
      return;
    }

    const { items, errors } = parseTsv(textarea.value);
    if (errors.length) {
      refreshEditorPreview();
      showEditorError(t('errFixItems'));
      return;
    }
    if (!items.length) {
      showEditorError(t('errAddOneItem'));
      return;
    }

    const checkedOwner = document.querySelector('input[name="owner"]:checked')?.value;
    const owner = normalizeOwnerId(checkedOwner || state.editor.owner || 'me');

    const payload = {
      store,
      date,
      owner,
      source: state.editor.source || 'manual',
      items,
    };
    if (isNew) {
      payload.id = state.editor.clientId;
    } else {
      payload.baseUpdatedAt = state.editor.baseUpdatedAt;
    }

    state.saving = true;
    const saveButtons = document.querySelectorAll('[data-action="save"]');
    saveButtons.forEach((button) => { button.disabled = true; });

    try {
      const url = isNew ? '/api/receipts' : `/api/receipts/${encodeURIComponent(state.editor.id)}`;
      const response = await fetch(url, {
        method: isNew ? 'POST' : 'PUT',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(payload),
      });
      const data = await response.json().catch(() => ({}));
      if (!response.ok) throw new Error(data.error || `HTTP ${response.status}`);

      const receipt = data.receipt;
      const index = state.receipts.findIndex((item) => item.id === receipt.id);
      if (index >= 0) state.receipts[index] = receipt;
      else state.receipts.push(receipt);

      state.signature = stateSignature(state.owners, state.receipts);
      state.editor = null;
      state.editorKey = '';
      showToast(t('receiptSaved'));
      location.hash = `#/receipt/${encodeURIComponent(receipt.id)}`;
      if (parseRoute().name === 'detail' && state.route?.id === receipt.id) render();
    } catch (error) {
      showEditorError(error.message);
    } finally {
      state.saving = false;
      saveButtons.forEach((button) => { button.disabled = false; });
    }
  }

  // -----------------------------------------------------------------------
  // settings modal & dynamic user management
  // -----------------------------------------------------------------------

  function openSettings() {
    state.settingsOpen = true;
    state.exportMenuOpen = false;
    syncExportMenu();
    renderSettingsModal();
    settingsModalEl.hidden = false;
  }

  function closeSettings() {
    state.settingsOpen = false;
    settingsModalEl.hidden = true;
    settingsModalEl.innerHTML = '';
  }

  function renderSettingsModal() {
    if (!state.settingsOpen) return;

    const userRows = state.owners.map((owner) => {
      const isDefault = owner.id === 'me';
      return `
        <div class="user-item">
          <div class="user-item-info">
            ${ownerBadge(owner.id)}
            ${isDefault ? `<span class="user-tag">(${esc(t('defaultTag'))})</span>` : ''}
          </div>
          <div class="user-item-actions">
            <button type="button" class="btn btn-small" data-owner-rename="${esc(owner.id)}">${esc(t('renameBtn'))}</button>
            ${isDefault ? '' : `<button type="button" class="btn btn-small btn-danger" data-owner-delete="${esc(owner.id)}">${esc(t('removeBtn'))}</button>`}
          </div>
        </div>
      `;
    }).join('');

    settingsModalEl.innerHTML = `
      <div class="modal" role="document">
        <div class="modal-head">
          <h2 id="settings-title">${esc(t('settingsTitle'))}</h2>
          <button type="button" class="btn btn-small" data-action="close-settings">${esc(t('close'))}</button>
        </div>
        <div class="modal-body">
          <div class="setting-block">
            <div class="setting-row">
              <span class="setting-label">${esc(t('settingLang'))}</span>
              <div class="seg-control" role="group">
                ${I18N.LANGS.map((code) => `
                  <button type="button" class="seg-btn${state.lang === code ? ' is-active' : ''}" data-lang="${code}">${code.toUpperCase()}</button>
                `).join('')}
              </div>
            </div>
          </div>

          <div class="setting-block">
            <div class="setting-row">
              <span class="setting-label">${esc(t('settingNames'))}</span>
              <div class="seg-control" role="group">
                <button type="button" class="seg-btn${state.nameMode === 'alias' ? ' is-active' : ''}" data-name-mode="alias">${esc(t('namesAlias'))}</button>
                <button type="button" class="seg-btn${state.nameMode === 'original' ? ' is-active' : ''}" data-name-mode="original">${esc(t('namesOriginal'))}</button>
              </div>
            </div>
            <div class="setting-help">${esc(t('settingNamesHelp'))}</div>
          </div>

          <div class="setting-block">
            <div class="setting-row">
              <span class="setting-label">${esc(t('settingOcr'))}</span>
              <div class="seg-control" role="group">
                <button type="button" class="seg-btn${state.ocrMode === 'browser' ? ' is-active' : ''}" data-ocr-mode="browser">${esc(t('ocrBrowser'))}</button>
                <button type="button" class="seg-btn${state.ocrMode === 'server' ? ' is-active' : ''}" data-ocr-mode="server">${esc(t('ocrServer'))}</button>
              </div>
            </div>
            <div class="setting-help">${esc(t('settingOcrHelp'))}</div>
          </div>

          <div class="setting-block">
            <div class="setting-label">${esc(t('settingUsers'))}</div>
            <div class="setting-help">${esc(t('settingUsersHelp'))}</div>
            <div class="user-list">${userRows}</div>
            <form class="user-add-row" id="add-user-form">
              <input type="text" id="new-user-name" maxlength="40" placeholder="${esc(t('userNamePlaceholder'))}" autocomplete="off">
              <button type="submit" class="btn btn-primary">${esc(t('addUserBtn'))}</button>
            </form>
          </div>
        </div>
      </div>
    `;
  }

  async function addOwnerFromForm(name) {
    const trimmed = String(name || '').trim();
    if (!trimmed) return;
    try {
      const response = await fetch('/api/owners', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ name: trimmed }),
      });
      const data = await response.json().catch(() => ({}));
      if (!response.ok) throw new Error(data.error || `HTTP ${response.status}`);
      state.owners = data.owners;
      state.signature = stateSignature(state.owners, state.receipts);
      showToast(t('userAdded'));
      render();
      renderSettingsModal();
    } catch (error) {
      showToast(error.message, true);
    }
  }

  async function renameOwner(ownerId) {
    const current = state.owners.find((o) => o.id === ownerId);
    if (!current) return;
    const next = window.prompt(t('renameUserPrompt'), current.name || '');
    if (next === null) return;
    try {
      const response = await fetch(`/api/owners/${encodeURIComponent(ownerId)}`, {
        method: 'PUT',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ name: next }),
      });
      const data = await response.json().catch(() => ({}));
      if (!response.ok) throw new Error(data.error || `HTTP ${response.status}`);
      state.owners = data.owners;
      state.signature = stateSignature(state.owners, state.receipts);
      showToast(t('userUpdated'));
      render();
      renderSettingsModal();
    } catch (error) {
      showToast(error.message, true);
    }
  }

  async function removeOwner(ownerId) {
    const label = ownerDisplayName(ownerId);
    const meLabel = ownerDisplayName('me');
    if (!window.confirm(t('deleteUserConfirm', { name: label, me: meLabel }))) return;
    try {
      const response = await fetch(`/api/owners/${encodeURIComponent(ownerId)}`, {
        method: 'DELETE',
      });
      const data = await response.json().catch(() => ({}));
      if (!response.ok) throw new Error(data.error || `HTTP ${response.status}`);
      state.owners = data.owners;
      for (const receipt of state.receipts) {
        if (receipt.owner === ownerId) receipt.owner = 'me';
      }
      if (state.filterOwner === ownerId) state.filterOwner = '';
      state.signature = stateSignature(state.owners, state.receipts);
      showToast(t('userRemoved'));
      render();
      renderSettingsModal();
    } catch (error) {
      showToast(error.message, true);
    }
  }

  // -----------------------------------------------------------------------
  // actions & exports (XLSX / CSV / JSON)
  // -----------------------------------------------------------------------

  async function deleteCurrentReceipt() {
    const route = state.route;
    if (!route || route.name !== 'detail') return;
    const receipt = findReceipt(route.id);
    if (!receipt) return;
    if (!window.confirm(t('deleteConfirm', { store: receipt.store, date: formatDate(receipt.date) }))) return;

    try {
      const response = await fetch(`/api/receipts/${encodeURIComponent(receipt.id)}`, { method: 'DELETE' });
      if (!response.ok) throw new Error(await readError(response));
      state.receipts = state.receipts.filter((item) => item.id !== receipt.id);
      state.signature = stateSignature(state.owners, state.receipts);
      location.hash = '#/';
      if (parseRoute().name === 'list') render();
      showToast(t('receiptDeleted'));
    } catch (error) {
      showToast(error.message, true);
    }
  }

  function exportIdsForRoute() {
    const route = state.route;
    if (!route) return null;
    if (route.name === 'detail') {
      const receipt = findReceipt(route.id);
      return receipt ? [receipt.id] : [];
    }
    if (route.name === 'list') {
      return visibleReceipts().map((receipt) => receipt.id);
    }
    return null;
  }

  async function runExport(format) {
    state.exportMenuOpen = false;
    syncExportMenu();
    const ids = exportIdsForRoute();
    if (!ids || !ids.length) {
      showToast(t('noReceiptsExport'), true);
      return;
    }

    const endpoint = `/api/export/${format}`;
    const body = { ids, lang: state.lang, nameMode: state.nameMode };

    try {
      const response = await fetch(endpoint, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(body),
      });
      if (!response.ok) throw new Error(await readError(response));

      const blob = await response.blob();
      const disposition = response.headers.get('Content-Disposition') || '';
      const match = /filename="([^"]+)"/.exec(disposition);
      const filename = match ? match[1] : `lvceks_${todayIso()}.${format}`;
      const url = URL.createObjectURL(blob);
      const link = document.createElement('a');
      link.href = url;
      link.download = filename;
      document.body.appendChild(link);
      link.click();
      link.remove();
      setTimeout(() => URL.revokeObjectURL(url), 2000);

      if (format === 'xlsx') showToast(t('excelDownloaded'));
      else if (format === 'csv') showToast(t('csvDownloaded'));
      else showToast(t('jsonDownloaded'));
    } catch (error) {
      showToast(error.message, true);
    }
  }

  function syncExportMenu() {
    const menu = document.getElementById('export-menu');
    const trigger = topActions.querySelector('[data-action="toggle-export"]');
    if (menu) menu.hidden = !state.exportMenuOpen;
    if (trigger) trigger.setAttribute('aria-expanded', state.exportMenuOpen ? 'true' : 'false');
  }

  async function copyText(text, successMessage) {
    try {
      if (navigator.clipboard && window.isSecureContext) {
        await navigator.clipboard.writeText(text);
      } else {
        throw new Error('clipboard unavailable');
      }
      showToast(successMessage);
    } catch (_) {
      const area = document.createElement('textarea');
      area.value = text;
      area.style.position = 'fixed';
      area.style.top = '-1000px';
      area.style.opacity = '0';
      document.body.appendChild(area);
      area.focus();
      area.select();
      try {
        document.execCommand('copy');
        showToast(successMessage);
      } catch (_err) {
        showToast(t('copyFailed'), true);
      } finally {
        area.remove();
      }
    }
  }

  function copySummary() {
    const receipts = visibleReceipts();
    if (!receipts.length) return;
    const multi = hasMultipleOwners();
    const header = multi
      ? [t('colStore'), t('colDate'), t('colUser'), t('colItems'), t('colPrice')]
      : [t('colStore'), t('colDate'), t('colItems'), t('colPrice')];
    const lines = [header.join('\t')];
    for (const receipt of receipts) {
      const priceStr = formatPriceInput(receiptTotal(receipt));
      const row = multi
        ? [receipt.store, formatDate(receipt.date), ownerDisplayName(normalizeOwnerId(receipt.owner)), receiptGoodsPrimary(receipt), priceStr]
        : [receipt.store, formatDate(receipt.date), receiptGoodsPrimary(receipt), priceStr];
      lines.push(row.join('\t'));
    }
    copyText(lines.join('\n'), t('copiedSheets'));
  }

  function copyItems() {
    const route = state.route;
    if (!route || route.name !== 'detail') return;
    const receipt = findReceipt(route.id);
    if (!receipt) return;
    const lines = [[t('colIndex'), t('colItem'), t('colWeight'), t('colPrice')].join('\t')];
    (receipt.items || []).forEach((item, index) => {
      lines.push([
        index + 1,
        itemPrimaryLabel(item),
        Math.round(Number(item.weight) || 0),
        formatPriceInput(item.price || 0),
      ].join('\t'));
    });
    copyText(lines.join('\n'), t('copiedSheets'));
  }

  function handleAction(action) {
    const route = state.route;
    if (action === 'toggle-export') {
      state.exportMenuOpen = !state.exportMenuOpen;
      syncExportMenu();
      return;
    }
    if (action === 'export-xlsx') {
      runExport('xlsx');
      return;
    }
    if (action === 'export-csv') {
      runExport('csv');
      return;
    }
    if (action === 'export-json') {
      runExport('json');
      return;
    }
    if (action === 'open-settings') {
      openSettings();
      return;
    }
    if (action === 'close-settings') {
      closeSettings();
      return;
    }
    if (action === 'new') {
      location.hash = '#/new';
      return;
    }
    if (action === 'save') {
      saveEditor();
      return;
    }
    if (action === 'cancel') {
      if (route?.name === 'edit' && route.id) {
        location.hash = `#/receipt/${encodeURIComponent(route.id)}`;
      } else {
        location.hash = '#/';
      }
      return;
    }
    if (action === 'edit' && route?.name === 'detail') {
      location.hash = `#/edit/${encodeURIComponent(route.id)}`;
      return;
    }
    if (action === 'delete' && route?.name === 'detail') {
      deleteCurrentReceipt();
      return;
    }
    if (action === 'copy-summary') {
      copySummary();
      return;
    }
    if (action === 'copy-items') {
      copyItems();
      return;
    }
    if (action === 'reload') {
      location.reload();
    }
  }

  // -----------------------------------------------------------------------
  // events
  // -----------------------------------------------------------------------

  topActions.addEventListener('click', (event) => {
    const langBtn = event.target.closest('button[data-lang]');
    if (langBtn) {
      setLang(langBtn.dataset.lang);
      return;
    }
    const button = event.target.closest('button[data-action]');
    if (button && !button.disabled) {
      event.stopPropagation();
      handleAction(button.dataset.action);
    }
  });

  document.addEventListener('click', (event) => {
    if (state.exportMenuOpen && !event.target.closest('#export-dropdown')) {
      state.exportMenuOpen = false;
      syncExportMenu();
    }
  });

  settingsModalEl.addEventListener('click', (event) => {
    if (event.target === settingsModalEl) {
      closeSettings();
      return;
    }
    const langBtn = event.target.closest('button[data-lang]');
    if (langBtn) {
      setLang(langBtn.dataset.lang);
      return;
    }
    const nameBtn = event.target.closest('button[data-name-mode]');
    if (nameBtn) {
      setNameMode(nameBtn.dataset.nameMode);
      return;
    }
    const ocrBtn = event.target.closest('button[data-ocr-mode]');
    if (ocrBtn) {
      setOcrMode(ocrBtn.dataset.ocrMode);
      return;
    }
    const renameBtn = event.target.closest('button[data-owner-rename]');
    if (renameBtn) {
      renameOwner(renameBtn.dataset.ownerRename);
      return;
    }
    const delBtn = event.target.closest('button[data-owner-delete]');
    if (delBtn) {
      removeOwner(delBtn.dataset.ownerDelete);
      return;
    }
    const actionBtn = event.target.closest('button[data-action]');
    if (actionBtn) {
      handleAction(actionBtn.dataset.action);
    }
  });

  settingsModalEl.addEventListener('submit', (event) => {
    if (event.target.id === 'add-user-form') {
      event.preventDefault();
      const input = document.getElementById('new-user-name');
      if (input) {
        const val = input.value;
        input.value = '';
        addOwnerFromForm(val);
      }
    }
  });

  window.addEventListener('keydown', (event) => {
    if (event.key === 'Escape') {
      if (state.settingsOpen) closeSettings();
      else if (state.exportMenuOpen) {
        state.exportMenuOpen = false;
        syncExportMenu();
      }
    }
  });

  main.addEventListener('click', (event) => {
    const dismissBtn = event.target.closest('button[data-dismiss-job]');
    if (dismissBtn) {
      dismissJob(dismissBtn.dataset.dismissJob);
      return;
    }
    const nameBtn = event.target.closest('button[data-name-mode]');
    if (nameBtn) {
      setNameMode(nameBtn.dataset.nameMode);
      return;
    }
    const actionEl = event.target.closest('[data-action]');
    if (actionEl && !actionEl.disabled) {
      event.preventDefault();
      handleAction(actionEl.dataset.action);
      return;
    }
    const row = event.target.closest('.receipt-row');
    if (row) openReceipt(row.dataset.id);
  });

  main.addEventListener('keydown', (event) => {
    const row = event.target.closest('.receipt-row');
    if (row && (event.key === 'Enter' || event.key === ' ')) {
      event.preventDefault();
      openReceipt(row.dataset.id);
      return;
    }
    if (event.target.id === 'tsv' && event.key === 'Tab'
        && !event.ctrlKey && !event.metaKey && !event.altKey && !event.shiftKey) {
      event.preventDefault();
      const textarea = event.target;
      const start = textarea.selectionStart;
      const end = textarea.selectionEnd;
      textarea.setRangeText('\t', start, end, 'end');
      if (state.editor) state.editor.dirty = true;
      refreshEditorPreview();
      return;
    }
    if (event.target.id === 'tsv' && (event.ctrlKey || event.metaKey) && event.key === 'Enter') {
      event.preventDefault();
      saveEditor();
    }
  });

  main.addEventListener('input', (event) => {
    if (event.target.id === 'tsv') refreshEditorPreview();
  });

  main.addEventListener('change', (event) => {
    if (event.target.id === 'store-filter') {
      state.filterStore = event.target.value;
      render();
    }
    if (event.target.id === 'owner-filter') {
      state.filterOwner = event.target.value;
      render();
    }
  });

  window.addEventListener('dragover', (event) => {
    if (event.dataTransfer?.types?.includes('Files')) event.preventDefault();
  });
  window.addEventListener('drop', (event) => {
    if (event.dataTransfer?.types?.includes('Files')) event.preventDefault();
  });

  window.addEventListener('hashchange', render);
  window.addEventListener('focus', refreshState);
  document.addEventListener('visibilitychange', () => {
    if (!document.hidden) refreshState();
  });

  // -----------------------------------------------------------------------
  // boot
  // -----------------------------------------------------------------------

  async function boot() {
    try {
      const response = await fetch('/api/state', { cache: 'no-store' });
      if (!response.ok) throw new Error(await readError(response));
      const data = await response.json();
      state.owners = Array.isArray(data.owners) && data.owners.length
        ? data.owners
        : [{ id: 'me', name: '' }];
      state.receipts = Array.isArray(data.receipts) ? data.receipts : [];
      state.jobs = Array.isArray(data.jobs) ? data.jobs : [];
      for (const job of state.jobs) {
        if (job.status === 'done') state.notifiedJobs.add(job.id);
      }
      state.signature = stateSignature(state.owners, state.receipts, state.jobs);
      state.loading = false;
      syncJobPolling();
      render();
      if (!state.pollTimer) {
        state.pollTimer = setInterval(refreshState, 15000);
      }
    } catch (error) {
      state.loading = false;
      main.innerHTML = `
        <div class="empty">
          <div class="empty-title">${esc(t('loadFailedTitle'))}</div>
          <p>${esc(error.message)}. ${esc(t('loadFailedBody'))}</p>
          <div class="empty-actions">
            <button type="button" class="btn btn-primary" data-action="reload">${esc(t('reload'))}</button>
          </div>
        </div>
      `;
      setPageTitle(t('errorTitle'));
    }
  }

  boot();
})();
