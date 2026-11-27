#!/usr/bin/env python3
"""Manage a small seminar without publishing participant data or mail credentials."""

import argparse
import csv
import fcntl
import hashlib
import html
import json
import os
from pathlib import Path
import re
import secrets
import subprocess
import sys
from datetime import datetime, time, timedelta, timezone
from urllib.parse import urlencode, urlparse
from zoneinfo import ZoneInfo

from api_client import post_json
import mail_templates

ROOT = Path(__file__).resolve().parents[1]
PRIVATE = Path(os.environ.get('D3_DATA_DIR', ROOT / '.private'))
CONFIG = Path(os.environ.get('D3_CONFIG', ROOT / 'site' / 'config.json'))
EVENT_ID = None
EMAIL_PATTERN = r'[^\s@<>\r\n]+@[^\s@<>\r\n]+\.[^\s@<>\r\n]+'
GROUP_SIZES = {'professor':5, 'student':15}


def validate_roles(records):
    if any(record.get('role', '') not in {'', 'member', *GROUP_SIZES} for record in records):
        raise ValueError('Set each participant role to professor or student, or leave it blank until assigned.')
    for role, count in GROUP_SIZES.items():
        if sum(record.get('role') == role for record in records) > count:
            raise ValueError(f'The roster has more than {count} participants with the role {role}.')


def now():
    return datetime.now(timezone.utc).isoformat(timespec='seconds')


def read_json(path):
    with path.open() as stream:
        return json.load(stream)


def save_private(path, data):
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    path.parent.chmod(0o700)
    temporary = path.with_suffix(path.suffix + '.tmp')
    with os.fdopen(os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), 'w') as stream:
        json.dump(data, stream, indent=2, ensure_ascii=False)
        stream.write('\n')
    temporary.replace(path)
    path.chmod(0o600)


def email_address(value):
    value = value.strip().lower()
    if len(value) > 254 or not re.fullmatch(EMAIL_PATTERN, value):
        raise ValueError('Enter a valid email address.')
    return value


def event_data(config, slot):
    event = dict(campaign_id=config['campaign_id'], end=slot['end'], location=config['location'],
                slot_id=slot['id'], start=slot['start'], timezone=config['timezone'], title=config['title'])
    if config.get('daily_hours'):
        event.update(daily_hours=config['daily_hours'], duration_days=config['duration_days'])
    return event


def programme_state(state):
    if not state.get('final_event') or not state.get('programme'):
        return state
    programme = state['programme']
    event = dict(state['final_event'], programme=programme)
    if 'room' in programme:
        event['location'] = programme['room']
    return dict(state, final_event=event)


def active_slots(poll, state):
    disabled = set(state.get('disabled_slot_ids', []))
    return [slot for slot in poll['slots'] if slot['id'] not in disabled]


def digest(value):
    return hashlib.sha256(value.encode()).hexdigest()


def event_revision(event):
    return digest(json.dumps(event, ensure_ascii=False, separators=(',', ':'), sort_keys=True))


def poll_data(config):
    poll = {key: config[key] for key in ('campaign_id', 'title', 'timezone', 'location', 'slots',
                                        'deadline', 'required_participants')}
    if config.get('duration_days'):
        poll['duration_days'] = config['duration_days']
    if config.get('daily_hours'):
        poll['daily_hours'] = config['daily_hours']
    return poll


def event_config(config, event_id=None):
    events = config.get('events', [{'id':'seminar-1', 'name':'Seminar 1'}])
    ids = [event['id'] for event in events]
    if len(set(ids)) != len(ids) or any(not re.fullmatch(r'[a-z0-9-]{1,40}', key) for key in ids):
        raise ValueError('Give each event a unique id using lowercase letters, numbers, and hyphens.')
    event = next((event for event in events if event['id'] == (event_id or ids[0])), None)
    if not event:
        raise ValueError('Unknown event.')
    return dict(config, **{key:value for key,value in event.items() if key != 'id'}, event_id=event['id'])


def event_private(config):
    key = config.get('event_id', 'seminar-1')
    return PRIVATE if key == 'seminar-1' else PRIVATE / 'events' / key


