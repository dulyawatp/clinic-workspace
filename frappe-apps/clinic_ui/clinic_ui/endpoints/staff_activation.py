"""Private User status proposal, native transition and projected readback."""

from copy import deepcopy
from dataclasses import dataclass, field

from clinic_ui.core.text import is_wire_safe_text
from clinic_ui.endpoints.staff_profile_edit import (
    _expected_with_readback_audit, _project, _table_audit_policy, _version,
)


_INPUT_KEYS = {"userId", "version", "enabled"}
_DISABLE_PREFERENCES = ("thread_notify", "send_me_a_copy", "allowed_in_mentions")


class _InvalidActivation(ValueError):
    pass


class _StaleActivation(ValueError):
    pass


class _UnexpectedActivationReadback(ValueError):
    pass


class _ActivationDenied(Exception):
    pass


class ActivationWriteUncertain(Exception):
    """A possibly committed or unclean activation must abort the RPC request."""

    http_status_code = 409
    safe_code = "WRITE_UNCERTAIN"


@dataclass(frozen=True)
class _Proposal:
    changes: tuple[tuple[str, int], ...] = field(repr=False)
    _version: str = field(repr=False)
    _actor: str = field(repr=False)
    _expected: dict = field(repr=False)
    _reset_tables: frozenset[str] = field(repr=False)
    _before: dict = field(repr=False)


def _snapshot(doc, error):
    try:
        meta = doc.meta
        if meta.name != "User":
            raise error
        checks = {}
        for name in ("enabled", *_DISABLE_PREFERENCES):
            definition = meta.get_field(name)
            value = getattr(doc, name, None)
            if (
                definition is None or definition.fieldname != name
                or definition.fieldtype != "Check" or definition.options not in (None, "")
                or type(definition.read_only) not in (int, bool)
                or definition.read_only != (name == "enabled")
                or getattr(definition, "is_virtual", None) or getattr(definition, "mask_readonly", None)
                or type(value) is not int or value not in (0, 1)
            ):
                raise error
            if name in _DISABLE_PREFERENCES:
                # Native Meta puts mask_readonly only on its actor-specific copies.
                mask = getattr(definition, "mask", None)
                if type(mask) not in (int, bool) or mask != 0:
                    raise error
            checks[name] = value

        version, snapshot = _project(doc, error)
        if (
            (doc.doctype, doc.name, doc.email, doc.owner) != tuple(
                snapshot[name] for name in ("doctype", "name", "email", "owner")
            )
            or _version(doc.modified) != version
            or not is_wire_safe_text(snapshot["owner"], 140)
            or "role_profile_name" not in snapshot
            or not isinstance(snapshot.get("role_profiles"), list)
            or any(type(snapshot.get(name)) is not int or snapshot[name] != value
                   for name, value in checks.items())
        ):
            raise error
        return version, snapshot
    except error:
        raise
    except Exception:
        raise error from None


def _propose(doc, body, *, actor, reset_tables=frozenset()):
    """Use an already authorized locked User and writer-corroborated table reset set."""
    if not (
        isinstance(body, dict) and set(body) == _INPUT_KEYS
        and is_wire_safe_text(body["userId"], 140)
        and is_wire_safe_text(body["version"], 64)
        and type(body["enabled"]) is bool
        and is_wire_safe_text(actor, 140)
        and body["userId"] not in (actor, "Administrator", "Guest")
    ):
        raise _InvalidActivation

    version, expected = _snapshot(doc, _InvalidActivation)
    user_id = body["userId"]
    if (
        (expected["doctype"], expected["name"], expected["email"]) != ("User", user_id, user_id)
        or not isinstance(reset_tables, frozenset)
        or not reset_tables <= {key for key, value in expected.items() if isinstance(value, list)}
    ):
        raise _InvalidActivation
    if version != body["version"]:
        raise _StaleActivation
    enabled = int(body["enabled"])
    if expected["enabled"] == enabled:
        raise _InvalidActivation

    before = deepcopy(expected)
    expected["enabled"] = enabled
    if not enabled:
        # Pinned User.disable_email_fields_if_user_disabled only zeroes on disable.
        expected.update(dict.fromkeys(_DISABLE_PREFERENCES, 0))
    return _Proposal((("enabled", enabled),), version, actor, expected, reset_tables, before)


