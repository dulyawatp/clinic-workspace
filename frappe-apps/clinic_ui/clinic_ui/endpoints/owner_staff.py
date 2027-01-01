"""Production-only, permission-filtered Owner staff list."""

from clinic_ui.core import owner_clinic_role_assignment as assignment
from clinic_ui.core import owner_staff_contract as contract
from clinic_ui.core.policy import SUPPORTED_ROLE_CODES
from clinic_ui.endpoints import production_read, staff_activation
from clinic_ui.runtime import staff_access, staff_maintainer, staff_role_summary

ROLE_ASSIGNMENT_CAPABILITY = "write.owner.staff.role_assignment"
ActivationWriteUncertain = staff_activation.ActivationWriteUncertain


class RoleAssignmentWriteUncertain(Exception):
    """Escalate a possibly committed assignment to the Frappe request boundary."""

    http_status_code = 409
    safe_code = "WRITE_UNCERTAIN"


def _role_gate(gateway, csrf=None, write=False):
    production = production_read.authorize_if_selected(
        gateway, SUPPORTED_ROLE_CODES, strict_selection=True,
    )
    if production is None:
        gateway.deny()
    settings, view, workspace = production
    if (
        not staff_access.role_actor_allowed(gateway, view)
        or (write and not gateway.csrf_token_valid(csrf))
    ):
        gateway.deny()
    choices = staff_access.role_edit_choices(gateway, settings.as_role_map())
    if not choices:
        gateway.deny()
    return settings, view, workspace, choices


def _create_gate(gateway, csrf=None, *, write=False):
    production = production_read.authorize_if_selected(
        gateway, SUPPORTED_ROLE_CODES, strict_selection=True,
    )
    if production is None:
        gateway.deny()
    settings, view, workspace = production
    native_session = getattr(gateway.frappe, "session", None)
    if (
        getattr(native_session, "user", None) != view.user
        or getattr(native_session, "sid", None) != view.sid
        or (write and not gateway.csrf_token_valid(csrf))
        or not staff_access.staff_allowed(gateway, "create")
        or (not write and not staff_access.safe_discovery_probe(
            gateway, lambda: gateway.staff_create_stock_ready(),
        ))
    ):
        gateway.deny()
    return view, settings.as_role_map(), workspace


def _same_create_context(gateway, csrf, view, role_map, workspace):
    fresh_view, fresh_role_map, fresh_workspace = _create_gate(gateway, csrf, write=True)
    return (
        (fresh_view.user, fresh_view.sid) == (view.user, view.sid)
        and fresh_workspace == workspace and fresh_role_map == role_map
    )


def _generic_create_choices(gateway, role_map):
    choices = staff_access.create_choices(gateway, role_map)
    if not choices:
        gateway.deny()
    return choices


def _mapped_choices(choices, role_map):
    """Annotate authorized native choices without expanding or shrinking the proposal."""
    rows = []
    for name in choices:
        codes = [code for code, mapped in role_map.items() for role in mapped if role == name]
        if len(codes) != 1 or codes[0] not in SUPPORTED_ROLE_CODES:
            raise ValueError("Choice requires one exact Clinic role mapping")
        rows.append({"role": name, "label": name, "clinicRole": codes[0]})
    return rows


def create_options(gateway):
    view, role_map, workspace = _create_gate(gateway)
    choices = _generic_create_choices(gateway, role_map)
    try:
        rows = _mapped_choices(choices, role_map)
    except ValueError:
        gateway.deny()
    result = {"choices": staff_role_summary.annotate_choices(gateway, view, rows)}
    def system_manager_available():
        if not staff_access.system_manager_allowed(
            gateway, view.user, view.sid, workspace, role_map, create=True,
        ):
            return False
        connection = gateway.frappe.db._conn
        if connection is None or not gateway.staff_role_edit_runtime_ready(connection):
            return False
        fresh_view, fresh_map, fresh_workspace = _create_gate(gateway)
        return (
            (fresh_view.user, fresh_view.sid, fresh_workspace) == (view.user, view.sid, workspace)
            and fresh_map == role_map
            and staff_access.system_manager_allowed(
                gateway, view.user, view.sid, workspace, role_map, create=True,
            )
            and gateway.frappe.db._conn is connection
        )

    if staff_access.safe_discovery_probe(gateway, system_manager_available):
        result["systemManager"] = {"assigned": False}
    return result