def validate_poll(poll):
    if not isinstance(poll, dict):
        raise ValueError('Invalid poll details.')
    for key in ('campaign_id', 'title', 'timezone', 'location', 'deadline'):
        if not isinstance(poll.get(key), str) or not 1 <= len(poll[key]) <= 300 or '\r' in poll[key] or '\n' in poll[key]:
            raise ValueError('Invalid poll details.')
    ZoneInfo(poll['timezone'])
    deadline = datetime.fromisoformat(poll['deadline'])
    if deadline.tzinfo is None:
        raise ValueError('The response deadline needs a UTC offset.')
    count = poll.get('required_participants')
    if type(count) is not int or not 1 <= count <= 100:
        raise ValueError('Set required_participants to the full group size (1–100).')
    slots = poll.get('slots')
    if not isinstance(slots, list) or not 2 <= len(slots) <= 12:
        raise ValueError('Provide 2–12 candidate times.')
    seen, times, durations = set(), set(), set()
    for slot in slots:
        if not isinstance(slot, dict) or not isinstance(slot.get('id'), str) or not re.fullmatch(r'[A-Za-z0-9_-]{1,60}', slot['id']) or slot['id'] in seen:
            raise ValueError('Give each candidate time a unique id.')
        seen.add(slot['id'])
        start, end = (datetime.fromisoformat(slot[key]) for key in ('start', 'end'))
        if start.tzinfo is None or end.tzinfo is None or end <= start or start <= deadline or start in times:
            raise ValueError('Candidate times must be distinct, after the deadline, and include UTC offsets.')
        times.add(start)
        durations.add(end - start)
    if len(durations) != 1 and not poll.get('duration_days'):
        raise ValueError('Use the same duration for every candidate time.')
    if poll.get('duration_days'):
        if type(poll['duration_days']) is not int or not 1 <= poll['duration_days'] <= 14:
            raise ValueError('Use a whole number of days for the onsite meeting.')
        zone = ZoneInfo(poll['timezone'])
        for slot in slots:
            start, end = (datetime.fromisoformat(slot[key]).astimezone(zone) for key in ('start', 'end'))
            if (end.date() - start.date()).days + 1 != poll['duration_days']:
                raise ValueError('Each onsite option must cover the configured number of calendar days.')
    if 'daily_hours' in poll:
        hours = poll['daily_hours']
        if not poll.get('duration_days') or not isinstance(hours, dict) or set(hours) not in ({'start', 'end'}, {'start', 'end', 'last_day_end'}):
            raise ValueError('Daily hours require a multi-day event and a start and end time.')
        if any(not isinstance(value, str) or not re.fullmatch(r'\d{2}:\d{2}', value) for value in hours.values()):
            raise ValueError('Write daily hours as HH:MM.')
        day_start, day_end = (time.fromisoformat(hours[key]) for key in ('start', 'end'))
        if day_start >= day_end:
            raise ValueError('Daily sessions must end after they start.')
        last_end = time.fromisoformat(hours.get('last_day_end', hours['end']))
        if 'last_day_end' in hours and (poll['duration_days'] < 2 or not day_start < last_end < day_end):
            raise ValueError('The final day must be shorter than a full day and end after it starts.')
        for slot in slots:
            start, end = (datetime.fromisoformat(slot[key]).astimezone(ZoneInfo(poll['timezone'])) for key in ('start', 'end'))
            if start.time() != day_start or end.time() != last_end:
                raise ValueError('Each onsite option must match the configured daily hours.')


def daily_hours_label(hours):
    full = f'{hours["start"]}–{hours["end"]}'
    if hours.get('last_day_end'):
        return f'{full}; final day {hours["start"]}–{hours["last_day_end"]}'
    return full + ' each day'


def when(slot, timezone_name, daily_hours=None):
    start = datetime.fromisoformat(slot['start']).astimezone(ZoneInfo(timezone_name))
    end = datetime.fromisoformat(slot['end']).astimezone(ZoneInfo(timezone_name))
    daily_hours = daily_hours or slot.get('daily_hours')
    if daily_hours:
        return f'{start:%A, %d %B %Y} to {end:%A, %d %B %Y}, {daily_hours_label(daily_hours)} ({timezone_name})'
    if start.date() != end.date():
        return f'{start:%A, %d %B %Y, %H:%M} to {end:%A, %d %B %Y, %H:%M} ({timezone_name})'
    return f'{start:%A, %d %B %Y}, {start:%H:%M}–{end:%H:%M} ({timezone_name})'


