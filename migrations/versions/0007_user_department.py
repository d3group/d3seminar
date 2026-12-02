"""Add optional department/chair affiliation to users and backfill known D3 chairs."""
import json
import re
import unicodedata

from alembic import op
import sqlalchemy as sa

revision = '0007_user_department'
down_revision = '0006_material_links'
branch_labels = None
depends_on = None

TITLE_PREFIX_RE = re.compile(r'^(?:(?:Jun\.-Prof\.|Prof\.|Professor|Dr\.|PD)\s+)+', re.IGNORECASE)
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
    bare = TITLE_PREFIX_RE.sub('', (name or '').strip()).strip().replace('-', ' ').replace('ß', 'ss').replace('ı', 'i')
    folded = ''.join(ch for ch in unicodedata.normalize('NFKD', bare) if not unicodedata.combining(ch))
    return ' '.join(folded.casefold().split())


def upgrade():
    op.add_column('users', sa.Column('department', sa.Text(), nullable=True))
    connection = op.get_bind()
    users = sa.table('users', sa.column('id', sa.Text), sa.column('name', sa.Text), sa.column('department', sa.Text))
    invitations = sa.table('invitations', sa.column('id', sa.Text), sa.column('data', sa.Text))
    user_departments = {}
    for user_id, name, department in connection.execute(sa.select(users.c.id, users.c.name, users.c.department)):
        dept = (department or '').strip()
        if not dept:
            dept = DEFAULT_DEPARTMENTS.get(_department_key(name), '')
            if dept:
                connection.execute(users.update().where(users.c.id == user_id).values(department=dept))
        if dept:
            user_departments[user_id] = dept
    for inv_id, raw in connection.execute(sa.select(invitations.c.id, invitations.c.data)):
        record = json.loads(raw)
        if (record.get('department') or '').strip():
            continue
        dept = user_departments.get(inv_id) or DEFAULT_DEPARTMENTS.get(_department_key(record.get('name')), '')
        if dept:
            record['department'] = dept
            connection.execute(invitations.update().where(invitations.c.id == inv_id).values(data=json.dumps(record)))


def downgrade():
    op.drop_column('users', 'department')