def create_staff(gateway, body, csrf):
    view, role_map, workspace = _create_gate(gateway, csrf, write=True)
    choices = _generic_create_choices(gateway, role_map)
    if (
        not isinstance(body, dict)
        or set(body) - {"systemManager"} != {"email", "firstName", "lastName", "roles"}
        or not staff_access.system_manager_intent(body)
        or ("systemManager" in body and body["systemManager"]["expected"])
        or any(not isinstance(body[key], str) or not body[key].strip()
               or len(body[key]) > 140 for key in ("email", "firstName", "lastName"))
        or not isinstance(body["roles"], list) or not body["roles"]
        or len(body["roles"]) > len(choices)
        or any(not isinstance(item, str) or item not in choices for item in body["roles"])
        or len(set(body["roles"])) != len(body["roles"])
    ):
        return gateway.respond_write(422, {"code": "VALIDATION"})
    if not staff_access.staff_allowed(
        gateway, "create", fields=staff_access.CREATE_FIELDS, roles=body["roles"],
    ):
        gateway.deny()
    elevated = {}
    if "systemManager" in body:
        if not staff_access.system_manager_allowed(
            gateway, view.user, view.sid, workspace, role_map, create=True,
        ):
            gateway.deny()
        elevated["system_manager_workspace"] = workspace
    return gateway.owner_staff_create(
        body, view.user, sid=view.sid,
        reauthorize=lambda: _same_create_context(gateway, csrf, view, role_map, workspace),
        **elevated,
    )


def _cashier_create_role(gateway, role_map):
    role = gateway.owner_cashier_create_role(role_map)
    if role != "Clinic Cashier":
        return None
    if not staff_access.staff_allowed(
        gateway, "create", fields=staff_access.CREATE_FIELDS, roles=(role,),
    ):
        gateway.deny()
    return role


def cashier_create_options(gateway):
    """Offer one dedicated role only after live, site-bound native attestation."""
    _, role_map, _ = _create_gate(gateway)
    role = _cashier_create_role(gateway, role_map)
    if role is None:
        return _assignment_unavailable(gateway)
    return {"choices": [{"role": role, "label": role}]}


def create_cashier(gateway, body, csrf):
    """Create a new cashier without accepting a role or invitation from the client."""
    view, role_map, workspace = _create_gate(gateway, csrf, write=True)
    if (
        not isinstance(body, dict)
        or set(body) != {"email", "firstName", "lastName"}
        or any(
            not isinstance(body[key], str)
            or not body[key].strip()
            or len(body[key]) > 140
            for key in ("email", "firstName", "lastName")
        )
    ):
        return gateway.respond_write(422, {"code": "VALIDATION"})
    role = _cashier_create_role(gateway, role_map)
    if role is None:
        return _assignment_unavailable(gateway)
    email = body["email"].strip().lower()
    try:
        result = gateway.owner_staff_create(
            {
                **body,
                "email": email,
                "roles": [role],
                "send_welcome_email": 0,
            },
            view.user,
            sid=view.sid,
            strict_roles=(role,),
            reauthorize=lambda: _same_create_context(gateway, csrf, view, role_map, workspace),
        )
    except Exception as exc:
        if gateway.is_native_permission_denial(exc):
            raise
        gateway.rollback()
        return gateway.respond_write(409, {"code": "WRITE_UNCERTAIN"})
    if isinstance(result, tuple):
        if result == (409, {"code": "EMAIL_IN_USE"}):
            return gateway.respond_write(409, {"code": "EMAIL_IN_USE"})
        return _writer_failure(gateway, result)
    if isinstance(result, dict) and set(result) == {"code"}:
        if result["code"] == "EMAIL_IN_USE":
            return gateway.respond_write(409, {"code": "EMAIL_IN_USE"})
        if result["code"] == "VALIDATION":
            return gateway.respond_write(422, {"code": "VALIDATION"})
        return gateway.respond_write(409, {"code": "WRITE_UNCERTAIN"})
    if (
        not isinstance(result, dict)
        or result.get("email") != email
        or result.get("userId") != email
        or result.get("enabled") is not True
        or result.get("roles") != [role]
    ):
        gateway.rollback()
        return gateway.respond_write(409, {"code": "WRITE_UNCERTAIN"})
    return {key: result[key] for key in ("userId", "email", "enabled", "roles")}


