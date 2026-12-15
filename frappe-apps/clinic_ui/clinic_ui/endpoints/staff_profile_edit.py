"""Private name-only User change contract and transaction."""

from copy import deepcopy
from dataclasses import dataclass, field
from datetime import datetime

from clinic_ui.core.text import is_valid_text, is_wire_safe_text


_INPUT_KEYS = {"userId", "version", "firstName", "lastName"}
_NAME_FIELDS = ("first_name", "last_name")
_SAVEPOINT = "clinic_staff_profile_edit"
_USER_FIELDS = {
    "doctype", "name", "email", "first_name", "middle_name", "last_name", "full_name",
    "owner", "creation", "enabled", "user_type", "roles",
}


class _InvalidProfileEdit(ValueError):
    pass


class _StaleProfileEdit(ValueError):
    pass


class _UnexpectedProfileReadback(ValueError):
    pass


class _ProfileDenied(Exception):
    pass


class _ProfileWriteUncertain(Exception):
    """A future request caller must abort if full native cleanup is unproven."""

    http_status_code = 409
    safe_code = "WRITE_UNCERTAIN"


@dataclass(frozen=True)
class _Proposal:
    changes: tuple[tuple[str, str], ...] = field(repr=False)
    _version: str = field(repr=False)
    _actor: str = field(repr=False)
    _expected: dict = field(repr=False)


def _version(value):
    if isinstance(value, datetime):
        value = str(value)
    return value if is_wire_safe_text(value, 64) else None


def _project(doc, error):
    """Detach persisted fields, including the original audit values."""
    snapshot = deepcopy(doc.as_dict(no_private_properties=True, ignore_computed_child_tables=True))
    if not _USER_FIELDS <= snapshot.keys() or not isinstance(snapshot["roles"], list):
        raise error
    version = _version(snapshot.get("modified"))
    if version is None:
        raise error

    def check_audit(row):
        if _version(row.get("modified")) is None or not is_wire_safe_text(row.get("modified_by"), 140):
            raise error

    check_audit(snapshot)
    for table, rows in snapshot.items():
        if not isinstance(rows, list):
            continue
        for row in rows:
            if (
                not isinstance(row, dict)
                or (row.get("parent"), row.get("parenttype"), row.get("parentfield"))
                != (snapshot["name"], "User", table)
            ):
                raise error
            check_audit(row)
    return version, snapshot


def _table_audit_policy(gateway, doc, actor, table_names):
    """Match pinned User parent-table reset behavior to native and current Meta."""
    def level_set(levels):
        if (not isinstance(levels, (tuple, list))
                or any(type(level) is not int or level < 0 for level in levels)
                or len(set(levels)) != len(levels)):
            raise _ProfileDenied
        return frozenset(levels)

    def layout(meta):
        fields = {}
        for table in meta.get_table_fields():
            name, level = table.fieldname, table.permlevel
            if (
                not is_valid_text(name, 140) or name in fields
                or table.fieldtype not in ("Table", "Table MultiSelect")
                or not is_valid_text(table.options, 140)
                or (level is not None and (type(level) is not int or level < 0))
                or getattr(table, "mask_readonly", None)
            ):
                raise _ProfileDenied
            fields[name] = (level or 0, table.fieldtype, table.options)
        higher = [
            (df.fieldname, (df.permlevel, df.fieldtype, df.options))
            for df in meta.get_high_permlevel_fields() if df.fieldname in fields
        ]
        if (
            meta.name != "User" or fields.keys() != table_names
            or any(type(spec[0]) is not int or spec[0] <= 0 for _, spec in higher)
            or len(dict(higher)) != len(higher)
            or dict(higher) != {name: spec for name, spec in fields.items() if spec[0]}
        ):
            raise _ProfileDenied
        return fields

    meta = doc.meta
    current = gateway._staff_user_meta_snapshot()
    table_layout = layout(meta)
    levels = level_set(doc.get_permlevel_access("write"))
    if (
        current is meta or doc.flags.get("ignore_permlevel_for_fields")
        or table_layout != layout(current)
        or levels != level_set(current.get_permlevel_access("write", user=actor))
    ):
        raise _ProfileDenied
    reset = frozenset(name for name, (level, _, _) in table_layout.items() if level and level not in levels)
    return table_layout, levels, reset


