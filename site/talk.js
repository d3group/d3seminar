import {loadConfig, apiUrl} from './api.js';

const byId = id => document.getElementById(id);
const canonical = location.origin + location.pathname + location.search;
const frame = byId('explainer');
let token = new URLSearchParams(location.hash.slice(1)).get('token') || '';
let objectUrl;
let configPromise;
let agendaUrl = new URL('agenda.html', location.href).href;

function resolveMaterialPath() {
  const params = new URLSearchParams(location.search);
  const talkParam = params.get('talk');
  if (talkParam) return '/talks/' + talkParam.replace(/^\/+/, '');
  const pathParam = params.get('path');
  if (pathParam) return pathParam;
  if (location.pathname.startsWith('/talks/')) return location.pathname;
  return '';
}

function updateAgendaLink() {
  const link = new URL(agendaUrl);
  if (token) link.hash = new URLSearchParams({token});
  byId('agenda-link').href = link.href;
}

// Uploaded scripts have an opaque origin, no network access and no access to the parent token.
const policy = "default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; img-src data: blob:; font-src data:; connect-src 'none'; form-action 'none'; base-uri 'none'";

const DEFAULT_AFFILIATION = 'University of Würzburg';
const DEFAULT_SEMINAR_VENUE = 'SR 321, Sanderring 2, University of Würzburg';

function formatTalkDate(iso) {
  if (!iso || !/^\d{4}-\d{2}-\d{2}$/.test(iso)) return iso || '';
  const date = new Date(iso + 'T12:00:00Z');
  if (Number.isNaN(date.getTime())) return iso;
  return new Intl.DateTimeFormat('en-GB', {timeZone:'UTC', weekday:'long', day:'numeric', month:'long', year:'numeric'}).format(date);
}

function formatTalkSchedule(meta) {
  if (meta.start) {
    const start = new Date(meta.start);
    if (!Number.isNaN(start.getTime())) {
      const zone = meta.timezone || 'Europe/Berlin';
      const day = new Intl.DateTimeFormat('en-GB', {timeZone:zone, weekday:'long', day:'numeric', month:'long', year:'numeric'}).format(start);
      const time = value => new Intl.DateTimeFormat('en-GB', {timeZone:zone, hour:'2-digit', minute:'2-digit', hourCycle:'h23'}).format(new Date(value));
      const end = meta.end ? new Date(meta.end) : null;
      const clock = end && !Number.isNaN(end.getTime()) ? `${time(start)}–${time(end)}` : time(start);
      return `${day}, ${clock}`;
    }
  }
  return formatTalkDate(meta.date);
}

function formatTalkVenue(meta) {
  const clean = value => {
    const text = String(value || '').trim();
    return !text || /location to be confirmed|test session/i.test(text) ? '' : text;
  };
  const place = clean(meta.room) || clean(meta.location);
  if (!place) return meta.event_kind === 'onsite' ? DEFAULT_AFFILIATION : DEFAULT_SEMINAR_VENUE;
  return /university of w[üu]rzburg|jmu/i.test(place) ? place : `${place}, ${DEFAULT_AFFILIATION}`;
}

function formatTiming(meta) {
  const parts = [];
  if (meta.presentation_minutes != null) parts.push(`${meta.presentation_minutes} min talk`);
  if (meta.questions_minutes != null) parts.push(`${meta.questions_minutes} min Q&A`);
  return parts.join(' · ');
}

function renderTalkHeader(meta, fallbackName) {
  const header = byId('talk-header');
  if (!meta) { header.hidden = true; return; }
  const title = meta.title || fallbackName || 'Explainer';
  document.title = 'D3 · ' + title;
  byId('material-name').textContent = title;

  const dateEl = byId('talk-date');
  dateEl.textContent = formatTalkSchedule(meta);
  if (meta.start || meta.date) dateEl.setAttribute('datetime', meta.start || meta.date);
  else dateEl.removeAttribute('datetime');

  const eventEl = byId('talk-event');
  eventEl.textContent = meta.event_name || '';
  eventEl.hidden = !meta.event_name;

  const badge = byId('talk-visibility');
  const isPublic = meta.visibility === 'public';
  badge.textContent = isPublic ? 'Public' : 'Internal';
  badge.classList.toggle('is-public', isPublic);

  const presenter = meta.name || (Array.isArray(meta.presenters) ? meta.presenters.join(' & ') : '');
  byId('talk-presenter').textContent = presenter;
  const affiliation = meta.affiliation || DEFAULT_AFFILIATION;
  const affiliationEl = byId('talk-affiliation');
  affiliationEl.textContent = presenter && affiliation ? ` (${affiliation})` : '';

  byId('talk-title').textContent = title;

  const locationEl = byId('talk-location');
  const venue = formatTalkVenue(meta);
  locationEl.textContent = venue;
  locationEl.hidden = !venue;

  const timing = formatTiming(meta);
  const timingEl = byId('talk-timing');
  timingEl.textContent = timing;
  timingEl.hidden = !timing;

  const abstractBox = byId('talk-abstract');
  abstractBox.replaceChildren();
  const rawAbstract = (meta.abstract || '').trim();
  if (rawAbstract) {
    for (const para of rawAbstract.split(/\r?\n\s*\r?\n/)) {
      const cleaned = para.replace(/\r?\n+/g, ' ').trim();
      if (!cleaned) continue;
      const p = document.createElement('p');
      p.textContent = cleaned;
      abstractBox.append(p);
    }
  } else {
    const p = document.createElement('p');
    p.className = 'talk-abstract-empty';
    p.textContent = 'Abstract to follow.';
    abstractBox.append(p);
  }
  header.hidden = false;
}

