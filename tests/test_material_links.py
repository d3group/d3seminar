import copy
import json
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).parents[1] / 'scripts'))
import presentations
import seminar
from models import MaterialLink, PresentationFile
from server import Application, Store, create_app
from test_server import INVITE, TOKEN


class MaterialLinkTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        config = json.loads((Path(__file__).parent / 'fixtures/programme.json').read_text())
        self.root = Store(Path(temporary.name) / 'responses.sqlite3')
        self.service = Application(self.root, config, admin_secret='test-only')
        self.service.port = 8765
        self.client = create_app(self.service).test_client()
        self.people = [dict(INVITE, role='student'), dict(INVITE, id='b'*24,
            name='Bea', email='bea@example.com', role='professor', token_hash=seminar.digest('B'*43))]
        for store in self.service.stores.values():
            store.sync(copy.deepcopy(self.people))
        self.child = self.service.stores['seminar-2']

    def get(self, url, **kwargs):
        response = self.client.get(url, base_url='http://localhost:8765', **kwargs)
        self.addCleanup(response.close)
        return response

    def upload(self, store=None, slug='research', token=TOKEN):
        store = store or self.child
        saved = presentations.save(store, token, dict(title='Research', abstract='Private abstract'))
        return presentations.upload(store, token, 'explainer', 'idea.html', b'<h1>Research</h1>',
            saved['version'], catalog=self.root, day='2026-12-01', slug=slug)

    def test_bookmarks_authentication_publication_and_revocation(self):
        saved = self.upload()
        file = saved['files']['explainer']
        path = file['path']
        self.assertEqual(path, '/talks/2026-12-01/research')
        redirected = self.get(path)
        self.assertEqual(redirected.status_code, 302)
        self.assertTrue(redirected.headers['Location'].endswith('/talk.html?talk=2026-12-01/research'))
        viewer = self.get('/talk.html')
        self.assertEqual(viewer.status_code, 200)
        self.assertEqual(viewer.headers['X-Robots-Tag'], 'noindex')
        url = '/api/material?path=' + path
        self.assertEqual(self.get(url).status_code, 401)
        self.assertEqual(self.get(url + '&token=' + TOKEN).status_code, 401)
        self.assertEqual(self.get(url, headers={'X-Invitation-Token':'X'*43}).status_code, 401)
        response = self.get(url, headers={'X-Invitation-Token':TOKEN})
        self.assertEqual(response.data, b'<h1>Research</h1>')
        self.assertIn('sandbox allow-scripts', response.headers['Content-Security-Policy'])
        self.assertEqual(response.headers['Cache-Control'], 'no-store')
        public = presentations.save(self.child, TOKEN, dict(saved, visibility='public'), saved['version'])
        self.assertEqual(self.get(url).status_code, 200)
        with self.child.session() as session:
            listing = presentations.listing(self.child, session)
        self.assertEqual(listing, [dict(name='Ada', title='Research', abstract='Private abstract', files=dict(explainer={
            key:file[key] for key in ('path', 'name', 'mime')}))])
        private = presentations.save(self.child, TOKEN, dict(public, visibility='internal'), public['version'])
        self.assertEqual(self.get(url).status_code, 401)
        self.child.sync(self.people[:1])
        self.assertEqual(self.get(url, headers={'X-Invitation-Token':'B'*43}).status_code, 401)
        presentations.save(self.child, TOKEN, dict(private, visibility='public'), private['version'])
        self.child.sync(self.people[1:])
        self.assertEqual(self.get(url).status_code, 401)

    def test_replacement_and_move_preserve_url_and_content(self):
        saved = self.upload()
        file = saved['files']['explainer']
        replaced = presentations.upload(self.child, TOKEN, 'explainer', 'new.html', b'<p>New</p>',
            saved['version'], catalog=self.root)
        self.assertEqual(replaced['files']['explainer']['id'], file['id'])
        self.assertEqual(replaced['files']['explainer']['path'], file['path'])
        with self.assertRaisesRegex(ValueError, 'permanent'):
            presentations.upload(self.child, TOKEN, 'explainer', 'new.html', b'<p>No</p>',
                replaced['version'], catalog=self.root, slug='changed')
        version = self.child.invitation(TOKEN, include_presentations=True)['presentation_order_version']
        presentations.move(self.child, self.root, self.people[0]['id'], version)
        response = self.get('/api/material?path=' + file['path'], headers={'X-Invitation-Token':TOKEN})
        self.assertEqual(response.data, b'<p>New</p>')
        self.assertEqual(self.child.invitation(TOKEN)['presentation'], {})

    def test_global_collisions_are_atomic_and_retired_urls_cannot_be_reused(self):
        saved = self.upload()
        other = presentations.save(self.root, TOKEN, dict(title='Other'))
        with self.assertRaisesRegex(ValueError, 'reserved'):
            presentations.upload(self.root, TOKEN, 'explainer', 'other.html', b'other',
                other['version'], catalog=self.root, day='2026-12-01', slug='research')
        self.assertEqual(self.root.invitation(TOKEN)['presentation'], other)
        presentations.save(self.child, TOKEN, {}, saved['version'], remove=True)
        self.assertEqual(self.get('/talks/2026-12-01/research').status_code, 404)
        with self.assertRaisesRegex(ValueError, 'reserved'):
            presentations.upload(self.root, TOKEN, 'explainer', 'other.html', b'other',
                other['version'], catalog=self.root, day='2026-12-01', slug='research')

    def test_simultaneous_reservations_have_one_winner(self):
        for store in (self.root, self.child):
            presentations.save(store, TOKEN, dict(title='Research'))
        def reserve(store):
            version = store.invitation(TOKEN)['presentation']['version']
            try:
                presentations.upload(store, TOKEN, 'explainer', 'idea.html', b'idea', version,
                    catalog=self.root, day='2026-12-01', slug='one-address')
                return True
            except ValueError as error:
                self.assertIn('reserved', str(error))
                return False
        with ThreadPoolExecutor(max_workers=2) as pool:
            self.assertEqual(sorted(pool.map(reserve, (self.root, self.child))), [False, True])

    def test_invalid_paths_and_backfill_do_not_change_files(self):
        for day, slug in [('2026-02-30', 'idea'), ('2026-1-01', 'idea'), ('2026-12-01', '../idea'),
                          ('2026-12-01', 'a/b'), ('2026-12-01', 'A'), ('2026-12-01', 'a'*81)]:
            with self.subTest(day=day, slug=slug), self.assertRaises(ValueError):
                presentations.material_path(day, slug)
        saved = self.upload()
        file = saved['files']['explainer']
        with self.root.session(write=True) as session:
            session.delete(session.get(MaterialLink, file['path']))
        with self.child.session(write=True) as session:
            session.get(PresentationFile, file['id']).path = None
        for _ in range(2):
            presentations.ensure_material_links(self.root, self.service.stores.values())
        backfilled = self.child.invitation(TOKEN)['presentation']['files']['explainer']
        self.assertEqual(backfilled['id'], file['id'])
        self.assertEqual(presentations.material(self.child, TOKEN, file['id'])['content'], b'<h1>Research</h1>')
        redirected = self.get(backfilled['path'])
        self.assertEqual(redirected.status_code, 302)
        self.assertTrue(redirected.headers['Location'].endswith('/talk.html?talk=' + backfilled['path'].removeprefix('/talks/')))

    def test_seven_day_cutoff_allows_only_publication_by_authors(self):
        saved = self.upload()
        end = datetime.fromisoformat('2026-12-01T18:00:00+01:00')
        with self.child.session(write=True) as session:
            self.child.write_state(session, dict(final_event=dict(start='2026-11-29T09:00:00+01:00', end=end.isoformat())))
        cutoff = end + timedelta(days=7)
        with patch('seminar.now', return_value=(cutoff-timedelta(seconds=1)).isoformat()):
            saved = presentations.save(self.child, TOKEN, dict(saved, abstract='Last edit'), saved['version'])
            self.assertFalse(self.child.invitation(TOKEN)['presentations_locked'])
        with patch('seminar.now', return_value=cutoff.isoformat()):
            invitation = self.child.invitation(TOKEN, include_presentations=True)
            self.assertTrue(invitation['presentations_locked'])
            self.assertEqual(invitation['presentation_edit_deadline'], cutoff.isoformat())
            operations = [
                lambda: presentations.save(self.child, TOKEN, dict(saved, title='Changed'), saved['version']),
                lambda: presentations.save(self.child, TOKEN, dict(saved, visibility='public', abstract='Changed'), saved['version']),
                lambda: presentations.save(self.child, TOKEN, {}, saved['version'], remove=True),
                lambda: presentations.save(self.child, 'B'*43, dict(title='Late talk')),
                lambda: presentations.upload(self.child, TOKEN, 'explainer', 'new.html', b'new', saved['version'], catalog=self.root),
                lambda: presentations.move(self.child, self.root, self.people[0]['id'], invitation['presentation_order_version']),
                lambda: presentations.reorder(self.child, [self.people[0]['id']], invitation['presentation_order_version']),
            ]
            for operation in operations:
                with self.assertRaisesRegex(ValueError, 'locked'):
                    operation()
            self.assertEqual(self.child.invitation(TOKEN)['presentation'], saved)
            public = presentations.save(self.child, TOKEN, dict(visibility='public'), saved['version'])
            self.assertEqual(public['abstract'], 'Last edit')
            self.assertEqual(public['files'], saved['files'])
            self.assertEqual(self.get('/api/material?path=' + saved['files']['explainer']['path']).status_code, 200)
            with self.assertRaisesRegex(ValueError, 'locked'):
                presentations.save(self.child, TOKEN, dict(visibility='internal'), public['version'])
