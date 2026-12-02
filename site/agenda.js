import {apiFetch, loadConfig, apiUrl, serviceNotice} from './api.js';
import {$, element, locationIcon, selectEvent, activeEventId, slotLabel, eventHref, preserveInvitationLinks, loadProgramme, renderProgramme, renderPresentationNudge, agendaSchedule, eventOver, nextSeminar, eventDisclosure} from './shared.js';

const token = new URLSearchParams(location.hash.slice(1)).get('token');
preserveInvitationLinks(token);
let config, entries = [], editingId, editingOwner, saving = false;
const drafts = new Map();
const expandedEvents = new Map();
let requestedEvent = new URLSearchParams(location.search).get('event');
const canPresent = invitation => ['student', 'professor', 'member'].includes(invitation?.role);

function timingLabel(talk) {
  const parts = [];
  if (talk.presentation_minutes != null) parts.push(`${talk.presentation_minutes} min presentation`);
  if (talk.questions_minutes != null) parts.push(`${talk.questions_minutes} min questions`);
  if (parts.length === 2) parts.push(`${talk.presentation_minutes + talk.questions_minutes} min total`);
  return parts.join(' · ');
}

function readTiming() {
  const minutes = id => $(id).value === '' ? null : Number($(id).value);
  return {presentation_minutes:minutes('presentation-minutes'), questions_minutes:minutes('questions-minutes')};
}

function updateTimingTotal() {
  const timing = readTiming();
  const complete = Object.values(timing).every(Number.isInteger) && $('presentation-minutes').validity.valid && $('questions-minutes').validity.valid;
  $('talk-duration-total').textContent = complete ? `${timing.presentation_minutes + timing.questions_minutes} min total` : 'Timings can follow later.';
}

function setStatus(message, kind = '') {
  const status = $('presentation-status');
  status.textContent = message; status.hidden = !message;
  status.classList.toggle('success', kind === 'success'); status.classList.toggle('error', kind === 'error');
}

function showSaved(entry, removed, talk = currentTalk()) {
  const heading = removed ? 'Proposal withdrawn.' : talk.status === 'placeholder' ? 'Your placeholder is saved.' : 'Your talk is saved.';
  setStatus(heading, 'success');
  const status = $('presentation-status');
  status.replaceChildren(element('h3', heading), element('p', removed ? entry.event.name : `“${talk.title}” · ${entry.event.name}`));
  if (!removed && timingLabel(talk)) status.append(element('p', timingLabel(talk)));
  const view = element('button', 'View in agenda', 'text-button');
  view.type = 'button'; view.addEventListener('click', closeEditor); status.append(view);
  status.focus({preventScroll:true}); status.scrollIntoView({block:'nearest'});
}

