import {apiFetch, loadConfig, apiUrl, serviceNotice} from './api.js';
import {renderCalendar} from './calendar.js';
import {$, firstName, availabilityCard, availabilityChoice, germanSlotLabel, selectEvent, activeEventId, dailyHoursLabel, preserveInvitationLinks, eventHref, answeredCount, activeSlots, responseComplete, eventFinished, nextEvent, eventOver, loadProgramme, programmeProgress, showSavedResponse, renderProgramme} from './shared.js';
preserveInvitationLinks(new URLSearchParams(location.hash.slice(1)).get('token'));
let config, poll, token, programme = [], saving = false, availabilityCalendar;
let disabledSlots = new Set();
const optionCount = () => poll.slots.filter(slot => !disabledSlots.has(slot.id)).length;
let eventId = new URLSearchParams(location.search).get('event');
const choices = [['available', 'Available'], ['unavailable', 'Unavailable']];
const fmt = (value, options) => new Intl.DateTimeFormat('de-DE', {timeZone:poll.timezone, ...options}).format(new Date(value));
const date = value => fmt(value, {day:'2-digit', month:'2-digit', year:'numeric'});
const time = value => fmt(value, {hour:'2-digit', minute:'2-digit', hourCycle:'h23'});

function notice(message, error = false) {
  $('notice').textContent = message;
  $('notice').classList.toggle('error', error);
  $('notice').hidden = !message;
}

function greet(firstName, message, completed = false) {
  const name = document.createElement('strong');
  const emphasis = document.createElement('em');
  emphasis.textContent = firstName; name.append(emphasis);
  const text = document.createElement('span');
  text.textContent = message;
  text.classList.toggle('preferences-saved', completed);
  $('greeting').replaceChildren('Hello ', name, '. ', text);
}

function renderIntroduction(invitation) {
  const completed = responseComplete(invitation);
  greet(firstName(invitation.name), completed
    ? 'Thank you for setting your preferences.'
    : 'Please mark all the times that work for you', completed);
  $('poll-deadline').hidden = completed;
}

function progress(edited = false) {
  const answered = $('poll-options').querySelectorAll('input:checked:not(:disabled)').length;
  $('answer-progress').textContent = `${answered} of ${optionCount()} options answered. ${answered < optionCount() ? 'You can save now and finish later.' : 'Ready to save.'}`;
  if (edited) {
    $('status-pill').textContent = 'Unsaved changes';
    $('saved-response').hidden = true;
  }
}

function renderJourney() {
  $('journey-progress').textContent = programmeProgress(programme);
  $('journey-events').replaceChildren();
  for (const {event, invitation} of programme) {
    const row = document.createElement('li');
    const label = document.createElement(invitation ? 'a' : 'span');
    label.textContent = event.name;
    if (invitation) label.href = eventHref(event.id, token);
    if (event.id === eventId) label.setAttribute('aria-current', 'step');
    const status = document.createElement('span');
    status.textContent = !invitation ? 'Unavailable' : invitation.state.final_event ? 'Confirmed'
      : invitation.state.availability_closed ? 'Closed' : eventFinished(invitation) ? 'Complete' : invitation.updated_at ? `${answeredCount(invitation)}/${activeSlots(invitation).length} answered` : 'To do';
    row.append(label, status); $('journey-events').append(row);
  }
  $('response-journey').hidden = false;
  const next = nextEvent(programme, eventId);
  $('submit-button').textContent = next ? `Save and continue to ${next.event.name}` : 'Save and return to programme';
  const current = programme.find(entry => entry.event.id === eventId).invitation;
  $('continue-link').hidden = !(current.state.final_event || current.state.availability_closed) || !next;
  if (next) {
    $('continue-link').href = eventHref(next.event.id, token);
    $('continue-link').textContent = `Continue to ${next.event.name}`;
  }
}

async function saveResponse(event) {
  event.preventDefault();
  if (saving || programme.find(entry => entry.event.id === eventId)?.invitation.state.availability_closed) return;
  const advance = event.submitter?.value !== 'stay';
  const form = $('response-form');
  const body = new URLSearchParams(new FormData(form));
  body.set('include_votes', 'true');
  saving = true; form.inert = true; form.setAttribute('aria-busy', 'true');
  $('submit-button').disabled = true; $('save-later').disabled = true;
  notice('Saving your availability…');
  try {
    let response, saved;
    try {
      response = await apiFetch('respond', {method:'POST', headers:{'Content-Type':'application/x-www-form-urlencoded', Accept:'application/json'}, body});
      saved = await response.json();
    } catch {
      throw new Error('Could not confirm the save. Your answers are still here. Please try saving again.');
    }
    if (!response.ok || !saved.ok) throw new Error(saved.error || 'Your response could not be saved. Please try again.');
    const current = programme.find(entry => entry.event.id === eventId);
    Object.assign(current.invitation, saved);
    $('response-version').value = saved.response_version;
    $('comment').value = saved.comment;
    $('status-pill').textContent = 'Saved';
    renderJourney();
    renderIntroduction(current.invitation);
    renderAvailabilityCalendar(current.invitation);
    if (advance) {
      const next = nextEvent(programme, eventId);
      const destination = new URL(next ? eventHref(next.event.id, token) : './#' + new URLSearchParams({token}), location.href);
      destination.searchParams.set('saved', eventId);
      location.assign(destination.href);
    } else {
      const count = answeredCount(current.invitation);
      notice(`Response saved. Your availability is saved for ${count} of ${optionCount()} options.`
        + (count < optionCount() ? ' You can finish the remaining options later.' : ' You can update it here.'));
    }
  } catch (error) {
    notice(error.message, true);
  } finally {
    saving = false; form.inert = false; form.removeAttribute('aria-busy');
    $('submit-button').disabled = false; $('save-later').disabled = false;
  }
}

