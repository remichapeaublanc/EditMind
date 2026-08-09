/**
 * voice_id_common.js
 *
 * Shared JavaScript functions for voice identification pages
 * Used by: "Personnes à compléter", "Candidats multiples", "Découverte"
 *
 * Each page should handle its own DOMContentLoaded init and page-specific functions
 * This file provides common state, API calls, UI helpers, and media players
 */

/* ============================================================================
 * SHARED STATE VARIABLES
 * ============================================================================ */

let minScore = 0.45;
let totalPersons = 0;
let totalSpeakers = 0;
let allPersonsCache = [];

// Page-specific variables declared here so they can be accessed by shared functions
var selectedPersonId = undefined;
var currentCandidates = [];
var selectedPersonData = null;
var unknownSpeakers = [];
var unknownOffset = 0;


/* ============================================================================
 * STATISTICS & DATA LOADING
 * ============================================================================ */

/**
 * Fetch and update voice identification statistics
 * Updates DOM elements: statPersons, statSpeakers, statCandidates, statBestScore,
 * statTotalSpeakers, progressFill
 */
async function loadStats() {
  try {
    const response = await fetch('/api/voice-id/stats');
    const data = await response.json();
    document.getElementById('statPersons').textContent = data.identified_persons || 0;
    document.getElementById('statSpeakers').textContent = data.identified_speakers || 0;
    document.getElementById('statCandidates').textContent = data.pending_candidates || 0;
    document.getElementById('statBestScore').textContent = Math.round((data.best_score || 0) * 100);
    const unidentified = data.unidentified_speakers || 0;
    totalSpeakers = (data.identified_speakers || 0) + unidentified;
    document.getElementById('statTotalSpeakers').textContent = totalSpeakers;
    const progress = totalPersons > 0 ? (data.identified_persons || 0) / totalPersons * 100 : 0;
    document.getElementById('progressFill').style.width = progress + '%';
  } catch (e) {
    console.error('Error loading stats:', e);
    showError('Erreur au chargement des statistiques');
  }
}

/**
 * Load all persons into cache for autocomplete search
 */
async function loadPersonsCache() {
  try {
    const resp = await fetch('/api/persons/list');
    if (resp.ok) allPersonsCache = await resp.json();
  } catch(e) {
    console.error('Failed to load persons cache', e);
  }
}


/* ============================================================================
 * FORMATTING & UTILITIES
 * ============================================================================ */

/**
 * Format wall clock timestamp to French date+time format
 */
function formatWallClockTime(wallClockStart) {
  if (!wallClockStart) return '-';
  const dt = new Date(wallClockStart);
  const date = dt.toLocaleDateString('fr-FR', { day: '2-digit', month: '2-digit' });
  const time = dt.toLocaleTimeString('fr-FR', { hour: '2-digit', minute: '2-digit' });
  return date + ' ' + time;
}


/* ============================================================================
 * VIDEO PLAYER
 * ============================================================================ */

/**
 * Cancel pending video load and clear player zone
 */
function cancelVideoLoad(playerZoneId) {
  const zone = document.getElementById(playerZoneId);
  if (!zone) return;
  if (zone._pendingVideo) {
    zone._pendingVideo.src = '';
    zone._pendingVideo = null;
  }
  zone.innerHTML = '';
}

/**
 * Play the full proxy video for a speaker in a given file.
 * Serverside (`/api/proxy/segment`) returns the pre-generated full proxy
 * (whole-file timeline) when available, transcoding only as a fallback.
 */