def _same_projection(actual, expected):
    """Do not let numeric equality hide changes such as True replacing 1."""
    if type(actual) is not type(expected):
        return False
    if isinstance(expected, dict):
        return actual.keys() == expected.keys() and all(
            _same_projection(actual[key], expected[key]) for key in expected
        )
    if isinstance(expected, list):
        return len(actual) == len(expected) and all(
            _same_projection(item, original) for item, original in zip(actual, expected)
        )
    return actual == expected


def _require_readback(proposal, doc):
    """Require only the projected status effects and exact native audits."""
    error = _UnexpectedActivationReadback
    observed = _snapshot(doc, error)
    try:
        expected = _expected_with_readback_audit(proposal, observed, error, proposal._reset_tables)
        if not _same_projection(observed[1], expected):
            raise error
    except error:
        raise
    except Exception:
        raise error from None


def _activation_scope(gateway, csrf):
    """Bind the write to the current selection, session, actor and company."""
    from clinic_ui.core.policy import SUPPORTED_ROLE_CODES
    from clinic_ui.endpoints import production_read
    from clinic_ui.runtime import staff_access

    gateway.refresh_site_config()
    production = production_read.authorize_if_selected(
        gateway, SUPPORTED_ROLE_CODES, strict_selection=True,
    )
    if production is None:
        raise _ActivationDenied
    settings, view, workspace = production
    session = gateway.frappe.session
    if (
        not gateway.csrf_token_valid(csrf)
        or (session.user, session.sid) != (view.user, view.sid)
    ):
        raise _ActivationDenied
    company = staff_access.role_actor_company(gateway, view)
    role_map = settings.as_role_map()
    if company is None or not isinstance(role_map, dict):
        raise _ActivationDenied
    return (view.user, view.sid, deepcopy(role_map), company, workspace)


class _ActivationGuard:
    """Verify freshness and authority after native validation, before persistence."""

    __slots__ = (
        "_gateway", "_csrf", "_scope", "_proposal", "_controller",
        "_document", "_actor", "_user", "_desired", "_database", "_connection",
        "_runs", "_continuity_marker",
    )

    def __init__(self, *, gateway, csrf, scope, proposal, controller,
                 document, actor, user, desired, database, connection):
        self._gateway = gateway
        self._csrf = csrf
        self._scope = scope
        self._proposal = proposal
        self._controller = controller
        self._document = document
        self._actor = actor
        self._user = user
        self._desired = desired
        self._database = database
        self._connection = connection
        self._runs = 0
        self._continuity_marker = None

    @property
    def connection(self):
        return self._connection

    @property
    def runs(self):
        return self._runs

    @property
    def database_current(self):
        from clinic_ui.runtime.staff_activation import database_current

        return database_current(self._database, self._connection)

    @property
    def transaction_current(self):
        marker = self._continuity_marker
        return marker is not None and marker.pending()

    @property
    def transaction_lost(self):
        return (
            not self.database_current
            or self._continuity_marker is not None and not self.transaction_current
        )

    def arm(self):
        from clinic_ui.runtime.staff_activation import install_continuity_marker

        self._continuity_marker = install_continuity_marker(
            self._database, self._connection,
            logout_target=None if self._desired else self._user,
        )
        if not self.transaction_current:
            raise _ActivationDenied

    def open_logout_window(self, doc):
        if doc is not self._document or self._desired or not self.transaction_current:
            raise _ActivationDenied
        self._continuity_marker.open_logout_window()

    def close_logout_window(self):
        self._continuity_marker.close_logout_window()

    def detach_marker(self):
        marker = self._continuity_marker
        self._continuity_marker = None
        if marker is not None:
            marker.detach()

    def verify_after_validation(self, doc):
        from clinic_ui.endpoints import owner_staff
        from clinic_ui.runtime import staff_access
        from clinic_ui.runtime import staff_activation as runtime

        try:
            if self._runs != 0:
                raise _ActivationDenied
            if not self.transaction_current:
                raise _ActivationDenied
            self._runs = 1
            if doc is not self._document:
                raise _ActivationDenied
            fresh_state = runtime.activation_fresh_state_safe(
                self._gateway, self._connection,
                actor=self._actor, sid=self._scope[1], csrf=self._csrf, company=self._scope[3],
                role_map=self._scope[2], workspace=self._scope[4], target=self._user,
                controller=self._controller,
            )
            if not isinstance(fresh_state, dict):
                raise _ActivationDenied
            fresh = fresh_state.get("target")
            if fresh is doc or fresh is None:
                raise _ActivationDenied
            observed_version, observed = _snapshot(fresh, _ActivationDenied)
            if (
                observed_version != self._proposal._version
                or not _same_projection(observed, self._proposal._before)
            ):
                raise _ActivationDenied
            if _activation_scope(self._gateway, self._csrf) != self._scope:
                raise _ActivationDenied
            options = owner_staff._activation_options(
                self._gateway, self._user, self._desired,
            )
            if (
                not isinstance(options, dict)
                or options.get("userId") != self._user
                or options.get("version") != self._proposal._version
                or options.get("enabled") is not (not self._desired)
            ):
                raise _ActivationDenied
            if not staff_access._activation_fields_read_allowed(
                self._gateway, fresh, self._actor,
            ):
                raise _ActivationDenied
            if (
                not self._gateway._staff_activation_target(
                    self._user, self._actor, self._scope[2], doc=fresh, enabled=self._desired,
                )
                or not runtime.automation_safe(self._gateway.frappe)
                or not runtime.activation_business_state_safe(
                    self._gateway, self._connection, self._user, user_doc=fresh,
                )
                or not self.transaction_current
            ):
                raise _ActivationDenied
        except _ActivationDenied:
            raise
        except Exception:
            raise _ActivationDenied from None