function renderPoll(answers = {}) {
  const deadline = document.createElement('time');
  deadline.dateTime = poll.deadline;
  deadline.textContent = `${fmt(poll.deadline, {weekday:'long'})}, ${date(poll.deadline)}`;
  $('poll-deadline').replaceChildren('by ', deadline, '.');
  $('poll-options').replaceChildren();
  for (const slot of poll.slots) {
    const fieldset = availabilityCard(slot, poll.timezone, poll.daily_hours);
    fieldset.dataset.slotId = slot.id;
    fieldset.disabled = disabledSlots.has(slot.id);
    fieldset.classList.toggle('is-disabled', fieldset.disabled);
    const heading = fieldset.querySelector('.poll-option-heading');
    const inspect = document.createElement('button');
    inspect.type = 'button'; inspect.className = 'poll-option-heading response-toggle';
    inspect.setAttribute('aria-label', `Show responses for ${germanSlotLabel(slot, poll.timezone, poll.daily_hours)}`);
    inspect.setAttribute('aria-controls', 'votes-' + eventId);
    inspect.setAttribute('aria-expanded', 'false');
    inspect.append(...heading.childNodes); heading.replaceWith(inspect);
    const showResponses = () => {
      if (disabledSlots.has(slot.id)) return;
      availabilityCalendar.showSlot(slot.id, inspect);
      const panel = $('availability-responses').querySelector('.calendar-votes:not([hidden])');
      panel?.scrollIntoView({block:'nearest', behavior:matchMedia('(prefers-reduced-motion: reduce)').matches ? 'instant' : 'smooth'});
    };
    inspect.addEventListener('click', showResponses);
    fieldset.addEventListener('click', event => {
      if (!event.target.closest('button, input, label, a')) showResponses();
    });
    const row = document.createElement('div');
    row.className = 'availability-choices';
    for (const [value, title] of choices) {
      row.append(availabilityChoice(slot.id, value, title, answers[slot.id] === value));
    }
    const clear = document.createElement('button');
    clear.type = 'button'; clear.className = 'clear-answer'; clear.textContent = 'Clear';
    clear.hidden = disabledSlots.has(slot.id);
    clear.setAttribute('aria-label', `Clear answer for ${date(slot.start)} at ${time(slot.start)}`);
    clear.addEventListener('click', () => { row.querySelectorAll('input').forEach(input => input.checked = false); progress(true); });
    fieldset.append(row, clear); $('poll-options').append(fieldset);
  }
  progress();
}

function renderAvailabilityCalendar(invitation) {
  const final = invitation.state.final_event;
  const container = $('availability-calendar');
  container.hidden = false;
  availabilityCalendar = renderCalendar(container, {...config, ...poll}, {
    confirmed:Boolean(final), confirmedSlotId:final?.slot_id, closed:Boolean(invitation.state.availability_closed), disabledSlotIds:invitation.state.disabled_slot_ids, people:invitation.participants,
    responseContainer:final ? null : $('availability-responses'),
    openDate:new URLSearchParams(location.search).get('date'),
    onInspect:slots => {
      const selected = new Set(slots.map(slot => slot.id));
      $('poll-options').querySelectorAll('[data-slot-id]').forEach(card => {
        card.classList.toggle('selected-date-option', selected.has(card.dataset.slotId));
        card.querySelector('.response-toggle').setAttribute('aria-expanded', String(selected.has(card.dataset.slotId)));
      });
    }
  });
}

async function calendar() {
  try {
    const response = await apiFetch('calendar', {method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify({token, event_id:eventId})});
    if (!response.ok) throw new Error('The calendar could not be downloaded. Please reload and try again.');
    const link = document.createElement('a');
    link.href = URL.createObjectURL(await response.blob()); link.download = 'd3-seminar.ics'; link.click();
    setTimeout(() => URL.revokeObjectURL(link.href), 1000);
  } catch (error) { notice(error.message, true); }
}

