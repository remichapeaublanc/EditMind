/*
 * EditMind v2 — shell.js
 * Interactions du shell : sidebar mobile, groupes expandables, stats bar (preset + drag-drop),
 * helpers (slider, toggle, scoreRing, avatarHue).
 *
 * Exposition : window.v2 = { ... }.
 * Dépendances : aucune.
 */
(function () {
  'use strict';

  // -------------------------------------------------------------------------
  // Helpers génériques
  // -------------------------------------------------------------------------
  const $ = (sel, root) => (root || document).querySelector(sel);
  const $$ = (sel, root) => Array.from((root || document).querySelectorAll(sel));

  const safeParse = (str, fallback) => {
    try { return JSON.parse(str); } catch { return fallback; }
  };
  const lsGet = (k, def) => {
    try { const v = localStorage.getItem(k); return v == null ? def : v; } catch { return def; }
  };
  const lsSet = (k, v) => { try { localStorage.setItem(k, v); } catch {} };
  const lsGetJSON = (k, def) => {
    try {
      const v = localStorage.getItem(k);
      return v == null ? def : JSON.parse(v);
    } catch { return def; }
  };
  const lsSetJSON = (k, v) => { try { localStorage.setItem(k, JSON.stringify(v)); } catch {} };

  // -------------------------------------------------------------------------
  // SIDEBAR (mobile drawer + groupes expandables)
  // -------------------------------------------------------------------------
  const SIDEBAR_KEY = 'em2:sidebar:open';

  function initSidebar() {
    const sidebar = $('[data-v2-sidebar]');
    const overlay = $('[data-v2-overlay]');
    const openBtns = $$('[data-v2-sidebar-open]');
    const closeBtns = $$('[data-v2-sidebar-close]');

    if (!sidebar) return;

    const isMobile = () => window.matchMedia('(max-width: 899.98px)').matches;

    const open = () => {
      sidebar.classList.add('is-open');
      if (overlay) {
        overlay.removeAttribute('hidden');
        overlay.classList.add('is-open');
      }
      document.body.style.overflow = 'hidden';
    };
    const close = () => {
      sidebar.classList.remove('is-open');
      if (overlay) {
        overlay.classList.remove('is-open');
        // Delay hidden to let transition finish
        setTimeout(() => { if (!overlay.classList.contains('is-open')) overlay.setAttribute('hidden', ''); }, 220);
      }
      document.body.style.overflow = '';
    };
    const toggle = () => {
      if (sidebar.classList.contains('is-open')) close(); else open();
    };

    openBtns.forEach(b => b.addEventListener('click', open));
    closeBtns.forEach(b => b.addEventListener('click', close));
    if (overlay) overlay.addEventListener('click', close);

    // Close on Escape
    document.addEventListener('keydown', (e) => {
      if (e.key === 'Escape' && sidebar.classList.contains('is-open') && isMobile()) close();
    });

    // Auto-close drawer when a nav link is clicked (mobile only)
    $$('[data-v2-nav-item]', sidebar).forEach(a => {
      a.addEventListener('click', () => { if (isMobile()) setTimeout(close, 80); });
    });

    // ----- Groupes expandables -----
    const groups = $$('[data-v2-group]', sidebar);
    groups.forEach(g => {
      const head = $('[data-v2-group-toggle]', g);
      const hasActive = g.getAttribute('data-v2-has-active') === '1';
      // Ouverture initiale : si enfant actif OU si persisté ouvert
      const id = g.getAttribute('data-v2-group');
      const persistedOpen = lsGet('em2:sidebar:group:' + id, null);
      const shouldOpen = hasActive || persistedOpen === '1' || (id === 'voice' && persistedOpen === null);
      g.classList.toggle('is-open', shouldOpen);
      if (head) head.setAttribute('aria-expanded', shouldOpen ? 'true' : 'false');

      if (head) {
        head.addEventListener('click', () => {
          const nowOpen = !g.classList.contains('is-open');
          g.classList.toggle('is-open', nowOpen);
          head.setAttribute('aria-expanded', nowOpen ? 'true' : 'false');
          lsSet('em2:sidebar:group:' + id, nowOpen ? '1' : '0');
        });
      }
    });

    return { open, close, toggle };
  }

  // -------------------------------------------------------------------------
  // STATS BAR — preset, custom, drag-drop, picker
  // -------------------------------------------------------------------------
  const SHARED_PRESETS_KEY = 'em2:stats:shared-presets';

  const iconSvg = {
    check: '<svg width="10" height="10" viewBox="0 0 20 20" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M4 10.5 8 14.5 16 6.5"/></svg>',
    plus:  '<svg width="10" height="10" viewBox="0 0 20 20" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M10 4v12M4 10h12"/></svg>',
    info:  '<svg width="13" height="13" viewBox="0 0 20 20" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><circle cx="10" cy="10" r="7.5"/><path d="M10 9.5v4M10 6.5v.01"/></svg>',
    drag:  '<svg width="12" height="12" viewBox="0 0 20 20" fill="currentColor" aria-hidden="true"><circle cx="7.5" cy="5" r="1"/><circle cx="12.5" cy="5" r="1"/><circle cx="7.5" cy="10" r="1"/><circle cx="12.5" cy="10" r="1"/><circle cx="7.5" cy="15" r="1"/><circle cx="12.5" cy="15" r="1"/></svg>',
    // module icons minis (12px) pour cards
    text:      '<svg width="12" height="12" viewBox="0 0 20 20" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M4 5h12M10 5v10M7 15h6"/></svg>',
    voice:     '<svg width="12" height="12" viewBox="0 0 20 20" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><rect x="7.5" y="2.5" width="5" height="10" rx="2.5"/><path d="M4 10a6 6 0 0 0 12 0"/><path d="M10 16v2"/></svg>',
    vision:    '<svg width="12" height="12" viewBox="0 0 20 20" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M2 10s3-6 8-6 8 6 8 6-3 6-8 6-8-6-8-6Z"/><circle cx="10" cy="10" r="2.5"/></svg>',
    time:      '<svg width="12" height="12" viewBox="0 0 20 20" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><circle cx="10" cy="10" r="7.5"/><path d="M10 5.5V10l3 1.8"/></svg>',
    position:  '<svg width="12" height="12" viewBox="0 0 20 20" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M10 17.5s6-5.5 6-10.5a6 6 0 0 0-12 0c0 5 6 10.5 6 10.5Z"/><circle cx="10" cy="7" r="2"/></svg>',
    narration: '<svg width="12" height="12" viewBox="0 0 20 20" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M3.5 4h10l3 3v9H3.5V4z"/><path d="M7 9h6M7 13h4"/></svg>',
  };

  function escapeHtml(str) {
    return String(str).replace(/[&<>"']/g, s => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[s]));
  }

  function initStatsBar(root) {
    const configEl = $('[data-v2-statsbar-config]', root);
    if (!configEl) return null;
    const cfg = safeParse(configEl.textContent, null);
    if (!cfg) return null;

    const LIB = cfg.library || {};
    const DEFAULT_PRESETS = cfg.presets || {};
    const storageKey = cfg.storageKey || 'em2:stats:default';
    const defaultPreset = cfg.defaultPreset || 'validation';

    // Elements
    const grid        = $('[data-v2-stats-grid]', root);
    const picker      = $('[data-v2-statsbar-picker]', root);
    const triggerWrap = $('[data-v2-statsbar-trigger-wrap]', root);
    const triggerBtn  = $('[data-v2-picker-open]', root);
    const doneBtn     = $('[data-v2-picker-done]', root);
    const presetChips = $('[data-v2-preset-chips]', root);
    const libChips    = $('[data-v2-lib-chips]', root);
    const reorderNote = $('[data-v2-reorder-note]', root);
    const pickerInfo  = $('[data-v2-picker-info]', root);

    // State
    let preset = lsGet(storageKey + ':preset', defaultPreset);
    if (!DEFAULT_PRESETS[preset] && preset !== 'custom') preset = defaultPreset;

    let sharedPresets = lsGetJSON(SHARED_PRESETS_KEY, null);
    sharedPresets = Object.assign({}, DEFAULT_PRESETS, sharedPresets || {});

    const defaultCustom = (DEFAULT_PRESETS[defaultPreset] && DEFAULT_PRESETS[defaultPreset].ids) || [];
    let customIds = lsGetJSON(storageKey + ':custom', defaultCustom.slice());
    if (!Array.isArray(customIds)) customIds = defaultCustom.slice();

    let pickerOpen = false;
    let dragId = null;
    let dragOverId = null;

    const isCustom = () => preset === 'custom';
    const currentIds = () => {
      if (isCustom()) return customIds;
      const sp = sharedPresets[preset] || DEFAULT_PRESETS[preset];
      return (sp && sp.ids) ? sp.ids : [];
    };
    const setIds = (nextIds) => {
      if (isCustom()) {
        customIds = nextIds.slice();
        lsSetJSON(storageKey + ':custom', customIds);
      } else {
        const base = sharedPresets[preset] || DEFAULT_PRESETS[preset] || { label: preset };
        sharedPresets = Object.assign({}, sharedPresets, { [preset]: Object.assign({}, base, { ids: nextIds.slice() }) });
        lsSetJSON(SHARED_PRESETS_KEY, sharedPresets);
      }
      renderCards();
      renderLibChips();
    };

    // ---- Rendering ----
    function renderCards() {
      if (!grid) return;
      const ids = currentIds();
      grid.innerHTML = '';
      ids.forEach(id => {
        const s = LIB[id];
        if (!s) return;
        const card = document.createElement('div');
        card.className = 'v2-stat-card';
        card.setAttribute('role', 'listitem');
        card.dataset.id = id;
        if (s.tone)   card.classList.add(s.tone);
        if (s.module) card.classList.add(s.module);
        card.style.position = 'relative';
        card.draggable = pickerOpen;
        card.style.cursor = pickerOpen ? 'grab' : 'default';

        const modIcon = s.module && iconSvg[s.module]
          ? `<span class="v2-stat-card-mod" style="color: var(--m-${s.module});">${iconSvg[s.module]}</span>`
          : '';

        const unit = s.unit ? `<span class="v2-stat-card-unit">${escapeHtml(s.unit)}</span>` : '';
        const sub  = s.sub  ? `<div class="v2-stat-sub">${escapeHtml(s.sub)}</div>` : '';
        const dragBadge = pickerOpen ? `<div class="v2-stat-card-drag">${iconSvg.drag}</div>` : '';

        card.innerHTML = `
          ${dragBadge}
          <div class="v2-stat-card-head">
            ${modIcon}
            <span class="v2-stat-label">${escapeHtml(s.label)}</span>
          </div>
          <div class="v2-stat-card-value-row">
            <span class="v2-stat-value">${escapeHtml(s.value)}</span>
            ${unit}
          </div>
          ${sub}
        `;

        // Drag-and-drop only when pickerOpen
        card.addEventListener('dragstart', (e) => {
          if (!pickerOpen) return;
          dragId = id;
          e.dataTransfer.effectAllowed = 'move';
          try { e.dataTransfer.setData('text/plain', id); } catch {}
          card.classList.add('is-dragging');
        });
        card.addEventListener('dragend', () => {
          card.classList.remove('is-dragging');
          $$('.v2-stat-card.is-over', grid).forEach(c => c.classList.remove('is-over'));
          dragId = null; dragOverId = null;
        });
        card.addEventListener('dragover', (e) => {
          if (!pickerOpen || !dragId) return;
          e.preventDefault();
          e.dataTransfer.dropEffect = 'move';
          if (dragOverId !== id) {
            dragOverId = id;
            $$('.v2-stat-card.is-over', grid).forEach(c => c.classList.remove('is-over'));
            card.classList.add('is-over');
          }
        });
        card.addEventListener('dragleave', () => {
          if (dragOverId === id) { card.classList.remove('is-over'); dragOverId = null; }
        });
        card.addEventListener('drop', (e) => {
          if (!pickerOpen) return;
          e.preventDefault();
          reorder(dragId, id);
          card.classList.remove('is-over');
          dragId = null; dragOverId = null;
        });

        grid.appendChild(card);
      });
    }

    function renderPresetChips() {
      if (!presetChips) return;
      presetChips.innerHTML = '';
      const keys = Object.keys(DEFAULT_PRESETS);
      keys.forEach(k => {
        const c = document.createElement('button');
        c.type = 'button';
        c.className = 'v2-chip sm is-clickable' + (preset === k ? ' selected' : '');
        c.textContent = (sharedPresets[k] && sharedPresets[k].label) || (DEFAULT_PRESETS[k] && DEFAULT_PRESETS[k].label) || k;
        c.addEventListener('click', () => { setPreset(k); });
        presetChips.appendChild(c);
      });
      // Custom chip
      const cc = document.createElement('button');
      cc.type = 'button';
      cc.className = 'v2-chip sm is-clickable' + (preset === 'custom' ? ' selected' : '');
      cc.textContent = 'Personnalisé';
      cc.addEventListener('click', () => { setPreset('custom'); });
      presetChips.appendChild(cc);
    }

    function renderPickerInfo() {
      if (!pickerInfo) return;
      pickerInfo.innerHTML = '';
      pickerInfo.classList.toggle('is-shared', !isCustom());
      const icon = document.createElement('span');
      icon.style.color = isCustom() ? 'var(--text-3)' : 'var(--info)';
      icon.innerHTML = iconSvg.info;
      pickerInfo.appendChild(icon);
      const text = document.createElement('div');
      if (isCustom()) {
        text.innerHTML = 'Le preset <strong>Personnalisé</strong> est lié à ce navigateur. Il reste intact quand vous passez sur un autre preset.';
      } else {
        const lbl = (sharedPresets[preset] && sharedPresets[preset].label) || (DEFAULT_PRESETS[preset] && DEFAULT_PRESETS[preset].label) || preset;
        text.innerHTML = 'Vous modifiez le preset <strong>' + escapeHtml(lbl) + '</strong> — les changements sont partagés avec toute l’équipe.';
      }
      pickerInfo.appendChild(text);
      if (!isCustom()) {
        const resetBtn = document.createElement('button');
        resetBtn.type = 'button';
        resetBtn.className = 'v2-statsbar-picker-info-reset';
        resetBtn.textContent = 'Réinitialiser';
        resetBtn.addEventListener('click', () => {
          const dflt = DEFAULT_PRESETS[preset];
          if (!dflt) return;
          sharedPresets = Object.assign({}, sharedPresets, { [preset]: Object.assign({}, dflt) });
          lsSetJSON(SHARED_PRESETS_KEY, sharedPresets);
          renderCards();
          renderLibChips();
        });
        pickerInfo.appendChild(resetBtn);
      }
    }

    function renderLibChips() {
      if (!libChips) return;
      libChips.innerHTML = '';
      const ids = currentIds();
      Object.keys(LIB).forEach(k => {
        const s = LIB[k];
        const on = ids.indexOf(k) !== -1;
        const chip = document.createElement('button');
        chip.type = 'button';
        chip.className = 'v2-chip sm is-clickable' + (on ? ' selected' : '');
        chip.innerHTML = (on ? iconSvg.check : iconSvg.plus) + ' ' + escapeHtml(s.label);
        chip.addEventListener('click', () => {
          const next = on ? ids.filter(x => x !== k) : ids.concat([k]);
          setIds(next);
        });
        libChips.appendChild(chip);
      });
    }

    function reorder(fromId, toId) {
      if (!fromId || !toId || fromId === toId) return;
      const ids = currentIds().slice();
      const from = ids.indexOf(fromId);
      const to = ids.indexOf(toId);
      if (from < 0 || to < 0) return;
      ids.splice(to, 0, ids.splice(from, 1)[0]);
      setIds(ids);
    }

    function setPreset(p) {
      preset = p;
      lsSet(storageKey + ':preset', preset);
      renderPresetChips();
      renderPickerInfo();
      renderLibChips();
      renderCards();
    }

    function openPicker() {
      pickerOpen = true;
      if (picker)      picker.removeAttribute('hidden');
      if (triggerWrap) triggerWrap.style.display = 'none';
      if (reorderNote) reorderNote.removeAttribute('hidden');
      renderPresetChips();
      renderPickerInfo();
      renderLibChips();
      renderCards();
    }
    function closePicker() {
      pickerOpen = false;
      if (picker)      picker.setAttribute('hidden', '');
      if (triggerWrap) triggerWrap.style.display = '';
      if (reorderNote) reorderNote.setAttribute('hidden', '');
      renderCards();
    }

    // Bindings
    if (triggerBtn) triggerBtn.addEventListener('click', openPicker);
    if (doneBtn)    doneBtn.addEventListener('click', closePicker);

    // Initial render
    renderCards();

    return {
      openPicker, closePicker,
      setPreset, getPreset: () => preset,
      getIds: () => currentIds().slice(),
    };
  }

  function initAllStatsBars() {
    return $$('[data-v2-statsbar]').map(initStatsBar).filter(Boolean);
  }

  // -------------------------------------------------------------------------
  // SLIDER binding — met à jour --v via input "input"
  // -------------------------------------------------------------------------
  function bindSlider(input, fillEl, thumbEl) {
    if (!input) return;
    const root = input.closest('.v2-slider') || input.parentElement;
    const apply = () => {
      const v = parseFloat(input.value);
      if (!isNaN(v) && root) root.style.setProperty('--v', String(v));
    };
    input.addEventListener('input', apply);
    input.addEventListener('change', apply);
    apply();
    return apply;
  }

  function autoBindSliders(root) {
    $$('.v2-slider input[type="range"]', root || document).forEach(input => bindSlider(input));
  }

  // -------------------------------------------------------------------------
  // TOGGLE binding — toggle .on au clic
  // -------------------------------------------------------------------------
  function bindToggle(el) {
    if (!el) return;
    const input = el.querySelector('input[type="checkbox"]');
    const sync = () => {
      if (!input) return;
      el.classList.toggle('on', !!input.checked);
    };
    if (input) {
      input.addEventListener('change', sync);
      sync();
    } else {
      // Fallback : no checkbox, click toggles .on
      el.addEventListener('click', () => { el.classList.toggle('on'); });
    }
    // Ensure clicking the label toggles even when outside the checkbox
    el.addEventListener('click', (e) => {
      if (!input) return;
      if (e.target === input) return;
      // Let default label behavior handle it; then sync.
      setTimeout(sync, 0);
    });
  }
  function autoBindToggles(root) {
    $$('.v2-toggle', root || document).forEach(bindToggle);
  }

  // -------------------------------------------------------------------------
  // SCORE RING — SVG generator
  // -------------------------------------------------------------------------
  function renderScoreRing(container, score, opts) {
    if (!container) return;
    opts = opts || {};
    const size     = opts.size     || 56;
    const stroke   = opts.stroke   || 4;
    const label    = opts.label    != null ? opts.label : true;
    const track    = opts.trackColor || 'var(--surface-3)';
    const s = Math.max(0, Math.min(100, Number(score) || 0));
    const tone = s >= 70 ? 'high' : s >= 40 ? 'medium' : 'low';
    const color = opts.color || (tone === 'high' ? 'var(--ok)' : tone === 'medium' ? 'var(--warn)' : 'var(--danger)');

    const r = (size - stroke) / 2;
    const cx = size / 2;
    const cy = size / 2;
    const C = 2 * Math.PI * r;
    const dash = (s / 100) * C;

    container.classList.add('v2-score-wrap');
    container.style.width = size + 'px';
    container.style.height = size + 'px';
    container.innerHTML = `
      <svg width="${size}" height="${size}" viewBox="0 0 ${size} ${size}" aria-hidden="true">
        <circle class="v2-score-track" cx="${cx}" cy="${cy}" r="${r}"
                stroke="${track}" stroke-width="${stroke}" />
        <circle class="v2-score-fill" cx="${cx}" cy="${cy}" r="${r}"
                stroke="${color}" stroke-width="${stroke}"
                stroke-dasharray="${dash} ${C - dash}" />
      </svg>
      ${label ? `<span class="v2-score-label v2-score ${tone}" style="font-size:${Math.round(size * 0.32)}px;">${Math.round(s)}</span>` : ''}
    `;
    return { tone, color };
  }

  // -------------------------------------------------------------------------
  // AVATAR HUE — compute --av-hue from name
  // -------------------------------------------------------------------------
  function avatarHue(name) {
    if (!name) return 80;
    const str = String(name);
    let sum = 0;
    for (let i = 0; i < str.length; i++) sum = (sum + str.charCodeAt(i)) | 0;
    return ((sum % 360) + 360) % 360;
  }

  function autoApplyAvatarHue(root) {
    $$('.v2-avatar.initials[data-name]', root || document).forEach(el => {
      const hue = avatarHue(el.getAttribute('data-name'));
      el.style.setProperty('--av-hue', String(hue));
    });
  }

  // -------------------------------------------------------------------------
  // AJOUTS — 2026-08-02 (Jalon 2, fondation front-end v2)
  // Feedback utilisateur mutualisé : remplace les alert()/confirm() natifs
  // (audit §F) par toast()/confirm() cohérents avec le design system, plus
  // des helpers d'état (loading/empty/error) pour une zone de contenu.
  // -------------------------------------------------------------------------

  // ----- TOAST -----
  function ensureToastContainer() {
    let c = $('#v2-toast-container');
    if (!c) {
      c = document.createElement('div');
      c.id = 'v2-toast-container';
      c.className = 'v2-toast-container';
      c.setAttribute('aria-live', 'polite');
      c.setAttribute('aria-atomic', 'true');
      document.body.appendChild(c);
    }
    return c;
  }

  function toast(message, type) {
    const container = ensureToastContainer();
    const tone = ['ok', 'warn', 'danger'].indexOf(type) !== -1 ? type : 'info';
    const el = document.createElement('div');
    el.className = 'v2-toast ' + tone;
    el.setAttribute('role', 'status');
    el.textContent = message == null ? '' : String(message);
    container.appendChild(el);
    requestAnimationFrame(() => el.classList.add('is-visible'));

    const remove = () => {
      el.classList.remove('is-visible');
      setTimeout(() => el.remove(), 200);
    };
    setTimeout(remove, 4000);
    return el;
  }

  // ----- CONFIRM (modale, remplace confirm() natif) -----
  function confirmDialog(options) {
    options = options || {};
    const title = options.title || 'Confirmer';
    const message = options.message || '';
    const confirmLabel = options.confirmLabel || 'Confirmer';
    const cancelLabel = options.cancelLabel || 'Annuler';
    const danger = !!options.danger;

    return new Promise((resolve) => {
      const backdrop = document.createElement('div');
      backdrop.className = 'v2-modal-backdrop';
      backdrop.innerHTML = `
        <div class="v2-modal" role="alertdialog" aria-modal="true" aria-labelledby="v2-modal-title" aria-describedby="v2-modal-message">
          <div class="v2-modal-title" id="v2-modal-title"></div>
          <div class="v2-modal-message" id="v2-modal-message"></div>
          <div class="v2-modal-actions">
            <button type="button" class="v2-btn secondary" data-v2-modal-cancel></button>
            <button type="button" class="v2-btn ${danger ? 'danger' : 'primary'}" data-v2-modal-confirm></button>
          </div>
        </div>
      `;
      backdrop.querySelector('.v2-modal-title').textContent = title;
      backdrop.querySelector('.v2-modal-message').textContent = message;
      backdrop.querySelector('[data-v2-modal-cancel]').textContent = cancelLabel;
      backdrop.querySelector('[data-v2-modal-confirm]').textContent = confirmLabel;
      document.body.appendChild(backdrop);
      const prevOverflow = document.body.style.overflow;
      document.body.style.overflow = 'hidden';

      const cleanup = (result) => {
        document.removeEventListener('keydown', onKey);
        backdrop.remove();
        document.body.style.overflow = prevOverflow;
        resolve(result);
      };
      const onKey = (e) => { if (e.key === 'Escape') cleanup(false); };
      document.addEventListener('keydown', onKey);
      backdrop.addEventListener('click', (e) => { if (e.target === backdrop) cleanup(false); });
      backdrop.querySelector('[data-v2-modal-cancel]').addEventListener('click', () => cleanup(false));
      backdrop.querySelector('[data-v2-modal-confirm]').addEventListener('click', () => cleanup(true));

      requestAnimationFrame(() => backdrop.classList.add('is-visible'));
    });
  }

  // ----- ÉTATS D'UNE ZONE DE CONTENU (loading / empty / error) -----
  function stateLoading(el, text) {
    if (!el) return;
    el.innerHTML = `<div class="v2-loading"><span class="v2-loading-spinner" aria-hidden="true"></span><span>${escapeHtml(text || 'Chargement…')}</span></div>`;
  }
  function stateEmpty(el, message) {
    if (!el) return;
    el.innerHTML = `<div class="v2-empty"><span>${escapeHtml(message || 'Aucun élément.')}</span></div>`;
  }
  function stateError(el, message) {
    if (!el) return;
    el.innerHTML = `<div class="v2-error"><span>${escapeHtml(message || 'Une erreur est survenue.')}</span></div>`;
  }

  // -------------------------------------------------------------------------
  // PAGINATION — barre réutilisable (page, pages, boutons préc./suiv. + saisie)
  // Remplace les implémentations JS dupliquées de l'ancien projet
  // (cf. static/js/components.js:201-223 de la source EditMind_v0).
  // Usage : window.v2.pagination(el, { page: 1, pages: 12, onGoto: (p) => {...} })
  // -------------------------------------------------------------------------
  function pagination(el, opts) {
    if (!el) return;
    opts = opts || {};
    const pages = Math.max(1, parseInt(opts.pages, 10) || 1);
    const page = Math.max(1, Math.min(parseInt(opts.page, 10) || 1, pages));
    const onGoto = typeof opts.onGoto === 'function' ? opts.onGoto : function () {};

    const goto = (p) => {
      const next = Math.max(1, Math.min(p, pages));
      if (next !== page) onGoto(next);
    };

    el.innerHTML = '';
    el.style.display = 'flex';
    el.style.alignItems = 'center';
    el.style.justifyContent = 'center';
    el.style.gap = '10px';

    const prev = document.createElement('button');
    prev.type = 'button';
    prev.className = 'v2-btn v2-btn-sm ghost';
    prev.setAttribute('aria-label', 'Page précédente');
    prev.disabled = page <= 1;
    prev.innerHTML = '<svg width="14" height="14" viewBox="0 0 20 20" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="m12 4-6 6 6 6"/></svg>';
    prev.addEventListener('click', () => goto(page - 1));

    const label = document.createElement('span');
    label.className = 'v2-mono v2-tnum';
    label.style.fontSize = '13px';
    label.style.color = 'var(--text-2)';
    label.textContent = `Page ${page} / ${pages}`;

    const next = document.createElement('button');
    next.type = 'button';
    next.className = 'v2-btn v2-btn-sm ghost';
    next.setAttribute('aria-label', 'Page suivante');
    next.disabled = page >= pages;
    next.innerHTML = '<svg width="14" height="14" viewBox="0 0 20 20" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="m8 4 6 6-6 6"/></svg>';
    next.addEventListener('click', () => goto(page + 1));

    el.appendChild(prev);
    el.appendChild(label);
    el.appendChild(next);
  }

  // -------------------------------------------------------------------------
  // INIT
  // -------------------------------------------------------------------------
  function init() {
    const sidebar = initSidebar();
    const statsbars = initAllStatsBars();
    autoBindSliders(document);
    autoBindToggles(document);
    autoApplyAvatarHue(document);

    // Expose
    window.v2 = Object.assign(window.v2 || {}, {
      sidebar,
      statsbars,
      bindSlider,
      autoBindSliders,
      bindToggle,
      autoBindToggles,
      renderScoreRing,
      avatarHue,
      autoApplyAvatarHue,
      initStatsBar,
      toast,
      confirm: confirmDialog,
      loading: stateLoading,
      empty: stateEmpty,
      error: stateError,
      pagination,
    });
  }

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', init);
  } else {
    init();
  }

})();
