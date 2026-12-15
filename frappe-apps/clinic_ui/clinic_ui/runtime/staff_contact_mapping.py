"""Private Contact-first evidence for name edits; no worker or deployment qualification."""

from datetime import datetime

from clinic_ui.core.staff_contact_membership import _Evidence, _fixed, _positive_u64, _valid_keys
from clinic_ui.core.staff_contact_sync import _Binding, _present_text
from clinic_ui.runtime.staff_contact_store import _ContactStore
from clinic_ui.runtime.staff_creation_freshness import _MAX_PARENT_ROWS, _verified_index


_CONTACT = "tabContact"
_EMAIL = "tabContact Email"
_PHONE = "tabContact Phone"
_LINK = "tabDynamic Link"
_CONTACT_FIELDS = (
    "name, creation, modified, email_id, user, is_primary_contact, "
    "pulled_from_google_contacts, sync_with_google_contacts, google_contacts, google_contacts_id, docstatus"
)
_CHILD_FIELDS = "name, creation, modified, parent, parenttype, parentfield, idx"
_EMAIL_FIELDS = _CHILD_FIELDS + ", email_id, is_primary, docstatus"
_PHONE_FIELDS = _CHILD_FIELDS + ", phone, is_primary_phone, is_primary_mobile_no, docstatus"
_LINK_FIELDS = _CHILD_FIELDS + ", link_doctype, link_name, docstatus"
_UNAVAILABLE = "staff Contact mapping unavailable"


class _ContactMappingUnavailable(RuntimeError):
    """Opaque veto; caller owns rollback."""


def _require(condition):
    if not condition:
        raise ValueError


def _clock(value):
    return type(value) is datetime and value.tzinfo is None


def _flag(value):
    return type(value) is int and value in (0, 1)


def _same_rows(left, right):
    # Equality alone would treat e.g. malformed boolean flags as integers.
    return left == right and all(
        type(a) is type(b) for earlier, later in zip(left, right) for a, b in zip(earlier, later)
    )


def _children(rows, parent, field):
    _require(all(
        _present_text(name) and _clock(created) and _clock(revision)
        and all(type(value) is str for value in (owner, parenttype, parentfield))
        and (owner, parenttype, parentfield) == (parent, "Contact", field)
        and type(idx) is int and idx > 0
        and type(status) is int and status == 0
        for name, created, revision, owner, parenttype, parentfield, idx, *_, status in rows
    ))
    _require(len({row[0] for row in rows}) == len({row[6] for row in rows}) == len(rows))