def _check_body(body):
    if not (
        isinstance(body, dict) and set(body) == _INPUT_KEYS
        and is_wire_safe_text(body["userId"], 140)
        and is_wire_safe_text(body["version"], 64)
        and is_wire_safe_text(body["firstName"], 140)
        and (body["lastName"] == "" or is_wire_safe_text(body["lastName"], 140))
    ):
        raise _InvalidProfileEdit


def _propose(doc, body, *, actor):
    """Prepare exact field assignments on an already authorized, locked User."""
    _check_body(body)
    if not is_wire_safe_text(actor, 140):
        raise _InvalidProfileEdit

    version, expected = _project(doc, _InvalidProfileEdit)
    user_id = body["userId"]
    first, middle, last = (expected[key] for key in ("first_name", "middle_name", "last_name"))
    if (
        (expected["doctype"], expected["name"], expected["email"]) != ("User", user_id, user_id)
        or not is_valid_text(first, 140)
        or (middle is not None and not isinstance(middle, str))
        or (last not in (None, "") and not is_valid_text(last, 140))
    ):
        raise _InvalidProfileEdit
    if version != body["version"]:
        raise _StaleProfileEdit

    changes = tuple(
        (key, requested)
        for key, current, requested in (
            ("first_name", first, body["firstName"]),
            ("last_name", last or "", body["lastName"]),
        )
        if requested != current
    )
    if changes:
        expected.update(changes)
        # Pinned User.set_full_name joins nonempty name parts, including middle name.
        expected["full_name"] = " ".join(
            part for part in (expected["first_name"], middle, expected["last_name"]) if part
        )
        if len(expected["full_name"]) > 140:
            raise _InvalidProfileEdit
    return _Proposal(changes, version, actor, expected)


def _require_readback(proposal, doc, *, reset_tables=frozenset()):
    """Require a fresh persisted readback after saving only a nonempty proposal."""
    if not proposal.changes:
        raise _UnexpectedProfileReadback
    observed = _project(doc, _UnexpectedProfileReadback)
    expected = _expected_with_readback_audit(proposal, observed, _UnexpectedProfileReadback, reset_tables)
    if observed[1] != expected:
        raise _UnexpectedProfileReadback


def _expected_with_readback_audit(proposal, observed, error, reset_tables):
    """Align only native save-generated audits; keep original audits on reset tables."""
    version, actual = observed
    expected = deepcopy(proposal._expected)

    def accept_fresh_audit(row, old):
        if _version(row["modified"]) != version or row["modified_by"] != proposal._actor:
            raise error
        old.update(modified=row["modified"], modified_by=row["modified_by"])

    accept_fresh_audit(actual, expected)
    for table, rows in expected.items():
        if isinstance(rows, list) and table not in reset_tables:
            current_rows = actual.get(table)
            if not isinstance(current_rows, list) or len(current_rows) != len(rows):
                raise error
            for row, old in zip(current_rows, rows):
                accept_fresh_audit(row, old)
    if version == proposal._version:
        raise error
    return expected


