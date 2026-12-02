import io
import json
from pathlib import Path
import secrets
import re
import unicodedata
from contextlib import contextmanager
from datetime import date, datetime, timedelta
from urllib.parse import urlparse
import zipfile

from sqlalchemy import delete, func, select

import seminar
from models import Invitation, Presentation, PresentationFile

MAX_FILE_SIZE = 20 * 1024 * 1024
PRESENTER_ROLES = {'student', 'professor', 'member'}
DOCTOR_NAMES = {'nikolai stein', 'niko stein', 'christian klöcker', 'christian kloecker'}
DEFAULT_DEPARTMENTS = {
    'christoph flath': 'Chair of Information Systems and Business Analytics',
    'nikolai stein': 'Chair of Information Systems and Business Analytics',
    'niko stein': 'Chair of Information Systems and Business Analytics',
    'aabhash dhakal': 'Chair of Information Systems and Business Analytics',
    'julien froidefond': 'Chair of Information Systems and Business Analytics',
    'nico elbert': 'Chair of Information Systems and Business Analytics',
    'robin derzbach': 'Chair of Information Systems and Business Analytics',
    'tim lachner': 'Chair of Information Systems and Business Analytics',
    'richard pibernik': 'Chair of Logistics and Quantitative Methods',
    'can ozbas': 'Chair of Logistics and Quantitative Methods',
    'ivane antonov': 'Chair of Logistics and Quantitative Methods',
    'kai gunder': 'Chair of Logistics and Quantitative Methods',
    'magnus maichle': 'Chair of Logistics and Quantitative Methods',
    'muge dedeoglu': 'Chair of Logistics and Quantitative Methods',
    'sohom mukherjee': 'Chair of Logistics and Quantitative Methods',
    'anh duy pham': 'Chair of Logistics and Quantitative Methods',
    'christiane kleespies': 'Chair of Logistics and Quantitative Methods & Chair of Information Systems Engineering',
    'frederic thiesse': 'Chair of Information Systems Engineering',
    'manuel zall': 'Chair of Information Systems Engineering',
    'martin mohle': 'Chair of Information Systems Engineering',
    'martin moehle': 'Chair of Information Systems Engineering',
    'sofia scattolin': 'Chair of Information Systems Engineering',
    'gunther gust': 'Chair of Business Informatics and AI in Business',
    'justus ameling': 'Chair of Business Informatics and AI in Business',
    'vanessa haustein': 'Chair of Business Informatics and AI in Business',
    'viet nguyen': 'Chair of Business Informatics and AI in Business',
    'lucas stich': 'Junior Professorship of Marketing Analytics',
    'carla hamm': 'Junior Professorship of Marketing Analytics',
    'christian klocker': 'Chair of Business Journalism and Business Communication',
    'christian kloecker': 'Chair of Business Journalism and Business Communication',
    'lea freimann': 'Chair of Business Journalism and Business Communication',
}


def _department_key(name):
    bare = seminar.TITLE_PREFIX_RE.sub('', (name or '').strip()).strip().replace('-', ' ').replace('ß', 'ss').replace('ı', 'i')
    folded = ''.join(ch for ch in unicodedata.normalize('NFKD', bare) if not unicodedata.combining(ch))
    return ' '.join(folded.casefold().split())


def presenter_department(person):
    if 'department' in person:
        return (person.get('department') or '').strip()
    return DEFAULT_DEPARTMENTS.get(_department_key(person.get('name')), '')


def presenter_affiliation(person):
    dept = presenter_department(person)
    if not dept:
        return ''
    academic_role = (person.get('academic_role') or '').strip()
    if academic_role == 'PhD' or (not academic_role and person.get('role') == 'student'):
        return f'PhD student at {dept}'
    return dept


def presenter_display_name(person):
    name = (person.get('name') or '').strip()
    if not name or re.match(r'^(?:Jun\.-Prof\.|Prof\.|Professor|Dr\.|PD)(?:\s|$)', name, re.IGNORECASE):
        return name
    academic_role = person.get('academic_role', '')
    if academic_role == 'Postdoc' or name.casefold() in DOCTOR_NAMES:
        return f'Dr. {name}'
    if person.get('role') == 'professor' or academic_role == 'Professor':
        return f'Prof. Dr. {name}'
    return name
