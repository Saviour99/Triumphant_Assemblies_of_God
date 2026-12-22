"""
Member IDs: a short, unique, easy-to-read code for every member
(members.member_code), e.g. "K7M4RXQ".

- 7 characters from an alphabet with no look-alikes (no 0/O, 1/I/L, 5/S)
  and no vowels, so a random code can't spell a word.
  26 symbols ** 7 = ~8 billion codes.
- Generated with `secrets`. Uniqueness is guaranteed by the DB UNIQUE
  constraint on members.member_code; a pre-check skips codes already in
  use, and commit_new_member() retries on the (astronomically unlikely)
  IntegrityError from a race.
- Assigned automatically on insert (before_insert listener in
  app/models.py), so every creation path gets one: public registration,
  admin add, bulk import. Never editable from the admin, never reused
  (members are only soft-deleted, so a code stays with its row forever).
- init_db.py backfills existing rows with backfill_member_codes().

This module has no Flask imports at module level so init_db.py (a
standalone script) can load it directly.
"""

import re
import secrets

MEMBER_CODE_ALPHABET = 'BCDFGHJKMNPQRTVWXYZ2346789'
MEMBER_CODE_LENGTH = 7
MAX_ATTEMPTS = 10

_CODE_RE = re.compile(r'^[%s]{%d}$' % (MEMBER_CODE_ALPHABET, MEMBER_CODE_LENGTH))


def generate_member_code():
    """A random code, not checked against the database."""
    return ''.join(secrets.choice(MEMBER_CODE_ALPHABET) for _ in range(MEMBER_CODE_LENGTH))


def is_member_code(value):
    return bool(value) and bool(_CODE_RE.match(value))


def normalize_member_code(raw):
    """What someone typed into a search box -> the stored form, or '' if it
    can't be a member code. Upper-cases and drops spaces/dashes."""
    s = re.sub(r'[\s\-]', '', (raw or '')).upper()
    return s if is_member_code(s) else ''


def unique_member_code(exists, taken=None):
    """A code that `exists(code)` says is free and that isn't in `taken`
    (a set of codes already handed out in this batch). Raises RuntimeError
    after MAX_ATTEMPTS collisions, which in practice means a broken
    generator, not a full code space."""
    taken = taken if taken is not None else set()
    for _ in range(MAX_ATTEMPTS):
        code = generate_member_code()
        if code not in taken and not exists(code):
            taken.add(code)
            return code
    raise RuntimeError('Could not generate a unique member code')


# ------------------------------------------------------------ SQLAlchemy side

def code_in_use_sa(connection_or_session):
    """exists() callable for unique_member_code(), on a SQLAlchemy
    Connection (inside a mapper event) or Session."""
    from sqlalchemy import text

    def exists(code):
        row = connection_or_session.execute(
            text('SELECT 1 FROM members WHERE member_code = :c LIMIT 1'), {'c': code}).first()
        return row is not None
    return exists


def _is_member_code_collision(session, member):
    """After an IntegrityError: is the cause another row already holding
    this member's code (vs. e.g. a duplicate email)?"""
    from sqlalchemy import text
    if not member.member_code:
        return False
    row = session.execute(text('SELECT 1 FROM members WHERE member_code = :c LIMIT 1'),
                          {'c': member.member_code}).first()
    return row is not None


def commit_new_member(member, session=None):
    """Commit a newly added Member, retrying with a fresh code if the commit
    hit a member_code UNIQUE collision. Any other IntegrityError (e.g. a
    duplicate email race) is re-raised unchanged."""
    from sqlalchemy.exc import IntegrityError
    if session is None:
        from app import db
        session = db.session
    if member not in session:
        session.add(member)
    for attempt in range(MAX_ATTEMPTS):
        try:
            session.commit()
            return member
        except IntegrityError:
            session.rollback()
            if attempt == MAX_ATTEMPTS - 1 or not _is_member_code_collision(session, member):
                raise
            member.member_code = unique_member_code(code_in_use_sa(session))
            session.add(member)
    return member


# ------------------------------------------------------------ DB-API backfill

def backfill_member_codes(conn, placeholder='%s'):
    """Give every member without a code one. Idempotent: only touches rows
    WHERE member_code IS NULL, one guarded UPDATE per row. Works on any
    DB-API connection (PyMySQL in init_db.py, sqlite3 in tests); pass the
    driver's paramstyle placeholder. Returns the number of rows filled."""
    p = placeholder
    cur = conn.cursor()
    cur.execute('SELECT id FROM members WHERE member_code IS NULL ORDER BY id')
    ids = [r[0] for r in cur.fetchall()]
    if not ids:
        return 0

    def exists(code):
        cur.execute(f'SELECT 1 FROM members WHERE member_code = {p} LIMIT 1', (code,))
        return cur.fetchone() is not None

    filled = 0
    for member_id in ids:
        for attempt in range(MAX_ATTEMPTS):
            code = unique_member_code(exists)
            try:
                cur.execute(
                    # updated_at = updated_at: MySQL's ON UPDATE would
                    # otherwise stamp every backfilled row as "edited now".
                    f'UPDATE members SET member_code = {p}, updated_at = updated_at '
                    f'WHERE id = {p} AND member_code IS NULL',
                    (code, member_id))
                filled += cur.rowcount
                break
            except Exception as exc:  # driver-specific IntegrityError: retry
                if type(exc).__name__ != 'IntegrityError' or attempt == MAX_ATTEMPTS - 1:
                    raise
    conn.commit()
    return filled
