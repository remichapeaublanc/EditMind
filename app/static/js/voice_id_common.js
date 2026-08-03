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
 * Play video proxy segment for a speaker in a given file
 * Creates video element with proxy stream from server
 */
function playVideo(fileId, speakerLabel, playerZoneId) {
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
      <span>Génération du proxy vidéo en cours...</span>
      <button onclick="cancelVideoLoad('${playerZoneId}')" style="margin-left:0.5rem;background:#333;border:1px solid #666;color:#aaa;border-radius:4px;padding:0.2rem 0.6rem;cursor:pointer;font-size:0.8rem;">Annuler</button>
    </div>
  `;
  const video = document.createElement('video');
  video.controls = true;
  video.preload = 'auto';
  zone._pendingVideo = video;
  video.src = `/api/proxy/segment?file_id=${fileId}&speaker_label=${encodeURIComponent(speakerLabel)}`;
  video.addEventListener('loadeddata', () => {
    if (!zone.querySelector('.video-loading')) return;
    zone._pendingVideo = null;
    zone.innerHTML = '';
    zone.appendChild(video);
    video.play().catch(() => {});
  });
  video.addEventListener('error', () => {
    zone._pendingVideo = null;
    if (zone.querySelector('.video-loading')) {
      zone.innerHTML = `<div class="video-error">Vidéo non disponible — essayez l'audio</div>`;
    }
  });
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
