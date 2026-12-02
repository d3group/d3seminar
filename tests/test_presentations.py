import copy
import json
import tempfile
import unittest
from unittest.mock import patch
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).parents[1] / 'scripts'))
import presentations
import seminar
from server import Store
from test_server import INVITE, POLL, RESPONSE, SLOT, TOKEN


class PresentationTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.store = Store(Path(temporary.name) / 'responses.sqlite3')
        self.people = [dict(INVITE, role='student'),
                       dict(INVITE, id='b'*24, role='professor', name='Bea', email='bea@example.com', token_hash=seminar.digest('B'*43)),
                       dict(INVITE, id='c'*24, role='student', name='Cora', email='cora@example.com', token_hash=seminar.digest('C'*43))]
        self.store.sync(self.people)
        self.talk = dict(title='A research update', abstract='An idea to discuss.', explainer_url='https://example.org/explainer', slides_url='')

    def test_students_and_professors_edit_only_their_own_talk_with_an_active_token(self):
        for token in ('X'*43, ''):
            with self.assertRaises(ValueError):
                presentations.save(self.store, token, self.talk)
        saved = presentations.save(self.store, TOKEN, self.talk)
        other = presentations.save(self.store, 'C'*43, dict(self.talk, title='Another talk'))
        professor = presentations.save(self.store, 'B'*43, dict(self.talk, title='An optional contribution'))
        result = self.store.invitation('B'*43, include_presentations=True)
        self.assertEqual(result['role'], 'professor')
        self.assertEqual(result['presentation'], professor)
        self.assertEqual([row['name'] for row in result['presentations']], ['Ada', 'Prof. Dr. Bea', 'Cora'])
        self.assertEqual([row['name'] for row in result['presentations'] if row['mine']], ['Prof. Dr. Bea'])
        self.assertEqual([row['email'] for row in result['presentations']], ['ada@example.com', 'bea@example.com', 'cora@example.com'])
        self.assertFalse(any('token_hash' in row for row in result['presentations']))
        with self.assertRaisesRegex(ValueError, 'changed'):
            presentations.save(self.store, TOKEN, self.talk)
        with self.assertRaises(ValueError):
            presentations.save(self.store, TOKEN, dict(self.talk, slides_url='javascript:alert(1)'), saved['version'])
        presentations.save(self.store, TOKEN, {}, saved['version'], remove=True)
        self.assertEqual(self.store.invitation(TOKEN)['presentation'], {})
        self.assertEqual(self.store.invitation('C'*43)['presentation']['version'], other['version'])
        self.assertEqual(self.store.invitation('B'*43)['presentation']['version'], professor['version'])
        uploaded = presentations.upload(self.store, 'B'*43, 'slides', 'talk.pdf', b'%PDF-1.4\n', professor['version'])
        self.assertEqual(presentations.material(self.store, TOKEN, uploaded['files']['slides']['id'])['content'], b'%PDF-1.4\n')
        self.store.sync([self.people[0], self.people[2]])
        with self.assertRaises(ValueError):
            presentations.save(self.store, 'B'*43, self.talk, uploaded['version'])
        self.assertEqual([row['name'] for row in self.store.invitation(TOKEN, include_presentations=True)['presentations']], ['Cora'])
        with self.assertRaises(ValueError):
            presentations.material(self.store, TOKEN, uploaded['files']['slides']['id'])

    def test_joint_presenters_share_editing_and_uploads_but_not_with_other_attendees(self):
        owner_id, partner_id = self.people[0]['id'], self.people[1]['id']
        saved = presentations.save(self.store, TOKEN, dict(self.talk, co_presenter_ids=[partner_id], visibility='public'))
        invitation = self.store.invitation('B'*43, include_presentations=True)
        self.assertEqual(invitation['presentation'], {})
        self.assertEqual(invitation['presentation_contribution']['title'], self.talk['title'])
        self.assertEqual(invitation['editable_presentations'][0]['participant_id'], owner_id)
        self.assertTrue(invitation['presentations'][0]['mine'])
        self.assertEqual([p['name'] for p in invitation['presentations'][0]['presenters']], ['Ada', 'Prof. Dr. Bea'])
        with self.store.session() as session:
            self.assertEqual(presentations.listing(self.store, session), [{'name':'Ada & Prof. Dr. Bea', 'title':self.talk['title'], 'abstract':self.talk['abstract']}])
        for operation in (
            lambda: presentations.save(self.store, 'C'*43, self.talk, saved['version'], participant_id=owner_id),
            lambda: presentations.save(self.store, 'C'*43, {}, saved['version'], remove=True, participant_id=owner_id),
            lambda: presentations.upload(self.store, 'C'*43, 'slides', 'talk.pdf', b'%PDF-1.4', saved['version'], participant_id=owner_id),
        ):
            with self.assertRaisesRegex(ValueError, 'Only listed presenters'):
                operation()
        updated = presentations.save(self.store, 'B'*43, dict(self.talk, title='Joint update'), saved['version'], participant_id=owner_id)
        self.assertEqual(updated['co_presenter_ids'], [partner_id])
        with self.assertRaisesRegex(ValueError, 'changed'):
            presentations.save(self.store, TOKEN, self.talk, saved['version'])
        uploaded = presentations.upload(self.store, 'B'*43, 'slides', 'talk.pdf', b'%PDF-1.4', updated['version'], participant_id=owner_id)
        self.assertEqual(self.store.invitation(TOKEN)['presentation']['files'], uploaded['files'])
        removed = presentations.save(self.store, TOKEN, dict(self.talk, co_presenter_ids=[]), uploaded['version'])
        self.assertEqual(self.store.invitation('B'*43, include_presentations=True)['editable_presentations'], [])
        with self.assertRaisesRegex(ValueError, 'Only listed presenters'):
            presentations.save(self.store, 'B'*43, self.talk, removed['version'], participant_id=owner_id)

    def test_joint_presenters_are_validated_and_move_together(self):
        owner_id, partner_id = self.people[0]['id'], self.people[1]['id']
        for ids in (None, 'Bea', [None], [{}], [partner_id, partner_id], [owner_id], ['unknown']):
            with self.subTest(ids=ids), self.assertRaisesRegex(ValueError, 'co-presenters'):
                presentations.save(self.store, TOKEN, dict(self.talk, co_presenter_ids=ids))
        saved = presentations.save(self.store, TOKEN, dict(self.talk, co_presenter_ids=[partner_id]))
        destination = Store(self.store.database.parent / 'next.sqlite3')
        destination.sync([self.people[0]])
        version = self.store.invitation(TOKEN, include_presentations=True)['presentation_order_version']
        with self.assertRaisesRegex(ValueError, 'co-presenter'):
            presentations.move(self.store, destination, owner_id, version)
        self.assertEqual(self.store.invitation(TOKEN)['presentation']['version'], saved['version'])
        destination.sync(self.people)
        presentations.move(self.store, destination, owner_id, version)
        self.assertEqual(self.store.invitation('B'*43)['presentation_contribution'], {})
        joint = destination.invitation('B'*43, include_presentations=True)['editable_presentations'][0]
        self.assertEqual(joint['participant_id'], owner_id)
        presentations.save(destination, 'B'*43, {}, joint['version'], remove=True, participant_id=owner_id)
        self.assertEqual(destination.invitation(TOKEN)['presentation'], {})

    def test_presentations_survive_date_changes_and_can_be_updated_after_finalization(self):
        self.store.respond(dict(RESPONSE, comment='Keep availability separate.'))
        saved = presentations.save(self.store, TOKEN, self.talk)
        self.assertEqual(self.store.invitation(TOKEN)['answers'], {SLOT:'available'})
        changed = copy.deepcopy(self.people)
        for person in changed:
            person['poll'] = dict(POLL, location='New room')
            person['revision'] = seminar.event_revision(person['poll'])
        self.store.sync(changed)
        self.assertEqual(self.store.invitation(TOKEN)['presentation'], saved)
        with self.store.session(write=True) as connection:
            self.store.write_state(connection, dict(final_event=seminar.event_data(POLL, POLL['slots'][0])))
        with patch('seminar.now', return_value=POLL['slots'][0]['end']):
            updated = presentations.save(self.store, TOKEN, dict(self.talk, abstract='Updated abstract.'), saved['version'])
        self.assertEqual(updated['abstract'], 'Updated abstract.')

    def test_author_timings_persist_and_reject_invalid_minutes(self):
        saved = presentations.save(self.store, TOKEN, self.talk)
        self.assertIsNone(saved['presentation_minutes'])
        self.assertIsNone(saved['questions_minutes'])
        proposal = dict(self.talk, presentation_minutes=25, questions_minutes=10)
        saved = presentations.save(self.store, TOKEN, proposal, saved['version'])
        uploaded = presentations.upload(self.store, TOKEN, 'slides', 'talk.pdf', b'%PDF-1.4\n', saved['version'])
        self.assertEqual(uploaded['presentation_minutes'], 25)
        self.assertEqual(uploaded['questions_minutes'], 10)
        talk = self.store.invitation('B'*43, include_presentations=True)['presentations'][0]
        self.assertEqual((talk['presentation_minutes'], talk['questions_minutes']), (25, 10))
        for key in ('presentation_minutes', 'questions_minutes'):
            for value in (-1, 481, 2.5, True, '20'):
                with self.subTest(key=key, value=value), self.assertRaises(ValueError):
                    presentations.save(self.store, TOKEN, dict(proposal, **{key:value}), uploaded['version'])
        with self.assertRaises(ValueError):
            presentations.save(self.store, TOKEN, dict(proposal, presentation_minutes=0), uploaded['version'])
        zero = presentations.save(self.store, TOKEN, dict(proposal, questions_minutes=0), uploaded['version'])
        self.assertEqual(zero['questions_minutes'], 0)
        cleared = presentations.save(self.store, TOKEN, dict(self.talk, questions_minutes=None), zero['version'])
        self.assertIsNone(cleared['questions_minutes'])
        self.assertEqual(cleared['presentation_minutes'], 25)

    def test_placeholder_requires_a_title_stays_internal_and_can_become_a_talk(self):
        with self.assertRaises(ValueError):
            presentations.save(self.store, TOKEN, dict(title='', status='placeholder'))
        with self.assertRaises(ValueError):
            presentations.save(self.store, TOKEN, dict(title='Provisional topic', status='placeholder', visibility='public'))
        saved = presentations.save(self.store, TOKEN, dict(title='Provisional topic', status='placeholder'))
        self.assertEqual(saved['status'], 'placeholder')
        self.assertEqual(self.store.invitation(TOKEN, include_presentations=True)['presentations'][0]['status'], 'placeholder')
        updated = presentations.save(self.store, TOKEN, dict(self.talk, status='talk'), saved['version'])
        self.assertEqual(updated['status'], 'talk')

    def test_visibility_defaults_to_internal_and_public_access_can_be_revoked(self):
        saved = presentations.save(self.store, TOKEN, self.talk)
        self.assertEqual(saved['visibility'], 'internal')
        # Existing proposals without a visibility choice remain internal.
        with self.store.session(write=True) as connection:
            legacy = {key:value for key,value in saved.items() if key not in ('files', 'visibility', 'presentation_minutes', 'questions_minutes')}
            connection.connection().exec_driver_sql('UPDATE presentations SET data=?', (json.dumps(legacy),))
        self.assertEqual(self.store.invitation(TOKEN)['presentation']['visibility'], 'internal')
        self.assertIsNone(self.store.invitation(TOKEN)['presentation']['presentation_minutes'])
        self.assertIsNone(self.store.invitation(TOKEN)['presentation']['questions_minutes'])
        uploaded = presentations.upload(self.store, TOKEN, 'slides', 'talk.pdf', b'%PDF-1.4\n', saved['version'])
        file_id = uploaded['files']['slides']['id']
        def public_talks():
            with self.store.session(write=True) as connection:
                return presentations.listing(self.store, connection)
        self.assertEqual(public_talks(), [])
        with self.assertRaises(ValueError):
            presentations.material(self.store, None, file_id)
        for visibility in ('everyone', '', None, True, []):
            with self.subTest(visibility=visibility), self.assertRaises(ValueError):
                presentations.save(self.store, TOKEN, dict(self.talk, visibility=visibility), uploaded['version'])
        public = presentations.save(self.store, TOKEN, dict(self.talk, visibility='public'), uploaded['version'])
        presentations.save(self.store, 'C'*43, dict(self.talk, title='Unpublished idea'))
        listing = public_talks()
        self.assertEqual([row['name'] for row in listing], ['Ada'])
        self.assertEqual(listing, [{'name':'Ada', 'title':self.talk['title'], 'abstract':self.talk['abstract']}])
        for token in (None, '', 'X'*43):
            with self.subTest(token=token), self.assertRaises(ValueError):
                presentations.material(self.store, token, file_id)
        private = self.store.invitation('B'*43, include_presentations=True)['presentations'][0]
        self.assertEqual(private['title'], self.talk['title'])
        self.assertEqual(private['abstract'], self.talk['abstract'])
        self.assertEqual(private['explainer_url'], self.talk['explainer_url'])
        self.assertEqual(presentations.material(self.store, 'B'*43, file_id)['content'], b'%PDF-1.4\n')
        internal = presentations.save(self.store, TOKEN, dict(self.talk, visibility='internal'), public['version'])
        self.assertEqual(public_talks(), [])
        with self.assertRaises(ValueError):
            presentations.material(self.store, None, file_id)
        self.assertEqual(presentations.material(self.store, 'B'*43, file_id)['content'], b'%PDF-1.4\n')
        public = presentations.save(self.store, TOKEN, dict(self.talk, visibility='public'), internal['version'])
        presentations.save(self.store, TOKEN, {}, public['version'], remove=True)
        self.assertEqual(public_talks(), [])
        with self.assertRaises(ValueError):
            presentations.material(self.store, None, file_id)

    def test_uploads_are_private_replaceable_and_revoked_with_the_presenter(self):
        saved = presentations.save(self.store, TOKEN, self.talk)
        for kind, name, data in [('slides', 'bad.html', b'<script>x</script>'), ('explainer', '../x.html', b'<p>x</p>'),
                                 ('slides', 'fake.pdf', b'not a PDF'), ('slides', 'large.pdf', b'%PDF-' + b'x'*presentations.MAX_FILE_SIZE)]:
            with self.subTest(name=name), self.assertRaises(ValueError):
                presentations.upload(self.store, TOKEN, kind, name, data, saved['version'])
        with self.assertRaises(ValueError):
            presentations.upload(self.store, 'B'*43, 'slides', 'talk.pdf', b'%PDF-1.4\n', '')
        uploaded = presentations.upload(self.store, TOKEN, 'explainer', 'idea.html', b'<h1>My idea</h1>', saved['version'])
        file_id = uploaded['files']['explainer']['id']
        self.assertEqual(presentations.material(self.store, 'B'*43, file_id)['content'], b'<h1>My idea</h1>')
        with self.assertRaises(ValueError):
            presentations.material(self.store, 'X'*43, file_id)
        replaced = presentations.upload(self.store, TOKEN, 'explainer', 'new.html', b'<h1>New idea</h1>', uploaded['version'])
        self.assertEqual(replaced['files']['explainer']['id'], file_id)
        self.assertEqual(replaced['files']['explainer']['path'], uploaded['files']['explainer']['path'])
        self.assertEqual(presentations.material(self.store, TOKEN, file_id)['content'], b'<h1>New idea</h1>')
        self.store.sync(self.people[1:])
        with self.assertRaises(ValueError):
            presentations.material(self.store, 'B'*43, replaced['files']['explainer']['id'])

    def test_material_meta_returns_consistent_talk_header_and_enforces_visibility(self):
        saved = presentations.save(self.store, TOKEN, dict(self.talk, co_presenter_ids=['b'*24], presentation_minutes=20, questions_minutes=10))
        uploaded = presentations.upload(self.store, TOKEN, 'explainer', 'notes.html', b'<h1>Notes</h1>', saved['version'], day='2026-12-01', slug='notes')
        file_id = uploaded['files']['explainer']['id']
        with self.assertRaises(ValueError):
            presentations.material_meta(self.store, None, file_id, public=True, event_name='Seminar 1')
        internal_meta = presentations.material_meta(self.store, 'B'*43, file_id, public=True, event_name='Seminar 1')
        self.assertEqual(internal_meta['title'], self.talk['title'])
        self.assertEqual(internal_meta['abstract'], self.talk['abstract'])
        self.assertEqual(internal_meta['name'], 'Ada & Prof. Dr. Bea')
        self.assertEqual(internal_meta['date'], '2026-12-01')
        self.assertEqual(internal_meta['event_name'], 'Seminar 1')
        self.assertEqual(internal_meta['visibility'], 'internal')
        self.assertNotIn('email', internal_meta)
        presentations.save(self.store, TOKEN, dict(self.talk, co_presenter_ids=['b'*24], visibility='public'), uploaded['version'])
        with self.store.session(write=True) as connection:
            self.store.write_state(connection, dict(programme=dict(room='Room 215, Sanderring 2')))
        public_meta = presentations.material_meta(self.store, None, file_id, public=True, event_name='Seminar 1')
        self.assertEqual(public_meta['visibility'], 'public')
        self.assertEqual(public_meta['name'], 'Ada & Prof. Dr. Bea')
        self.assertEqual(presentations.presenter_display_name({'name':'Nikolai Stein', 'role':'professor'}), 'Dr. Nikolai Stein')
        self.assertEqual(presentations.presenter_display_name({'name':'Dr. Nikolai Stein', 'role':'professor'}), 'Dr. Nikolai Stein')
        self.assertEqual(presentations.presenter_display_name({'name':'Christian Klöcker', 'role':'member', 'academic_role':'Postdoc'}), 'Dr. Christian Klöcker')
        self.assertEqual(presentations.presenter_display_name({'name':'Dr. Christian Klöcker', 'role':'member', 'academic_role':'Postdoc'}), 'Dr. Christian Klöcker')
        self.assertEqual(presentations.presenter_display_name({'name':'Christoph Flath', 'role':'professor'}), 'Prof. Dr. Christoph Flath')
        self.assertEqual(presentations.presenter_display_name({'name':'Prof. Dr. Christoph Flath', 'role':'professor'}), 'Prof. Dr. Christoph Flath')
        self.assertEqual(presentations.presenter_department({'name':'Prof. Dr. Christoph Flath'}), 'Chair of Information Systems and Business Analytics')
        self.assertEqual(presentations.presenter_department({'name':'Dr. Nikolai Stein'}), 'Chair of Information Systems and Business Analytics')
        self.assertEqual(presentations.presenter_department({'name':'Prof. Dr. Richard Pibernik'}), 'Chair of Logistics and Quantitative Methods')
        self.assertEqual(presentations.presenter_department({'name':'Müge Dedeoğlu'}), 'Chair of Logistics and Quantitative Methods')
        self.assertEqual(presentations.presenter_department({'name':'Prof. Dr. Christoph Flath', 'department':''}), '')
        self.assertEqual(presentations.presenter_department({'name':'Ada', 'department':'Custom Chair'}), 'Custom Chair')
        self.assertEqual(presentations.presenter_affiliation({'name':'Prof. Dr. Christoph Flath', 'role':'professor', 'academic_role':'Professor'}), 'Chair of Information Systems and Business Analytics')
        self.assertEqual(presentations.presenter_affiliation({'name':'Aabhash Dhakal', 'role':'student', 'academic_role':'PhD'}), 'PhD student at Chair of Information Systems and Business Analytics')
        self.assertEqual(presentations.presenter_affiliation({'name':'Aabhash Dhakal', 'role':'student'}), 'PhD student at Chair of Information Systems and Business Analytics')
        self.assertEqual(presentations.presenter_affiliation({'name':'Dr. Nikolai Stein', 'role':'member', 'academic_role':'Postdoc'}), 'Chair of Information Systems and Business Analytics')
        self.assertEqual(public_meta['affiliation'], 'University of Würzburg')
        self.assertEqual(public_meta['room'], 'Room 215, Sanderring 2')
        self.assertEqual(public_meta['location'], 'Room 215, Sanderring 2')
        self.assertEqual(public_meta['abstract'], self.talk['abstract'])