function playVideo(fileId, speakerLabel, speakerId, playerZoneId) {
  const zone = document.getElementById(playerZoneId);
  if (!zone) return;
  const existingVideo = zone.querySelector('video');
  if (existingVideo) {
    if (existingVideo.paused) existingVideo.play();
    else existingVideo.pause();
    return;
  }
  zone.innerHTML = `
    <div class="video-loading">
      <div class="spinner"></div>
      <span>Chargement de la vidéo...</span>
      <button onclick="cancelVideoLoad('${playerZoneId}')" style="margin-left:0.5rem;background:#333;border:1px solid #666;color:#aaa;border-radius:4px;padding:0.2rem 0.6rem;cursor:pointer;font-size:0.8rem;">Annuler</button>
    </div>
  `;
  const video = document.createElement('video');
  video.controls = true;
  video.preload = 'auto';
  zone._pendingVideo = video;
  video.src = `/api/proxy/segment?file_id=${fileId}&speaker_label=${encodeURIComponent(speakerLabel || '')}`;
  // On ne vide JAMAIS la zone entiere ici : la bande de temps y est deja montee
  // (buildSegmentBand plus bas) et un innerHTML = '' la detruisait silencieusement.
  // On retire seulement le message de chargement, et on insere le lecteur AVANT
  // la bande pour garder l ordre lecteur puis bande.
  video.addEventListener('loadeddata', () => {
    const loading = zone.querySelector('.video-loading');
    if (!loading) return;
    zone._pendingVideo = null;
    loading.remove();
    zone.insertBefore(video, zone.firstChild);
    video.play().catch(() => {});
  });
  video.addEventListener('error', () => {
    zone._pendingVideo = null;
    const loading = zone.querySelector('.video-loading');
    if (loading) {
      const err = document.createElement('div');
      err.className = 'video-error';
      err.textContent = "Vidéo non disponible — essayez l'audio";
      zone.replaceChild(err, loading);
    }
  });
  // Bande de temps : chargée dès qu'on monte le lecteur, sans attendre la vidéo.
  buildSegmentBand(zone, speakerId, () => video);
}


/* ============================================================================
 * AUDIO PLAYER
 * ============================================================================ */

/**
 * Play or toggle audio for a speaker
 * If no playerZoneId, opens audio in a floating element
 */
function playAudio(speakerId, playerZoneId) {
  if (!playerZoneId) {
    const audio = new Audio(`/api/voice-id/speaker/${speakerId}/audio`);
    audio.play().catch(e => { showError('Audio non disponible'); });
    return;
  }
  const zone = document.getElementById(playerZoneId);
  if (!zone) { showError('Zone lecteur non trouvée'); return; }
  let audioElement = zone.querySelector('audio');
  if (audioElement) {
    if (audioElement.paused) {
      audioElement.play().catch(e => { showError('Erreur lecture audio'); });
    } else {
      audioElement.pause();
    }
  } else {
    audioElement = document.createElement('audio');
    audioElement.controls = true;
    audioElement.src = `/api/voice-id/speaker/${speakerId}/audio`;
    zone.innerHTML = '';
    zone.appendChild(audioElement);
    audioElement.play().catch(e => {
      zone.innerHTML = `<div class="video-error">Audio non disponible</div>`;
    });
  }
  // Bande de temps : chargée dès qu'on monte le lecteur.
  buildSegmentBand(zone, speakerId, () => audioElement);
}


/* ============================================================================
 * SEGMENT TIME BAND (LOT B — qui parle quand dans le fichier)
 * ============================================================================ */

/**
 * Charge les segments d'un speaker et monte la bande de temps sous le lecteur.
 * @param {HTMLElement} zone zone du lecteur
 * @param {number} speakerId identifiant du speaker écouté
 * @param {function():HTMLMediaElement|null} getMedia renvoie l'élément audio/video
 */
