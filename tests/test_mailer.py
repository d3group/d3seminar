import contextlib
import io
import json
import os
from pathlib import Path
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch
from urllib.error import HTTPError

sys.path.insert(0, str(Path(__file__).parents[1] / 'scripts'))
import seminar
import presentations
import mailer
from waitress.wasyncore import close_all
from server import Store, create_server


class MailerTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        config = seminar.read_json(Path(__file__).parent / 'fixtures/programme.json')
        config.update(test_mode=False, site_url='http://localhost:8765/')
        store = Store(self.root / 'responses.sqlite3')
        self.server = create_server(0, store=store, config=config, admin_secret='test-secret')
        self.thread = threading.Thread(target=self.server.run, daemon=True)
        self.thread.start()
        self.addCleanup(self.stop)
        self.settings = dict(api_url=f'http://127.0.0.1:{self.server.effective_port}/', admin_secret='test-secret',
                             sender_email='organizer@example.com', sender_name='Organizer', smtp_username='uni-user',
                             smtp_host='smtp.invalid', smtp_port=465)
        seminar.save_private(self.root / 'settings.json', dict(self.settings, test_recipient='ada@example.com'))
        for event in config['events']:
            poll = seminar.poll_data(seminar.event_config(config, event['id']))
            people = [dict(id=letter*24, name=name, email=name.lower()+'@example.com', role=role,
                           token=letter.upper()*43, poll=poll, revision=seminar.event_revision(poll), deliveries={})
                      for letter, name, role in [('a','Ada','student'),('b','Bea','student'),('c','Cora','professor')]]
            current = self.server.d3_app.stores[event['id']]
            current.sync([dict(p, token_hash=seminar.digest(p['token']), site_url=config['site_url']) for p in people])
            seminar.save_private(current.database.parent / 'invitations.json', people)
        self.clock = patch.object(seminar, 'now', return_value='2026-10-05T12:00:00+00:00')
        self.clock.start()
        self.addCleanup(self.clock.stop)

    def stop(self):
        self.server.task_dispatcher.shutdown()
        self.server.trigger.pull_trigger(lambda: close_all(self.server._map))
        self.thread.join(timeout=3)

    def preview(self, kind):
        return mailer.api(self.settings, 'preview_mail', mail_event='next', kind=kind)

    def complete(self, token='A'*43):
        store = self.server.d3_app.store
        invite = store.invitation(token)
        store.respond(dict(token=token, revision=invite['revision'], response_version=invite['response_version'], **{'answer:'+s['id']:'available' for s in invite['poll']['slots']}))

    def test_next_seminar_invites_everyone_and_reminds_only_unfinished_invitees(self):
        self.complete()
        plan = self.preview('invite')
        self.assertEqual(plan['event_id'], 'seminar-1')
        self.assertEqual(len(plan['messages']), 3)
        self.assertEqual(self.preview('remind')['messages'], [])
        for row in plan['messages']:
            claim = mailer.api(self.settings, 'claim_mail', event_id=plan['event_id'], kind='invite', participant_id=row['id'], preview=row['preview'], message_id='<test@example.com>')
            self.assertTrue(claim['claimed'])
            mailer.api(self.settings, 'finish_mail', event_id=plan['event_id'], participant_id=row['id'], key=row['key'], message_id='<test@example.com>')
        self.assertEqual(self.preview('invite')['messages'], [])
        self.assertEqual([m['name'] for m in self.preview('remind')['messages']], ['Bea','Cora'])
        store = self.server.d3_app.store
        with store.session(write=True) as connection:
            poll = store.dashboard(connection)['poll']
            store.write_state(connection, dict(final_event=seminar.event_data(poll, poll['slots'][0]), finalized_at='2026-10-08T12:00:00+00:00'))
        confirmed = self.preview('invite')['messages']
        self.assertEqual(len(confirmed), 3)
        self.assertTrue(all(len(row['attachments']) == 1 for row in confirmed))
        self.assertEqual(self.preview('remind')['messages'], [])
        with patch.object(seminar, 'now', return_value='2026-10-10T12:00:00+00:00'):
            self.assertEqual(self.preview('invite')['event_id'], 'seminar-2')

    def test_initial_sender_label_keeps_the_university_address_and_personal_signature(self):
        plan = self.preview('initial')
        self.assertEqual(plan['sender_name'], 'Organizer D3 Seminar')
        mail = mailer.message(plan, plan['messages'][0])
        self.assertEqual(str(mail['From']), 'Organizer D3 Seminar <organizer@example.com>')
        self.assertIn('Best,\nOrganizer\n', plan['messages'][0]['body'])
        self.assertEqual(self.preview('invite')['sender_name'], 'Organizer')
        content = mailer.api(self.settings, 'email_draft', mail_event='seminar-1', kind='initial')
        example = mailer.api(self.settings, 'email_example', mail_event='seminar-1', kind='initial',
                             subject=content['subject'], body=content['body'])
        self.assertEqual(example['sender_name'], plan['sender_name'])

    def test_student_nudges_link_to_later_placeholders_and_skip_planned_students(self):
        plan = self.preview('present')
        self.assertEqual([m['name'] for m in plan['messages']], ['Ada','Bea'])
        self.assertIn('present=seminar-1', plan['messages'][0]['body'])
        self.assertIn('present=seminar-2&placeholder=1', plan['messages'][0]['body'])
        self.assertIn('provisional title', plan['messages'][0]['body'])
        self.assertNotIn('Cora', json.dumps(plan['messages']))
        later = self.server.d3_app.stores['seminar-2']
        presentations.save(later, 'A'*43, dict(title='Early research idea', status='placeholder'))
        self.assertEqual([m['name'] for m in self.preview('present')['messages']], ['Bea'])
        row = plan['messages'][0]
        claim = mailer.api(self.settings, 'claim_mail', event_id='seminar-1', kind='present', participant_id=row['id'], preview=row['preview'], message_id='<test@example.com>')
        self.assertFalse(claim['claimed'])

    def test_joint_proposal_counts_for_each_presenter_in_email_eligibility(self):
        later = self.server.d3_app.stores['seminar-2']
        self.assertEqual([m['name'] for m in self.preview('present')['messages']], ['Ada', 'Bea'])
        saved = presentations.save(later, 'A'*43, dict(title='Joint provisional topic', co_presenter_ids=['b'*24]))
        self.assertEqual(self.preview('present')['messages'], [])
        presentations.save(later, 'A'*43, dict(title='Now a solo topic', co_presenter_ids=[]), saved['version'])
        self.assertEqual([m['name'] for m in self.preview('present')['messages']], ['Bea'])

    def test_local_preview_does_not_send_and_smtp_failure_cannot_duplicate_mail(self):
        with patch.object(mailer.smtplib, 'SMTP_SSL') as smtp, contextlib.redirect_stdout(io.StringIO()):
            mailer.run(self.settings, self.root/'local-mail', 'invite')
            smtp.assert_not_called()
        self.assertEqual(len(list((self.root/'local-mail/outbox').glob('*.eml'))), 3)
        self.assertEqual(len(self.preview('invite')['messages']), 3)
        with patch.object(mailer.getpass, 'getpass', return_value='local-only-password'), \
             patch.object(mailer.smtplib, 'SMTP_SSL') as smtp, contextlib.redirect_stdout(io.StringIO()):
            client = smtp.return_value.__enter__.return_value
            client.send_message.side_effect = TimeoutError('Ambiguous SMTP outcome')
            with self.assertRaises(TimeoutError):
                mailer.run(self.settings, self.root/'local-mail', 'invite', send=True)
            client.login.assert_called_once_with('uni-user', 'local-only-password')
            self.assertEqual(client.send_message.call_args.kwargs['to_addrs'], ['ada@example.com'])
        self.assertEqual([m['name'] for m in self.preview('invite')['messages']], ['Bea','Cora'])
        self.assertNotIn('local-only-password', (self.root/'invitations.json').read_text())
        with self.assertRaises(ValueError):
            mailer.api(self.settings, 'send_mail', kind='invite', password='must-not-send')

    def test_unauthorized_mail_access_and_changed_previews_are_rejected(self):
        with self.assertRaises(ValueError):
            mailer.api(dict(self.settings, admin_secret='wrong'), 'preview_mail', kind='invite')
        plan = self.preview('invite')
        row = plan['messages'][0]
        self.server.d3_app.config['semester'] = 'Changed semester'
        with self.assertRaisesRegex(ValueError, 'changed'):
            mailer.api(self.settings, 'claim_mail', event_id='seminar-1', kind='invite', participant_id=row['id'], preview=row['preview'], message_id='<test@example.com>')
        self.server.d3_app.config['test_mode'] = True
        with self.assertRaisesRegex(ValueError, 'Test mode'):
            self.preview('invite')

    def test_successful_local_sending_rechecks_reminders_after_password_entry(self):
        with patch.object(mailer.getpass, 'getpass', return_value='local-only'), patch.object(mailer.smtplib, 'SMTP_SSL') as smtp, contextlib.redirect_stdout(io.StringIO()):
            mailer.run(self.settings, self.root/'mail', 'invite', send=True)
            client = smtp.return_value.__enter__.return_value
            self.assertEqual(client.send_message.call_count, 3)
            self.assertTrue(all(len(call.kwargs['to_addrs']) == 1 for call in client.send_message.call_args_list))
            mailer.run(self.settings, self.root/'mail', 'invite', send=True)
            self.assertEqual(client.send_message.call_count, 3)
        def password():
            self.complete()
            return 'local-only'
        with patch.object(mailer.getpass, 'getpass', side_effect=lambda _:password()), patch.object(mailer.smtplib, 'SMTP_SSL') as smtp, contextlib.redirect_stdout(io.StringIO()):
            mailer.run(self.settings, self.root/'mail', 'remind', send=True)
            sent = smtp.return_value.__enter__.return_value.send_message.call_args_list
            self.assertEqual([call.kwargs['to_addrs'] for call in sent], [['bea@example.com'], ['cora@example.com']])
        self.assertEqual(self.preview('remind')['messages'], [])

    def test_confirmation_preview_has_a_stable_calendar_timestamp(self):
        poll = self.server.d3_app.store.dashboard()['poll']
        with self.server.d3_app.store.session(write=True) as connection:
            self.server.d3_app.store.write_state(connection, dict(final_event=seminar.event_data(poll, poll['slots'][0]), finalized_at='2026-10-01T12:34:56+00:00'))
        plan = self.preview('confirm')
        self.assertIn('DTSTAMP:20261001T123456Z', plan['messages'][0]['attachments'][0]['content'])
        row = plan['messages'][0]
        self.assertTrue(mailer.api(self.settings, 'claim_mail', event_id='seminar-1', kind='confirm', participant_id=row['id'], preview=row['preview'], message_id='<test@example.com>')['claimed'])

    def test_draft_recipient_exclusions_survive_edits_and_apply_to_preview(self):
        from models import MailDraft
        draft = mailer.api(self.settings, 'email_draft', mail_event='seminar-1', kind='invite')
        with self.server.d3_app.store.session(write=True) as session:
            session.merge(MailDraft(id='seminar-1:invite', data={
                'subject':draft['subject'], 'body':draft['body'], 'audience':'all',
                'excluded_participant_ids':['b'*24]}))
        draft = mailer.api(self.settings, 'email_draft', mail_event='seminar-1', kind='invite')
        self.assertEqual([row['name'] for row in self.preview('invite')['messages']], ['Ada', 'Cora'])
        mailer.api(self.settings, 'save_email_draft', mail_event='seminar-1', kind='invite',
                   subject=draft['subject'], body=draft['body'] + '\nUpdated wording.',
                   audience='all', version=draft['version'])
        self.assertEqual([row['name'] for row in self.preview('invite')['messages']], ['Ada', 'Cora'])
        self.assertEqual(len(self.server.d3_app.store.responses()), 3)

    def test_both_clients_report_invalid_and_unsuccessful_api_responses(self):
        def reply(environ, start_response):
            start_response(status, [('Content-Type', 'application/json')])
            return [body]

        self.server.application = reply
        with patch.object(seminar, 'PRIVATE', self.root), patch.dict(os.environ, {'D3_API_URL':self.settings['api_url']}):
            for status, body in [('200 OK', b'[]'), ('200 OK', b'null'), ('200 OK', b'not json'),
                                 ('503 Unavailable', b'not json'), ('403 Forbidden', b'{"ok":false,"error":"Denied"}'),
                                 ('503 Unavailable', b'{"ok":true}')]:
                for client in (lambda:seminar.backend({}, 'responses'), lambda:mailer.api(self.settings, 'preview_mail')):
                    with self.subTest(status=status, body=body), self.assertRaises(ValueError):
                        client()

    def test_local_message_preserves_unicode_bodies_and_calendar_bytes(self):
        poll = self.server.d3_app.store.dashboard()['poll']
        with self.server.d3_app.store.session(write=True) as session:
            self.server.d3_app.store.write_state(session, dict(final_event=seminar.event_data(poll, poll['slots'][0]), finalized_at='2026-10-01T12:34:56+00:00'))
        plan = self.preview('confirm')
        row = plan['messages'][0]
        mail = mailer.message(plan, row)
        self.assertEqual(mail['To'], row['to'])
        self.assertEqual(str(mail['Subject']), row['subject'])
        self.assertEqual(mail.get_body(preferencelist=('plain',)).get_content().rstrip(), row['body'].rstrip())
        self.assertEqual(mail.get_body(preferencelist=('html',)).get_content().rstrip(), row['html'].rstrip())
        self.assertEqual(mail.get_content_type(), 'multipart/alternative')
        part = next(part for part in mail.walk() if part.get_content_type() == 'text/calendar')
        self.assertEqual(part.get_content_disposition(), 'inline')
        self.assertIsNone(part.get_filename())
        self.assertEqual(part.get_payload(decode=True), row['attachments'][0]['content'].encode())
        self.assertEqual(part.get_content_type(), 'text/calendar')
        self.assertIsNotNone(mail['Message-ID'])

    def test_confirmation_only_includes_selected_event_when_other_dates_are_confirmed(self):
        for event_id in ('seminar-1', 'seminar-2'):
            store = self.server.d3_app.stores[event_id]
            with store.session(write=True) as session:
                poll = store.dashboard(session)['poll']
                store.write_state(session, dict(final_event=seminar.event_data(poll, poll['slots'][0]), finalized_at='2026-10-01T12:34:56+00:00'))
        for event_id in ('seminar-1', 'seminar-2'):
            plan = mailer.api(self.settings, 'preview_mail', mail_event=event_id, kind='confirm')
            event = self.server.d3_app.stores[event_id].dashboard()['state']['final_event']
            expected_uid = 'UID:' + event['campaign_id'] + '@d3seminar'
            for row in plan['messages']:
                self.assertEqual(len(row['attachments']), 1)
                self.assertIn(expected_uid, row['attachments'][0]['content'])
                mails = mailer.messages(plan, row)
                self.assertEqual(len(mails), 2)
                self.assertEqual(mails[1].get_body(preferencelist=('plain',)).get_content().rstrip(), row['body'].rstrip())
                self.assertEqual(mails[1].get_body(preferencelist=('html',)).get_content().rstrip(), row['html'].rstrip())
            draft = mailer.api(self.settings, 'email_draft', mail_event=event_id, kind='confirm')
            example = mailer.api(self.settings, 'email_example', mail_event=event_id, kind='confirm',
                                 subject=draft['subject'], body=draft['body'])
            self.assertEqual(len(example['attachments']), 1)

    def test_calendar_requests_send_separately_and_partial_failure_is_not_retried(self):
        for event_id in ('seminar-1', 'seminar-2'):
            store = self.server.d3_app.stores[event_id]
            with store.session(write=True) as session:
                poll = store.dashboard(session)['poll']
                store.write_state(session, dict(final_event=seminar.event_data(poll, poll['slots'][0]), finalized_at='2026-10-01T12:34:56+00:00'))
        plan = self.preview('invite')
        row = plan['messages'][0]
        with self.assertRaisesRegex(ValueError, 'own email'):
            mailer.message(plan, row)
        bundle = mailer.messages(plan, row)
        self.assertEqual(len(bundle), 3)
        self.assertEqual(len({mail['Message-ID'] for mail in bundle}), 3)
        self.assertEqual(bundle[0].get_body(preferencelist=('plain',)).get_content().rstrip(), row['body'].rstrip())
        for event_id, request, part in zip(('seminar-1', 'seminar-2'), bundle[1:], row['attachments'], strict=True):
            self.assertEqual(request.get_content_type(), 'multipart/alternative')
            self.assertEqual([p.get_content_type() for p in request.iter_parts()], ['text/plain', 'text/html', 'text/calendar'])
            calendar = list(request.iter_parts())[-1]
            self.assertEqual(calendar.get_payload(decode=True), part['content'].encode())
            self.assertEqual(calendar.get_param('method'), 'REQUEST')
            self.assertEqual(request['To'], row['to'])
            self.assertFalse(request.get_all('Cc') or request.get_all('Bcc'))
            plain = request.get_body(preferencelist=('plain',)).get_content()
            html = request.get_body(preferencelist=('html',)).get_content()
            unfolded = part['content'].replace('\r\n ', '')
            for label, key in [('View agenda', 'event'), ('Add your talk', 'present')]:
                url = f'http://localhost:8765/agenda.html?{key}={event_id}#token=' + 'A'*43
                self.assertIn(label + ': ' + url, plain)
                self.assertIn(f'<a href="{url}">{label}</a>', html)
                self.assertIn(label + ': ' + url, unfolded)
            self.assertNotIn('This invitation is for your calendar', plain)

        with patch.object(mailer.getpass, 'getpass', return_value='local-only'), patch.object(mailer.smtplib, 'SMTP_SSL') as smtp, contextlib.redirect_stdout(io.StringIO()):
            client = smtp.return_value.__enter__.return_value
            client.send_message.side_effect = [None, None, TimeoutError('Uncertain calendar delivery')]
            with self.assertRaises(TimeoutError):
                mailer.run(self.settings, self.root/'mail', 'invite', send=True)
        receipts = list((self.root/'mail/outbox').glob('*-delivery.json'))
        self.assertEqual(len(receipts), 1)
        self.assertEqual([part['status'] for part in json.loads(receipts[0].read_text())], ['accepted', 'accepted', 'attempted'])
        self.assertNotIn(row['id'], [person['id'] for person in self.preview('invite')['messages']])
        with patch.object(mailer.getpass, 'getpass', return_value='local-only'), patch.object(mailer.smtplib, 'SMTP_SSL') as smtp, contextlib.redirect_stdout(io.StringIO()):
            mailer.run(self.settings, self.root/'mail', 'invite', send=True)
            self.assertTrue(all(call.kwargs['to_addrs'] != [row['to']] for call in smtp.return_value.__enter__.return_value.send_message.call_args_list))
        self.assertEqual(self.preview('invite')['messages'], [])

    def test_clients_reject_redirects_without_contacting_the_destination(self):
        visited = []

        def redirect(environ, start_response):
            visited.append(environ['PATH_INFO'])
            start_response(f'{code} Redirect', [('Location', self.settings['api_url'] + 'destination')])
            return []

        self.server.application = redirect
        with patch.object(seminar, 'PRIVATE', self.root), \
             patch.dict(os.environ, {'D3_API_URL':self.settings['api_url'], 'D3_MAIL_API_URL':self.settings['api_url']}):
            for code in (301, 302, 303, 307, 308):
                for name, request in [('organizer', lambda:seminar.backend({}, 'responses')),
                                      ('mailer', lambda:mailer.api(self.settings, 'preview_mail', kind='invite'))]:
                    with self.subTest(client=name, status=code):
                        with self.assertRaises((ValueError, HTTPError)) as caught:
                            request()
                        self.assertNotIn('/destination', visited)
                        if isinstance(caught.exception, HTTPError):
                            caught.exception.close()
                        if code in (301, 302, 303):
                            self.assertIn('redirect', str(caught.exception).lower())

    def test_setup_rejects_invalid_api_addresses_without_saving_settings(self):
        addresses = ['http://outside.example/', 'https://api.example.org/nested/',
                     'http://localhost:0/', 'https://api.example.org/#token=test']
        for index, address in enumerate(addresses):
            directory = self.root / f'bad-mail-{index}'
            args = ['mailer.py', 'setup', '--from-settings', str(self.root / 'settings.json'), '--api-url', address]
            with self.subTest(address=address), patch.object(mailer, 'PRIVATE', directory), \
                 patch.object(sys, 'argv', args), contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
                with self.assertRaises(SystemExit) as stopped:
                    mailer.main()
                self.assertEqual(stopped.exception.code, 1)
                self.assertFalse((directory / 'settings.json').exists())
        for index, address in enumerate([self.settings['api_url'], 'https://api.example.org/']):
            directory = self.root / f'valid-mail-{index}'
            args = ['mailer.py', 'setup', '--from-settings', str(self.root / 'settings.json'), '--api-url', address]
            with patch.object(mailer, 'PRIVATE', directory), patch.object(sys, 'argv', args), contextlib.redirect_stdout(io.StringIO()):
                mailer.main()
            self.assertEqual(seminar.read_json(directory / 'settings.json')['api_url'], address)

    def test_api_validates_settings_and_environment_before_sending_credentials(self):
        visited = []

        def receive(environ, start_response):
            visited.append(environ['PATH_INFO'])
            start_response('200 OK', [('Content-Type', 'application/json')])
            return [b'{"ok":true}']

        self.server.application = receive
        invalid = self.settings['api_url'] + 'nested/'
        for override in (False, True):
            settings = dict(self.settings, api_url=self.settings['api_url'] if override else invalid)
            with self.subTest(override=override), patch.dict(os.environ, {'D3_MAIL_API_URL':invalid if override else ''}):
                with self.assertRaises(ValueError):
                    mailer.api(settings, 'preview_mail', kind='invite')
        self.assertEqual(visited, [])


if __name__ == '__main__':
    unittest.main()