MATERIAL_POLICY = "sandbox allow-scripts; default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; img-src data: blob:; font-src data:; connect-src 'none'; form-action 'none'; base-uri 'none'; frame-ancestors 'none'"


def edit_deadline(store, session):
    end = (store.state(session).get('final_event') or {}).get('end')
    return (datetime.fromisoformat(end) + timedelta(days=7)).isoformat() if end else None


def content_locked(store, session):
    deadline = edit_deadline(store, session)
    return bool(deadline and datetime.fromisoformat(seminar.now()) >= datetime.fromisoformat(deadline))


def material_path(day, slug):
    if not isinstance(day, str) or not re.fullmatch(r'\d{4}-\d{2}-\d{2}', day):
        raise ValueError('Choose a valid date for the explainer URL.')
    date.fromisoformat(day)
    if not isinstance(slug, str) or not re.fullmatch(r'[a-z0-9]+(?:-[a-z0-9]+)*', slug) or len(slug) > 80:
        raise ValueError('Use up to 80 lowercase letters, numbers and hyphens for the URL name.')
    return f'/talks/{day}/{slug}'


def default_slug(name):
    name = unicodedata.normalize('NFKD', Path(name).stem).encode('ascii', 'ignore').decode().lower()
    return re.sub(r'[^a-z0-9]+', '-', name).strip('-')[:60].strip('-') or 'explainer'


@contextmanager
def linked_session(store, catalog):
    # Reserve the global URL and write the event file in the same SQLite transaction.
    with catalog.session(write=True) as session:
        if store.database.resolve() != catalog.database.resolve():
            connection = session.connection()
            connection.exec_driver_sql('ATTACH DATABASE ? AS material_event', (str(store.database.resolve()),))
            connection.execution_options(schema_translate_map={None:'material_event'})
        yield session


def reserve_path(session, file_id, path):
    connection = session.connection()
    existing = connection.exec_driver_sql('SELECT file_id FROM main.material_links WHERE path=?', (path,)).scalar()
    if existing is not None and existing != file_id:
        raise ValueError('That explainer URL is already reserved. Choose another name.')
    connection.exec_driver_sql('INSERT OR IGNORE INTO main.material_links (path, file_id) VALUES (?, ?)', (path, file_id))


def ensure_material_links(catalog, stores):
    """Give existing explainers permanent URLs once, keeping their IDs and bytes."""
    for store in stores:
        with linked_session(store, catalog) as session:
            for file in session.scalars(select(PresentationFile).where(PresentationFile.kind == 'explainer', PresentationFile.path.is_(None))):
                state = store.state(session)
                day = (state.get('final_event') or {}).get('start', seminar.now())[:10]
                file.path = material_path(day, default_slug(file.name) + '-' + file.id[:8])
                reserve_path(session, file.id, file.path)


def own(session, participant_id):
    result = session.scalar(select(Presentation.data).where(Presentation.participant_id == participant_id))
    if result is None:
        return {}
    result.setdefault('visibility', 'internal')
    result.setdefault('status', 'talk')
    result.setdefault('presentation_minutes', None)
    result.setdefault('questions_minutes', None)
    result['files'] = {kind:dict(id=key, name=name, mime=mime, size=size, path=path) for key, kind, name, mime, size, path in session.execute(
        select(PresentationFile.id, PresentationFile.kind, PresentationFile.name, PresentationFile.mime,
               func.length(PresentationFile.content), PresentationFile.path).where(PresentationFile.participant_id == participant_id))}
    return result


def ordered_people(people, state):
    order = {key:index for index, key in enumerate(state.get('programme_order', []))}
    return sorted(people, key=lambda person: (order.get(person['id'], len(order)), person['name'].casefold(), person['id']))


def contribution(session, participant_id):
    """Count a participant's own or joint contribution toward presentation progress."""
    for owner_id, talk in session.execute(select(Presentation.participant_id, Presentation.data)):
        if owner_id != participant_id and participant_id not in talk.get('co_presenter_ids', []):
            continue
        owner = session.get(Invitation, owner_id)
        if owner and owner.data.get('active') and owner.data.get('role') in PRESENTER_ROLES:
            return {key:talk.get(key, '') for key in ('title', 'abstract')}
    return {}