def role_options(gateway, user_id):
    settings, view, workspace, choices = _role_gate(gateway)
    if not isinstance(user_id, str) or not user_id or len(user_id) > 140:
        return gateway.respond_write(422, {"code": "VALIDATION"})
    try:
        role_map = settings.as_role_map()
        elevated = staff_access.safe_discovery_probe(gateway, lambda: staff_access.system_manager_allowed(
            gateway, view.user, view.sid, workspace, role_map,
        ))
        doc, roles = gateway.staff_role_edit_target(
            user_id, view.user, role_map, **({"system_manager": True} if elevated else {}),
        )
        choices = gateway.staff_role_edit_choices_for_target(doc, view.user, roles, choices)
        result = {
            "userId": doc.name,
            "version": str(doc.modified),
            "editContract": "checked-membership-v1",
            "roles": sorted(set(roles).intersection(choices)),
            "choices": staff_role_summary.annotate_choices(
                gateway, view, _mapped_choices(choices, role_map),
            ),
        }
        assigned = staff_access.SYSTEM_MANAGER in roles
        if elevated and gateway.staff_system_manager_target(doc, roles, role_map) and (
            assigned or staff_access.safe_discovery_probe(gateway, lambda: gateway._staff_role_addition_allowed(
                doc, staff_access.SYSTEM_MANAGER, view.user,
            ))
        ):
            result["systemManager"] = {"assigned": assigned}
        maintainer = staff_maintainer.ROLE in roles
        if elevated and staff_access.safe_discovery_probe(gateway, lambda: (
            staff_maintainer.target_allowed(gateway, doc, roles, role_map, adding=not maintainer)
            and (maintainer or (
                staff_maintainer.grant_allowed(gateway)
                and gateway._staff_role_addition_allowed(doc, staff_maintainer.ROLE, view.user)
            ))
            and (gateway.frappe.session.user, gateway.frappe.session.sid) == (view.user, view.sid)
        )):
            result["clinicalMasterMaintainer"] = {"assigned": maintainer}
        accounting = staff_maintainer.ACCOUNTING_ROLE in roles
        if elevated and staff_access.safe_discovery_probe(gateway, lambda: (
            staff_maintainer.accounting_target_allowed(gateway, doc, roles, role_map)
            and (accounting or (
                staff_maintainer.accounting_grant_allowed(gateway)
                and gateway._staff_role_addition_allowed(doc, staff_maintainer.ACCOUNTING_ROLE, view.user)
            ))
            and (gateway.frappe.session.user, gateway.frappe.session.sid) == (view.user, view.sid)
        )):
            result["accountingSetup"] = {"assigned": accounting}
        return result
    except Exception:
        gateway.deny()


def profile_options(gateway, user_id):
    """Read only the exact editable identity for an already selected workspace."""
    from datetime import datetime

    from clinic_ui.core.text import is_valid_text, is_wire_safe_text

    production = production_read.authorize_if_selected(
        gateway, SUPPORTED_ROLE_CODES, strict_selection=True,
    )
    if production is None or not is_wire_safe_text(user_id, 140):
        gateway.deny()
    _, view, _ = production
    fields = ("first_name", "last_name")
    result = {}

    def same_session():
        session = gateway.frappe.session
        return session.user == view.user and session.sid == view.sid

    def read():
        if not staff_access.role_actor_allowed(gateway, view) or user_id in (
            view.user, "Administrator", "Guest",
        ) or not same_session():
            return False
        frappe = gateway.frappe
        doc = frappe.get_doc("User", user_id)
        if doc is None or not same_session() or not staff_access.staff_allowed(
            gateway, "edit", target=user_id, fields=fields, target_doc=doc,
        ):
            return False
        if not same_session() or not staff_access.profile_fields_read_allowed(gateway, doc, view.user):
            return False
        first_name, last_name = doc.first_name, getattr(doc, "last_name", None)
        modified = doc.modified
        if isinstance(modified, datetime):
            modified = str(modified)
        if (
            not is_valid_text(first_name, 140)
            or (last_name not in (None, "") and not is_valid_text(last_name, 140))
            or not is_wire_safe_text(modified, 64)
            or not same_session()
            or doc.doctype != "User" or doc.name != user_id or doc.email != user_id
        ):
            return False
        result.update(userId=doc.name, firstName=first_name, lastName=last_name or "", version=modified)
        return True

    if not staff_access.safe_discovery_probe(gateway, read):
        gateway.deny()
    return result


def _activation_options(gateway, user_id, enabled):
    """Review one exact requested state transition without exposing or writing it."""
    from datetime import datetime

    from clinic_ui.core.text import is_wire_safe_text

    production = production_read.authorize_if_selected(
        gateway, SUPPORTED_ROLE_CODES, strict_selection=True,
    )
    if production is None or type(enabled) is not bool or not is_wire_safe_text(user_id, 140):
        gateway.deny()
    settings, view, _ = production
    result = {}

    def same_session():
        session = gateway.frappe.session
        return session.user == view.user and session.sid == view.sid

    def read():
        if user_id in (view.user, "Administrator", "Guest"):
            return False
        company = staff_access.role_actor_company(gateway, view)
        if company is None or not same_session():
            return False
        doc = gateway.frappe.get_doc("User", user_id)
        if not same_session() or not gateway._staff_activation_target(
            user_id, view.user, settings.as_role_map(), doc=doc, enabled=enabled,
        ):
            return False
        if not same_session() or not staff_access._activation_fields_read_allowed(gateway, doc, view.user):
            return False
        if not same_session() or staff_access.role_actor_company(gateway, view) != company:
            return False
        current, modified = doc.enabled, doc.modified
        if isinstance(modified, datetime):
            modified = str(modified)
        if (
            type(current) is not int or current != int(not enabled)
            or not is_wire_safe_text(modified, 64)
            or doc.doctype != "User" or doc.name != user_id or doc.email != user_id
            or not same_session()
        ):
            return False
        result.update(userId=user_id, enabled=bool(current), version=modified)
        return True

    if not staff_access.safe_discovery_probe(gateway, read):
        gateway.deny()
    return result


