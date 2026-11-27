import argparse
import contextlib
import copy
import importlib.util
import io
import json
import os
import sys
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).parents[1] / 'scripts'))
SPEC = importlib.util.spec_from_file_location('seminar', Path(__file__).parents[1] / 'scripts/seminar.py')
seminar = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(seminar)
CONFIG = json.loads((Path(__file__).parent / 'fixtures/programme.json').read_text())
ADDRESS = 'organizer@example.com'


class SeminarTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        root = Path(self.temp.name)
        (root / 'site').mkdir()
        (root / 'site/config.json').write_text(json.dumps(CONFIG))
        for name, value in [('ROOT', root), ('PRIVATE', root / '.private'), ('CONFIG', root / 'site/config.json')]:
            patcher = patch.object(seminar, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        output = contextlib.redirect_stdout(io.StringIO())
        output.__enter__()
        self.addCleanup(output.__exit__, None, None, None)
        seminar.initialize(argparse.Namespace(email=ADDRESS, name='Organizer', smtp_user='jmu-user'))

    def invites(self):
        return seminar.read_json(seminar.PRIVATE / 'invitations.json')

    def remote(self, invite, status='pending', updated=''):
        return dict(id=invite['id'], email=invite['email'], revision=invite['revision'],
                    token_hash=seminar.digest(invite['token']), answers={slot['id']:'available' for slot in CONFIG['slots']} if status == 'confirmed' else {}, updated_at=updated, comment='')


    def test_preparing_again_preserves_tokens_and_delivery_history(self):
        records = self.invites()
        records[0]['deliveries']['invite'] = {'status': 'sent'}
        seminar.save_private(seminar.PRIVATE / 'invitations.json', records)
        seminar.prepare(argparse.Namespace(csv=None))
        self.assertEqual(self.invites(), records)

    def test_roster_roles_survive_preparation_and_invalid_roles_are_rejected(self):
        before = self.invites()[0]
        roster = seminar.PRIVATE / 'participants.csv'
        roster.write_text('name,email,role\nOrganizer,' + ADDRESS + ',student\n')
        seminar.prepare(argparse.Namespace(csv=None))
        after = self.invites()[0]
        self.assertEqual(after['role'], 'student')
        self.assertEqual(after['token'], before['token'])
        self.assertEqual(after['revision'], before['revision'])
        roster.write_text('name,email,role\nOrganizer,' + ADDRESS + ',visitor\n')
        with self.assertRaisesRegex(ValueError, 'role'):
            seminar.prepare(argparse.Namespace(csv=None))
        self.assertEqual(self.invites()[0], after)

    def test_changed_time_preserves_personal_link_and_archives_old_invitation(self):
        before = self.invites()[0]
        config = copy.deepcopy(CONFIG)
        config['location'] = 'New room'
        seminar.CONFIG.write_text(json.dumps(config))
        with self.assertRaisesRegex(ValueError, 'details changed'):
            seminar.load_invitations(config)
        seminar.prepare(argparse.Namespace(csv=None))
        after = self.invites()[0]
        self.assertEqual(before['token'], after['token'])
        self.assertEqual(len(list((seminar.PRIVATE / 'history').glob('*.json'))), 1)
        self.assertNotEqual(before['revision'], after['revision'])
        self.assertEqual(after['deliveries'], {})

    def test_preparation_reuses_staged_csv_tokens_and_accepts_phd_label(self):
        config = copy.deepcopy(CONFIG)
        config['test_mode'] = False
        seminar.CONFIG.write_text(json.dumps(config))
        roster = seminar.PRIVATE / 'participants.csv'
        roster.write_text('name,email,role,id,token\nNew,new@example.org,PhD,' + 'b'*24 + ',' + 'B'*43 + '\n')
        seminar.prepare(argparse.Namespace(csv=None))
        invite = self.invites()[0]
        self.assertEqual((invite['id'], invite['token'], invite['role']), ('b'*24, 'B'*43, 'student'))
        roster.write_text(roster.read_text().replace('B'*43, 'C'*43))
        with self.assertRaisesRegex(ValueError, 'preserve the existing'):
            seminar.prepare(argparse.Namespace(csv=None))
        self.assertEqual(self.invites()[0], invite)

    def test_test_mode_rejects_another_recipient_without_changing_state(self):
        before = self.invites()
        (seminar.PRIVATE / 'participants.csv').write_text('name,email,slot_id\nOther,other@example.com,test-session\n')
        with self.assertRaisesRegex(ValueError, 'Test mode'):
            seminar.prepare(argparse.Namespace(csv=None))
        self.assertEqual(self.invites(), before)

    def test_personal_mail_contains_fragment_link_and_no_backend_secret(self):
        local = seminar.settings()
        mail = seminar.message_content(CONFIG, local, self.invites()[0], 'invite')
        self.assertEqual(mail['to'], ADDRESS)
        self.assertTrue(mail['subject'].startswith('[TEST]'))
        plain = mail['body']
        self.assertIn('#token=', plain)
        self.assertIn('Europe/Berlin', plain)
        self.assertNotIn(local['admin_secret'], str(mail))
        html_body = mail['html']
        self.assertIn('<p ', html_body)
        self.assertIn('<br>', html_body)
        self.assertIn('>Open your personal invitation</a>', html_body)

    def test_confirmation_has_calendar_attachment(self):
        mail = seminar.message_content(CONFIG, seminar.settings(), self.invites()[0], 'confirm', {'final_event':seminar.event_data(CONFIG, CONFIG['slots'][0])})
        attachments = mail['attachments']
        self.assertEqual(attachments[0]['name'], 'd3-seminar.ics')
        self.assertIn(b'STATUS:CONFIRMED', attachments[0]['content'].encode())
        self.assertIn(b'DTSTART:20261009T120000Z', attachments[0]['content'].encode())
        self.assertIn(b'DTEND:20261009T140000Z', attachments[0]['content'].encode())
        self.assertEqual(attachments[0]['method'], 'REQUEST')
        self.assertIn('METHOD:REQUEST', attachments[0]['content'])
        self.assertIn('ORGANIZER:mailto:' + seminar.settings()['sender_email'], attachments[0]['content'])
        self.assertIn('ATTENDEE;RSVP=TRUE;PARTSTAT=NEEDS-ACTION:mailto:' + ADDRESS, attachments[0]['content'])

    def test_single_meeting_description_contains_personalized_draft(self):
        config = dict(CONFIG, test_mode=False)
        event = dict(seminar.event_data(config, config['slots'][0]), location='Room 123', calendar_rsvp=False)
        draft = dict(subject='Updated seminar', body='Hello {first_name},\n\nUpdated timing:\n{schedule}\n{location}\n\n{presentation_link}\n\n{invitation_link}\n\nBest,\nOrganizers')
        invite = self.invites()[0]
        mail = seminar.message_content(config, seminar.settings(), invite, 'confirm', {'final_event':event}, draft=draft)
        calendar = mail['attachments'][0]['content'].replace('\r\n ', '')
        self.assertIn('DESCRIPTION:Hello Organizer\\,\\n\\nUpdated timing:', calendar)
        self.assertIn('Room 123', calendar)
        self.assertIn('RSVP=FALSE', calendar)
        self.assertIn('agenda.html?present=seminar-1#token=' + invite['token'], calendar)
        self.assertIn('event.html?event=seminar-1#token=' + invite['token'], calendar)
        for field in ('first_name', 'schedule', 'location', 'presentation_link', 'invitation_link'):
            self.assertNotIn('{' + field + '}', calendar)

    def test_email_bold_formatting_keeps_html_escaped_and_plain_text_readable(self):
        draft = dict(subject='Test', body='Please respond by **{deadline}**.\n\n**<script>alert(1)</script>**\n{invitation_link}')
        mail = seminar.message_content(CONFIG, seminar.settings(), self.invites()[0], 'invite', draft=draft)
        self.assertRegex(mail['html'], r'<strong>[^<]*Europe/Berlin[^<]*</strong>')
        self.assertIn('<strong>&lt;script&gt;alert(1)&lt;/script&gt;</strong>', mail['html'])
        self.assertNotIn('<script>', mail['html'])
        self.assertNotIn('**', mail['body'])
        self.assertIn('>Open your personal invitation</a>', mail['html'])

    def test_calendar_update_can_disable_rsvp_without_changing_meeting_identity(self):
        event = seminar.event_data(CONFIG, CONFIG['slots'][0])
        original = seminar.calendar_bytes(event, organizer='organizer@example.com', attendee=ADDRESS).decode()
        updated = seminar.calendar_bytes(dict(event, calendar_rsvp=False, calendar_sequence=2),
                                         organizer='organizer@example.com', attendee=ADDRESS).decode()
        self.assertIn('METHOD:REQUEST', updated)
        self.assertIn('ATTENDEE;RSVP=FALSE;PARTSTAT=NEEDS-ACTION:mailto:' + ADDRESS, updated)
        self.assertNotIn('RSVP=TRUE', updated)
        self.assertIn('SEQUENCE:2', updated)
        self.assertEqual([line for line in original.splitlines() if line.startswith(('UID:', 'DTSTART:', 'DTEND:'))],
                         [line for line in updated.splitlines() if line.startswith(('UID:', 'DTSTART:', 'DTEND:'))])
        self.assertIn('RSVP=TRUE', original)
        with self.assertRaisesRegex(ValueError, 'RSVP'):
            seminar.calendar_bytes(dict(event, calendar_rsvp='false'))

    def test_calendar_buffer_extends_only_the_calendar_once_and_preserves_uid(self):
        event = seminar.event_data(CONFIG, CONFIG['slots'][0])
        buffered = dict(event, calendar_buffer_minutes=15, calendar_sequence=1, calendar_updated_at='2026-11-03T16:00:00+00:00')
        original = seminar.calendar_bytes(event).decode()
        download = seminar.calendar_bytes(buffered).decode()
        mail = seminar.message_content(CONFIG, seminar.settings(), self.invites()[0], 'confirm', {'final_event':buffered})
        request = mail['attachments'][0]
        self.assertEqual(request['calendar_buffer_minutes'], 15)
        for content in (download, request['content']):
            self.assertIn('DTEND:20261009T141500Z', content)
            self.assertIn('UID:' + event['campaign_id'] + '@d3seminar', content)
        self.assertIn('DTEND:20261009T140000Z', original)
        self.assertIn('SEQUENCE:1', request['content'])
        self.assertIn('DTSTAMP:20261103T160000Z', request['content'])
        self.assertEqual(buffered['end'], event['end'])

    def test_timing_emails_use_the_saved_deadline_in_event_local_time(self):
        invite = self.invites()[0]
        for instant, expected in [('2026-10-16T15:00:00+00:00', 'Friday, 16 October 2026 at 17:00'),
                                  ('2026-11-10T16:00:00+00:00', 'Tuesday, 10 November 2026 at 17:00')]:
            invite['poll']['deadline'] = instant
            for kind in ('initial', 'invite', 'remind'):
                mail = seminar.message_content(CONFIG, seminar.settings(), invite, kind)
                notice = 'Please set your preferences by ' + expected + ' (Europe/Berlin).'
                self.assertIn(notice, mail['body'])
                self.assertIn(notice, mail['html'])

    def test_timing_emails_and_student_presentation_nudges_are_separate(self):
        for role in ('student', 'professor', ''):
            invite = dict(self.invites()[0], role=role)
            for kind in ('invite', 'remind', 'confirm'):
                mail = seminar.message_content(CONFIG, seminar.settings(), invite, kind,
                    {'final_event':seminar.event_data(CONFIG, CONFIG['slots'][0])})
                self.assertNotIn('agenda.html?present=', mail['body'])
            if role != 'student':
                with self.assertRaises(ValueError):
                    seminar.message_content(CONFIG, seminar.settings(), invite, 'present')
            else:
                mail = seminar.message_content(CONFIG, seminar.settings(), invite, 'present', later=[dict(id='seminar-2', name='Seminar 2')])
                plain = mail['body']
                self.assertIn('agenda.html?present=seminar-1#token=', plain)
                self.assertIn('provisional title', plain)
                self.assertIn('Reserve Seminar 2</a>', mail['html'])

    def test_reminder_and_confirmation_target_correct_states(self):
        invite = self.invites()[0]
        self.assertFalse(seminar.eligible(invite, self.remote(invite), 'remind'))
        invite['deliveries']['invite:' + invite['revision']] = {'status': 'sent'}
        self.assertEqual(seminar.eligible(invite, self.remote(invite), 'remind'), 'remind:' + invite['revision'])
        self.assertFalse(seminar.eligible(invite, self.remote(invite, 'confirmed'), 'remind'))
        self.assertFalse(seminar.eligible(invite, self.remote(invite), 'confirm'))
        state = dict(final_event=seminar.event_data(CONFIG, CONFIG['slots'][0]), finalized_at='today')
        self.assertEqual(seminar.eligible(invite, self.remote(invite, 'confirmed'), 'confirm', state), 'confirm:today')
        self.assertEqual(seminar.eligible(invite, self.remote(invite), 'invite', state), 'confirm:today')
        invite['deliveries']['confirm:today'] = {'status':'sent'}
        for kind in ('confirm', 'invite'):
            self.assertFalse(seminar.eligible(invite, self.remote(invite), kind, state))

    def test_retired_conditional_reply_is_unfinished_and_check_mail_is_rejected(self):
        invite = self.invites()[0]
        invite['deliveries']['invite:' + invite['revision']] = dict(status='sent')
        response = dict(answers={slot['id']:'if_needed' for slot in CONFIG['slots']})
        self.assertEqual(seminar.eligible(invite, response, 'remind'), 'remind:' + invite['revision'])
        self.assertFalse(seminar.eligible(invite, response, 'check'))
        with self.assertRaises(ValueError):
            seminar.message_content(CONFIG, seminar.settings(), invite, 'check')

    def test_calendar_cannot_be_sent_before_finalization(self):
        with self.assertRaisesRegex(ValueError, 'Finalize'):
            seminar.message_content(CONFIG, seminar.settings(), self.invites()[0], 'confirm')


    def test_backend_cannot_send_admin_secret_to_another_host(self):
        local = seminar.settings()
        local['local_base_url'] = 'https://example.com/'
        seminar.save_private(seminar.PRIVATE / 'settings.json', local)
        with self.assertRaisesRegex(ValueError, 'D3_API_URL'):
            seminar.backend(CONFIG, 'responses')

    def test_container_public_url_overrides_local_links_without_changing_mail_settings(self):
        before = seminar.settings()
        with patch.dict(os.environ, {'D3_SITE_URL':'http://localhost:8080/'}):
            config = seminar.load_config()
        self.assertEqual(config['site_url'], 'http://localhost:8080/')
        self.assertEqual(config['backend_url'], 'http://localhost:8080/api/respond')
        self.assertEqual(seminar.settings(), before)
        for value in ['http://outside.example/', 'http://localhost:8080/#token=bad']:
            with self.subTest(value=value), patch.dict(os.environ, {'D3_SITE_URL':value}):
                with self.assertRaises(ValueError):
                    seminar.load_config()

    def test_pages_and_api_addresses_can_be_configured_independently(self):
        with patch.dict(os.environ, {'D3_SITE_URL':'https://d3group.github.io/d3seminar/', 'D3_API_URL':'https://seminar-api.example.org/'}):
            config = seminar.load_config()
        self.assertEqual(config['site_url'], 'https://d3group.github.io/d3seminar/')
        self.assertEqual(config['api_url'], 'https://seminar-api.example.org/')
        self.assertEqual(config['backend_url'], 'https://seminar-api.example.org/api/respond')

    def test_events_share_the_personal_link_but_keep_deliveries_separate(self):
        first = self.invites()[0]
        first['deliveries']['invite:' + first['revision']] = {'status':'sent'}
        seminar.save_private(seminar.PRIVATE / 'invitations.json', [first])
        with patch.object(seminar, 'EVENT_ID', 'seminar-2'):
            seminar.prepare(argparse.Namespace(csv=None))
            config = seminar.load_config()
            second = seminar.load_invitations(config)[0]
            self.assertEqual(second['token'], first['token'])
            self.assertNotEqual(second['revision'], first['revision'])
            self.assertEqual(second['deliveries'], {})
            self.assertIn('event=seminar-2#token=', seminar.invitation_url(config, second))
            self.assertIn('event=seminar-2#token=', seminar.message_content(config, seminar.settings(), second, 'invite')['body'])
        self.assertEqual(self.invites()[0], first)

    def test_onsite_mail_and_calendar_cover_both_dates(self):
        with patch.object(seminar, 'EVENT_ID', 'onsite'):
            seminar.prepare(argparse.Namespace(csv=None))
            config = seminar.load_config()
            invite = seminar.load_invitations(config)[0]
            event = seminar.event_data(config, config['slots'][0])
            mail = seminar.message_content(config, seminar.settings(), invite, 'confirm', {'final_event':event})
            plain = mail['body']
            self.assertIn('Monday, 02 November 2026', plain)
            self.assertIn('Tuesday, 03 November 2026', plain)
            self.assertIn('onsite meeting', str(mail['subject']))
            self.assertEqual(len(mail['attachments']), 2)
            for part in mail['attachments']:
                self.assertEqual(part['content'].count('BEGIN:VEVENT'), 1)
                self.assertIn('METHOD:REQUEST', part['content'])
            calendar = ''.join(part['content'] for part in mail['attachments']).encode()
            self.assertIn(b'DTSTART:20261102T080000Z', calendar)
            self.assertIn(b'DTEND:20261103T160000Z', calendar)
            self.assertEqual(calendar.count(b'BEGIN:VEVENT'), 2)
            self.assertIn(b'DTEND:20261102T160000Z', calendar)
            self.assertIn(b'DTSTART:20261103T080000Z', calendar)
            self.assertIn(b'UID:d3seminar-mvp-onsite-day-1@d3seminar', calendar)
            self.assertIn(b'UID:d3seminar-mvp-onsite-day-2@d3seminar', calendar)
            self.assertIn('09:00–17:00 each day', plain)

    def test_onsite_options_require_two_calendar_days(self):
        poll = seminar.poll_data(seminar.event_config(CONFIG, 'onsite'))
        bad = copy.deepcopy(poll)
        bad['slots'][0]['end'] = '2026-11-02T17:00:00+01:00'
        with self.assertRaisesRegex(ValueError, 'calendar days'):
            seminar.validate_poll(bad)
        bad = copy.deepcopy(poll)
        bad['slots'][0] = dict(id='dst-change', start='2026-10-24T09:00:00+02:00', end='2026-10-25T17:00:00+01:00')
        seminar.validate_poll(bad)

    def test_daily_calendar_hours_follow_local_clock_across_daylight_saving(self):
        config = seminar.event_config(CONFIG, 'onsite')
        slot = dict(id='dst-change', start='2026-10-24T09:00:00+02:00', end='2026-10-25T17:00:00+01:00')
        calendar = seminar.calendar_bytes(seminar.event_data(config, slot))
        self.assertEqual(calendar.count(b'BEGIN:VEVENT'), 2)
        for line in [b'DTSTART:20261024T070000Z', b'DTEND:20261024T150000Z', b'DTSTART:20261025T080000Z', b'DTEND:20261025T160000Z']:
            self.assertIn(line, calendar)

    def test_onsite_final_morning_is_validated_and_exported_without_blocking_afternoons(self):
        config = seminar.event_config(CONFIG, 'onsite')
        config.update(duration_days=3, daily_hours=dict(start='09:00', end='17:00', last_day_end='13:00'))
        config['slots'] = [dict(id='dst', start='2026-10-24T09:00:00+02:00', end='2026-10-26T13:00:00+01:00'),
                           dict(id='nov', start='2026-11-02T09:00:00+01:00', end='2026-11-04T13:00:00+01:00')]
        poll = seminar.poll_data(config)
        seminar.validate_poll(poll)
        invite = dict(self.invites()[0], poll=poll)
        event = seminar.event_data(config, config['slots'][0])
        mail = seminar.message_content(config, seminar.settings(), invite, 'confirm', {'final_event':event})
        plain = mail['body']
        self.assertIn('final day 09:00–13:00', plain)
        self.assertEqual(len(mail['attachments']), 3)
        for part in mail['attachments']:
            self.assertEqual(part['content'].count('BEGIN:VEVENT'), 1)
            self.assertIn('METHOD:REQUEST', part['content'])
        calendar = ''.join(part['content'] for part in mail['attachments']).encode()
        self.assertEqual(calendar.count(b'BEGIN:VEVENT'), 3)
        for line in [b'DTSTART:20261024T070000Z', b'DTEND:20261024T150000Z', b'DTSTART:20261025T080000Z',
                     b'DTEND:20261025T160000Z', b'DTSTART:20261026T080000Z', b'DTEND:20261026T120000Z']:
            self.assertIn(line, calendar)
        invitation = seminar.message_content(config, seminar.settings(), invite, 'invite')['body']
        self.assertIn('final day 09:00–13:00', invitation)
        self.assertNotIn('two consecutive days', invitation)
        bad = copy.deepcopy(poll)
        bad['slots'][0]['end'] = '2026-10-26T17:00:00+01:00'
        with self.assertRaisesRegex(ValueError, 'daily hours'):
            seminar.validate_poll(bad)
        for end in ['09:00', '08:00', '17:00', '18:00']:
            bad = copy.deepcopy(poll)
            bad['daily_hours']['last_day_end'] = end
            with self.assertRaises(ValueError):
                seminar.validate_poll(bad)

    def test_private_state_permissions(self):
        self.assertEqual((seminar.PRIVATE / 'settings.json').stat().st_mode & 0o777, 0o600)
        self.assertEqual(seminar.PRIVATE.stat().st_mode & 0o777, 0o700)


if __name__ == '__main__':
    unittest.main()