async function buildSegmentBand(zone, speakerId, getMedia) {
  let data;
  try {
    const resp = await fetch(`/api/voice-id/speaker/${speakerId}/segments`);
    if (!resp.ok) throw new Error('HTTP ' + resp.status);
    data = await resp.json();
  } catch (e) {
    showError('Bande de temps indisponible pour cette voix');
    return;
  }

  let wrap = zone.querySelector('.vp-segband');
  if (!wrap) {
    wrap = document.createElement('div');
    wrap.className = 'vp-segband';
    zone.appendChild(wrap);
  }
  wrap.innerHTML = '';

  if (!data.has_segments || !data.file_duration_s) {
    const none = document.createElement('div');
    none.className = 'vp-segband-none';
    none.textContent = 'Minutage indisponible pour cette voix';
    wrap.appendChild(none);
    return;
  }

  const target = (data.target_segments || []);
  const ctx = (data.context_segments || []);
  const duration = Number(data.file_duration_s) || 1;

  // Résumé chiffré en français courant.
  const nTotal = Math.round(target.reduce((a, s) => a + (Number(s.end_s) - Number(s.start_s)), 0));
  // Meme regle que la hachure plus bas : 0 concurrent = seule, sinon superposee.
  const nOverlap = target.filter(s => s.is_solo === false || Number(s.n_concurrent_voices) >= 1).length;
  const nTarget = target.length;
  const summary = document.createElement('div');
  summary.className = 'vp-segband-summary';
  summary.textContent =
    `${nTarget} prise${nTarget > 1 ? 's' : ''} de parole · ${fmtBandDur(nTotal)} au total` +
    (nOverlap > 0 ? ` · ${nOverlap} avec une autre voix par-dessus` : '');
  wrap.appendChild(summary);

  const track = document.createElement('div');
  track.className = 'vp-segband-track';
  wrap.appendChild(track);

  const pct = s => `${(Number(s) / duration) * 100}%`;

  // Segments du locuteur visé — couleur pleine et lisible ; les passages avec une
  // autre voix par-dessus portent en plus un classis hachuré (cas ambigu) et
  // indiquent AVEC QUI (nom de personne si identifiée, sinon label non-identifié).
  target.forEach(seg => {
    const b = document.createElement('div');
    // n_concurrent_voices compte les AUTRES voix : 0 = la personne parle seule.
    // Le test doit donc etre >= 1, sinon le cas le plus frequent — une seule voix
    // par-dessus — n etait pas hachure alors que c est justement le cas ambigu.
    const overlap = seg.is_solo === false || Number(seg.n_concurrent_voices) >= 1;
    b.className = 'vp-seg target' + (overlap ? ' overlap' : '');
    b.style.left = pct(seg.start_s);
    b.style.width = pct(seg.end_s - seg.start_s);
    const info = concurrentLabel(seg);
    b.title = `${fmtBandDur(seg.end_s - seg.start_s)}${info ? ' — ' + info : ''}`;
    b.addEventListener('mouseenter', () => { if (info) showBandTip(b, info); });
    b.addEventListener('mouseleave', hideBandTip);
    b.addEventListener('click', (e) => { e.stopPropagation(); seekBand(getMedia(), seg.start_s); if (info) showBandTip(b, info); });
    track.appendChild(b);
  });

  // Contexte : autres locuteurs du même fichier, en fond discret.
  const ctxByLabel = new Map();
  ctx.forEach(s => {
    if (!ctxByLabel.has(s.speaker_label)) ctxByLabel.set(s.speaker_label, []);
    ctxByLabel.get(s.speaker_label).push(s);
  });
  const ctxColors = ['vp-seg-ctx-1', 'vp-seg-ctx-2', 'vp-seg-ctx-3'];
  let ci = 0;
  ctxByLabel.forEach(segs => {
    const cls = ctxColors[ci % ctxColors.length]; ci++;
    segs.forEach(s => {
      const b = document.createElement('div');
      b.className = 'vp-seg ' + cls;
      b.style.left = pct(s.start_s);
      b.style.width = pct(s.end_s - s.start_s);
      b.title = `Autre voix ${s.speaker_label} · ${fmtBandDur(s.end_s - s.start_s)}`;
      b.addEventListener('click', (e) => { e.stopPropagation(); seekBand(getMedia(), s.start_s); });
      track.appendChild(b);
    });
  });

  // Curseur de lecture qui suit la position réelle du media en temps réel.
  const playhead = document.createElement('div');
  playhead.className = 'vp-segband-playhead';
  track.appendChild(playhead);
  const updatePlayhead = () => {
    const media = getMedia();
    const d = media && isFinite(media.duration) ? media.duration : duration;
    const frac = media && isFinite(media.currentTime) ? media.currentTime / d : 0;
    playhead.style.left = `${Math.max(0, Math.min(1, frac)) * 100}%`;
    return false;
  };

  // Barre cliquable : clic n'importe où sur la piste = lecture à cette position.
  track.addEventListener('click', (e) => {
    const rect = track.getBoundingClientRect();
    const frac = (e.clientX - rect.left) / rect.width;
    seekBand(getMedia(), frac * duration);
  });

  // Navigation : boutons précédent / suivant + mode « n'écouter que cette voix ».
  const nav = document.createElement('div');
  nav.className = 'vp-segband-nav';
  wrap.appendChild(nav);

  const prevBtn = document.createElement('button');
  prevBtn.className = 'v2-btn v2-btn-sm secondary';
  prevBtn.textContent = '← Prise précédente';
  prevBtn.addEventListener('click', () => stepBand(getMedia(), target, -1));
  const nextBtn = document.createElement('button');
  nextBtn.className = 'v2-btn v2-btn-sm secondary';
  nextBtn.textContent = 'Prise suivante →';
  nextBtn.addEventListener('click', () => stepBand(getMedia(), target, 1));
  nav.appendChild(prevBtn);
  nav.appendChild(nextBtn);

  const soloBtn = document.createElement('button');
  soloBtn.className = 'v2-btn v2-btn-sm primary';
  soloBtn.textContent = 'N\'écouter que cette voix';
  nav.appendChild(soloBtn);

  let solo = false;
  let activeIdx = -1;
  soloBtn.addEventListener('click', () => {
    const media = getMedia();
    if (!media) return;
    solo = !solo;
    soloBtn.setAttribute('aria-pressed', String(solo));
    soloBtn.classList.toggle('is-active', solo);
    if (solo) {
      // Sauter au premier segment de cette voix qui commence à/passe la position
      // courante ; sinon au premier segment tout court.
      const t = media.currentTime || 0;
      let idx = target.findIndex(s => Number(s.end_s) > t);
      if (idx < 0) idx = 0;
      activeIdx = idx;
      seekBand(media, target[idx].start_s);
      media.play && media.play().catch(() => {});
    }
  });

  // En mode solo : à la fin de chaque passage, on enchaîne le suivant. L'écouteur
  // timeupdate est attaché une fois le media principal disponible, une seule fois.
  let soloBound = false;
  const bindSoloSeek = (media) => {
    if (soloBound || !media) return;
    soloBound = true;
    media.addEventListener('timeupdate', () => {
      if (!solo || activeIdx < 0) return;
      const seg = target[activeIdx];
      if (!seg) return;
      if (media.currentTime >= Number(seg.end_s) - 0.02) {
        const next = target[activeIdx + 1];
        if (next) {
          activeIdx += 1;
          seekBand(media, next.start_s);
        } else {
          solo = false;
          soloBtn.setAttribute('aria-pressed', 'false');
          soloBtn.classList.remove('is-active');
        }
      }
    });
  };

  // Curseur en temps réel : boucle rAF tant que la bande reste dans le DOM.
  const tick = () => {
    if (!document.body.contains(wrap)) return;
    updatePlayhead();
    const media = getMedia();
    if (media && !soloBound && media.readyState >= 1) bindSoloSeek(media);
    requestAnimationFrame(tick);
  };
  requestAnimationFrame(tick);
}