def activation_options(gateway, user_id, enabled):
    """Return the current state for one exact desired transition."""
    return _activation_options(gateway, user_id, enabled)


def activation_status(gateway, user_id):
    """Report current state after fresh read-only authorization; never writes."""
    from datetime import datetime

    from clinic_ui.core.text import is_wire_safe_text

    production = production_read.authorize_if_selected(
        gateway, SUPPORTED_ROLE_CODES, strict_selection=True,
    )
    if production is None or not is_wire_safe_text(user_id, 140):
        gateway.deny()
    _, view, _ = production
    result = {}

    def same_session():
        session = gateway.frappe.session
        return session.user == view.user and session.sid == view.sid

    def read():
        if user_id in (view.user, "Administrator", "Guest"):
            return False
        company = staff_access.role_actor_company(gateway, view)
        if company is None or not same_session():
            return False
        doc = gateway.frappe.get_doc("User", user_id)
        if (
            doc is None or not same_session()
            or not gateway.frappe.has_permission(
                "User", ptype="read", user=view.user, doc=doc,
                ignore_share_permissions=True, throw=False,
            ) is True
            or not staff_access.activation_status_fields_read_allowed(
                gateway, doc, view.user,
            )
            or not same_session()
            or staff_access.role_actor_company(gateway, view) != company
        ):
            return False
        current, modified = doc.enabled, doc.modified
        if isinstance(modified, datetime):
            modified = str(modified)
        if (
            type(current) is not int or current not in (0, 1)
            or not is_wire_safe_text(modified, 64)
            or doc.doctype != "User" or doc.name != user_id or doc.email != user_id
            or not same_session()
        ):
            return False
        result.update(userId=user_id, version=modified, enabled=bool(current))
        return True

    if not staff_access.safe_discovery_probe(gateway, read):
        gateway.deny()
    return result


def _reset_options(gateway, user_id):
    """Review one exact enabled target; this does not authorize password reset."""
    from datetime import datetime

    from clinic_ui.core.text import is_wire_safe_text

    production = production_read.authorize_if_selected(
        gateway, SUPPORTED_ROLE_CODES, strict_selection=True,
    )
    if production is None or not is_wire_safe_text(user_id, 140):
        gateway.deny()
    settings, view, _ = production
    result = {}

    def same_session():
        session = gateway.frappe.session
        return session.user == view.user and session.sid == view.sid

    def read():
        if user_id in (view.user, "Administrator", "Guest"):
            return False
        company = staff_access.role_actor_company(gateway, view)
        if company is None or not same_session():
            return False
        doc = gateway.frappe.get_doc("User", user_id)
        if doc is None or not same_session() or not gateway.staff_user_target(
            user_id, view.user, settings.as_role_map(), doc=doc,
        ):
            return False
        if not same_session() or not staff_access._reset_fields_read_allowed(gateway, doc, view.user):
            return False
        if not same_session() or staff_access.role_actor_company(gateway, view) != company:
            return False
        enabled, modified = doc.enabled, doc.modified
        if isinstance(modified, datetime):
            modified = str(modified)
        if (
            type(enabled) is not int or enabled != 1
            or not is_wire_safe_text(modified, 64)
            or doc.doctype != "User" or doc.name != user_id or doc.email != user_id
            or not same_session()
        ):
            return False
        result.update(userId=user_id, version=modified)
        return True

    if not staff_access.safe_discovery_probe(gateway, read):
        gateway.deny()
    return result


def update_activation(gateway, body, csrf):
    """Run one reviewed native account status transition."""
    return staff_activation._update_activation(gateway, body, csrf)