def calendar_sessions(event):
    sessions = [(event['campaign_id'], datetime.fromisoformat(event['start']), datetime.fromisoformat(event['end']), event['title'])]
    buffer = event.get('calendar_buffer_minutes', 0)
    if not isinstance(buffer, int) or isinstance(buffer, bool) or not 0 <= buffer <= 60:
        raise ValueError('Calendar buffer must be between 0 and 60 minutes.')
    if buffer and not event.get('daily_hours'):
        uid, start, end, title = sessions[0]
        sessions[0] = (uid, start, end + timedelta(minutes=buffer), title)
    if event.get('daily_hours'):
        zone = ZoneInfo(event['timezone'])
        first_day = datetime.fromisoformat(event['start']).astimezone(zone).date()
        sessions = []
        for index in range(event['duration_days']):
            day = first_day + timedelta(days=index)
            hours = event['daily_hours']
            finish = hours.get('last_day_end', hours['end']) if index == event['duration_days'] - 1 else hours['end']
            start, end = (datetime.combine(day, time.fromisoformat(value), tzinfo=zone) for value in (hours['start'], finish))
            sessions.append((f'{event["campaign_id"]}-day-{index + 1}', start, end, f'{event["title"]} (day {index + 1})'))
    return sessions


def calendar_bytes(event, created_at=None, organizer=None, attendee=None):
    def stamp(value):
        return value.astimezone(timezone.utc).strftime('%Y%m%dT%H%M%SZ')
    def escape(value):
        return value.replace('\\', '\\\\').replace('\r', '').replace('\n', '\\n').replace(',', '\\,').replace(';', '\\;')
    sessions = calendar_sessions(event)
    rsvp = event.get('calendar_rsvp', True)
    if not isinstance(rsvp, bool):
        raise ValueError('Calendar RSVP must be true or false.')
    lines = ['BEGIN:VCALENDAR', 'VERSION:2.0', 'PRODID:-//D3//Seminar//EN']
    if organizer and attendee:
        if len(sessions) != 1:
            raise ValueError('Send each separate meeting as its own calendar invitation.')
        lines.append('METHOD:REQUEST')
    for uid, start, end, title in sessions:
        updated = event.get('calendar_updated_at') or created_at
        created = datetime.fromisoformat(updated) if updated else datetime.now(timezone.utc)
        lines.extend(['BEGIN:VEVENT', f'UID:{uid}@d3seminar', f'DTSTAMP:{stamp(created)}',
                      f'DTSTART:{stamp(start)}', f'DTEND:{stamp(end)}', f'SUMMARY:{escape(title)}'])
        if event.get('location'):
            lines.append(f'LOCATION:{escape(event["location"])}')
        if organizer and attendee:
            lines.extend([f'ORGANIZER:mailto:{email_address(organizer)}',
                          f'ATTENDEE;RSVP={str(rsvp).upper()};PARTSTAT=NEEDS-ACTION:mailto:{email_address(attendee)}',
                          f'SEQUENCE:{event.get("calendar_sequence", 0)}', 'TRANSP:OPAQUE'])
        programme = event.get('programme', {})
        description = '\n'.join(programme[key] for key in ('topic', 'presenters', 'agenda') if programme.get(key))
        for label, url in event.get('calendar_links', []):
            description += ('\n\n' if description else '') + label + ': ' + url
        description = event.get('calendar_description', description)
        if description:
            lines.append('DESCRIPTION:' + escape(description))
        lines.extend(['STATUS:CONFIRMED', 'END:VEVENT'])
    lines.extend(['END:VCALENDAR', ''])
    # Fold by bytes so calendar applications also accept long Unicode titles.
    folded = []
    for line in lines:
        part = ''
        for char in line:
            if len((part + char).encode()) > 75:
                folded.append(part)
                part = ' '
            part += char
        folded.append(part)
    return '\r\n'.join(folded).encode()