/**
 * Déplace la lecture d'un media vers une seconde donnée.
 */
function seekBand(media, sec) {
  if (!media) return;
  try { media.currentTime = Number(sec); } catch (e) {}
}

/**
 * Saute au segment précédent / suivant du locuteur visé selon la position courante.
 * @param {HTMLMediaElement} media élément lecture
 * @param {Array} target segments du locuteur visé (triés par start_s)
 * @param {number} dir -1 = précédent, +1 = suivant
 */
function stepBand(media, target, dir) {
  if (!media || !target || target.length === 0) return;
  const t = media.currentTime || 0;
  if (dir > 0) {
    const next = target.find(s => Number(s.start_s) > t + 0.1);
    const idx = next ? target.indexOf(next) : 0;
    seekBand(media, target[idx].start_s);
  } else {
    let idx = -1;
    for (let i = 0; i < target.length; i++) {
      if (Number(target[i].start_s) < t - 0.1) idx = i;
    }
    if (idx < 0) idx = target.length - 1;
    seekBand(media, target[idx].start_s);
  }
  if (media.play) media.play().catch(() => {});
}

/**
 * Formate une durée (secondes) pour la bande, en style compact homogène.
 */
function fmtBandDur(sec) {
  const s = Number(sec) || 0;
  if (s >= 60) {
    const m = Math.floor(s / 60);
    const r = Math.round(s % 60);
    return r === 60 ? (m + 1) + ' min' : `${m} min ${r} s`;
  }
  if (s >= 1) return `${Math.round(s)} s`;
  return `${(Math.round(s * 10) / 10).toString().replace('.', ',')} s`;
}