class _Mapping:
    def __init__(self, gateway, connection, cursor):
        self.gateway, self.connection, self.cursor = gateway, connection, cursor
        self.local = gateway.frappe.local
        self.database = self.local.db
        self.db_binding = gateway.frappe.db

    def _writer(self):
        frappe = self.gateway.frappe
        _require(
            self.connection is not None and self.cursor is not None
            and frappe.local is self.local and self.local.db is self.database
            and frappe.db is self.db_binding
            and self.database._conn is self.db_binding._conn is self.connection
            and self.database._cursor is self.db_binding._cursor is self.cursor
            and not self.database._disable_transaction_control
        )
        flag = self.database.auto_commit_on_many_writes
        _require(flag is False or (type(flag) is int and flag == 0))

    def _read(self, sql, params, *, width, cap):
        self._writer()
        self.cursor.execute(sql, params)
        rows = self.cursor.fetchall()
        self._writer()
        _require(type(rows) in (list, tuple) and len(rows) <= cap)
        _require(all(type(row) is tuple and len(row) == width for row in rows))
        return tuple(rows)

    def _transaction(self):
        rows = self._read(
            "SELECT @@SESSION.tx_isolation, @@SESSION.autocommit, @@SESSION.in_transaction",
            (), width=3, cap=1,
        )
        _require(len(rows) == 1)
        isolation, auto, active = rows[0]
        _require(type(isolation) is str and isolation == "REPEATABLE-READ"
                 and type(auto) is int and auto == 0 and type(active) is int and active == 1)

    def _index(self, table, column, *, missing_ok=False):
        self._writer()
        index = _verified_index(
            self.cursor, f"`{table}`", table, column, single_column=True, missing_ok=missing_ok,
        )
        self._writer()
        return index

    def _range(self, table, index, fields, where, params, width, *, cap=_MAX_PARENT_ROWS, lock=False):
        return self._read(
            f"SELECT {fields} FROM `{table}` FORCE INDEX ({index}){where} ORDER BY name LIMIT %s"
            + (" FOR UPDATE" if lock else ""),
            (*params, cap + 1), width=width, cap=cap,
        )

    def _pair(self, *args, snapshot=None, **options):
        if snapshot is None:
            snapshot = self._range(*args, **options)
        current = self._range(*args, **options, lock=True)
        _require(_same_rows(snapshot, current))
        return current

    def _trust(self):
        self._writer()
        raw = self.gateway._staff_profile_contact_trust(connection=self.connection, cursor=self.cursor)
        self._writer()
        _require(type(raw) is tuple and len(raw) == 5)
        scope, continuity, version, key, tokens = raw
        _require(_fixed(scope) and continuity is True and _positive_u64(version) and _fixed(key) and callable(tokens))
        return raw

    def _facts(self, identity):
        user, user_creation, email = identity
        _require(all(_present_text(value) for value in identity) and user == email)
        self._transaction()

        # Match native email-child discovery, but admit no extra row, even a
        # foreign parenttype or orphan that native would skip.
        email_args = (
            _EMAIL, self._index(_EMAIL, "email_id"), _EMAIL_FIELDS, " WHERE email_id = %s", (email,), 10,
        )
        discovered = self._range(*email_args, cap=1)
        _require(len(discovered) == 1 and _present_text(discovered[0][3]))
        contact = discovered[0][3]
        primary_index = self._index(_CONTACT, "name")
        parent = self._pair(
            _CONTACT, primary_index, _CONTACT_FIELDS, " WHERE name = %s", (contact,), 11, cap=1,
        )
        _require(len(parent) == 1)
        (
            name, created, revision, parent_email, linked_user, primary, pulled, sync, google, google_id, status,
        ) = parent[0]
        _require(
            all(_present_text(value) for value in (name, parent_email, linked_user))
            and (name, parent_email, linked_user) == (contact, email, user)
            and _clock(created) and _clock(revision)
            and all(type(value) is int and value == 0 for value in (primary, pulled, sync, status))
            and all(value is None or (type(value) is str and not value) for value in (google, google_id))
        )

        emails, phones, links = (
            self._pair(table, self._index(table, "parent"), fields, " WHERE parent = %s", (contact,), width)
            for table, fields, width in (
                (_EMAIL, _EMAIL_FIELDS, 10), (_PHONE, _PHONE_FIELDS, 11), (_LINK, _LINK_FIELDS, 10),
            )
        )
        competing = self._pair(*email_args, snapshot=discovered, cap=1)
        parent_email_hits = self._pair(
            _CONTACT, self._index(_CONTACT, "email_id"), "name, email_id",
            " WHERE email_id = %s", (email,), 2, cap=1,
        )
        owner_index = self._index(_CONTACT, "user", missing_ok=True)
        if owner_index is not None:
            owners = self._pair(
                _CONTACT, owner_index, "name, user", " WHERE user = %s", (user,), 2, cap=1,
            )
            _require(_same_rows(owners, ((contact, user),)))
        else:
            # No filter before cap. The complete ordered scan discloses only
            # two equality bits (nullable user), never unrelated identities.
            owners = self._pair(
                _CONTACT, primary_index, "name = %s, user = %s", "", (contact, user), 2,
            )
            _require(
                all(_flag(candidate) and (owner is None or _flag(owner)) for candidate, owner in owners)
                and tuple(row for row in owners if 1 in row) == ((1, 1),)
            )
        _require(_same_rows(parent_email_hits, ((contact, email),)) and not links)
        _children(emails, contact, "email_ids")
        _children(phones, contact, "phone_nos")
        _require(all(_present_text(row[7]) and _flag(row[8]) for row in emails))
        _require(all(_present_text(row[7]) and _flag(row[8]) and _flag(row[9]) for row in phones)
                 and all(sum(row[flag] for row in phones) <= 1 for flag in (8, 9)))
        _require(_same_rows(tuple(row for row in emails if row[7] == email or row[8] == 1), competing)
                 and competing[0][7:9] == (email, 1))
        child = competing[0]
        evidence = _Evidence(
            _Binding(user, user_creation, contact, str(created)), email, child[7], child[0], str(child[1]),
        )
        # Keep revision and complete child state transient, not in durable fingerprints.
        return evidence, (parent, emails, phones, links, competing, parent_email_hits, owners)

    def _mapping(self, identity, derive_tokens):
        evidence, rows = self._facts(identity)
        binding = evidence.binding
        keys = derive_tokens(self.connection, self.cursor, (binding.user_name, evidence.email, binding.contact_name))
        _require(_valid_keys(keys))
        self._transaction()
        return (keys, evidence), rows

    def provider(self, identity):
        trust = self._trust()
        scope, continuity, version, key, derive_tokens = trust
        initial, original_rows = self._mapping(identity, derive_tokens)

        def read(locked_identity):
            try:
                _require(locked_identity == identity)
                current_trust = self._trust()
                _require(current_trust[:4] == trust[:4])
                mapping, rows = self._mapping(locked_identity, current_trust[4])
                _require(mapping == initial and rows == original_rows)
                return mapping
            except Exception:
                pass
            raise _ContactMappingUnavailable(_UNAVAILABLE) from None

        return _ContactStore(
            self.connection, scope=scope, continuity=continuity, key_version=version, key=key,
        ), initial, read


def _contact_provider(gateway, identity, *, connection, cursor):
    try:
        return _Mapping(gateway, connection, cursor).provider(identity)
    except Exception:
        return None