async function start() {
  token = new URLSearchParams(location.hash.slice(1)).get('token');
  if (!token) {
    location.replace('./?' + new URLSearchParams({event:eventId}));
    return;
  }
  const programmeConfig = await loadConfig();
  const activeId = activeEventId(programmeConfig, eventId);
  if (activeId !== eventId) {
    const url = new URL(location.href); url.searchParams.set('event', activeId); url.searchParams.delete('date');
    history.replaceState(null, '', url);
  }
  eventId = activeId;
  config = selectEvent(programmeConfig, eventId); poll = config;
  document.title = config.name + ' · ' + config.semester;
  $('event-semester').textContent = config.semester;
  $('event-title').textContent = config.name;
  $('event-description').textContent = 'A date will be confirmed once everyone is available.';
  $('event-position').textContent = `${config.events.findIndex(event => event.id === eventId) + 1} of ${config.events.length}`;
  $('event-id').value = eventId;
  if (config.service_status !== 'ready') {
    $('status-pill').textContent = 'Not open';
    $('card-title').textContent = 'Availability';
    $('greeting').textContent = 'Please return to your invitation later.';
    notice(serviceNotice(config), config.service_status === 'unavailable');
    return;
  }
  if (config.kind === 'onsite') {
    $('poll-help').textContent = `Each option covers ${config.duration_days} consecutive dates, ${dailyHoursLabel(config.daily_hours)}. Mark Available if you can attend the whole meeting. If you can attend only part, choose Unavailable and leave a note below.`;
    $('all-available-label').textContent = 'All onsite options work';
  }
  const home = './' + (token ? '#' + new URLSearchParams({token}) : '');
  $('back-home').href = home; document.querySelector('.brand').href = home;
  $('calendar').addEventListener('click', calendar);
  $('response-form').addEventListener('input', () => progress(true));
  for (const answer of ['available', 'unavailable']) {
    $(`all-${answer}`).addEventListener('click', () => {
      $('poll-options').querySelectorAll(`input[value="${answer}"]:not(:disabled)`).forEach(input => input.checked = true); progress(true);
    });
  }
  $('response-form').addEventListener('submit', saveResponse);
  if (!/^[A-Za-z0-9_-]{43}$/.test(token)) throw new Error('This invitation link is incomplete. Please open the full link from your email.');
  programme = await loadProgramme(config, token, true);
  const current = programme.find(entry => entry.event.id === eventId);
  const invitation = current.invitation;
  if (!invitation) throw new Error(current.error || 'Your invitation could not be loaded.');
  renderJourney(); showSavedResponse(programme, token);
  // Read current options from the backend, so existing email links survive a new round.
  poll = invitation.poll; disabledSlots = new Set(invitation.state.disabled_slot_ids || []); renderPoll(invitation.answers);
  renderAvailabilityCalendar(invitation);
  renderIntroduction(invitation);
  $('response-form').action = apiUrl('respond');
  $('token').value = token; $('revision').value = invitation.revision;
  $('response-version').value = invitation.response_version;
  $('comment').value = invitation.comment;
  const state = invitation.state;
  if (state.final_event) {
    $('status-pill').textContent = 'Confirmed';
    $('card-title').textContent = 'Confirmed date';
    greet(firstName(invitation.name), 'We found a time everyone can attend.');
    const event = state.final_event;
    $('final-session').hidden = false;
    $('final-time').textContent = `${germanSlotLabel(event, poll.timezone, poll.daily_hours)} · ${poll.timezone}`;
    $('session-location').textContent = event.location;
    renderProgramme($('final-programme'), state.programme, 'h4', {over:eventOver(poll, event)});
    $('calendar').hidden = false;
    $('poll-deadline').hidden = true;
    notice('The time is finalized. Please contact Aabhash if your availability changes.');
    return;
  }
  $('status-pill').textContent = invitation.updated_at ? 'Saved' : 'Not answered';
  $('response-form').hidden = false;
  if (state.availability_closed) {
    $('status-pill').textContent = 'Closed';
    $('card-title').textContent = 'Your saved availability';
    greet(firstName(invitation.name), 'Availability is closed. Your saved choices are shown below.');
    $('poll-deadline').hidden = true;
    $('poll-help').hidden = true;
    $('response-form').querySelectorAll('input[type="radio"]').forEach(input => input.disabled = true);
    $('poll-options').querySelectorAll('.clear-answer').forEach(button => button.hidden = true);
    $('all-available').parentElement.hidden = true;
    $('submit-button').parentElement.hidden = true;
    $('comment').readOnly = true;
    $('comment').placeholder = '';
    $('comment-hint').textContent = '(saved, read-only)';
    $('answer-progress').textContent = `${answeredCount(invitation)} of ${optionCount()} options answered. No further changes allowed.`;
    notice('Availability is closed. Saved choices and notes are preserved.');
    return;
  }
  const count = answeredCount(invitation);
  notice(invitation.updated_at ? `Your saved answers are shown below (${count}/${optionCount()}). You can update them here.` : 'Nothing is preselected. Save and continue when you’re ready.');

}

start().catch(error => { notice(error.message, true); $('response-form').hidden = true; });
window.addEventListener('hashchange', () => location.reload());
window.addEventListener('pageshow', event => { if (event.persisted) location.reload(); });