def update_roles(gateway, body, csrf):
    from clinic_ui.core.text import is_valid_text

    settings, view, workspace, choices = _role_gate(gateway, csrf, write=True)
    if (
        not isinstance(body, dict)
        or set(body) - {"systemManager", "clinicalMasterMaintainer", "accountingSetup"}
            != {"userId", "version", "expectedRoles", "roles"}
        or not staff_access.system_manager_intent(body)
        or not staff_access.role_membership_intent(body, "clinicalMasterMaintainer")
        or not staff_access.role_membership_intent(body, "accountingSetup")
        or not isinstance(body["userId"], str)
        or not body["userId"] or len(body["userId"]) > 140
        or not isinstance(body["version"], str)
        or not body["version"] or len(body["version"]) > 64
        or any(
            not isinstance(roles, list) or len(roles) > 128
            or any(not is_valid_text(role, 140) or role != role.strip() for role in roles)
            or len(set(roles)) != len(roles)
            for roles in (body["expectedRoles"], body["roles"])
        )
        or ("accountingSetup" in body and (
            {"systemManager", "clinicalMasterMaintainer"}.intersection(body)
            or set(body["expectedRoles"]) != set(body["roles"])
        ))
    ):
        return gateway.respond_write(422, {"code": "VALIDATION"})
    role_map = settings.as_role_map()

    def reauthorize():
        fresh_settings, fresh_view, fresh_workspace, fresh_choices = _role_gate(gateway, csrf, write=True)
        return (
            fresh_view.user == view.user and fresh_view.sid == view.sid
            and fresh_workspace == workspace
            and fresh_settings.as_role_map() == role_map and fresh_choices == choices
        )

    return gateway.owner_role_update(
        body, view.user, sid=view.sid, role_map=role_map, choices=choices,
        reauthorize=reauthorize, **({"workspace": workspace} if workspace in ("MGR", "ADM") else {}),
    )


def _assignment_gate(gateway, csrf=None, write=False):
    """Require current staff authority in the strictly selected browser workspace."""
    production = production_read.authorize_if_selected(
        gateway, SUPPORTED_ROLE_CODES, strict_selection=True,
    )
    if production is None:
        gateway.deny()
    settings, view, _ = production
    if (
        (write and not gateway.csrf_token_valid(csrf))
        or not gateway.owner_assignment_actor_authorized(view)
    ):
        gateway.deny()
    role_map = settings.as_role_map()
    choices = gateway.owner_assignment_role_choices()
    if not _valid_assignment_catalog(choices):
        return settings, view, role_map, None
    return settings, view, role_map, choices


def _assignment_unavailable(gateway):
    return gateway.respond_write(503, {"code": "UNAVAILABLE"})


def _role_names(value):
    return (
        isinstance(value, (list, tuple))
        and all(isinstance(role, str) and role and role == role.strip() for role in value)
        and len(value) == len(set(value))
    )


def _valid_assignment_catalog(catalog):
    if not isinstance(catalog, dict):
        return False
    legacy_keys = assignment.OWNER_ASSIGNMENT_VERIFIED_KEYS
    keys = frozenset(catalog)
    if not keys <= legacy_keys and keys not in assignment.RELEASE_KEY_SETS:
        return False
    for key, bundle in catalog.items():
        reviewed = assignment.REVIEWED_CATALOG[key]
        if (
            not isinstance(bundle, (list, tuple)) or not bundle
            or not all(isinstance(role, str) and role for role in bundle)
            or tuple(bundle) != (reviewed["role"],)
        ):
            return False
    return True


def _receipt_matches(receipt, actor, target_id, version, catalog, *, strict_catalog=True):
    """Validate an actor-bound receipt; a write always needs the live catalog to agree."""
    if not isinstance(receipt, dict):
        return False
    snapshot = receipt.get("catalog")
    if not _valid_assignment_catalog(snapshot):
        return False
    if strict_catalog and snapshot != catalog:
        return False
    if not strict_catalog and catalog and snapshot != catalog:
        return False
    allowed = receipt.get("allowedKeys")
    return (
        receipt.get("actor") == actor
        and receipt.get("userId") == target_id
        and receipt.get("version") == version
        and _role_names(receipt.get("roles"))
        and isinstance(allowed, (list, tuple, set, frozenset))
        and all(isinstance(key, str) for key in allowed)
        and frozenset(allowed) == assignment.assignment_allowed_keys(receipt["roles"], snapshot)
        and (receipt.get("profile") is None or isinstance(receipt.get("profile"), str))
    )


def _writer_failure(gateway, result):
    """Only translate known non-success result envelopes; everything else is uncertain."""
    safe = {
        (409, "STALE_VERSION"), (409, "STALE_REVIEW"),
        (409, "WRITE_UNCERTAIN"), (422, "VALIDATION"), (503, "UNAVAILABLE"),
    }
    if (
        isinstance(result, tuple) and len(result) == 2
        and isinstance(result[0], int) and not isinstance(result[0], bool)
        and isinstance(result[1], dict) and set(result[1]) == {"code"}
        and isinstance(result[1]["code"], str)
        and (result[0], result[1]["code"]) in safe
    ):
        return gateway.respond_write(result[0], {"code": result[1]["code"]})
    return gateway.respond_write(409, {"code": "WRITE_UNCERTAIN"})