def listing(store, session, viewer_id=None):
    people = ordered_people(store.records(session), store.state(session))
    eligible = {person['id']:person for person in people if person['active'] and person.get('role') in PRESENTER_ROLES}
    result = []
    for person in people:
        if not person['active'] or person.get('role') not in PRESENTER_ROLES:
            continue
        talk = own(session, person['id'])
        if talk and (viewer_id is not None or talk['visibility'] == 'public'):
            presenters = [person, *[eligible[key] for key in talk.get('co_presenter_ids', []) if key in eligible]]
            row = dict(name=' & '.join(presenter_display_name(presenter) for presenter in presenters), title=talk['title'], abstract=talk.get('abstract', ''))
            departments = list(dict.fromkeys(dept for dept in (presenter_affiliation(presenter) for presenter in presenters) if dept))
            if departments:
                row['department'] = ' · '.join(departments)
            if viewer_id is None and talk['files'].get('explainer', {}).get('path'):
                file = talk['files']['explainer']
                row['files'] = {'explainer':{key:file[key] for key in ('path', 'mime', 'name')}}
            if viewer_id is not None:
                row['presenters'] = [dict(id=presenter['id'], name=presenter_display_name(presenter), email=presenter['email'], department=presenter_department(presenter)) for presenter in presenters]
                row['participant_id'] = person['id']
                row['email'] = person['email']
                row.update({key:talk[key] for key in ('abstract', 'visibility', 'status', 'presentation_minutes', 'questions_minutes', 'explainer_url', 'slides_url', 'files')})
                row['mine'] = viewer_id in [presenter['id'] for presenter in presenters]
            result.append(row)
    return result


def order_version(talks):
    return seminar.event_revision([talk['participant_id'] for talk in talks])


def reorder(store, ordered_ids, version):
    with store.session(write=True) as session:
        if content_locked(store, session):
            raise ValueError('Talks are locked seven days after the event ends.')
        talks = listing(store, session, viewer_id='')
        current = [talk['participant_id'] for talk in talks]
        if version != order_version(talks):
            raise ValueError('The running order changed. Reload the agenda before moving a talk.')
        if (not isinstance(ordered_ids, list) or any(not isinstance(key, str) for key in ordered_ids)
                or len(ordered_ids) != len(current) or set(ordered_ids) != set(current)):
            raise ValueError('Include each current presenter exactly once in the running order.')
        store.write_state(session, dict(store.state(session), programme_order=ordered_ids))


