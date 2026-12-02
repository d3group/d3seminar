"""Plain-text email composer with a small set of personalized programme placeholders."""

import re
from string import Formatter


FIELDS = {
    'first_name': 'First name',
    'name': 'Full name',
    'semester': 'Semester',
    'schedule': 'Active events & dates',
    'programme_link': 'Personal programme link',
    'presentation_link': 'Personal agenda & talk link',
    'invitation_link': 'Personal invitation link',
    'sender_name': 'Sender name',
    'sender_email': 'Sender email',
}
SUBJECT_FIELDS = {'name', 'first_name', 'semester', 'sender_name', 'sender_email'}
LINK_FIELDS = {'programme_link', 'presentation_link', 'invitation_link'}


PRESETS = [
    dict(
        id='confirmed',
        label='Confirmed dates & talks',
        audience='all',
        include_calendar=True,
        subject='D3 seminars: confirmed dates, talks and planning',
        body=(
            'Hello {first_name},\n\n'
            'We would like to confirm dates for the upcoming D3 research seminars:\n'
            '{schedule}\n\n'
            'Please use your personalized link to add your talk, if you would like to present your work '
            'or anything that may be of interest to the wider group:\n'
            '{presentation_link}\n\n'
            'Feel free to add provisional titles if you have not finalized the talk yet. '
            'Also please select **Internal** for contributions you would like to keep within the group. '
            '**Public** agenda entries are visible and made indexable on the wider web.\n\n'
            'Your personal seminar invitation:\n'
            '{programme_link}\n\n'
            'Best,\n'
            '{sender_name}\n\n'
            'Please send any comments or suggestions to {sender_email}.'
        ),
    ),
    dict(
        id='poll',
        label='Availability poll',
        audience='all',
        include_calendar=False,
        subject='Organization of D3 seminar | {semester}',
        body=(
            'Hello {first_name},\n\n'
            'Please enter your availability for our upcoming D3 research seminars and onsite meeting '
            'so we can choose times when everyone can attend:\n'
            '{schedule}\n\n'
            'Open your personal invitation link to set your preferences:\n'
            '{programme_link}\n\n'
            'If you would like to present your work, please add your talk on the agenda:\n'
            '{presentation_link}\n\n'
            'A calendar invite will be sent out once everyone has filled out their preferences.\n\n'
            'Best,\n'
            '{sender_name}\n\n'
            'Please send any comments or suggestions to {sender_email}.'
        ),
    ),
    dict(
        id='talks',
        label='Add your talk reminder',
        audience='students',
        include_calendar=False,
        subject='D3 seminar next week: please add your talk',
        body=(
            'Hello {first_name},\n\n'
            'Please add your talk for the D3 seminar next week. Work in progress, an early result, '
            'or a question you would like feedback on is welcome.\n\n'
            'Start with a title; your abstract, explainer and slides can follow later.\n'
            'Add your presentation by following your personal link here:\n'
            '{presentation_link}\n\n'
            'Not ready for the next seminar? Reserve a later seminar with a provisional title. '
            'You can develop it into a full talk later.\n\n'
            'Plan to contribute at least once across the seminars and at the onsite meeting.\n\n'
            'Best,\n'
            '{sender_name}'
        ),
    ),
    dict(
        id='update',
        label='Schedule / room update',
        audience='all',
        include_calendar=True,
        subject='D3 seminar · Updated calendar invitation',
        body=(
            'Hello {first_name},\n\n'
            'Please find the updated calendar invite for the D3 seminar next week.\n'
            'Updated timing:\n'
            '{schedule}\n\n'
            'Please use your personalized agenda link to add or update your talk:\n'
            '{presentation_link}\n\n'
            'Your personal seminar invitation:\n'
            '{programme_link}\n\n'
            'Best,\n'
            '{sender_name}'
        ),
    ),
]


def default_template(config=None):
    first = PRESETS[0]
    return dict(subject=first['subject'], body=first['body'])


def validate(draft):
    if not isinstance(draft, dict) or set(draft) != {'subject', 'body'}:
        raise ValueError('Provide an email subject and message.')
    for field, limit, allowed in [('subject', 250, SUBJECT_FIELDS), ('body', 20000, set(FIELDS))]:
        value = draft[field]
        if not isinstance(value, str) or not value.strip() or len(value) > limit:
            raise ValueError(f'The email {field} must contain 1–{limit} characters.')
        if any(ord(c) < 32 and (field == 'subject' or c not in '\n\t') or ord(c) == 127 for c in value):
            raise ValueError('Use a single-line subject and plain text in the message.')
        if re.search(r'token=[A-Za-z0-9_-]{43}', value):
            raise ValueError('Use a personal-link placeholder instead of pasting an invitation token.')
        used = set()
        try:
            for _, name, spec, conversion in Formatter().parse(value):
                if name is None:
                    continue
                if name not in allowed or spec or conversion:
                    raise ValueError
                used.add(name)
        except ValueError:
            raise ValueError(f'Use only the listed placeholders in the {field}, with single braces.') from None
        if field == 'body' and not (used & LINK_FIELDS):
            raise ValueError('Keep at least one personal link in the message: '
                             + ', '.join('{' + name + '}' for name in sorted(LINK_FIELDS)))


def render(draft, values):
    validate(draft)
    subject, body = draft['subject'].format_map(values), draft['body'].format_map(values)
    if any(ord(c) < 32 or ord(c) == 127 for c in subject):
        raise ValueError('The personalized subject must be a single line.')
    return subject, body