def _assignment_evidence_matches(
    evidence, *, status, review_id, target_id, additions, receipt, catalog,
):
    if not isinstance(evidence, dict):
        return False
    if (
        evidence.get("status") != status
        or evidence.get("reviewId") != review_id
        or evidence.get("userId") != target_id
        or evidence.get("requestedAdditions") != additions
        or not isinstance(evidence.get("version"), str)
        or not evidence["version"]
        or not _role_names(evidence.get("beforeRoles"))
        or not _role_names(evidence.get("afterRoles"))
        or not _role_names(evidence.get("added"))
        or not _role_names(evidence.get("removed"))
        or evidence.get("beforeRoles") != list(receipt["roles"])
        or evidence.get("beforeProfile") != receipt.get("profile")
        or evidence.get("afterProfile") != receipt.get("profile")
    ):
        return False
    before = set(receipt["roles"])
    requested_native = {role for key in additions for role in catalog[key]}
    if status == "applied":
        expected_after = before | requested_native
        return (
            set(evidence["afterRoles"]) == expected_after
            and set(evidence["added"]) == expected_after - before
            and not evidence["removed"]
        )
    if status == "not_applied":
        return (
            not requested_native.intersection(before)
            and set(evidence["afterRoles"]) == before
            and not evidence["added"]
            and not evidence["removed"]
        )
    return False


def role_assignment_options(gateway, body, csrf):
    """POST preview; exact body and CSRF are required before issuing a receipt."""
    _, view, role_map, catalog = _assignment_gate(gateway, csrf, write=True)
    if catalog is None:
        return _assignment_unavailable(gateway)
    if (
        not isinstance(body, dict) or set(body) != {"user_id"}
        or not isinstance(body["user_id"], str)
    ):
        return gateway.respond_write(422, {"code": "VALIDATION"})
    user_id = body["user_id"]
    if not isinstance(user_id, str) or not user_id or user_id != user_id.strip() or len(user_id) > 140:
        return gateway.respond_write(422, {"code": "VALIDATION"})
    issue = getattr(gateway, "owner_role_assignment_receipt_issue", None)
    try:
        doc, roles = gateway.owner_assignment_target(user_id, view.user, role_map)
        if not _role_names(roles):
            return _assignment_unavailable(gateway)
        version = str(doc.modified)
        allowed = assignment.assignment_allowed_keys(roles, catalog)
        receipt = None
        # No permitted key means read-only preview; no receipt can be confirmed.
        if allowed:
            if not callable(issue):
                return _assignment_unavailable(gateway)
            receipt = issue(
                view.user, doc.name, version, dict(catalog), list(roles),
                getattr(doc, "role_profile_name", None), csrf=csrf,
            )
            if not isinstance(receipt, str) or not receipt or len(receipt) > 256:
                return _assignment_unavailable(gateway)
        return {
            "userId": doc.name,
            "version": version,
            "reviewId": receipt,
            "currentRoles": sorted(set(roles)),
            "allowedAdditions": [
                {"key": key, "role": role, "label": role}
                for key in sorted(allowed)
                for role in catalog[key]
            ],
        }
    except Exception:
        gateway.deny()