/**
 * Libellé « en même temps que … » pour un segment en chevauchement.
 * Utilise concurrent_speakers (endpoint /segments) : nom de personne quand la voix
 * concurrente est identifiée, sinon speaker_label avec mention « non identifié ».
 * Retourne une chaîne vide si aucun concurrent connu.
 */
function concurrentLabel(seg) {
  const peers = seg && Array.isArray(seg.concurrent_speakers) ? seg.concurrent_speakers : [];
  if (peers.length === 0) return '';
  const names = peers.map(p => {
    if (p.person_name) return p.person_name;
    return `${p.speaker_label || '?'} (non identifié)`;
  });
  const unique = Array.from(new Set(names));
  // Formulation au singulier si une seule voix concurrente, au pluriel sinon.
  return unique.length === 1
    ? 'en même temps que ' + unique[0]
    : 'en même temps que ' + unique.join(' et ');
}

/**
 * Affiche un petit intitulé sous le segment survolé (ou au clic). Un seul tip à la
 * fois, positionné près de l'élément dans la bande. Voir hideBandTip.
 */
function showBandTip(anchorEl, text) {
  hideBandTip();
  const tip = document.createElement('div');
  tip.className = 'vp-segband-tip';
  tip.textContent = text;
  // Élément position:fixed attaché au body pour un positionnement stable au-dessus
  // de la bande, aligné sur le centre du segment survolé.
  const aRect = anchorEl.getBoundingClientRect();
  tip.style.visibility = 'hidden';
  document.body.appendChild(tip);
  const tRect = tip.getBoundingClientRect();
  tip.style.left = `${Math.max(0, aRect.left + aRect.width / 2 - tRect.width / 2)}px`;
  tip.style.top = `${Math.max(0, aRect.top - tRect.height - 8)}px`;
  tip.style.visibility = 'visible';
}

/**
 * Retire le tooltip de la bande s'il existe.
 */
function hideBandTip() {
  const tips = document.querySelectorAll('.vp-segband-tip');
  tips.forEach(t => t.remove());
}


/* ============================================================================
 * CANDIDATE VALIDATION & REJECTION
 * ============================================================================ */

/**
 * Validate a speaker-person candidate pairing
 * After success, refreshes candidate list and stats
 */
async function validateCandidate(speakerId, personId, minScoreValue) {
  try {
    const response = await fetch('/api/voice-id/validate-and-refresh', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ speaker_id: speakerId, person_id: personId, min_score: minScoreValue })
    });
    const data = await response.json();
    if (response.ok && data.status === 'success') {
      const card = document.querySelector(`[data-speaker-id="${speakerId}"]`);
      if (card) { card.classList.add('slideOut'); }
      setTimeout(() => {
        currentCandidates = data.candidates || [];
        if (selectedPersonData) {
          selectedPersonData.n_validated += 1;
          selectedPersonData.n_candidates = data.remaining_candidates || 0;
        }
        if (typeof renderCandidates === 'function') renderCandidates();
        if (typeof updatePersonItemStats === 'function') updatePersonItemStats(personId);
        loadStats();
      }, 300);
    } else {
      showError('Erreur lors de la validation');
    }
  } catch (e) {
    console.error('Error validating candidate:', e);
    showError('Erreur lors de la validation');
  }
}

/**
 * Reject a speaker-person candidate pairing
 * After success, removes card and refreshes stats
 */