def _writes_pending(database):
    writes = getattr(database, "transaction_writes", None)
    return type(writes) is int and writes > 0


def _update_activation(gateway, body, csrf):
    """Run one native activation transition against qualified native state."""
    from clinic_ui.endpoints import owner_staff
    from clinic_ui.runtime import staff_access
    from clinic_ui.runtime import staff_activation as runtime
    from clinic_ui.runtime.patient_registration_transaction import (
        commit_transaction, rollback_transaction,
    )

    frappe = gateway.frappe
    status = code = None
    result = None
    transaction = mutated = committed = commit_attempted = False
    unexpected_commit = abort_request = guard_installed = False
    guard = None

    try:
        database = frappe.local.db
        connection = database._conn
        scope = _activation_scope(gateway, csrf)
        # Native authorization reads may open the first connection on this database.
        if connection is None:
            connection = database._conn
        if not runtime.database_current(database, connection):
            raise _ActivationDenied
        actor = scope[0]
        if not (
            isinstance(body, dict) and set(body) == _INPUT_KEYS
            and is_wire_safe_text(body["userId"], 140)
            and is_wire_safe_text(body["version"], 64)
            and type(body["enabled"]) is bool
        ):
            return gateway.respond_write(422, {"code": "VALIDATION"})
        body = dict(body)
        user, desired = body["userId"], body["enabled"]
        if user in (actor, "Administrator", "Guest"):
            raise _ActivationDenied
        options = owner_staff._activation_options(gateway, user, desired)
        if (
            not isinstance(options, dict)
            or options.get("userId") != user
            or type(options.get("enabled")) is not bool
            or options["enabled"] is not (not desired)
        ):
            raise _ActivationDenied
        if options.get("version") != body["version"]:
            return gateway.respond_write(409, {"code": "STALE_VERSION"})
        if _activation_scope(gateway, csrf) != scope:
            raise _ActivationDenied
        if not desired and not staff_access.activation_logout_defaults_safe(
            gateway, actor, connection=connection,
        ):
            raise _ActivationDenied
        if staff_access.activation_write_ready(
            gateway, connection, target=user, desired=desired,
        ) is not True:
            raise _ActivationDenied

        controller = runtime.activation_controller()
        fresh_state = runtime.activation_fresh_state_safe(
            gateway, connection,
            actor=actor, sid=scope[1], csrf=csrf, company=scope[3],
            role_map=scope[2], workspace=scope[4], target=user, controller=controller,
        )
        doc = fresh_state.get("target") if fresh_state is not None else None
        if (
            doc is None or doc.doctype != "User"
            or doc.name != user or doc.email != user
        ):
            raise _ActivationDenied
        if (
            _activation_scope(gateway, csrf) != scope
            or not gateway._staff_activation_target(
                user, actor, scope[2], doc=doc, enabled=desired,
            )
            or not staff_access._activation_fields_read_allowed(gateway, doc, actor)
        ):
            raise _ActivationDenied

        _, snapshot = _snapshot(doc, _ActivationDenied)
        tables = {key for key, value in snapshot.items() if isinstance(value, list)}
        audit_policy = _table_audit_policy(gateway, doc, actor, tables)
        reset_tables = audit_policy[2]
        proposal = _propose(doc, body, actor=actor, reset_tables=reset_tables)
        for fieldname, value in proposal.changes:
            setattr(doc, fieldname, value)
        if (
            _activation_scope(gateway, csrf) != scope
            or _table_audit_policy(gateway, doc, actor, tables) != audit_policy
            or not runtime.database_current(database, connection)
            or type(database.transaction_writes) is not int or database.transaction_writes != 0
            or database._disable_transaction_control
            or database.auto_commit_on_many_writes
            or (not desired and not staff_access.activation_logout_defaults_safe(
                gateway, actor, connection=connection,
            ))
        ):
            raise _ActivationDenied

        guard = _ActivationGuard(
            gateway=gateway, csrf=csrf, scope=scope, proposal=proposal,
            controller=controller, document=doc, actor=actor, user=user,
            desired=desired, database=database, connection=connection,
        )
        frappe.local._clinic_staff_activation = guard
        guard_installed = True
        transaction = True
        guard.arm()
        mutated = True
        runtime.save_activation_user(doc, guard=guard, connection=connection)

        if guard.runs != 1 or not guard.transaction_current or not _writes_pending(database):
            unexpected_commit = True
            abort_request = True
            status, code = 409, "WRITE_UNCERTAIN"
        else:
            fresh_state = runtime.activation_fresh_state_safe(
                gateway, connection,
                actor=actor, sid=scope[1], csrf=csrf, company=scope[3],
                role_map=scope[2], workspace=scope[4], target=user, controller=controller,
            )
            after = fresh_state.get("target") if isinstance(fresh_state, dict) else None
            if (
                after is doc or after is None
                or after.doctype != "User" or after.name != user or after.email != user
                or _activation_scope(gateway, csrf) != scope
                or not staff_access._activation_fields_read_allowed(gateway, after, actor)
                or not runtime.activation_business_state_safe(
                    gateway, connection, user, user_doc=after, notification_enabled=int(desired),
                )
                or _table_audit_policy(gateway, after, actor, tables) != audit_policy
            ):
                raise _ActivationDenied
            _require_readback(proposal, after)
            if _activation_scope(gateway, csrf) != scope:
                raise _ActivationDenied
            result = {
                "userId": user,
                "version": _version(after.modified),
                "enabled": bool(after.enabled),
            }
            if result["version"] is None or result["enabled"] is not desired:
                raise _ActivationDenied
            if not guard.transaction_current:
                raise ActivationWriteUncertain
            guard.detach_marker()
            commit_attempted = True
            if commit_transaction(database) is True and guard.database_current:
                committed = True
            else:
                abort_request = True
                status, code = 409, "WRITE_UNCERTAIN"
    except _StaleActivation:
        status, code = ((409, "WRITE_UNCERTAIN") if mutated else (409, "STALE_VERSION"))
    except _InvalidActivation:
        status, code = ((409, "WRITE_UNCERTAIN") if mutated else (422, "VALIDATION"))
    except _ActivationDenied:
        status, code = ((409, "WRITE_UNCERTAIN") if mutated else (403, None))
    except ActivationWriteUncertain:
        status, code, abort_request = 409, "WRITE_UNCERTAIN", True
    except Exception:
        status, code = ((409, "WRITE_UNCERTAIN") if mutated else (403, None))
    finally:
        try:
            if guard is not None and not commit_attempted and guard.transaction_lost:
                unexpected_commit = abort_request = True
        except Exception:
            unexpected_commit = abort_request = True
        try:
            if guard_installed and getattr(frappe.local, "_clinic_staff_activation", None) is guard:
                delattr(frappe.local, "_clinic_staff_activation")
        except Exception:
            abort_request = True
        try:
            if guard is not None:
                guard.detach_marker()
        except Exception:
            abort_request = True
        try:
            if (
                transaction and not committed and not commit_attempted
                and not unexpected_commit
                and (not guard.database_current or rollback_transaction(database) is not True
                     or not guard.database_current)
            ):
                abort_request = True
        except Exception:
            abort_request = True
        try:
            gateway.strip_message_channels()
        except Exception:
            abort_request = True

    if abort_request:
        raise ActivationWriteUncertain from None
    if status == 403:
        gateway.deny()
    if status is not None:
        return gateway.respond_write(status, {"code": code})
    return result