def move(store, destination, participant_id, version):
    if store.database == destination.database:
        raise ValueError('Choose a different event.')
    # One SQLite transaction covers both event databases, including uploaded files.
    with store.session(write=True) as session:
        if content_locked(store, session):
            raise ValueError('Talks are locked seven days after the event ends.')
        connection = session.connection()
        connection.exec_driver_sql('ATTACH DATABASE ? AS destination', (str(destination.database.resolve()),))
        talks = listing(store, session, viewer_id='')
        if version != order_version(talks):
            raise ValueError('The running order changed. Reload the agenda before moving a talk.')
        if participant_id not in [talk['participant_id'] for talk in talks]:
            raise ValueError('Choose a current presenter.')
        person = next(person for person in store.records(session) if person['id'] == participant_id)
        target = connection.exec_driver_sql('SELECT data FROM destination.invitations WHERE id=?', (participant_id,)).scalar()
        target = json.loads(target) if target else None
        if (not target or not target.get('active') or target.get('role') not in PRESENTER_ROLES
                or target['token_hash'] != person['token_hash'] or target['email'] != person['email']):
            raise ValueError('The author needs a matching active invitation to the destination event.')
        talk = own(session, participant_id)
        for key in talk.get('co_presenter_ids', []):
            source = session.get(Invitation, key)
            raw = connection.exec_driver_sql('SELECT data FROM destination.invitations WHERE id=?', (key,)).scalar()
            co_presenter = json.loads(raw) if raw else None
            if (not source or not co_presenter or not co_presenter.get('active')
                    or co_presenter.get('role') not in PRESENTER_ROLES
                    or co_presenter['token_hash'] != source.data['token_hash']
                    or co_presenter['email'] != source.data['email']):
                raise ValueError('Every co-presenter needs a matching active invitation to the destination event.')
        if connection.exec_driver_sql('SELECT 1 FROM destination.presentations WHERE participant_id=?', (participant_id,)).scalar():
            raise ValueError('This author already has a talk in that event. Ask them to resolve it before moving this talk.')
        target_state = connection.exec_driver_sql('SELECT data FROM destination.poll_state WHERE id=1').scalar()
        target_state = json.loads(target_state) if target_state else {}
        if target_state.get('archived'):
            raise ValueError('Talks cannot be moved into an archived event.')
        target_end = (target_state.get('final_event') or {}).get('end')
        if target_end and datetime.fromisoformat(seminar.now()) >= datetime.fromisoformat(target_end) + timedelta(days=7):
            raise ValueError('Talks are locked seven days after the destination event ends.')
        target_people = [json.loads(raw) for raw, in connection.exec_driver_sql('SELECT data FROM destination.invitations')]
        target_talks = set(connection.exec_driver_sql('SELECT participant_id FROM destination.presentations').scalars())
        target_state['programme_order'] = [person['id'] for person in ordered_people(target_people, target_state)
                                           if person['active'] and person['id'] in target_talks] + [participant_id]
        connection.exec_driver_sql('INSERT INTO destination.presentations (participant_id, data) SELECT participant_id, data FROM main.presentations WHERE participant_id=?', (participant_id,))
        connection.exec_driver_sql('INSERT INTO destination.presentation_files (id, participant_id, kind, name, mime, content, path) SELECT id, participant_id, kind, name, mime, content, path FROM main.presentation_files WHERE participant_id=?', (participant_id,))
        connection.exec_driver_sql('DELETE FROM main.presentation_files WHERE participant_id=?', (participant_id,))
        connection.exec_driver_sql('DELETE FROM main.presentations WHERE participant_id=?', (participant_id,))
        connection.exec_driver_sql('INSERT INTO destination.poll_state (id, data) VALUES (1, ?) ON CONFLICT(id) DO UPDATE SET data=excluded.data', (json.dumps(target_state),))
        state = store.state(session)
        state['programme_order'] = [talk['participant_id'] for talk in talks if talk['participant_id'] != participant_id]
        store.write_state(session, state)


def editable(store, session, token, version, participant_id=None):
    person = store.lookup(session, token)
    if store.state(session).get('archived'):
        raise ValueError('This event is archived. Add or edit your talk in the next seminar.')
    if person.get('role') not in PRESENTER_ROLES:
        raise ValueError('Your invitation does not allow presentation submissions. Please contact Aabhash.')
    owner_id = participant_id or person['id']
    if not isinstance(owner_id, str):
        raise ValueError('Choose a valid talk.')
    current = own(session, owner_id)
    owner = session.get(Invitation, owner_id)
    if (not owner or not owner.data.get('active') or owner.data.get('role') not in PRESENTER_ROLES
            or (owner_id != person['id'] and person['id'] not in current.get('co_presenter_ids', []))):
        raise ValueError('Only listed presenters can edit this talk.')
    if version != current.get('version', ''):
        raise ValueError('This presentation changed in another window. Reload the Agenda page before saving.')
    return owner.data, current


def write(session, participant_id, proposal):
    data = {key:value for key,value in proposal.items() if key != 'files'}
    data.update(version=secrets.token_hex(16), updated_at=seminar.now())
    session.merge(Presentation(participant_id=participant_id, data=data))
    return own(session, participant_id)