function explainerHref(path, withToken = false) {
  const ref = path.replace(/^\/talks\//, '');
  const url = new URL('talk.html', location.href);
  url.search = '?talk=' + ref;
  if (withToken && token) url.hash = new URLSearchParams({token});
  return url.href;
}

function materialsCell(event, talk, kind) {
  const cell = element('td', '', 'talk-material');
  cell.dataset.label = kind === 'explainer' ? 'Explainer' : 'Slides';
  if (talk[kind + '_url']) {
    const link = element('a', 'Link'); link.href = talk[kind + '_url'];
    link.target = '_blank'; link.rel = 'noopener noreferrer';
    link.setAttribute('aria-label', `${cell.dataset.label} link for ${talk.title}`); cell.append(link);
  }
  const file = talk.files?.[kind];
  if (file) {
    if (file.path) {
      const link = element('a', file.mime.startsWith('text/html') ? 'Open explainer' : 'Open PDF explainer', 'material-download');
      link.href = explainerHref(file.path, true); link.target = '_blank'; link.rel = 'noopener noreferrer'; link.title = file.name;
      cell.append(link); return cell;
    }
    const form = element('form', '', 'material-download');
    form.action = apiUrl('material'); form.method = 'post'; form.target = '_blank'; form.rel = 'noopener';
    for (const [name, value] of Object.entries({...(token ? {token} : {}), event_id:event.id, file_id:file.id})) {
      const input = document.createElement('input'); input.type = 'hidden'; input.name = name; input.value = value; form.append(input);
    }
    const button = element('button', kind === 'explainer' && file.mime.startsWith('text/html') ? 'Open explainer' : 'Download ' + kind, 'text-button');
    button.type = 'submit'; button.title = file.name; form.append(button); cell.append(form);
  }
  return cell;
}

function durationBar(talk) {
  if (talk.presentation_minutes == null || talk.questions_minutes == null) return element('p', timingLabel(talk) || 'Duration to follow', 'talk-duration-pending');
  const timing = element('div', '', 'talk-duration');
  const bar = element('div', '', 'talk-duration-bar');
  bar.setAttribute('role', 'img'); bar.setAttribute('aria-label', timingLabel(talk));
  const labels = element('div', '', 'talk-duration-labels'); labels.setAttribute('aria-hidden', 'true');
  for (const [minutes, kind, label] of [[talk.presentation_minutes, 'presentation', 'talk'], [talk.questions_minutes, 'questions', 'Q&A']]) {
    const segment = element('span', '', 'duration-' + kind); segment.style.flexGrow = minutes;
    if (minutes) bar.append(segment);
    labels.append(element('span', `${minutes} min ${label}`, 'duration-label-' + kind));
  }
  timing.append(bar, labels);
  return timing;
}

function timeCell(event, slot) {
  const cell = element('td', '', 'talk-timeslot'); cell.dataset.label = 'Time slot';
  if (slot.start) {
    cell.append(element('strong', `${slot.start}–${slot.end}`));
    if (event.duration_days > 1) cell.append(element('span', `Day ${slot.day}`));
  } else cell.append(element('span', slot.reason, 'material-pending'));
  return cell;
}

const DEFAULT_AFFILIATION = 'University of Würzburg';
const DEFAULT_SEMINAR_VENUE = 'SR 321, Sanderring 2, University of Würzburg';

function formatVenue(event, room, fallbackLocation = '') {
  const clean = value => {
    const text = String(value || '').trim();
    return !text || /location to be confirmed|test session/i.test(text) ? '' : text;
  };
  const place = clean(room) || clean(fallbackLocation);
  if (!place) return event?.kind === 'onsite' || event?.daily_hours ? DEFAULT_AFFILIATION : DEFAULT_SEMINAR_VENUE;
  return /university of w[üu]rzburg|jmu/i.test(place) ? place : `${place}, ${DEFAULT_AFFILIATION}`;
}

function formatPaperDateOnly(event, finalEvent) {
  const zone = event.timezone || 'Europe/Berlin';
  if (finalEvent) {
    const day = value => new Intl.DateTimeFormat('de-DE', {timeZone:zone, day:'2-digit', month:'2-digit', year:'numeric'}).format(new Date(value));
    if (event.daily_hours) {
      const startDay = day(finalEvent.start), endDay = day(Date.parse(finalEvent.end) - 1);
      return startDay === endDay ? startDay : `${startDay} – ${endDay}`;
    }
    return day(finalEvent.start);
  }
  const month = new Intl.DateTimeFormat('en-GB', {timeZone:zone, month:'long', year:'numeric'});
  return [...new Set((event.slots || []).flatMap(item => [month.format(new Date(item.start)), month.format(new Date(Date.parse(item.end) - 1))]))].join(' · ');
}

function formatPaperDateTime(event, finalEvent, slot = null) {
  const zone = event.timezone || 'Europe/Berlin';
  if (finalEvent) {
    if (event.daily_hours) {
      const base = slotLabel(finalEvent, zone, event.daily_hours);
      return slot?.start ? `${base} · Day ${slot.day}, ${slot.start}–${slot.end}` : base;
    }
    const day = new Intl.DateTimeFormat('en-GB', {timeZone:zone, weekday:'long', day:'numeric', month:'long', year:'numeric'}).format(new Date(finalEvent.start));
    if (slot?.start) return `${day}, ${slot.start}–${slot.end}`;
    const time = value => new Intl.DateTimeFormat('en-GB', {timeZone:zone, hour:'2-digit', minute:'2-digit', hourCycle:'h23'}).format(new Date(value));
    return `${day}, ${time(finalEvent.start)}–${time(finalEvent.end)}`;
  }
  const month = new Intl.DateTimeFormat('en-GB', {timeZone:zone, month:'long', year:'numeric'});
  const months = [...new Set((event.slots || []).flatMap(item => [month.format(new Date(item.start)), month.format(new Date(Date.parse(item.end) - 1))]))].join(' · ');
  return slot?.start ? `${months} · ${slot.start}–${slot.end}` : months;
}

function abstractParagraphs(text) {
  return String(text || '').trim().split(/\r?\n\s*\r?\n/).map(part => part.replace(/\r?\n+/g, ' ').trim()).filter(Boolean);
}

function talkTitleElement(talk, {withToken = false, className = ''} = {}) {
  const strong = element('strong', '', className);
  const href = talk.files?.explainer?.path ? explainerHref(talk.files.explainer.path, withToken) : talk.explainer_url || '';
  if (href) {
    const link = element('a', talk.title, 'talk-title-link');
    link.href = href; link.target = '_blank'; link.rel = 'noopener noreferrer';
    if (talk.files?.explainer?.name) link.title = talk.files.explainer.name;
    strong.append(link);
  } else {
    strong.textContent = talk.title;
  }
  return strong;
}

function talkTable(event, talks, finalEvent, organizer) {
  const over = eventOver(event, finalEvent);
  if (over && !talks.length) return element('p', 'No talks recorded for this event.', 'agenda-empty');
  const table = element('table', '', 'talk-table');
  table.setAttribute('aria-label', 'Talks · ' + event.name);
  const schedule = agendaSchedule(event, talks, finalEvent);
  const head = element('thead', ''), headings = element('tr', '');
  for (const label of ['Presenter', 'Time slot', 'Talk & abstract', 'Slides']) {
    const cell = element('th', label); cell.scope = 'col'; headings.append(cell);
  }
  head.append(headings); table.append(head);
  const body = element('tbody', '');
  const rows = talks.map((talk, index) => ({talk, slot:schedule.slots[index]}));
  if (!over) rows.push(...schedule.open.map(slot => ({slot})));
  rows.sort((a, b) => a.slot.start && b.slot.start
    ? a.slot.day - b.slot.day || a.slot.start.localeCompare(b.slot.start)
    : Number(Boolean(b.slot.start)) - Number(Boolean(a.slot.start)));
  for (const {talk, slot} of rows) {
    const row = element('tr', '', talk ? 'talk-row' : 'agenda-open-slot');
    if (!talk) {
      const name = element('th', '—'); name.scope = 'row'; name.setAttribute('aria-label', 'No presenter assigned');
      const details = element('td', '', 'talk-description'); details.colSpan = 2;
      const placeholder = element('div', '', 'agenda-open-placeholder');
      placeholder.append(element('strong', 'Open slot'), element('p', slot.minutes ? `${slot.minutes} min available` : 'Timing to be confirmed'));
      details.append(placeholder); row.append(name, timeCell(event, slot), details); body.append(row);
      continue;
    }
    const name = element('th', ''); name.scope = 'row'; name.dataset.label = 'Presenter';
    row.dataset.presenter = talk.participant_id;
    for (const presenter of talk.presenters || [talk]) {
      const person = element('div', '', 'talk-presenter');
      person.append(element('span', presenter.name));
      if (presenter.email) {
        const email = element('a', presenter.email, 'talk-presenter-email'); email.href = 'mailto:' + encodeURIComponent(presenter.email);
        person.append(email);
      }
      name.append(person);
    }
    if (organizer) {
      const controls = element('div', '', 'talk-order-controls');
      const position = talks.indexOf(talk);
      for (const [direction, label, symbol] of [[-1, 'earlier', '↑'], [1, 'later', '↓']]) {
        const button = element('button', symbol, 'secondary'); button.type = 'button';
        button.dataset.reorder = talk.participant_id;
        button.setAttribute('aria-label', `Move ${talk.name} ${label} in ${event.name}`);
        button.disabled = saving || position + direction < 0 || position + direction >= talks.length;
        button.addEventListener('click', () => moveTalk(event.id, talk.participant_id, direction));
        controls.append(button);
      }
      const destination = element('select', '');
      destination.setAttribute('aria-label', `Destination event for ${talk.name}`);
      const prompt = element('option', 'Move to…'); prompt.value = ''; destination.append(prompt);
      for (const entry of entries.filter(entry => entry.event.id !== event.id && entry.invitation?.is_organizer && !entry.invitation.presentations_locked)) {
        const option = element('option', entry.event.name); option.value = entry.event.id; destination.append(option);
      }
      const move = element('button', 'Move', 'secondary'); move.type = 'button'; move.disabled = true;
      move.dataset.reorder = talk.participant_id;
      move.setAttribute('aria-label', `Move ${talk.name} to selected event`);
      destination.addEventListener('change', () => { move.disabled = saving || !destination.value; });
      move.addEventListener('click', () => moveToEvent(event.id, talk.participant_id, destination.value));
      controls.append(destination, move);
      name.append(controls);
    }
    const details = element('td', '', 'talk-description'); details.dataset.label = 'Talk & abstract';
    details.append(talkTitleElement(talk, {withToken:true}));
    if (talk.presentation_minutes != null || talk.questions_minutes != null) details.append(durationBar(talk));
    const flags = element('div', '', 'talk-flags');
    if (talk.status === 'placeholder' && !over) flags.append(element('span', 'Provisional title', 'talk-visibility'));
    flags.append(element('span', talk.visibility === 'public' ? 'Public' : 'Internal', 'talk-visibility'));
    if (talk.files?.explainer?.path) {
      flags.append(element('span', 'Explainer', 'talk-flag has-explainer'));
      if (talk.explainer_url) {
        const ext = element('a', 'External link', 'talk-ext-link'); ext.href = talk.explainer_url;
        ext.target = '_blank'; ext.rel = 'noopener noreferrer';
        ext.setAttribute('aria-label', `External explainer link for ${talk.title}`);
        flags.append(ext);
      }
    } else if (talk.explainer_url) {
      flags.append(element('span', 'Explainer link', 'talk-flag has-explainer'));
    }
    details.append(flags);
    const paragraphs = abstractParagraphs(talk.abstract);
    if (!paragraphs.length && !over) details.append(element('p', 'Abstract to follow', 'material-pending'));
    const timeslot = timeCell(event, slot);
    row.append(name, timeslot, details, materialsCell(event, talk, 'slides'));
    if (paragraphs.length) {
      row.classList.add('has-abstract');
      name.rowSpan = 2;
      timeslot.rowSpan = 2;
    }
    body.append(row);
    if (paragraphs.length) {
      const abstractRow = element('tr', '', 'talk-abstract-row');
      const abstractCell = element('td', '', 'talk-abstract-cell');
      abstractCell.colSpan = 2;
      const abstract = element('div', '', 'talk-abstract paper-abstract-block');
      abstract.append(element('span', 'Abstract', 'talk-abstract-label paper-abstract-label'), ...paragraphs.map(part => element('p', part)));
      abstractCell.append(abstract); abstractRow.append(abstractCell); body.append(abstractRow);
    }
  }
  table.append(body);
  return table;
}

async function moveTalk(eventId, participantId, direction) {
  if (saving) return;
  const entry = entries.find(entry => entry.event.id === eventId);
  const order = entry.invitation.presentations.map(talk => talk.participant_id);
  const from = order.indexOf(participantId), to = from + direction;
  if (from < 0 || to < 0 || to >= order.length) return;
  [order[from], order[to]] = [order[to], order[from]];
  saving = true;
  document.querySelectorAll('[data-reorder], [data-present]').forEach(button => button.disabled = true);
  const notice = $('agenda-notice'); notice.hidden = false; notice.classList.remove('error');
  notice.textContent = 'Saving running order…';
  try {
    const saved = await result(await apiFetch('admin', {method:'POST', headers:{'Content-Type':'application/json'},
      body:JSON.stringify({action:'reorder_presentations', token, event_id:eventId, ordered_ids:order, version:entry.invitation.presentation_order_version})}));
    entry.invitation.presentations = saved.presentations;
    entry.invitation.presentation_order_version = saved.presentation_order_version;
    notice.textContent = 'Running order saved.';
  } catch (error) { notice.textContent = error.message; notice.classList.add('error'); }
  finally { saving = false; renderAgendas(); }
  document.querySelector(`[data-event="${eventId}"] [data-presenter="${participantId}"] button:not(:disabled)`)?.focus();
}

async function moveToEvent(eventId, participantId, destinationId) {
  if (saving || !destinationId) return;
  const entry = entries.find(entry => entry.event.id === eventId);
  const destination = entries.find(entry => entry.event.id === destinationId);
  rememberDraft();
  const ownTalk = entry.invitation.presentations.find(talk => talk.participant_id === participantId)?.mine;
  if (ownTalk && drafts.has(`${eventId}/${participantId}`)) {
    const notice = $('agenda-notice'); notice.hidden = false; notice.classList.add('error');
    notice.textContent = 'Save your draft before moving this talk to another event.';
    return;
  }
  saving = true;
  document.querySelectorAll('[data-reorder], [data-present]').forEach(button => button.disabled = true);
  const notice = $('agenda-notice'); notice.hidden = false; notice.classList.remove('error');
  notice.textContent = 'Moving talk…';
  try {
    const saved = await result(await apiFetch('admin', {method:'POST', headers:{'Content-Type':'application/json'},
      body:JSON.stringify({action:'move_presentation', token, event_id:eventId, destination_event_id:destinationId,
        participant_id:participantId, version:entry.invitation.presentation_order_version})}));
    entry.invitation = saved.source;
    destination.invitation = saved.destination;
    editingId = null;
    expandedEvents.set(destinationId, true);
    $('presentation-editor').hidden = true;
    const url = new URL(location.href); url.searchParams.delete('present'); history.replaceState(null, '', url);
    notice.textContent = `Talk moved to ${destination.event.name}.`;
  } catch (error) { notice.textContent = error.message; notice.classList.add('error'); }
  finally { saving = false; renderAgendas(); }
}

function presenterList(event, talks, finalEvent = null, room = '') {
  const section = element('section', '', 'public-presenters');
  section.append(element('h3', 'Public talks'));
  const list = element('ul', '');
  const when = formatPaperDateOnly(event, finalEvent);
  const venue = formatVenue(event, room || finalEvent?.location, event.location);
  for (const talk of talks) {
    const row = element('li', '', 'paper-talk');
    if (talk.title) row.append(talkTitleElement(talk, {withToken:false, className:'public-talk-title paper-title'}));
    const author = element('p', '', 'paper-author');
    const affiliation = talk.department
      ? (/würzburg|wuerzburg/i.test(talk.department) ? talk.department : `${talk.department}, ${DEFAULT_AFFILIATION}`)
      : DEFAULT_AFFILIATION;
    author.append(element('strong', talk.name, 'public-talk-presenter'), element('span', affiliation, 'paper-affiliation'));
    row.append(author);
    if (talk.files?.explainer?.path) {
      const flags = element('div', '', 'talk-flags');
      flags.append(element('span', 'Explainer', 'talk-flag has-explainer'));
      row.append(flags);
    }
    const paragraphs = abstractParagraphs(talk.abstract);
    const metaRow = (includeAbstract) => {
      const head = element('div', '', 'paper-abstract-heading');
      if (includeAbstract) head.append(element('span', 'Abstract', 'public-talk-abstract-label paper-abstract-label'));
      if (when) head.append(element('span', when, 'paper-datetime'));
      if (venue) {
        const place = element('span', '', 'paper-venue venue-with-icon');
        place.append(locationIcon(), document.createTextNode(venue));
        head.append(place);
      }
      return head;
    };
    if (paragraphs.length) {
      const abstract = element('div', '', 'public-talk-abstract paper-abstract');
      abstract.append(metaRow(true), ...paragraphs.map(part => element('p', part)));
      row.append(abstract);
    } else if (when || venue) {
      row.append(metaRow(false));
    }
    list.append(row);
  }
  section.append(list);
  return section;
}

function renderEvent(event, invitation, error, publicTalks = [], open = false, publicFinal = null, publicRoom = '') {
  const finalEvent = invitation?.state.final_event || publicFinal;
  const room = invitation?.state.programme?.room || publicRoom || '';
  const over = eventOver(event, finalEvent);
  const row = element('article', '', 'agenda-event'); row.dataset.event = event.id;
  const heading = element('div', '', 'agenda-event-heading');
  const title = element('h2', event.name); title.id = 'agenda-' + event.id; title.tabIndex = -1;
  row.setAttribute('aria-labelledby', title.id); heading.append(title);
  const meta = element('div', '', 'agenda-event-meta');
  meta.append(element('p', formatPaperDateTime(event, finalEvent), 'agenda-timing'));
  const venue = formatVenue(event, room || finalEvent?.location, event.location);
  if (venue) {
    const place = element('p', '', 'agenda-venue venue-with-icon');
    place.append(locationIcon(), document.createTextNode(venue));
    meta.append(place);
  }
  heading.append(meta);
  const content = element('div', '', 'event-content');
  if (invitation) {
    const header = element('div', '', 'agenda-event-header');
    const actions = element('div', '', 'agenda-event-actions');
    const link = element('a', finalEvent ? 'Event details' : 'View event', 'text-link');
    link.href = eventHref(event.id, error ? null : token);
    link.setAttribute('aria-label', `${link.textContent} for ${event.name}`); actions.append(link);
    if (canPresent(invitation) && (!invitation.presentations_locked || invitation.presentation?.title || invitation.editable_presentations?.length)) {
      const edit = element('button', invitation.presentations_locked ? 'View your talk' : invitation.presentation?.title || invitation.editable_presentations?.length ? 'Edit your talk' : 'Add a talk', 'secondary');
      edit.type = 'button'; edit.dataset.present = event.id; edit.disabled = saving;
      edit.addEventListener('click', () => openEditor(event.id)); actions.append(edit);
    }
    header.append(actions);
    if (invitation.is_organizer) {
      const manage = element('a', 'Organize event', 'text-link');
      manage.href = 'admin.html?' + new URLSearchParams({event:event.id}) + '#' + new URLSearchParams({token});
      actions.append(manage);
    }
    content.append(header);
  }
  const details = element('section', '', 'agenda-details');
  const pending = config.service_status !== 'ready';
  if (pending) details.append(element('p', config.service_status === 'pending' ? 'Agenda to follow.' : 'Agenda temporarily unavailable.', 'agenda-empty'));
  else if (error) details.append(element('p', 'This agenda could not be loaded.', 'agenda-empty'));
  else if (finalEvent && invitation) renderProgramme(details, invitation.state.programme, 'h3', {over});
  if (details.childElementCount) content.append(details);
  const talks = invitation?.presentations || publicTalks;
  if (!error && !pending) content.append(invitation ? talkTable(event, talks, finalEvent, invitation.is_organizer && !invitation.presentations_locked)
    : talks.length ? presenterList(event, talks, finalEvent, room) : element('p', 'No public talks yet.', 'agenda-empty'));
  row.append(eventDisclosure(heading, content, open, expanded => expandedEvents.set(event.id, expanded)));
  $('agenda-list').append(row);
  return row;
}

function renderAgendas() {
  $('agenda-list').replaceChildren();
  const programme = entries.map(entry => ({...entry, event:{...selectEvent(config, entry.event.id), ...entry.event, ...entry.invitation?.poll}}));
  const next = nextSeminar(programme);
  programme.forEach(entry => {
    const open = expandedEvents.get(entry.event.id) ?? (entry === programme[0] || entry.event.id === requestedEvent);
    const row = renderEvent(entry.event, entry.invitation, entry.error, entry.presentations, open, entry.final_event, entry.room);
    if (entry === next) row.prepend(element('p', 'Up next!', 'next-seminar-note'));
  });
  renderPresentationNudge($('presentation-nudge'), entries, token);
  if (!$('presentation-editor').hidden) $('presentation-nudge').hidden = true;
}

function selectedEntry() { return entries.find(entry => entry.event.id === $('presentation-event').value); }

function currentTalk() {
  const invitation = entries.find(entry => entry.event.id === editingId)?.invitation;
  return invitation?.editable_presentations?.find(talk => talk.participant_id === editingOwner)
    || (editingOwner === invitation?.participant_id ? invitation?.presentation : null) || {};
}

function draftKey() { return `${editingId}/${editingOwner}`; }

function readCoPresenters() {
  return [...document.querySelectorAll('#co-presenter-options input:checked')].map(input => input.value);
}

function chooseTalk(ownerId) {
  const invitation = selectedEntry().invitation;
  const talks = invitation.editable_presentations || [];
  const ownId = invitation.participant_id;
  const chosen = ownerId || (invitation.presentation?.title ? ownId : talks[0]?.participant_id) || ownId;
  const options = talks.map(talk => ({id:talk.participant_id, title:talk.title}));
  if (!talks.some(talk => talk.participant_id === ownId)) options.push({id:ownId, title:'Add a new talk'});
  $('presentation-talk').replaceChildren();
  for (const item of options) {
    const option = element('option', item.title); option.value = item.id; $('presentation-talk').append(option);
  }
  $('presentation-talk').value = chosen;
  $('talk-choice').hidden = options.length < 2;
  editingOwner = chosen;
}

function visibility() { return document.querySelector('input[name="visibility"]:checked').value; }

function updateVisibilityNote() {
  const provisional = $('talk-placeholder').checked;
  const publicChoice = document.querySelector('input[name="visibility"][value="public"]');
  publicChoice.disabled = provisional;
  if (provisional) document.querySelector('input[name="visibility"][value="internal"]').checked = true;
  if (provisional) {
    $('visibility-note').textContent = 'Provisional topics stay within the group. Update your title and uncheck the provisional option when your talk is ready.';
    return;
  }
  $('visibility-note').textContent = visibility() === 'public'
    ? 'Your title, abstract, presenter names and uploaded explainer will be public. Your slides stay within the group.'
    : 'Only invited participants can see your talk and materials.';
}

function currentFiles() {
  const talk = currentTalk();
  for (const kind of ['explainer', 'slides']) {
    $(kind + '-current').textContent = talk.files?.[kind] ? 'Uploaded: ' + talk.files[kind].name : '';
  }
  $('withdraw-presentation').hidden = !talk.version;
  $('editor-title').textContent = talk.version ? 'Edit your talk' : 'Add your talk';
  if (talk.files?.explainer?.path) {
    const [, , day, slug] = talk.files.explainer.path.split('/');
    $('explainer-date').value = day; $('explainer-slug').value = slug;
  }
  updateExplainerPath(); applyEditWindow();
}

function updateExplainerPath() {
  const day = $('explainer-date').value, slug = $('explainer-slug').value;
  $('explainer-path').textContent = day && slug
    ? new URL('talk.html?talk=' + day + '/' + slug, config?.site_url || location.href).href
    : 'Use lowercase letters, numbers and hyphens.';
}

function applyEditWindow() {
  const entry = selectedEntry(), talk = currentTalk();
  const locked = Boolean(entry.invitation.presentations_locked);
  if (locked) $('editor-title').textContent = 'Your archived talk';
  const deadline = entry.invitation.presentation_edit_deadline;
  const notice = $('talk-edit-window'); notice.hidden = !deadline;
  notice.textContent = locked ? 'Editing closed seven days after the event. You can still make an Internal talk and its explainer Public.'
    : deadline ? 'You can edit your talk until ' + new Intl.DateTimeFormat('de-DE', {dateStyle:'long', timeStyle:'short', timeZone:config.timezone}).format(new Date(deadline)) + '.' : '';
  document.querySelectorAll('#presentation-form input, #presentation-form textarea').forEach(node => node.disabled = saving || locked);
  document.querySelector('input[name="visibility"][value="public"]').disabled = saving || locked || $('talk-placeholder').checked;
  $('explainer-date').readOnly = $('explainer-slug').readOnly = Boolean(talk.files?.explainer?.path);
  $('save-presentation').hidden = locked;
  $('withdraw-presentation').hidden = locked || !talk.version;
  $('publish-presentation').hidden = !locked || !talk.version || talk.visibility === 'public' || talk.status === 'placeholder';
}

function rememberDraft() {
  if (!editingId) return;
  const draft = {title:$('talk-title').value, abstract:$('talk-abstract').value, co_presenter_ids:readCoPresenters(), status:$('talk-placeholder').checked ? 'placeholder' : 'talk', visibility:visibility(), ...readTiming(),
    explainer_url:$('explainer-url').value, slides_url:$('slides-url').value,
    material_date:$('explainer-date').value, material_slug:$('explainer-slug').value,
    uploads:Object.fromEntries(['explainer', 'slides'].map(kind => [kind, [...$(kind + '-file').files]]))};
  const saved = currentTalk();
  const changed = ['title', 'abstract', 'explainer_url', 'slides_url'].some(key => draft[key] !== (saved[key] || ''));
  const timingChanged = ['presentation_minutes', 'questions_minutes'].some(key => draft[key] !== (saved[key] ?? null));
  const presentersChanged = JSON.stringify(draft.co_presenter_ids) !== JSON.stringify(saved.co_presenter_ids || []);
  if (changed || timingChanged || presentersChanged || draft.status !== (saved.status || 'talk') || draft.visibility !== (saved.visibility || 'internal') || Object.values(draft.uploads).some(files => files.length)) drafts.set(draftKey(), draft);
  else drafts.delete(draftKey());
}

function loadEditor() {
  editingId = selectedEntry().event.id;
  const draft = selectedEntry().invitation.presentations_locked ? null : drafts.get(draftKey());
  const talk = draft || currentTalk();
  const people = selectedEntry().invitation.presenter_options || [];
  $('talk-submitter').textContent = people.find(person => person.id === editingOwner)?.name || selectedEntry().invitation.name;
  $('co-presenter-options').replaceChildren();
  for (const person of people.filter(person => person.id !== editingOwner)) {
    const label = element('label', '', 'consent');
    const input = document.createElement('input'); input.type = 'checkbox'; input.value = person.id;
    input.checked = (talk.co_presenter_ids || []).includes(person.id);
    label.append(input, document.createTextNode(person.name)); $('co-presenter-options').append(label);
  }
  $('talk-title').value = talk.title || ''; $('talk-abstract').value = talk.abstract || '';
  $('talk-placeholder').checked = talk.status === 'placeholder';
  $('presentation-minutes').value = talk.presentation_minutes ?? ''; $('questions-minutes').value = talk.questions_minutes ?? '';
  updateTimingTotal();
  document.querySelectorAll('input[name="visibility"]').forEach(input => input.checked = input.value === (talk.visibility || 'internal'));
  updateVisibilityNote();
  $('explainer-date').value = draft?.material_date || selectedEntry().invitation.state.final_event?.start?.slice(0, 10) || new Date().toLocaleDateString('sv-SE', {timeZone:config.timezone});
  $('explainer-slug').value = draft?.material_slug || '';
  for (const kind of ['explainer', 'slides']) {
    $(kind + '-url').value = talk[kind + '_url'] || ''; $(kind + '-file').value = '';
    if (draft?.uploads[kind].length) {
      const transfer = new DataTransfer();
      draft.uploads[kind].forEach(file => transfer.items.add(file)); $(kind + '-file').files = transfer.files;
    }
  }
  currentFiles(); setStatus(draft ? 'Draft restored. Save when ready.' : '');
}

function openEditor(eventId) {
  if (saving || !entries.some(entry => entry.event.id === eventId && canPresent(entry.invitation))) return;
  expandedEvents.set(eventId, true);
  rememberDraft(); $('presentation-event').value = eventId; chooseTalk(); loadEditor();
  $('presentation-editor').hidden = false; $('presentation-nudge').hidden = true;
  const url = new URL(location.href); url.searchParams.set('present', eventId); history.replaceState(null, '', url);
  $('editor-title').focus();
}

function closeEditor() {
  if (saving) return;
  rememberDraft(); $('presentation-editor').hidden = true;
  const url = new URL(location.href); url.searchParams.delete('present'); history.replaceState(null, '', url);
  expandedEvents.set(editingId, true);
  renderAgendas();
  [...document.querySelectorAll('[data-present]')].find(button => button.dataset.present === editingId)?.focus();
}

function updatePresentation(entry, saved) {
  expandedEvents.set(entry.event.id, true);
  entry.invitation.presentation = saved.presentation;
  entry.invitation.editable_presentations = saved.editable_presentations;
  entry.invitation.presentation_contribution = saved.presentation_contribution;
  entry.invitation.presentations = saved.presentations;
  entry.invitation.presentation_order_version = saved.presentation_order_version;
  entry.invitation.is_organizer = saved.is_organizer;
  entry.invitation.presentations_locked = saved.presentations_locked;
  entry.invitation.presentation_edit_deadline = saved.presentation_edit_deadline;
  currentFiles(); renderAgendas();
}

async function result(response) {
  const data = await response.json();
  if (!response.ok || !data.ok) throw new Error(data.error || 'Your presentation could not be saved. Please try again.');
  return data;
}

async function savePresentation(remove = false) {
  if (saving) return;
  const entry = selectedEntry();
  const proposal = {title:$('talk-title').value, abstract:$('talk-abstract').value, co_presenter_ids:readCoPresenters(), status:$('talk-placeholder').checked ? 'placeholder' : 'talk', visibility:visibility(), ...readTiming(),
    explainer_url:$('explainer-url').value, slides_url:$('slides-url').value};
  const files = ['explainer', 'slides'].map(kind => [kind, $(kind + '-file').files[0]]).filter(([, file]) => file);
  const status = $('presentation-status');
  if (!remove && files.length && editingOwner !== entry.invitation.participant_id && !proposal.co_presenter_ids.includes(entry.invitation.participant_id)) {
    setStatus('Upload your materials before removing yourself as a presenter.', 'error'); return;
  }
  if (!remove && files.some(([, file]) => file.size > 20 * 1024 * 1024)) {
    setStatus('Choose files of at most 20 MB each.', 'error'); return;
  }
  if (!remove && files.some(([kind]) => kind === 'explainer') && (!$('explainer-date').value || !$('explainer-slug').value)) {
    setStatus('Choose a date and a URL name for your explainer.', 'error'); return;
  }
  saving = true;
  document.querySelectorAll('#presentation-editor input, #presentation-editor textarea, #presentation-editor select, #presentation-editor button, [data-present]').forEach(node => node.disabled = true);
  $('presentation-form').setAttribute('aria-busy', 'true');
  $('save-presentation').textContent = remove ? 'Withdrawing…' : 'Saving…';
  setStatus(remove ? 'Withdrawing…' : 'Saving your talk…');
  let saved = false;
  try {
    const response = await apiFetch('presentation', {method:'POST', headers:{'Content-Type':'application/json'},
      body:JSON.stringify({token, event_id:entry.event.id, participant_id:editingOwner, version:currentTalk().version || '', presentation:proposal, remove})});
    updatePresentation(entry, await result(response)); saved = true;
    if (!remove) {
      for (const [kind, file] of files) {
        const response = await apiFetch('presentation-upload', {method:'POST', body:file, headers:{
          'X-Invitation-Token':token, 'X-Event-Id':entry.event.id, 'X-Material-Kind':kind,
          'X-File-Name':encodeURIComponent(file.name), 'X-Presentation-Version':currentTalk().version, 'X-Presentation-Owner':editingOwner,
          ...(kind === 'explainer' ? {'X-Material-Date':$('explainer-date').value, 'X-Material-Slug':$('explainer-slug').value} : {})
        }});
        updatePresentation(entry, await result(response)); $(kind + '-file').value = '';
      }
    }
    drafts.delete(draftKey());
    if (remove) { chooseTalk(); loadEditor(); }
    showSaved(entry, remove, proposal);
    if (!remove && !currentTalk().version) {
      editingId = null;
      $('presentation-editor').hidden = true;
      renderAgendas();
      $('agenda-notice').hidden = false;
      $('agenda-notice').textContent = 'Talk saved. You are no longer listed as a presenter for this talk.';
    } else chooseTalk(editingOwner);
  } catch (error) {
    setStatus((saved ? 'Talk saved. Materials could not all be uploaded: ' : remove ? 'Your proposal could not be withdrawn. ' : 'Your talk could not be saved. ') + error.message, 'error');
    status.focus({preventScroll:true}); status.scrollIntoView({block:'nearest'});
  } finally {
    saving = false;
    $('presentation-form').setAttribute('aria-busy', 'false'); $('save-presentation').textContent = 'Save talk';
    document.querySelectorAll('#presentation-editor input, #presentation-editor textarea, #presentation-editor select, #presentation-editor button, [data-present]').forEach(node => node.disabled = false);
    updateVisibilityNote();
    applyEditWindow();
  }
}

function setupEditor() {
  const editable = entries.filter(entry => canPresent(entry.invitation));
  if (!editable.length) return;
  for (const {event} of editable) {
    const option = element('option', event.name); option.value = event.id; $('presentation-event').append(option);
  }
  const requested = new URLSearchParams(location.search).get('present');
  if (editable.some(entry => entry.event.id === requested)) {
    openEditor(requested);
    if (new URLSearchParams(location.search).get('placeholder') === '1' && !selectedEntry().invitation.presentation?.title) {
      $('talk-placeholder').checked = true; updateVisibilityNote();
    }
  }
  $('presentation-event').addEventListener('change', () => openEditor($('presentation-event').value));
  $('presentation-talk').addEventListener('change', () => {
    rememberDraft(); editingOwner = $('presentation-talk').value; loadEditor();
  });
  $('close-editor').addEventListener('click', closeEditor);
  document.querySelectorAll('input[name="visibility"]').forEach(input => input.addEventListener('change', updateVisibilityNote));
  $('talk-placeholder').addEventListener('change', updateVisibilityNote);
  $('presentation-nudge').addEventListener('click', event => {
    const link = event.target.closest('a');
    if (!link || event.ctrlKey || event.metaKey || event.shiftKey || event.altKey) return;
    event.preventDefault(); openEditor(new URL(link.href).searchParams.get('present'));
  });
  $('presentation-form').addEventListener('input', () => { updateTimingTotal(); setStatus('Unsaved changes'); });
  $('presentation-form').addEventListener('invalid', event => { const details = event.target.closest('details'); if (details) details.open = true; }, true);
  $('presentation-form').addEventListener('submit', event => { event.preventDefault(); savePresentation(); });
  $('withdraw-presentation').addEventListener('click', () => savePresentation(true));
}

for (const id of ['explainer-date', 'explainer-slug']) $(id).addEventListener('input', updateExplainerPath);
$('explainer-file').addEventListener('change', () => {
  if (!$('explainer-slug').value && $('explainer-file').files[0]) {
    $('explainer-slug').value = $('explainer-file').files[0].name.replace(/\.[^.]+$/, '').normalize('NFKD').replace(/[\u0300-\u036f]/g, '').toLowerCase().replace(/[^a-z0-9]+/g, '-').replace(/^-|-$/g, '').slice(0, 80).replace(/-$/, '') || 'explainer';
  }
  updateExplainerPath();
});
$('publish-presentation').addEventListener('click', async () => {
  if (saving) return;
  const entry = selectedEntry(); saving = true; $('publish-presentation').disabled = true;
  try {
    const response = await apiFetch('presentation', {method:'POST', headers:{'Content-Type':'application/json'},
      body:JSON.stringify({token, event_id:entry.event.id, participant_id:editingOwner, version:currentTalk().version,
        presentation:{visibility:'public'}})});
    updatePresentation(entry, await result(response)); loadEditor(); setStatus('Your talk and uploaded explainer are now public.', 'success');
  } catch (error) { setStatus(error.message, 'error'); }
  finally { saving = false; $('publish-presentation').disabled = false; applyEditWindow(); }
});

async function start() {
  config = await loadConfig();
  const url = new URL(location.href);
  for (const key of ['event', 'present']) {
    if (url.searchParams.has(key)) url.searchParams.set(key, activeEventId(config, url.searchParams.get(key)));
  }
  history.replaceState(null, '', url);
  requestedEvent = url.searchParams.get('event');
  document.title = 'Agenda · D3 · ' + config.semester;
  entries = config.events.map(event => ({event}));
  if (config.service_status !== 'ready') {
    renderAgendas();
    $('agenda-notice').textContent = serviceNotice(config);
    $('agenda-notice').classList.toggle('error', config.service_status === 'unavailable');
    return;
  }
  if (token) {
    if (!/^[A-Za-z0-9_-]{43}$/.test(token)) throw new Error('Your personal link is incomplete. Please open the full link from your email.');
    entries = await loadProgramme(config, token, false, true);
    if (!entries.some(entry => entry.invitation)) throw new Error('Your invitation could not be loaded. Please reopen your email link or contact Aabhash.');
  } else {
    entries = await Promise.all(config.events.map(async event => {
      try {
        const response = await apiFetch('public-event', {method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify({event_id:event.id})});
        const data = await response.json();
        if (!response.ok || !data.ok) throw new Error(data.error || 'Public talks could not be loaded.');
        return {event:{...event, ...data.poll, slots:data.final_event ? [data.final_event] : data.poll.slots}, presentations:data.presentations, final_event:data.final_event, room:data.room || ''};
      } catch (error) { return {event, error:error.message}; }
    }));
  }
  renderAgendas(); setupEditor();
  const failed = entries.some(entry => entry.error);
  $('agenda-notice').hidden = !failed;
  $('agenda-notice').classList.toggle('error', failed);
  $('agenda-notice').textContent = failed ? 'Some agendas could not be loaded. Please try again.' : '';
  if ($('presentation-editor').hidden) {
    const target = $('agenda-' + new URLSearchParams(location.search).get('event'));
    if (target) {
      target.focus({preventScroll:true});
      target.scrollIntoView({block:'start'});
    }
  }
}

start().catch(error => { $('agenda-notice').hidden = false; $('agenda-notice').textContent = error.message; $('agenda-notice').classList.add('error'); });
window.addEventListener('hashchange', () => location.reload());
window.addEventListener('pageshow', event => { if (event.persisted) location.reload(); });