def confirm_role_assignment(gateway, body, csrf):
    """Confirm only catalog keys from a server-held review; never use replacement roles."""
    _, view, _, catalog = _assignment_gate(gateway, csrf, write=True)
    if catalog is None:
        return _assignment_unavailable(gateway)
    if (
        not isinstance(body, dict)
        or set(body) != {"userId", "version", "reviewId", "additions"}
        or not isinstance(body["userId"], str)
        or not body["userId"] or body["userId"] != body["userId"].strip()
        or len(body["userId"]) > 140
        or not isinstance(body["version"], str)
        or not body["version"] or len(body["version"]) > 64
        or not isinstance(body["reviewId"], str)
        or not body["reviewId"] or len(body["reviewId"]) > 256
        or not isinstance(body["additions"], list)
        or not body["additions"]
        or len(body["additions"]) > len(catalog)
        or any(not isinstance(key, str) or key not in catalog for key in body["additions"])
        or len(set(body["additions"])) != len(body["additions"])
    ):
        return gateway.respond_write(422, {"code": "VALIDATION"})
    read_receipt = getattr(gateway, "owner_role_assignment_receipt_read", None)
    save = getattr(gateway, "owner_role_assignment_additive_save", None)
    if not callable(read_receipt) or not callable(save):
        return _assignment_unavailable(gateway)
    try:
        receipt = read_receipt(view.user, body["reviewId"])
    except Exception:
        return _assignment_unavailable(gateway)
    if (
        not _receipt_matches(
            receipt, view.user, body["userId"], body["version"], catalog,
        )
        or receipt.get("state") != "pending"
        or not set(body["additions"]).issubset(receipt["allowedKeys"])
    ):
        return gateway.respond_write(409, {"code": "STALE_REVIEW"})
    try:
        # This is intentionally a capability contract, not an implementation
        # through owner_role_update: the runtime must lock, re-authorize, compare
        # actor/session/CSRF, target eligibility, catalog and version, then
        # perform the exact additive native lifecycle atomically.
        result = save(
            view.user, body["reviewId"], body["userId"], body["version"],
            body["additions"], receipt, csrf=csrf,
        )
        if isinstance(result, tuple) or result is None:
            return _writer_failure(gateway, result)
        if not _assignment_evidence_matches(
            result, status="applied", review_id=body["reviewId"],
            target_id=body["userId"], additions=body["additions"],
            receipt=receipt, catalog=catalog,
        ):
            return gateway.respond_write(409, {"code": "WRITE_UNCERTAIN"})
        # Project the validated evidence into the shape the staff editor reads.
        return dict(result, profilePreserved=True)
    except Exception as exc:
        # Do not rollback the request's shared transaction here. Raising at the
        # RPC boundary lets Frappe own rollback for the whole request.
        raise RoleAssignmentWriteUncertain() from exc


def reconcile_role_assignment(gateway, review_id):
    """Read the outcome of one exact server-held review, without replaying it."""
    _, view, _, catalog = _assignment_gate(gateway)
    if catalog is None:
        return _assignment_unavailable(gateway)
    if not isinstance(review_id, str) or not review_id or len(review_id) > 256:
        return gateway.respond_write(422, {"code": "VALIDATION"})
    reconcile = getattr(gateway, "owner_role_assignment_reconcile", None)
    if not callable(reconcile):
        return _assignment_unavailable(gateway)
    read_receipt = getattr(gateway, "owner_role_assignment_receipt_read", None)
    if not callable(read_receipt):
        return _assignment_unavailable(gateway)
    try:
        receipt = read_receipt(view.user, review_id)
        if (
            not isinstance(receipt, dict)
            or not isinstance(receipt.get("userId"), str)
            or not isinstance(receipt.get("version"), str)
            # Reconciliation is read-only: it validates the reviewed snapshot the
            # receipt already carries, and only insists the live catalog agrees
            # while that catalog is still configured.
            or not _receipt_matches(
                receipt, view.user, receipt["userId"], receipt["version"], catalog,
                strict_catalog=False,
            )
        ):
            return {"status": "unknown"}
        snapshot = receipt["catalog"]
        additions = receipt.get("requestedAdditions")
        if (
            not isinstance(additions, (list, tuple))
            or any(not isinstance(key, str) or key not in snapshot for key in additions)
            or len(set(additions)) != len(additions)
            or not set(additions).issubset(receipt["allowedKeys"])
        ):
            return {"status": "unknown"}
        if not additions:
            if receipt.get("state") != "closed":
                return {"status": "unknown"}
            result = reconcile(view.user, review_id)
            if (
                isinstance(result, dict)
                and set(result) == {"status", "reviewId", "proof"}
                and result.get("status") == "closed"
                and result.get("reviewId") == review_id
                and result.get("proof") == "closed"
            ):
                return {"status": "not_applied", "reviewId": review_id}
            return {"status": "unknown"}
        if receipt.get("state") not in {"dispatched", "applied", "unknown"}:
            return {"status": "unknown"}
        # The read-only seam must return fresh, complete evidence for this
        # actor-bound receipt and its exact requested additions.
        result = reconcile(view.user, review_id)
    except Exception:
        return {"status": "unknown"}
    if not isinstance(result, dict) or result.get("status") not in {"applied", "not_applied"}:
        return {"status": "unknown"}
    if not _assignment_evidence_matches(
        result, status=result["status"], review_id=review_id,
        target_id=receipt["userId"], additions=list(additions),
        receipt=receipt, catalog=snapshot,
    ):
        return {"status": "unknown"}
    return result