def validate_site_url(base):
    if not isinstance(base, str) or any(c.isspace() for c in base) or '\\' in base:
        raise ValueError('Use a valid website URL.')
    url = urlparse(base)
    local = url.scheme == 'http' and url.hostname in ('127.0.0.1', 'localhost')
    if (url.scheme != 'https' and not local) or not url.hostname or url.username is not None or url.password is not None or url.query or url.fragment or not url.path.endswith('/'):
        raise ValueError('site_url must be HTTPS, or HTTP on localhost, and end with /.')
    if url.port is not None and not 1 <= url.port <= 65535:
        raise ValueError('Invalid URL port.')
    return base


def validate_api_url(base):
    validate_site_url(base)
    if urlparse(base).path != '/':
        raise ValueError('api_url must use the backend root and end with /.')
    return base


def load_config():
    programme = read_json(CONFIG)
    for event in programme.get('events', []):
        validate_poll(poll_data(event_config(programme, event['id'])))
    config = event_config(programme, EVENT_ID)
    local_file = PRIVATE / 'settings.json'
    site = os.environ.get('D3_SITE_URL')
    if not site and local_file.exists():
        site = read_json(local_file).get('local_base_url')
    config['site_url'] = validate_site_url(site or config['site_url'])
    api = os.environ.get('D3_API_URL') or (site if site else config.get('api_url'))
    if not api and config.get('backend_url'):
        api = config['backend_url'].removesuffix('api/respond')
    if api:
        config['api_url'] = validate_api_url(api)
        config['backend_url'] = api + 'api/respond'
    if not isinstance(config.get('test_mode'), bool):
        raise ValueError('Set test_mode explicitly to true or false.')
    validate_poll(poll_data(config))
    return config


def settings():
    filename = PRIVATE / 'settings.json'
    if not filename.exists():
        raise ValueError('Run init first.')
    return read_json(filename)


def initialize(args):
    if (PRIVATE / 'settings.json').exists():
        raise ValueError('Already initialized; use configure to change settings.')
    address = email_address(args.email)
    load_config()
    save_private(PRIVATE / 'settings.json', {
        'sender_email': address, 'sender_name': args.name, 'smtp_username': args.smtp_user or '',
        'smtp_host': 'mailmaster.uni-wuerzburg.de', 'smtp_port': 465,
        'test_recipient': address, 'admin_secret': secrets.token_urlsafe(32),
        'local_base_url': 'http://127.0.0.1:8765/',
    })
    with (PRIVATE / 'participants.csv').open('w', newline='') as stream:
        writer = csv.DictWriter(stream, fieldnames=['name', 'email', 'role'])
        writer.writeheader()
        writer.writerow(dict(name=args.name, email=address, role=getattr(args, 'role', '')))
    (PRIVATE / 'participants.csv').chmod(0o600)
    prepare(argparse.Namespace(csv=None))
    print('Created private settings and a participant list containing only your test address.')


def configure(args):
    local = settings()
    if args.smtp_user:
        local['smtp_username'] = args.smtp_user
    if args.local:
        local['local_base_url'] = 'http://127.0.0.1:8765/'
    save_private(PRIVATE / 'settings.json', local)
    print('Settings updated. No password is stored.')


