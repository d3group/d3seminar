"""Organiser edits and email delivery records."""

import copy
import fcntl
import json
import re
from contextlib import contextmanager
from datetime import datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo

import seminar
from sqlalchemy import select
from models import Invitation, User


def local_datetime(value, zone):
    if not isinstance(value, str) or not re.fullmatch(r'\d{4}-\d{2}-\d{2}T\d{2}:\d{2}', value):
        raise ValueError('Enter a date and time in the event timezone.')
    naive = datetime.fromisoformat(value)
    first = naive.replace(tzinfo=ZoneInfo(zone), fold=0)
    second = first.replace(fold=1)
    if first.astimezone(timezone.utc).astimezone(first.tzinfo).replace(tzinfo=None) != naive or first.utcoffset() != second.utcoffset():
        raise ValueError('This clock time is ambiguous or does not exist because of daylight saving. Choose another time.')
    return first


def write_config(path, config):
    temporary = path.with_suffix('.json.tmp')
    temporary.write_text(json.dumps(config, indent=2, ensure_ascii=False) + '\n')
    temporary.replace(path)


class Organizer:
    def __init__(self, config, stores, config_file, private):
        self.config, self.stores, self.config_file, self.private = config, stores, config_file, private
        with (private / 'command.lock').open('a'):
            pass
        self.journal = private / 'pending-edit.json'
        if self.journal.exists():
            with self.lock():
                edit = seminar.read_json(self.journal)
                poll = stores[edit['event_id']].dashboard()['poll']
                version = 'after' if seminar.event_revision(poll) == edit['revision'] else 'before'
                self.write_edit(edit, version)
                self.reload_config()
                self.journal.unlink()

    @contextmanager
    def lock(self):
        with (self.private / 'command.lock').open('a') as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                raise ValueError('Another organiser action is running. Please wait and try again.') from None
            yield

    def directory(self, event_id):
        return self.stores[event_id].database.parent

    def reload_config(self):
        replacement = seminar.read_json(self.config_file)
        if not isinstance(replacement, dict) or not isinstance(replacement.get('test_mode'), bool):
            raise ValueError('Set test_mode explicitly to true or false.')
        events = replacement.get('events')
        if not isinstance(events, list) or not events:
            raise ValueError('Provide at least one event in the programme.')
        for event in events:
            seminar.validate_poll(seminar.poll_data(seminar.event_config(replacement, event['id'])))
        local = {key:self.config[key] for key in ('site_url', 'api_url', 'backend_url') if key in self.config}
        replacement.update(local)
        seminar.validate_site_url(replacement['site_url'])
        if replacement.get('api_url'):
            seminar.validate_api_url(replacement['api_url'])
        self.config = replacement

    def records(self, event_id):
        path = self.directory(event_id) / 'invitations.json'
        saved = {r['id']:r for r in seminar.read_json(path)} if path.exists() else {}
        with self.stores['seminar-1'].session() as session:
            people = {u.id:u for u in session.scalars(select(User))}
        with self.stores[event_id].session() as session:
            current = self.stores[event_id].records(session)
        records = []
        for record in current:
            if not record['active']:
                continue
            previous, user = saved.get(record['id']), people.get(record['id'])
            token = user.token if user and not user.is_archived else (previous or {}).get('token', '')
            if (user and user.is_archived) or seminar.digest(token) != record['token_hash'] or (
                    not user and (not previous or previous['revision'] != record['revision'])):
                raise ValueError('Invitations and saved responses differ. Prepare and sync the event before continuing.')
            records.append(dict({key:record[key] for key in ('id', 'name', 'email', 'poll', 'revision')},
                                role=record.get('role', ''), token=token, deliveries=(previous or {}).get('deliveries', {})))
        return records

    def preview_schedule(self, event_id, proposal):
        dashboard = self.stores[event_id].dashboard()
        if not dashboard['poll']:
            raise ValueError('Register the event before editing its dates.')
        if dashboard['state'].get('final_event'):
            raise ValueError('This event is finalized. Its dates cannot be changed.')
        if dashboard['state'].get('availability_closed'):
            raise ValueError('Availability is closed. Its candidate dates and saved choices cannot be changed.')
        poll = copy.deepcopy(dashboard['poll'])
        zone = poll['timezone']
        poll['deadline'] = local_datetime(proposal['deadline'], zone).isoformat()
        options = proposal['options']
        if not isinstance(options, list) or not 2 <= len(options) <= 12:
            raise ValueError('Provide 2–12 candidate times.')
        poll['slots'] = []
        for option in options:
            value = option['start']
            if poll.get('daily_hours'):
                value += 'T' + poll['daily_hours']['start']
            start = local_datetime(value, zone)
            if poll.get('daily_hours'):
                last = start.date() + timedelta(days=poll['duration_days'] - 1)
                hours = poll['daily_hours']
                end = datetime.combine(last, time.fromisoformat(hours.get('last_day_end', hours['end'])), tzinfo=start.tzinfo)
            else:
                end = (start.astimezone(timezone.utc) + timedelta(hours=2)).astimezone(start.tzinfo)
            key = option.get('id') or 'option-' + seminar.digest(start.isoformat())[:12]
            poll['slots'].append(dict(id=key, start=start.isoformat(), end=end.isoformat()))
        seminar.validate_poll(poll)
        old_slots = dashboard['poll']['slots']
        resets = any(slot not in poll['slots'] for slot in old_slots) and any(slot not in old_slots for slot in poll['slots'])
        return dict(poll=poll, resets_answers=resets, preview=seminar.event_revision(dict(poll=poll, snapshot=dashboard['snapshot'])),
                    options=[seminar.when(s, zone, poll.get('daily_hours')) for s in poll['slots']])

    def write_edit(self, edit, version):
        write_config(self.config_file, edit[version]['config'])
        seminar.save_private(self.directory(edit['event_id']) / 'invitations.json', edit[version]['invitations'])

    def save_schedule(self, event_id, proposal, preview, confirm_reset):
        with self.lock():
            checked = self.preview_schedule(event_id, proposal)
            if checked['preview'] != preview:
                raise ValueError('The dates or responses changed. Preview the changes again.')
            if checked['resets_answers'] and confirm_reset is not True:
                raise ValueError('Confirm that you want to start a new round before changing candidate dates.')
            poll, store = checked['poll'], self.stores[event_id]
            invitations = self.records(event_id)
            config = seminar.read_json(self.config_file)
            updated_config, updated_invitations = copy.deepcopy(config), copy.deepcopy(invitations)
            event = next(e for e in updated_config['events'] if e['id'] == event_id)
            event.update(slots=poll['slots'], deadline=poll['deadline'])
            revision = seminar.event_revision(poll)
            if all(r['revision'] == revision for r in invitations):
                return dict(resets_answers=False)
            for invite in updated_invitations:
                old_revision = invite['revision']
                unchanged_options = poll['slots'] == invite['poll']['slots']
                invite.update(poll=poll, revision=revision)
                if unchanged_options:
                    for kind in ('invite', 'remind', 'present'):
                        old_key = kind + ':' + old_revision
                        if old_key in invite['deliveries']:
                            invite['deliveries'][kind + ':' + revision] = invite['deliveries'][old_key]
            edit = dict(event_id=event_id, revision=revision, before=dict(config=config, invitations=invitations),
                        after=dict(config=updated_config, invitations=updated_invitations))
            with store.session(write=True) as session:
                dashboard = store.dashboard(session)
                if seminar.event_revision(dict(poll=poll, snapshot=dashboard['snapshot'])) != preview:
                    raise ValueError('Responses changed. Preview the changes again.')
                records, state = store.records(session), store.state(session)
                store.archive(session, records, state)
                slot_ids = {slot['id'] for slot in poll['slots']}
                for record in records:
                    if not record['active']:
                        continue
                    record.update(poll=poll, revision=revision)
                    if checked['resets_answers']:
                        record.update(answers={}, comment='', updated_at='')
                    else:
                        record['answers'] = {key:value for key,value in record['answers'].items() if key in slot_ids}
                    session.get(Invitation, record['id']).data = record
                if checked['resets_answers']:
                    store.write_state(session, {key:value for key,value in state.items() if key.startswith('programme')})
                seminar.save_private(self.journal, edit)
                try:
                    self.write_edit(edit, 'after')
                except OSError:
                    self.write_edit(edit, 'before')
                    self.journal.unlink()
                    raise
            self.reload_config()
            self.journal.unlink()
            return dict(resets_answers=checked['resets_answers'])

    def save_programme(self, event_id, programme, snapshot):
        fields = {'topic':300, 'presenters':500, 'room':300, 'agenda':2000}
        if not isinstance(programme, dict) or set(programme) != set(fields):
            raise ValueError('Provide a topic, presenters, room and agenda.')
        for key, limit in fields.items():
            value = programme[key]
            if not isinstance(value, str) or len(value) > limit or any(ord(c) < 32 and c not in '\n\t' for c in value):
                raise ValueError('Check the programme text and its length.')
        with self.lock(), self.stores[event_id].session(write=True) as session:
            store = self.stores[event_id]
            if store.dashboard(session)['snapshot'] != snapshot:
                raise ValueError('The event changed. Refresh responses before saving its programme.')
            state = store.state(session)
            state.update(programme={key:value.strip() for key,value in programme.items()}, programme_updated_at=seminar.now())
            store.write_state(session, state)

    def upcoming_seminars(self):
        now = datetime.fromisoformat(seminar.now())
        events = []
        for entry in self.config['events']:
            if entry.get('kind') != 'seminar' or entry['id'] not in self.stores:
                continue
            dashboard = self.stores[entry['id']].dashboard()
            if dashboard['state'].get('archived'):
                continue
            poll = dashboard['poll']
            if not poll:
                continue
            final = dashboard['state'].get('final_event')
            slots = [final] if final else poll['slots']
            remaining = [s for s in slots if datetime.fromisoformat(s['end']) > now]
            if remaining:
                events.append((min(s['start'] for s in remaining), entry))
        return [entry for _, entry in sorted(events, key=lambda item:datetime.fromisoformat(item[0]))]

    def active_events(self):
        events = []
        for entry in self.config['events']:
            if entry['id'] not in self.stores:
                continue
            dashboard = self.stores[entry['id']].dashboard()
            if dashboard['state'].get('archived') or not dashboard['poll']:
                continue
            events.append((entry, seminar.event_config(self.config, entry['id']), dashboard))
        return events

    def programme_schedule_text(self):
        lines = []
        for _, config, dashboard in self.active_events():
            name = config.get('name', config['title'])
            poll, state = dashboard['poll'], dashboard['state']
            if state.get('final_event'):
                final = state['final_event']
                timing = seminar.when(final, poll['timezone'], poll.get('daily_hours'))
                room = ((state.get('programme') or {}).get('room') or final.get('location') or '').strip()
                if room and not re.search(r'location to be confirmed|test session', room, re.IGNORECASE):
                    lines.append(f'**{name}:** {timing} · {room}')
                else:
                    lines.append(f'**{name}:** {timing}')
            elif state.get('availability_closed'):
                lines.append(f'**{name}:** Date confirmation to follow')
            else:
                deadline = datetime.fromisoformat(poll['deadline']).astimezone(ZoneInfo(poll['timezone']))
                lines.append(f'**{name}:** Availability open (reply by {deadline:%d %B %Y})')
        return '\n'.join(lines)

    def confirmed_calendars(self):
        now = datetime.fromisoformat(seminar.now())
        calendars = []
        for entry, _, dashboard in self.active_events():
            state = dashboard['state']
            final = state.get('final_event')
            if final and datetime.fromisoformat(final['end']) > now:
                calendars.append(dict(
                    event_id=entry['id'],
                    event=final,
                    finalized_at=state['finalized_at'],
                    participant_ids={person['id'] for person in dashboard['participants']},
                ))
        return calendars

    def provisional_calendar_example(self):
        active = self.active_events()
        if not active:
            return []
        entry, config, dashboard = active[0]
        poll = dashboard['poll']
        return [dict(
            event_id=entry['id'],
            event=seminar.event_data(config, poll['slots'][0]),
            finalized_at=seminar.now(),
            participant_ids=set(),
        )]

    def mail_deliveries(self):
        path = self.private / 'mail_deliveries.json'
        return seminar.read_json(path) if path.exists() else {}

    def save_mail_deliveries(self, deliveries):
        seminar.save_private(self.private / 'mail_deliveries.json', deliveries)

    def mail_queue(self):
        from email_queue import draft
        active = self.active_events()
        if not active:
            raise ValueError('There are no active events for emails.')
        local = seminar.read_json(self.private / 'settings.json')
        sender_name = local['sender_name']
        people = {}
        for entry, config, dashboard in active:
            invitations = self.records(entry['id'])
            if config['test_mode'] and any(r['email'] != local['test_recipient'] for r in invitations):
                raise ValueError('Test mode allows only your test address. No email was sent.')
            responses = {p['id']: p for p in dashboard['participants']}
            open_poll = not dashboard['state'].get('final_event') and not dashboard['state'].get('availability_closed')
            for invite in invitations:
                person = people.setdefault(invite['id'], dict(
                    id=invite['id'],
                    name=invite['name'],
                    email=invite['email'],
                    token=invite['token'],
                    roles=set(),
                    unanswered=False,
                ))
                if invite.get('role'):
                    person['roles'].add(invite['role'])
                if open_poll and not responses.get(invite['id'], {}).get('complete'):
                    person['unanswered'] = True
        saved = draft(self)
        audience = saved['audience']
        include_calendar = bool(saved.get('include_calendar'))
        excluded = set(saved.get('excluded_participant_ids', []))
        template = {key: saved[key] for key in ('subject', 'body')}
        schedule_text = self.programme_schedule_text()
        calendars = self.confirmed_calendars() if include_calendar else []
        deliveries = self.mail_deliveries()
        content_key = 'mail:' + seminar.event_revision(dict(
            subject=template['subject'],
            body=template['body'],
            include_calendar=include_calendar,
            calendar_ids=[(c['event_id'], c['finalized_at']) for c in calendars],
        ))[:24]
        messages = []
        for person in sorted(people.values(), key=lambda item: (item['name'].casefold(), item['id'])):
            if person['id'] in excluded:
                continue
            if audience == 'professors' and 'professor' not in person['roles']:
                continue
            if audience == 'students' and 'student' not in person['roles']:
                continue
            if audience == 'unanswered' and not person['unanswered']:
                continue
            if content_key in deliveries.get(person['id'], {}):
                continue
            person_calendars = [c for c in calendars if person['id'] in c['participant_ids']]
            row = dict(
                id=person['id'],
                key=content_key,
                name=person['name'],
                **seminar.message_content(
                    self.config, local, person, draft=template,
                    schedule_text=schedule_text, calendar_events=person_calendars),
            )
            row['preview'] = seminar.event_revision(dict(
                message=row, sender=local['sender_email'], sender_name=sender_name,
                audience=audience, include_calendar=include_calendar))
            messages.append(row)
        return dict(
            messages=messages,
            audience=audience,
            include_calendar=include_calendar,
            sender=local['sender_email'],
            sender_name=sender_name,
        )

    def preview_mail(self):
        with self.lock():
            return self.mail_queue()

    def claim_mail(self, participant_id, preview, message_id, batch_id=None):
        if not isinstance(message_id, str) or not re.fullmatch(r'<[^<>\s]{1,250}>', message_id):
            raise ValueError('Invalid message identifier.')
        with self.lock():
            if batch_id is not None:
                from email_queue import approved
                if not approved(self, batch_id, participant_id, preview):
                    return dict(claimed=False)
            queue = self.mail_queue()
            row = next((m for m in queue['messages'] if m['id'] == participant_id), None)
            if not row:
                return dict(claimed=False)
            if row['preview'] != preview:
                raise ValueError('The email details changed. Preview the emails again before sending.')
            deliveries = self.mail_deliveries()
            deliveries.setdefault(participant_id, {})[row['key']] = dict(
                status='attempted', at=seminar.now(), message_id=message_id)
            self.save_mail_deliveries(deliveries)
            return dict(claimed=True)

    def finish_mail(self, participant_id, key, message_id):
        with self.lock():
            deliveries = self.mail_deliveries()
            delivery = deliveries.get(participant_id, {}).get(key)
            if not delivery or delivery.get('message_id') != message_id:
                raise ValueError('This email attempt does not match the delivery record.')
            delivery.update(status='sent', sent_at=seminar.now())
            self.save_mail_deliveries(deliveries)