def _update_profile(gateway, body, csrf):
    """Run an internal transaction; no RPC or deployment is qualified to call it."""
    from clinic_ui.core.policy import SUPPORTED_ROLE_CODES
    from clinic_ui.core.staff_contact_membership import _MISSES, _Evidence
    from clinic_ui.endpoints import production_read
    from clinic_ui.runtime import staff_access
    from clinic_ui.runtime.owner_assignment_site_policy import _selected_database_matches
    from clinic_ui.runtime.patient_registration_transaction import commit_transaction, rollback_transaction
    from clinic_ui.runtime.staff_contact_store import _ContactStore
    from clinic_ui.runtime.staff_creation_freshness import staff_profile_edit_current

    transaction = mutated = committed = abort_request = False
    status = code = None

    def require(condition):
        if not condition:
            raise _ProfileDenied

    try:
        frappe = gateway.frappe
        local, db_binding, session_binding = frappe.local, frappe.db, frappe.session
        database, session = local.db, local.session
        site, connection, cursor = gateway.site, database._conn, database._cursor
        db_name = frappe.conf.get("db_name")
        actor, sid = session.user, session.sid

        def transaction_current():
            return (
                connection is not None and cursor is not None and frappe.local is local
                and frappe.db is db_binding and local.db is database
                and database._conn is connection and db_binding._conn is connection
                and database._cursor is cursor and db_binding._cursor is cursor
                and not database._disable_transaction_control
            )

        def bound():
            return (
                transaction_current()
                and frappe.session is session_binding and local.session is session
                and (session.user, session.sid) == (session_binding.user, session_binding.sid)
                == (actor, sid)
                and gateway.site == site and frappe.conf.get("db_name") == db_name
            )

        def auto_commit_disabled():
            flag = getattr(database, "auto_commit_on_many_writes", None)
            return flag is False or (type(flag) is int and flag == 0)

        def writer_current():
            return (
                bound() and auto_commit_disabled()
                and _selected_database_matches(connection, db_name) and bound()
                and auto_commit_disabled()
            )

        def clean_counter():
            return type(database.transaction_writes) is int and database.transaction_writes == 0

        def current_scope():
            require(writer_current())
            gateway.refresh_site_config()
            selected = production_read.authorize_if_selected(
                gateway, SUPPORTED_ROLE_CODES, strict_selection=True,
            )
            require(selected is not None and gateway.csrf_token_valid(csrf))
            settings, view, workspace = selected
            require((view.user, view.sid) == (actor, sid))
            company = staff_access.role_actor_company(gateway, view)
            require(company and writer_current())
            return workspace, deepcopy(settings.as_role_map()), company

        def authorize(doc):
            flag_names = (
                "ignore_permissions", "ignore_validate", "ignore_links", "ignore_mandatory",
                "ignore_validate_update_after_submit",
            )
            require(
                writer_current() and doc is not None
                and (doc.doctype, doc.name, doc.email) == ("User", user, user)
                and isinstance(doc.flags, dict) and not any(doc.flags.get(flag) for flag in flag_names)
                and not any(frappe.flags.get(flag) for flag in (
                    "ignore_permissions", "in_install", "in_patch", "in_migrate", "in_import",
                ))
                and staff_access.staff_allowed(
                    gateway, "edit", target=user, fields=_NAME_FIELDS, target_doc=doc,
                )
                and staff_access.profile_fields_read_allowed(gateway, doc, actor)
                and writer_current()
            )

        def corroborate(doc):
            require(
                writer_current() and staff_profile_edit_current(
                    gateway, connection, actor, doc, role_set, company,
                ) and writer_current()
            )

        def identity(doc):
            creation = _version(doc.creation)
            require(creation is not None)
            return doc.name, creation, doc.email

        def mapping_for(doc):
            require(current_scope() == scope)
            actual = identity(doc)
            require(actual == preview_identity)  # Incarnation drift is a veto, not a rebind.
            mapping = read_mapping(actual)
            require(current_scope() == scope and mapping == initial_mapping)
            keys, evidence = mapping
            require(
                type(evidence) is _Evidence
                and (evidence.binding.user_name, evidence.binding.user_creation, evidence.email)
                == actual
            )
            return keys, evidence

        def write_gate():
            require(current_scope() == scope and clean_counter())

        def rearm():
            write_gate()
            database.sql(f"RELEASE SAVEPOINT {_SAVEPOINT}")
            require(bound())
            database.savepoint(_SAVEPOINT)
            require(writer_current() and clean_counter())

        def begin_registry_write():
            nonlocal mutated
            rearm()
            mutated = True

        require(bound() and gateway._staff_profile_edit_deployment_ready(connection) is True)
        scope = current_scope()
        _check_body(body)
        body = dict(body)
        user = body["userId"]
        company = scope[2]
        require(user not in (actor, "Administrator", "Guest"))
        require(writer_current() and clean_counter())

        transaction = True
        database.savepoint(_SAVEPOINT)
        require(writer_current())
        preview = frappe.get_doc("User", user, for_update=False)
        authorize(preview)
        preview_identity = identity(preview)
        write_gate()
        provider = gateway._staff_profile_contact_provider(
            preview_identity, connection=connection, cursor=cursor, scope=scope,
        )
        write_gate()
        require(provider is not None)
        store, initial_mapping, read_mapping = provider
        require(type(store) is _ContactStore and store._connection is connection)
        registry = store._lock_profile()
        write_gate()

        locked = frappe.get_doc("User", user, for_update=True)
        require(locked is not preview)
        authorize(locked)
        roles = tuple(row.role for row in locked.roles)
        role_set = frozenset(roles)
        require(len(role_set) == len(roles))
        corroborate(locked)  # Veto only; refreshes native permission caches.
        snapshot = _project(locked, _ProfileDenied)
        require(current_scope() == scope)

        current = frappe.get_doc("User", user, for_update=True)
        require(current is not locked and current is not preview)
        authorize(current)
        require(
            _project(current, _ProfileDenied) == snapshot
            and is_valid_text(current.first_name, 140)
            and (current.middle_name is None or isinstance(current.middle_name, str))
            and (current.last_name in (None, "") or is_valid_text(current.last_name, 140))
        )
        proposal = _propose(current, body, actor=actor)
        keys, evidence = mapping_for(current)
        hits = store._review_profile(keys=keys, evidence=evidence, expected=registry)
        write_gate()
        after = current
        if proposal.changes:
            tables = {key for key, val in snapshot[1].items() if isinstance(val, list)}
            audit_policy = _table_audit_policy(gateway, current, actor, tables)
            require(_table_audit_policy(gateway, locked, actor, tables) == audit_policy)
            reset_tables = audit_policy[2]
            for fieldname, value in proposal.changes:
                setattr(current, fieldname, value)
            authorize(current)
            require(current_scope() == scope)
            require(_table_audit_policy(gateway, current, actor, tables) == audit_policy)
            if hits is _MISSES:
                write_gate()
                registry = store._enroll(
                    keys=keys, evidence=evidence, expected=registry,
                    before_insert=begin_registry_write, fence=write_gate,
                )
            # Rearm independently of registry writes; native save may also run callbacks.
            rearm()
            mutated = True
            gateway._staff_profile_save(
                current, user, actor=actor, sid=sid, connection=connection, cursor=cursor,
            )
            require(current_scope() == scope)
            after = frappe.get_doc("User", user, for_update=True)
            require(after is not current and after is not locked and after is not preview)
            authorize(after)
            _require_readback(proposal, after, reset_tables=reset_tables)
            require(tuple(row.role for row in after.roles) == roles)
            corroborate(after)
            require(current_scope() == scope)
            authorize(after)  # Use the permissions renewed by corroboration.
            require(_table_audit_policy(gateway, after, actor, tables) == audit_policy)
            _require_readback(proposal, after, reset_tables=reset_tables)
            final_keys, final_evidence = mapping_for(after)
            require(store._review_profile(
                keys=final_keys, evidence=final_evidence, expected=registry,
            ) == (final_evidence.binding,) * 3)

        result = {"userId": user, "firstName": after.first_name, "lastName": after.last_name or "",
                  "version": _version(after.modified)}
        require(current_scope() == scope)
        database.sql(f"RELEASE SAVEPOINT {_SAVEPOINT}")
        require(writer_current())
        if mutated:
            require(commit_transaction(database) is True and bound() and database.transaction_writes == 0)
            committed = True
    except _StaleProfileEdit:
        status, code = (409, "WRITE_UNCERTAIN") if mutated else (409, "STALE_VERSION")
    except _InvalidProfileEdit:
        status, code = (409, "WRITE_UNCERTAIN") if mutated else (422, "VALIDATION")
    except Exception:
        status, code = (409, "WRITE_UNCERTAIN") if mutated else (403, None)
    finally:
        try:
            if transaction and not committed:
                # Never issue rollback on a replacement surface or treat a
                # suppressed/partial native rollback as safe request cleanup.
                abort_request = not (
                    transaction_current() and rollback_transaction(database) is True
                    and transaction_current()
                )
        except Exception:
            abort_request = True
        finally:
            gateway.strip_message_channels()

    if abort_request:
        raise _ProfileWriteUncertain
    if status == 403:
        gateway.deny()
    if status is not None:
        return gateway.respond_write(status, {"code": code})
    return result