async function ensureConfig() {
  if (!configPromise) {
    configPromise = loadConfig().then(config => {
      if (config.site_url) {
        try { agendaUrl = new URL('agenda.html', config.site_url).href; } catch {}
      }
      updateAgendaLink();
      return config;
    });
  }
  return configPromise;
}

async function openExplainer() {
  updateAgendaLink();
  byId('status').textContent = '';
  byId('invitation-form').hidden = true;
  byId('talk-header').hidden = true;
  byId('pdf-actions').hidden = true;
  frame.hidden = true;
  byId('access').hidden = false;
  byId('access-title').textContent = 'Opening the explainer…';
  try {
    const materialPath = resolveMaterialPath();
    if (!materialPath) throw new Error('This explainer address is incomplete.');
    const config = await ensureConfig();
    if (config.service_status !== 'ready') {
      throw new Error('The explainer service is temporarily unavailable. Please try again shortly.');
    }
    const headers = token ? {'X-Invitation-Token':token} : {};
    const query = new URLSearchParams({path:materialPath});
    const [response, metaResponse] = await Promise.all([
      fetch(apiUrl('material') + '?' + query, {headers, credentials:'omit', cache:'no-store', redirect:'error'}),
      fetch(apiUrl('material-meta') + '?' + query, {headers, credentials:'omit', cache:'no-store', redirect:'error'}).catch(() => null)
    ]);
    if (response.status === 401) {
      byId('access-title').textContent = 'Open this internal explainer';
      byId('status').textContent = token ? 'That invitation could not open this material. Use an active invitation for this event.' : '';
      byId('invitation-form').hidden = false;
      return;
    }
    if (!response.ok) throw new Error(response.status === 404 ? 'This explainer is no longer available.' : 'The explainer could not be loaded. Please try again.');
    const disposition = response.headers.get('Content-Disposition') || '';
    const filename = disposition.match(/filename\*=UTF-8''(.+)$/)?.[1];
    const displayFile = filename ? decodeURIComponent(filename) : 'Explainer';
    byId('material-name').textContent = displayFile;
    let meta = null;
    if (metaResponse && metaResponse.ok) {
      try { meta = await metaResponse.json(); } catch {}
    }
    if (!meta) {
      const parts = materialPath.split('/');
      meta = {title: displayFile, date: parts[2] || '', name: '', abstract: '', visibility: 'internal'};
    }
    renderTalkHeader(meta, displayFile);
    if (response.headers.get('Content-Type')?.startsWith('text/html')) {
      const content = await response.text();
      // Reading links open separately, keeping the bookmark and iframe history intact.
      const links = `<script>window.addEventListener('click', event => {
        const link = event.target.closest?.('a[href]');
        if (!link) return;
        const href = link.getAttribute('href');
        if (href.startsWith('#')) {
          event.preventDefault();
          try { document.getElementById(decodeURIComponent(href.slice(1)))?.scrollIntoView(); } catch {}
        } else if (/^https?:/.test(link.href)) { link.target = '_blank'; link.rel = 'noopener noreferrer'; }
      }, true);<\/script>`;
      frame.srcdoc = '<!doctype html><meta http-equiv="Content-Security-Policy" content="' + policy + '"><meta name="referrer" content="no-referrer">' + links + content;
      frame.hidden = false;
      byId('access').hidden = true;
    } else {
      if (objectUrl) URL.revokeObjectURL(objectUrl);
      objectUrl = URL.createObjectURL(await response.blob());
      const link = byId('pdf-download');
      link.href = objectUrl;
      link.download = displayFile;
      byId('pdf-actions').hidden = false;
      byId('access').hidden = true;
    }
  } catch (error) {
    byId('talk-header').hidden = true;
    byId('access-title').textContent = 'Explainer unavailable';
    byId('status').textContent = error.message;
  }
}

byId('invitation-form').addEventListener('submit', event => {
  event.preventDefault();
  const value = byId('invitation').value.trim();
  let candidate = value;
  try { const link = new URL(value); candidate = new URLSearchParams(link.hash.slice(1)).get('token') || ''; } catch {}
  if (!/^[A-Za-z0-9_-]{43}$/.test(candidate)) {
    byId('status').textContent = 'Paste your complete personal invitation link.'; return;
  }
  token = candidate; byId('invitation').value = '';
  history.replaceState(null, '', canonical + '#' + new URLSearchParams({token}));
  openExplainer();
});

byId('copy-link').addEventListener('click', async () => {
  try { await navigator.clipboard.writeText(canonical); byId('copy-status').textContent = 'Link copied. Your personal invitation is not included.'; }
  catch { const input = byId('share-link'); input.value = canonical; input.hidden = false; input.focus(); input.select(); byId('copy-status').textContent = 'Copy this link. It contains no personal invitation.'; }
});
window.addEventListener('hashchange', () => {
  const next = new URLSearchParams(location.hash.slice(1)).get('token') || '';
  if (next !== token) { token = next; openExplainer(); }
});
openExplainer();
