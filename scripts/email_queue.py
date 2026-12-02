"""Organizer-reviewed batches for the on-demand local email sender."""

from collections import Counter
import re
import secrets

from sqlalchemy import select
from models import MailBatch, MailDraft
import seminar
import mail_templates


DRAFT_ID = 'programme'
AUDIENCES = {'all', 'unanswered', 'professors', 'students'}


def draft(organizer):
    default = mail_templates.default_template(organizer.config)
    with organizer.stores['seminar-1'].session() as session:
        saved = session.get(MailDraft, DRAFT_ID)
        data = dict(saved.data) if saved else dict(default, updated_at=None)
        data.setdefault('audience', 'all')
        data.setdefault('include_calendar', False)
    version = seminar.event_revision(dict(id=DRAFT_ID, **data))
    return dict(**data, version=version, default=default,
                presets=mail_templates.PRESETS,
                fields=mail_templates.FIELDS,
                subject_fields=sorted(mail_templates.SUBJECT_FIELDS),
                link_fields=sorted(mail_templates.LINK_FIELDS))


def save_draft(organizer, content, version, audience=None, include_calendar=None):
    mail_templates.validate(content)
    with organizer.lock():
        current = draft(organizer)
        if current['version'] != version:
            raise ValueError('This draft changed in another window. Reload it before saving.')
        audience = current['audience'] if audience is None else audience
        if not isinstance(audience, str) or audience not in AUDIENCES:
            raise ValueError('Choose a valid email audience.')
        include_calendar = current['include_calendar'] if include_calendar is None else include_calendar
        if not isinstance(include_calendar, bool):
            raise ValueError('Choose whether to attach calendar invitations.')
        data = dict(content, audience=audience, include_calendar=include_calendar, updated_at=seminar.now())
        if current.get('excluded_participant_ids'):
            data['excluded_participant_ids'] = current['excluded_participant_ids']
        with organizer.stores['seminar-1'].session(write=True) as session:
            session.merge(MailDraft(id=DRAFT_ID, data=data))
        return draft(organizer)


def example(organizer, content, include_calendar=False):
    mail_templates.validate(content)
    if not isinstance(include_calendar, bool):
        raise ValueError('Choose whether to attach calendar invitations.')
    with organizer.lock():
        local = seminar.read_json(organizer.private / 'settings.json')
        schedule_text = organizer.programme_schedule_text()
        calendars = organizer.confirmed_calendars() if include_calendar else []
        provisional = include_calendar and not calendars
        if provisional:
            calendars = organizer.provisional_calendar_example()
        person = dict(name='Person A', email='person.a@example.org', role='student', token='example-link')
        mail = seminar.message_content(
            organizer.config, local, person, draft=content,
            schedule_text=schedule_text, calendar_events=calendars)
        return dict(mail, sender=local['sender_email'], sender_name=local['sender_name'],
                    provisional=provisional, attachments=[part['name'] for part in mail['attachments']])


def review(plan):
    messages = [dict(id=row['id'], name=row['name'], to=row['to'], subject=row['subject'],
                     body=re.sub(r'(?<=token=)[A-Za-z0-9_-]{43}', '[personal-link]', row['body']),
                     attachments=[part['name'] for part in row['attachments']]) for row in plan['messages']]
    version = seminar.event_revision(dict(
        audience=plan['audience'],
        include_calendar=plan['include_calendar'],
        messages=[m['preview'] for m in plan['messages']]))
    return dict(sender=plan['sender'], audience=plan['audience'],
                include_calendar=plan['include_calendar'], messages=messages, version=version)


def preview(organizer, draft_version=None):
    with organizer.lock():
        if draft_version is not None and draft(organizer)['version'] != draft_version:
            raise ValueError('This draft changed in another window. Reload it before previewing.')
        return review(organizer.mail_queue())


def batches(organizer):
    with organizer.stores['seminar-1'].session() as session:
        return sorted(session.scalars(select(MailBatch.data)), key=lambda batch: (batch['created_at'], batch['id']))


def status(organizer, batch):
    error, plan = '', None
    try:
        plan = organizer.mail_queue()
        current = {row['id']: row for row in plan['messages']}
    except ValueError as caught:
        error, current = str(caught), {}
    deliveries = organizer.mail_deliveries()
    people = []
    for row in batch['recipients']:
        delivery = deliveries.get(row['id'], {}).get(row['key'], {})
        candidate = current.get(row['id'])
        state = delivery.get('status') or (
            'cancelled' if batch.get('cancelled') else 'review' if error else
            'skipped' if not candidate else 'ready' if candidate['preview'] == row['preview'] else 'review')
        people.append(dict(id=row['id'], name=row['name'], to=row['to'], status=state))
    return dict(
        id=batch['id'],
        subject=batch.get('subject') or batch.get('event_name', 'D3 seminar email'),
        audience=batch.get('audience', 'all'),
        include_calendar=batch.get('include_calendar', False),
        created_at=batch['created_at'],
        cancelled=batch.get('cancelled', False),
        recipients=people,
        counts=dict(Counter(p['status'] for p in people)),
        error=error,
    ), plan


def listing(organizer):
    with organizer.lock():
        return [status(organizer, batch)[0] for batch in reversed(batches(organizer))]


def enqueue(organizer, version):
    with organizer.lock():
        plan = organizer.mail_queue()
        if review(plan)['version'] != version:
            raise ValueError('Recipients or email details changed. Preview again before queuing.')
        if not plan['messages']:
            raise ValueError('There are no eligible emails to queue.')
        for batch in batches(organizer):
            if batch.get('cancelled'):
                continue
            if batch['version'] == version:
                return batch['id']
            if status(organizer, batch)[0]['counts'].get('ready'):
                raise ValueError('Cancel the existing queued batch before queuing a new one.')
        batch_id = secrets.token_hex(12)
        subject_preview = plan['messages'][0]['subject']
        data = dict(
            id=batch_id,
            subject=subject_preview,
            audience=plan['audience'],
            include_calendar=plan['include_calendar'],
            created_at=seminar.now(),
            version=version,
            cancelled=False,
            recipients=[{key: row[key] for key in ('id', 'name', 'to', 'key', 'preview')} for row in plan['messages']],
        )
        with organizer.stores['seminar-1'].session(write=True) as session:
            session.add(MailBatch(id=batch_id, data=data))
        return batch_id


def cancel(organizer, batch_id):
    with organizer.lock(), organizer.stores['seminar-1'].session(write=True) as session:
        batch = session.get(MailBatch, batch_id)
        if not batch:
            raise ValueError('Unknown email batch.')
        batch.data = dict(batch.data, cancelled=True)


def approved(organizer, batch_id, participant_id, preview_hash):
    with organizer.stores['seminar-1'].session() as session:
        batch = session.get(MailBatch, batch_id)
        if not batch or batch.data.get('cancelled'):
            return False
        return any(row['id'] == participant_id and row['preview'] == preview_hash for row in batch.data['recipients'])


def sender_preview(organizer):
    plans = []
    with organizer.lock():
        for batch in batches(organizer):
            overview, plan = status(organizer, batch)
            if not overview['counts'].get('ready'):
                continue
            ready = {row['id'] for row in overview['recipients'] if row['status'] == 'ready'}
            plans.append(dict(plan, batch_id=batch['id'],
                              messages=[row for row in plan['messages'] if row['id'] in ready]))
    return plans