def close_unused_role_assignment(gateway, body, csrf):
    """Explicit POST opt-in to close this actor-bound, expired unused review."""
    _, view, _, catalog = _assignment_gate(gateway, csrf, write=True)
    if catalog is None:
        return _assignment_unavailable(gateway)
    if (
        not isinstance(body, dict) or set(body) != {"reviewId"}
        or not isinstance(body["reviewId"], str)
        or len(body["reviewId"]) != 64
        or any(char not in "0123456789abcdef" for char in body["reviewId"])
    ):
        return gateway.respond_write(422, {"code": "VALIDATION"})
    close = getattr(gateway, "owner_role_assignment_close_unused", None)
    if not callable(close):
        return {"status": "unknown", "reviewId": body["reviewId"]}
    result = close(view.user, body["reviewId"], csrf=csrf)
    if (
        isinstance(result, dict)
        and set(result) == {"status", "reviewId", "proof"}
        and result.get("status") == "closed"
        and result.get("reviewId") == body["reviewId"]
        and result.get("proof") == "closed"
    ):
        return {"status": "not_applied", "reviewId": body["reviewId"]}
    return {"status": "unknown", "reviewId": body["reviewId"]}


def _number(value, maximum):
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        number = value
    elif isinstance(value, str) and value.isascii() and value.isdigit() and len(value) <= 6:
        number = int(value)
    else:
        return None
    return number if 0 <= number <= maximum else None


def legacy_directory_allowed(gateway, view, role, *, require_headers):
    """The unchanged legacy gate, never an implication of native list access."""
    try:
        if role != "MGR":
            return False
        if require_headers:
            headers = gateway.frappe.local.request.headers
            if (headers.get("X-Clinic-Workspace") != "MGR"
                    or not headers.get("X-Clinic-Session-Epoch")):
                return False
        fresh = gateway.fresh_user_roles(view.user)
        return (
            isinstance(fresh, tuple) and "System Manager" in fresh
            and gateway.native_doctype_can_read("User") is True
        )
    except Exception:
        return False


def list_staff(gateway, start=0, page_size=25, query=None):
    from clinic_ui.core.text import is_valid_text

    production = production_read.authorize_if_selected(
        gateway, SUPPORTED_ROLE_CODES, strict_selection=True
    )
    if production is None:
        gateway.deny()
    settings, view, role = production
    # The legacy writer projection remains available only through all its
    # original gates. It never follows from independent directory read.
    legacy = staff_access.safe_discovery_probe(
        gateway, lambda: legacy_directory_allowed(gateway, view, role, require_headers=True)
    )
    preflight = []
    if not legacy:
        def prepare():
            state = staff_access.directory_read_preflight(gateway, view)
            if state is None:
                return False
            preflight.append(state)
            return True
        if not staff_access.safe_discovery_probe(gateway, prepare):
            gateway.deny()
    start = _number(start, contract.MAX_START)
    page_size = _number(page_size, contract.MAX_PAGE_SIZE)
    if start is None or page_size is None or page_size == 0:
        return gateway.respond_write(422, {"code": "VALIDATION"})
    if query is not None:
        if not isinstance(query, str):
            return gateway.respond_write(422, {"code": "VALIDATION"})
        query = query.strip()
        if query and not is_valid_text(query, 140):
            return gateway.respond_write(422, {"code": "VALIDATION"})
    search = {"query": query} if query else {}
    role_map = settings.as_role_map()
    if legacy:
        result = gateway.owner_staff_list(start, page_size, role_map, view.user, **search)
    else:
        elevated = role in ("MGR", "ADM") and staff_access.safe_discovery_probe(gateway, lambda: (
            staff_access.role_actor_allowed(gateway, view) and staff_access.system_manager_allowed(
                gateway, view.user, view.sid, role, role_map,
            )
        ))
        result = gateway.owner_staff_list(
            start, page_size, role_map, view.user, read_only=True, preflight=preflight[0],
            **({"system_manager": True} if elevated else {}), **search,
        )
    if result is None:
        gateway.deny()
    if not legacy:
        if not isinstance(result, dict) or not isinstance(result.get("staff"), list):
            gateway.deny()
        if any(not isinstance(row, dict) for row in result["staff"]):
            gateway.deny()
        response = {key: result[key] for key in ("staff", "start", "pageSize", "hasMore")
                    if key in result}
        response["staff"] = [dict(row, editable=False) for row in result["staff"]]
        return response
    if isinstance(result, dict):
        response = dict(result)
        existing = response.get("capabilities")
        capabilities = dict(existing) if isinstance(existing, dict) else {}
        # Never pass through a capability claim from the list projection. Only
        # the dedicated target-independent readiness predicate may restore it.
        capabilities.pop(ROLE_ASSIGNMENT_CAPABILITY, None)
        try:
            readiness = getattr(
                gateway, "owner_role_assignment_directory_capable", None,
            )
            enabled = (
                callable(readiness)
                and readiness(view.user, role, role_map) is True
            )
        except Exception:
            enabled = False
        if enabled:
            capabilities[ROLE_ASSIGNMENT_CAPABILITY] = "enabled"
        if capabilities:
            response["capabilities"] = capabilities
        else:
            response.pop("capabilities", None)
        return response
    return result