def prepare(args):
    config, local = load_config(), settings()
    directory = event_private(config)
    source = Path(args.csv) if args.csv else PRIVATE / 'participants.csv'
    with source.open(newline='') as stream:
        participants = list(csv.DictReader(stream))
    if not 1 <= len(participants) <= 100:
        raise ValueError('The participant list must contain 1–100 people.')
    state_file = directory / 'invitations.json'
    previous = read_json(state_file) if state_file.exists() else []
    by_email = {record['email']: record for record in previous}
    shared_file = PRIVATE / 'invitations.json'
    shared = {r['email']:r for r in read_json(shared_file)} if shared_file.exists() else {}
    records, seen = [], set()
    for participant in participants:
        address = email_address(participant['email'])
        if address in seen:
            raise ValueError('Duplicate participant email.')
        seen.add(address)
        name = participant['name'].strip()
        if not name or len(name) > 120 or any(char in name for char in '\r\n'):
            raise ValueError('Each participant needs a name of 1–120 characters.')
        if config['test_mode'] and address != local['test_recipient']:
            raise ValueError('Test mode allows only the test recipient. No invitations were changed.')
        poll = poll_data(config)
        revision = event_revision(poll)
        old = by_email.get(address)
        identity = old or shared.get(address)
        role = participant.get('role', (identity or {}).get('role', '')).strip().lower()
        role = 'student' if role == 'phd' else role
        if participant.get('id') or participant.get('token'):
            supplied = {key:participant.get(key, '').strip() for key in ('id', 'token')}
            if not re.fullmatch(r'[a-f0-9]{24}', supplied['id']) or not re.fullmatch(r'[A-Za-z0-9_-]{43}', supplied['token']):
                raise ValueError('Provide a valid user id and personal token together.')
            if identity and any(identity[key] != supplied[key] for key in supplied):
                raise ValueError('The CSV must preserve the existing personal invitation identity.')
            identity = identity or supplied
        records.append(dict(id=identity['id'] if identity else secrets.token_hex(12), name=name, email=address, role=role,
                            token=identity['token'] if identity else secrets.token_urlsafe(32),
                            revision=revision, poll=poll,
                            deliveries=old.get('deliveries', {}) if old else {}))
    for field in ('id', 'token'):
        if len({record[field] for record in records}) != len(records):
            raise ValueError('Duplicate participant ' + field + '.')
    validate_roles(records)
    if previous and previous != records:
        save_private(directory / 'history' / (datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S%f') + '-invitations.json'), previous)
    save_private(state_file, records)
    print(f'{config.get("name", config["title"])}: prepared {len(records)} personal invitation(s). Nothing sent.')


def load_invitations(config):
    records = read_json(event_private(config) / 'invitations.json')
    for record in records:
        if record['revision'] != event_revision(poll_data(config)):
            raise ValueError('Seminar details changed. Run prepare, then sync before sending.')
    return records


def backend(config, action, **data):
    base = os.environ.get('D3_API_URL')
    if not base:
        base = settings().get('local_base_url', '')
        url = urlparse(base)
        if url.scheme != 'http' or url.hostname not in ('127.0.0.1', 'localhost'):
            raise ValueError('Set D3_API_URL explicitly for a hosted backend.')
    validate_api_url(base)
    payload = dict(action=action, event_id=config.get('event_id', 'seminar-1'), secret=settings()['admin_secret'], **data)
    return post_json(base + 'api/admin', payload)


def synchronize(args):
    config = load_config()
    records = load_invitations(config)
    invites = [dict(id=item['id'], name=item['name'], email=item['email'], role=item.get('role', ''), poll=item['poll'], event_id=config.get('event_id', 'seminar-1'),
                    revision=item['revision'], token_hash=digest(item['token']), site_url=config['site_url']) for item in records]
    result = backend(config, 'sync', invites=invites)
    print(f'Synchronized {result["count"]} invitation(s) to local SQLite. Existing responses to unchanged invitations are preserved.')


def status(args):
    config = load_config()
    dashboard = backend(config, 'dashboard')
    responses = dashboard['participants']
    save_private(event_private(config) / 'responses.json', {'fetched_at':now(), 'records':responses})
    for response in responses:
        count = len(response['answers'])
        print(f'{response["name"]}: {count}/{len(dashboard["poll"]["slots"])} options answered')
        if response['comment']:
            print('  ' + response['comment'].replace('\n', '\n  '))
    print('A private snapshot is saved in ' + str(event_private(config) / 'responses.json') + '.')


def open_page(args):
    config = load_config()
    if args.command == 'admin':
        url = config['site_url'] + 'admin.html?' + urlencode(dict(event=config.get('event_id', 'seminar-1'))) + '#' + urlencode(dict(key=settings()['admin_secret']))
    else:
        invite = next(item for item in load_invitations(config) if item['email'] == settings()['test_recipient'])
        url = config['site_url'] + '#' + urlencode(dict(token=invite['token'])) if args.command == 'home' else invitation_url(config, invite)
    if getattr(args, 'print_url', False):
        print(url)
    else:
        subprocess.run(['open', url], check=True)


def invitation_url(config, invite):
    return config['site_url'] + 'event.html?' + urlencode(dict(event=config.get('event_id', 'seminar-1'))) + '#' + urlencode(dict(token=invite['token']))


def message_content(config, local, invite, kind, state=None, later=None, draft=None, calendar_events=None):
    poll = invite['poll']
    state = state or {}
    draft = draft if draft is not None else mail_templates.default_template(kind, config)
    onsite_note = ''
    if config.get('kind') == 'onsite' and kind != 'confirm':
        hours = poll.get('daily_hours')
        timing = f', {daily_hours_label(hours)}' if hours else ''
        onsite_note = f' Each option covers {poll["duration_days"]} consecutive dates{timing}. Please respond for the whole meeting.'
    if kind == 'confirm' or kind in {'present', 'invite'} and state.get('final_event'):
        event = state.get('final_event')
        if not event:
            raise ValueError('Finalize a time for everyone before sending confirmations.')
        details = when(event, poll['timezone'])
        programme = event.get('programme', {})
        details += ''.join('\n' + programme[key] for key in ('topic', 'presenters', 'agenda') if programme.get(key))
    else:
        details = '\n'.join(when(slot, poll['timezone'], poll.get('daily_hours')) for slot in poll['slots'])
    deadline = datetime.fromisoformat(poll['deadline']).astimezone(ZoneInfo(poll['timezone']))
    test_note = 'This is an MVP test sent only to you. All dates below are test options.\n\n' if config['test_mode'] else ''
    presentation_url = config['site_url'] + 'agenda.html?' + urlencode(dict(present=config.get('event_id', 'seminar-1'))) + '#' + urlencode(dict(token=invite['token']))
    programme_url = config['site_url'] + '#' + urlencode(dict(token=invite['token']))
    links = {invitation_url(config, invite):'Open your personal invitation', programme_url:'View all events', presentation_url:'Add your presentation'}
    later_options = ''
    if kind == 'present':
        if invite.get('role') != 'student':
            raise ValueError('Presentation nudges are for students only.')
        if later:
            later_options = 'Not ready for the next seminar? Reserve a later seminar with a provisional title. You can develop it into a full talk later.\n'
            for event in later:
                link = config['site_url'] + 'agenda.html?' + urlencode(dict(present=event['id'], placeholder='1')) + '#' + urlencode(dict(token=invite['token']))
                later_options += event['name'] + ': ' + link + '\n'
                links[link] = 'Reserve ' + event['name']
        else:
            later_options = 'If you cannot present at this seminar, please contact me to plan a contribution.'
    values = dict(name=invite['name'], first_name=invite['name'].strip().split()[0], event_name=config.get('name', poll['title']),
                  semester=config.get('semester', ''), schedule=details,
                  location=state['final_event']['location'] if kind == 'confirm' else poll['location'],
                  deadline=f'{deadline:%A, %d %B %Y at %H:%M} ({poll["timezone"]})', onsite_note=onsite_note,
                  invitation_link=invitation_url(config, invite), programme_link=programme_url, presentation_link=presentation_url,
                  later_options=later_options.strip(), sender_name=local['sender_name'], sender_email=local['sender_email'])
    subject, body = mail_templates.render(draft, kind, values)
    subject = ('[TEST] ' if config['test_mode'] else '') + subject
    body = test_note + body.strip() + '\n\nPlease keep your personal links private; anyone with them can update your responses and presentations.\n'
    bold = r'\*\*([^\n]+?)\*\*'
    safe_body = re.sub(bold, r'<strong>\1</strong>', html.escape(body))
    body = re.sub(bold, r'\1', body)
    for link, label in links.items():
        safe_body = safe_body.replace(html.escape(link), '<a href="' + html.escape(link, quote=True) + '">' + html.escape(label) + '</a>')
    paragraphs = ''.join('<p style="margin:0 0 18px">' + paragraph.replace('\n', '<br>') + '</p>'
                         for paragraph in safe_body.strip().split('\n\n'))
    html_body = ('<html><body><div style="font:15px/1.7 Arial,sans-serif;max-width:600px;color:#152d35">'
                 + paragraphs + '</div></body></html>')
    attachments = []
    if kind in {'confirm', 'invite'} and state.get('final_event'):
        scheduled = calendar_events or [dict(event=state['final_event'], finalized_at=state.get('finalized_at'))]
        for meeting in scheduled:
            event = meeting['event']
            event_id = meeting.get('event_id', config.get('event_id', 'seminar-1'))
            calendar_links = [(label, config['site_url'] + 'agenda.html?' + urlencode({key:event_id})
                               + '#' + urlencode(dict(token=invite['token'])))
                              for label, key in [('View agenda', 'event'), ('Add your talk', 'present')]]
            sessions = calendar_sessions(event)
            for uid, start, end, title in sessions:
                single = {key:value for key,value in event.items() if key not in {'daily_hours', 'duration_days', 'calendar_buffer_minutes'}}
                single.update(campaign_id=uid, start=start.isoformat(), end=end.isoformat(), title=title, calendar_links=calendar_links)
                if len(scheduled) == len(sessions) == 1:
                    single['calendar_description'] = body
                attachments.append(dict(name='d3-seminar.ics', method='REQUEST', links=calendar_links, calendar_buffer_minutes=event.get('calendar_buffer_minutes', 0),
                    content=calendar_bytes(single, meeting.get('finalized_at'), local['sender_email'], invite['email']).decode()))
        if len(attachments) > 1:
            for index, attachment in enumerate(attachments, 1):
                attachment['name'] = f'd3-seminar-{index}.ics'
    return dict(to=invite['email'], subject=subject, body=body, html=html_body, attachments=attachments)


def eligible(invite, response, kind, state=None):
    if kind not in {'initial', 'invite', 'remind', 'confirm', 'present'}:
        return False
    deliveries = invite.get('deliveries', {})
    state = state or {}
    answers = {key:value for key,value in (response or {}).get('answers', {}).items() if value in {'available', 'unavailable'}}
    revision = invite['revision']
    initial_key = 'initial:' + invite['poll']['campaign_id']
    key = initial_key if kind == 'initial' else kind + ':' + revision
    if kind == 'confirm':
        if not state.get('final_event'):
            return False
        key = 'confirm:' + state['finalized_at']
    elif kind == 'present':
        if invite.get('role') != 'student':
            return False
    elif kind == 'invite' and state.get('final_event'):
        key = 'confirm:' + state['finalized_at']
    else:
        if state.get('final_event') or state.get('availability_closed'):
            return False
        if kind == 'remind' and all(answers.get(slot['id']) for slot in active_slots(invite['poll'], state)):
            return False
        if kind == 'remind' and not any(deliveries.get(key, {}).get('status') == 'sent' for key in ('invite:' + revision, initial_key)):
            return False
    return key if key not in deliveries else False


def main():
    global EVENT_ID
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--event', default='seminar-1', help='Event id, or all for prepare, sync, and status')
    commands = parser.add_subparsers(dest='command', required=True)
    init = commands.add_parser('init', help='Create private settings and one test participant')
    init.add_argument('--email', required=True)
    init.add_argument('--name', required=True)
    init.add_argument('--smtp-user')
    init.add_argument('--role', choices=['professor', 'student'], default='')
    init.set_defaults(run=initialize)
    config = commands.add_parser('configure')
    config.add_argument('--local', action='store_true', help='Use the backend at http://127.0.0.1:8765')
    config.add_argument('--smtp-user')
    config.set_defaults(run=configure)
    prepare_cmd = commands.add_parser('prepare', help='Create or refresh invitation links from a CSV')
    prepare_cmd.add_argument('--csv')
    prepare_cmd.set_defaults(run=prepare)
    commands.add_parser('sync', help='Register invitation hashes with the local SQLite backend').set_defaults(run=synchronize)
    commands.add_parser('status', help='Fetch current participant responses').set_defaults(run=status)
    for command, help_text in [('admin', 'Open the private organizer dashboard'), ('open-test', 'Open your personal test invitation'), ('home', 'Open your personal programme homepage')]:
        page = commands.add_parser(command, help=help_text)
        page.add_argument('--print-url', action='store_true', help='Print the private link instead of opening a browser')
        page.set_defaults(run=open_page)
    args = parser.parse_args()
    PRIVATE.mkdir(exist_ok=True, mode=0o700)
    with (PRIVATE / 'command.lock').open('w') as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            parser.exit(1, 'Another seminar command is running. Please wait.\n')
        try:
            if args.event == 'all':
                if args.command not in {'prepare', 'sync', 'status'}:
                    raise ValueError('Use --event all only with prepare, sync, or status.')
                for event in read_json(CONFIG)['events']:
                    EVENT_ID = event['id']
                    args.run(args)
            else:
                EVENT_ID = args.event
                args.run(args)
        except (ValueError, OSError, KeyError) as error:
            parser.exit(1, f'Error: {error}\n')


if __name__ == '__main__':
    main()