def save(store, token, proposal, version='', remove=False, participant_id=None):
    with store.session(write=True) as session:
        person, current = editable(store, session, token, version, participant_id)
        if content_locked(store, session):
            if (remove or not current or not isinstance(proposal, dict)
                    or proposal.get('visibility') != 'public' or current.get('status') == 'placeholder'
                    or any(key != 'visibility' and value != current.get(key) for key, value in proposal.items())):
                raise ValueError('Talks are locked seven days after the event ends. You can only make an existing talk Public.')
            return write(session, person['id'], dict(current, visibility='public'))
        if remove:
            session.execute(delete(PresentationFile).where(PresentationFile.participant_id == person['id']))
            session.execute(delete(Presentation).where(Presentation.participant_id == person['id']))
            return {}
        if not isinstance(proposal, dict):
            raise ValueError('Enter your presentation details.')
        data = {}
        co_presenters = proposal.get('co_presenter_ids', current.get('co_presenter_ids', []))
        eligible = {record['id'] for record in store.records(session)
                    if record['active'] and record.get('role') in PRESENTER_ROLES and record['id'] != person['id']}
        if (not isinstance(co_presenters, list) or any(not isinstance(key, str) for key in co_presenters)
                or len(set(co_presenters)) != len(co_presenters) or not set(co_presenters) <= eligible):
            raise ValueError('Choose co-presenters from the active attendees for this event.')
        data['co_presenter_ids'] = co_presenters
        visibility = proposal.get('visibility', 'internal')
        if visibility not in ('internal', 'public'):
            raise ValueError('Choose Internal or Public for your talk.')
        data['visibility'] = visibility
        status = proposal.get('status', current.get('status', 'talk'))
        if status not in {'talk', 'placeholder'}:
            raise ValueError('Choose a talk or a provisional placeholder.')
        if status == 'placeholder' and visibility != 'internal':
            raise ValueError('Keep provisional placeholders internal until the topic is ready to share.')
        data['status'] = status
        for key, minimum, label in [('presentation_minutes', 1, 'Presentation'), ('questions_minutes', 0, 'Questions')]:
            value = proposal.get(key, current.get(key))
            if value is not None and (type(value) is not int or not minimum <= value <= 480):
                raise ValueError(f'{label} time must be a whole number from {minimum} to 480 minutes.')
            data[key] = value
        for key, limit in [('title', 200), ('abstract', 5000), ('explainer_url', 2048), ('slides_url', 2048)]:
            value = proposal.get(key, '')
            if not isinstance(value, str) or len(value) > limit:
                raise ValueError(f'Keep {key.replace("_", " ")} under {limit:,} characters.')
            data[key] = value.strip()
        if not data['title']:
            raise ValueError('Enter a title for your talk.')
        for key in ('explainer_url', 'slides_url'):
            if not data[key]:
                continue
            url = urlparse(data[key])
            if url.scheme != 'https' or not url.hostname or url.username or url.password or any(c.isspace() for c in data[key]):
                raise ValueError('Use a full HTTPS link for presentation materials.')
        return write(session, person['id'], data)


def upload(store, token, kind, name, content, version, participant_id=None, *, catalog=None, day=None, slug=None):
    with linked_session(store, catalog or store) as session:
        person, talk = editable(store, session, token, version, participant_id)
        if content_locked(store, session):
            raise ValueError('Talks are locked seven days after the event ends. Uploads can no longer be changed.')
        if not talk:
            raise ValueError('Save a talk title before uploading materials.')
        if kind not in ('explainer', 'slides') or not isinstance(name, str) or not 1 <= len(name) <= 180 or any(c in name for c in '/\\\r\n\x00'):
            raise ValueError('Choose a valid presentation filename.')
        if not 0 < len(content) <= MAX_FILE_SIZE:
            raise ValueError('Choose a file of at most 20 MB.')
        suffix = Path(name).suffix.lower()
        if suffix == '.pdf' and content.startswith(b'%PDF-'):
            mime = 'application/pdf'
        elif kind == 'explainer' and suffix in ('.html', '.htm'):
            try:
                text = content.decode('utf-8-sig')
            except UnicodeDecodeError:
                raise ValueError('Upload a UTF-8 HTML explainer.') from None
            if '\x00' in text:
                raise ValueError('Upload a UTF-8 HTML explainer.')
            mime = 'text/html; charset=utf-8'
        elif kind == 'slides' and suffix == '.pptx' and zipfile.is_zipfile(io.BytesIO(content)):
            with zipfile.ZipFile(io.BytesIO(content)) as archive:
                if not {'[Content_Types].xml', 'ppt/presentation.xml'} <= set(archive.namelist()):
                    raise ValueError('Upload a valid PowerPoint file.')
            mime = 'application/vnd.openxmlformats-officedocument.presentationml.presentation'
        else:
            raise ValueError('Explainers accept HTML or PDF. Slides accept PDF or PPTX.')
        file = session.scalar(select(PresentationFile).where(PresentationFile.participant_id == person['id'], PresentationFile.kind == kind))
        if file is None:
            file = PresentationFile(id=secrets.token_hex(24), participant_id=person['id'], kind=kind, name=name, mime=mime, content=content)
            session.add(file)
        if kind == 'explainer':
            if not file.path:
                day = day or (store.state(session).get('final_event') or {}).get('start', seminar.now())[:10]
                file.path = material_path(day, slug or default_slug(name) + '-' + file.id[:8])
                reserve_path(session, file.id, file.path)
            elif (day or slug) and material_path(day or file.path.split('/')[2], slug or file.path.split('/')[3]) != file.path:
                raise ValueError('The explainer URL is permanent. Replace the file at its existing address.')
        file.name, file.mime, file.content = name, mime, content
        return write(session, person['id'], talk)