async function rejectCandidate(speakerId, personId) {
  try {
    const response = await fetch('/api/voice-id/reject', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ speaker_id: speakerId, person_id: personId })
    });
    if (response.ok) {
      const card = document.querySelector(`[data-speaker-id="${speakerId}"]`);
      if (card) { card.classList.add('slideOut'); }
      setTimeout(() => {
        currentCandidates = currentCandidates.filter(c => c.speaker_id !== speakerId);
        if (selectedPersonData) { selectedPersonData.n_candidates -= 1; }
        if (typeof renderCandidates === 'function') renderCandidates();
        if (typeof updatePersonItemStats === 'function') updatePersonItemStats(personId);
        loadStats();
      }, 300);
    } else {
      showError('Erreur lors du rejet');
    }
  } catch (e) {
    console.error('Error rejecting candidate:', e);
    showError('Erreur lors du rejet');
  }
}


/* ============================================================================
 * SPEAKER ASSIGNMENT & PERSON CREATION
 * ============================================================================ */

/**
 * Assign an unidentified speaker to an existing person
 * After success, refreshes stats and unknown speakers list
 */
async function assignSpeaker(speakerId, personId) {
  try {
    const response = await fetch('/api/voice-id/assign-speaker', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ speaker_id: speakerId, person_id: personId })
    });
    const data = await response.json();
    if (response.ok && data.status === 'success') {
      showSuccess(`Speaker assigné à ${data.person_name}`);
      loadStats();
      if (typeof loadUnknowns === 'function') loadUnknowns();
      document.getElementById('rightPanel').innerHTML = '<div class="empty-state">Speaker identifié avec succès</div>';
    } else {
      showError(data.detail || 'Erreur');
    }
  } catch (e) {
    showError('Erreur réseau');
  }
}

/**
 * Create a new person and assign a speaker to them
 */
async function createPerson(speakerId) {
  const name = document.getElementById('newPersonName').value.trim();
  if (!name) { showError('Nom requis'); return; }
  const dossard = document.getElementById('newPersonDossard').value || null;
  const category = document.getElementById('newPersonCategory').value || null;
  try {
    const response = await fetch('/api/voice-id/create-person', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ name, speaker_id: speakerId, dossard: dossard ? parseInt(dossard) : null, race_category: category })
    });
    const data = await response.json();
    if (response.ok && data.status === 'success') {
      showSuccess(`${data.person_name} créé(e) et speaker assigné`);
      loadStats();
      if (typeof loadUnknowns === 'function') loadUnknowns();
      document.getElementById('rightPanel').innerHTML = '<div class="empty-state">Personne créée avec succès</div>';
    } else {
      showError(data.detail || 'Erreur lors de la création');
    }
  } catch (e) {
    showError('Erreur réseau');
  }
}


/* ============================================================================
 * PERSON SEARCH & FORM RENDERING
 * ============================================================================ */

/**
 * Filter and display person search results based on input
 * Uses allPersonsCache for autocomplete
 */
function filterPersonSearch(inputEl, speakerId) {
  const resultsDiv = document.getElementById('personSearchResults');
  if (!inputEl || !resultsDiv) return;
  const query = inputEl.value.trim().toLowerCase();
  if (query.length < 2) {
    resultsDiv.innerHTML = '<div style="color:#666; font-size:0.8rem; padding:0.25rem;">Tapez au moins 2 caractères...</div>';
    return;
  }
  const matches = allPersonsCache.filter(p => {
    const nameMatch = p.name && p.name.toLowerCase().includes(query);
    const dossardMatch = p.dossard && p.dossard.toString().includes(query);
    return nameMatch || dossardMatch;
  }).slice(0, 15);
  if (matches.length === 0) {
    resultsDiv.innerHTML = '<div style="color:#666; font-size:0.8rem; padding:0.25rem;">Aucun résultat</div>';
    return;
  }
  resultsDiv.innerHTML = matches.map(p => {
    const dossardStr = p.dossard ? ` <span style="color:#888;">#${p.dossard}</span>` : '';
    const roleStr = p.role ? ` <span style="color:#666; font-size:0.75rem;">(${p.role})</span>` : '';
    return `<div class="person-search-result" onclick="assignSpeaker(${speakerId}, ${p.id})"
      style="padding:0.4rem 0.5rem; cursor:pointer; border-bottom:1px solid #333; display:flex; justify-content:space-between; align-items:center;"
      onmouseover="this.style.background='#333'" onmouseout="this.style.background='transparent'">
      <span>${p.name}${dossardStr}${roleStr}</span>
      <button class="action-btn accept-btn" onclick="event.stopPropagation(); assignSpeaker(${speakerId}, ${p.id})"
        style="padding:0.2rem 0.5rem; font-size:0.75rem;">Assigner</button>
    </div>`;
  }).join('');
}