def material(store, token, file_id, public=False):
    with store.session() as session:
        row = session.execute(select(PresentationFile.name, PresentationFile.mime, PresentationFile.content, Invitation.data,
                                     PresentationFile.kind, Presentation.data)
                                 .join(Invitation, Invitation.id == PresentationFile.participant_id)
                                 .join(Presentation, Presentation.participant_id == PresentationFile.participant_id)
                                 .where(PresentationFile.id == file_id)).first()
        if not row:
            raise ValueError('This material is no longer available.')
        owner = row[3]
        if not owner['active'] or owner.get('role') not in PRESENTER_ROLES:
            raise ValueError('This material is no longer available.')
        if not (public and row[4] == 'explainer' and row[5].get('visibility') == 'public'):
            store.lookup(session, token)
        return dict(name=row[0], mime=row[1], content=row[2])


def material_meta(store, token, file_id, *, public=False, event_name='', event_kind='seminar', event_location='', timezone='Europe/Berlin'):
    with store.session() as session:
        row = session.execute(select(PresentationFile.name, PresentationFile.mime, PresentationFile.path,
                                     PresentationFile.kind, Invitation.id, Invitation.data, Presentation.data)
                                 .join(Invitation, Invitation.id == PresentationFile.participant_id)
                                 .join(Presentation, Presentation.participant_id == PresentationFile.participant_id)
                                 .where(PresentationFile.id == file_id)).first()
        if not row:
            raise ValueError('This material is no longer available.')
        name, mime, path, kind, owner_id, owner, talk = row
        if not owner['active'] or owner.get('role') not in PRESENTER_ROLES:
            raise ValueError('This material is no longer available.')
        if not (public and kind == 'explainer' and talk.get('visibility') == 'public'):
            store.lookup(session, token)
        eligible = {person['id']:person for person in store.records(session)
                    if person['active'] and person.get('role') in PRESENTER_ROLES}
        presenter_records = [owner, *[eligible[key] for key in talk.get('co_presenter_ids', [])
                                      if key in eligible and key != owner_id]]
        presenters = [presenter_display_name(p) for p in presenter_records]
        departments = list(dict.fromkeys(dept for dept in (presenter_department(p) for p in presenter_records) if dept))
        affiliation = ' · '.join(departments) if departments else 'University of Würzburg'
        state = store.state(session)
        final = state.get('final_event') or {}
        room = (state.get('programme') or {}).get('room', '').strip()
        raw_location = room or (final.get('location') or event_location or '').strip()
        if re.search(r'location to be confirmed|test session', raw_location, re.IGNORECASE):
            raw_location = ''
        parts = (path or '').split('/')
        day = parts[2] if len(parts) >= 4 else final.get('start', '')[:10]
        return dict(
            title=talk.get('title', ''),
            abstract=talk.get('abstract', ''),
            presenters=presenters,
            name=' & '.join(presenters),
            affiliation=affiliation,
            date=day,
            start=final.get('start', ''),
            end=final.get('end', ''),
            timezone=final.get('timezone') or timezone or 'Europe/Berlin',
            room=room,
            location=raw_location,
            event_name=event_name,
            event_kind=event_kind,
            visibility=talk.get('visibility', 'internal'),
            presentation_minutes=talk.get('presentation_minutes'),
            questions_minutes=talk.get('questions_minutes'),
            file=dict(name=name, mime=mime, path=path),
        )