/**
 * Render the create person form in the designated area
 */
function showCreatePersonForm(speakerId) {
  const area = document.getElementById('createPersonArea');
  if (!area) return;
  area.innerHTML = `
    <div class="candidate-card" style="margin-top:1rem; border-color:#4fc3f7;">
      <div style="font-weight:600; color:#e0e0e0; margin-bottom:0.75rem;">Créer une nouvelle personne</div>
      <div style="margin-bottom:0.5rem;">
        <input type="text" id="newPersonName" placeholder="Prénom NOM" style="width:100%; padding:0.5rem; background:#2a2a2a; border:1px solid #444; border-radius:3px; color:#e0e0e0;">
      </div>
      <div style="display:flex; gap:0.5rem; margin-bottom:0.75rem;">
        <input type="number" id="newPersonDossard" placeholder="Dossard" style="width:80px; padding:0.5rem; background:#2a2a2a; border:1px solid #444; border-radius:3px; color:#e0e0e0;">
        <select id="newPersonCategory" style="flex:1; padding:0.5rem; background:#2a2a2a; border:1px solid #444; border-radius:3px; color:#e0e0e0;">
          <option value="">Catégorie...</option>
          <option value="ultimate">Ultimate</option>
          <option value="orga">Orga</option>
          <option value="medical">Médical</option>
          <option value="mecanique">Mécanique</option>
          <option value="presse">Presse</option>
        </select>
      </div>
      <button class="action-btn accept-btn" onclick="createPerson(${speakerId})">Créer et assigner</button>
    </div>
  `;
  document.getElementById('newPersonName').focus();
}


/* ============================================================================
 * UI NOTIFICATIONS
 * ============================================================================ */

/**
 * Show success toast notification
 */
function showSuccess(msg) {
  const div = document.createElement('div');
  div.style.cssText = 'position:fixed; top:1rem; right:1rem; background:#2d5a2d; border:1px solid #81c784; border-radius:4px; padding:1rem; color:#81c784; z-index:999;';
  div.textContent = msg;
  document.body.appendChild(div);
  setTimeout(() => div.remove(), 3000);
}

/**
 * Show error toast notification
 */
function showError(msg) {
  const errorDiv = document.createElement('div');
  errorDiv.style.cssText = 'position: fixed; top: 1rem; right: 1rem; background: #5a2d2d; border: 1px solid #e57373; border-radius: 4px; padding: 1rem; color: #e57373; z-index: 999;';
  errorDiv.textContent = msg;
  document.body.appendChild(errorDiv);
  setTimeout(() => errorDiv.remove(), 4000);
}


/* ============================================================================
 * THRESHOLD & FILTERING
 * ============================================================================ */

/**
 * Handle score threshold slider changes
 * Updates minScore and refreshes relevant lists
 * Calls page-specific render functions if they exist
 */
function onThresholdChange(value) {
  minScore = parseFloat(value);
  document.getElementById('thresholdValue').textContent = value;
  if (typeof renderPersonsList === 'function') renderPersonsList();
  clearTimeout(window.thresholdTimeout);
  window.thresholdTimeout = setTimeout(() => {
    if (typeof selectedPersonId !== 'undefined' && selectedPersonId && typeof loadCandidates === 'function') {
      loadCandidates(selectedPersonId);
    }
    if (typeof fetchUnknownSpeakers === 'function') {
      if (typeof unknownOffset !== 'undefined') unknownOffset = 0;
      if (typeof unknownSpeakers !== 'undefined') unknownSpeakers = [];
      fetchUnknownSpeakers();
    }
  }, 300);
}
