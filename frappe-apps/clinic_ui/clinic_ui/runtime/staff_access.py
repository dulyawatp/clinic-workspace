"""Native, action-specific staff authority. Unknown or unverified paths deny."""

from collections.abc import Mapping, MutableMapping
from copy import deepcopy

from clinic_ui.core.owner_clinic_role_assignment import (
    PROTECTED_ROLE_NAMES, REVIEWED_CATALOG, native_permission_mapping,
)
from clinic_ui.core.policy import AUTOMATIC_FRAMEWORK_ROLES
from clinic_ui.core.text import is_valid_text

_DIRECTORY_FIELDS = (
    "full_name", "enabled", "user_type", "role_profile_name", "roles",
)
_PROFILE_FIELDS = {"first_name", "last_name"}
_ACTIVATION_FIELDS = {"enabled"}
CREATE_FIELDS = (
    "email", "first_name", "last_name", "enabled", "user_type",
    "send_welcome_email", "roles",
)
REC_HEALTHCARE_ADMINISTRATOR = "Healthcare Administrator"
MGR_ADM_GENERIC_ROLES = {"MGR": "Purchase User", "ADM": "Item Manager"}


def safe_discovery_probe(gateway, probe):
    """Discard only diagnostic side effects produced by an optional probe."""
    missing = object()
    try:
        local = gateway.frappe.local
        flags = getattr(local, "flags", None)
        response = getattr(local, "response", None)
        targets = [(local, key) for key in ("message_log", "error_log", "debug_log")]
        if flags is not None:
            targets += [(flags, "error_message"), (flags, "has_permission_check_logs")]
        if isinstance(response, MutableMapping):
            targets += [(response, key) for key in (
                "exc", "_exc_source", "_debug_messages", "_server_messages",
                "_error_message", "exception", "message_log", "messages", "debug",
                "errors", "exc_type",
            )]
        saved = []
        for container, key in targets:
            if isinstance(container, MutableMapping):
                value = container.get(key, missing)
            else:
                value = getattr(container, key, missing)
            saved.append((container, key, deepcopy(value) if isinstance(value, (list, dict)) else value))
        try:
            return probe() is True
        finally:
            for container, key, value in saved:
                if isinstance(container, MutableMapping):
                    if value is missing:
                        container.pop(key, None)
                    else:
                        container[key] = value
                elif value is missing:
                    if hasattr(container, key):
                        delattr(container, key)
                else:
                    setattr(container, key, value)
    except Exception:
        return False


def single_company(gateway):
    """Return the exact readable company only on a provably single-company site."""
    try:
        frappe = gateway.frappe
        count = frappe.db.count("Company", {"is_group": 0})
        if type(count) is not int or count != 1:
            return None
        if not gateway._fields_readable(frappe.get_meta("Company"), ("is_group",)):
            return None
        rows = frappe.get_list(
            "Company", filters={"is_group": 0}, fields=["name"], page_length=2,
        )
        if (not isinstance(rows, (list, tuple)) or len(rows) != 1
                or not isinstance(rows[0].name, str) or not rows[0].name):
            return None
        doc = frappe.get_doc("Company", rows[0].name)
        if (
            doc.name == rows[0].name and doc.is_group == 0
            and frappe.permissions.has_permission(
                "Company", ptype="read", doc=doc, user=frappe.session.user,
                print_logs=False,
            ) is True
        ):
            return doc.name
    except Exception:
        pass
    return None


def directory_company_scoped(gateway):
    return single_company(gateway) is not None


def directory_read_allowed(gateway, view):
    try:
        return (
            gateway.frappe.session.user == view.user
            and gateway.frappe.session.sid == view.sid
            and staff_allowed(gateway, "list", fields=_DIRECTORY_FIELDS)
            and gateway._staff_fields_authorized(
                "User", "read", ("role_profiles",), user=view.user
            )
            and directory_company_scoped(gateway)
        ) is True
    except Exception:
        return False


def directory_read_preflight(gateway, view):
    """Prepare the same native list boundary used by discovery and the RPC."""
    try:
        if not directory_read_allowed(gateway, view):
            return None
        return gateway.staff_directory_preflight()
    except Exception:
        return None


def create_choices(gateway, role_map):
    """Return only currently grantable generic roles."""
    choices = gateway.owner_role_choices(role_map, create=True)
    if not isinstance(choices, tuple):
        return ()
    return tuple(
        role for role in choices
        if staff_allowed(gateway, "create", fields=CREATE_FIELDS, roles=(role,))
    )


def eligible_role(role):
    """Return True only when the stock role catalog still offers this role.

    Stock eligibility is role metadata (active domain, enabled, not
    automatic). It narrows a configured role; it never authorizes a grant.
    """
    try:
        from frappe.core.doctype.user.user import get_all_roles

        eligible = get_all_roles()
        return (
            isinstance(eligible, list) and bool(eligible)
            and all(isinstance(name, str) and name for name in eligible)
            and role in eligible
        )
    except Exception:
        return False


SYSTEM_MANAGER = "System Manager"


def system_manager_intent(body):
    return role_membership_intent(body, "systemManager")


def role_membership_intent(body, key):
    """Omission is the only no-op; explicit requests must change membership."""
    if key not in body:
        return True
    intent = body[key]
    return (
        isinstance(intent, dict) and set(intent) == {"expected", "desired"}
        and all(type(value) is bool for value in intent.values())
        and intent["expected"] != intent["desired"]
    )


def system_manager_allowed(gateway, actor, sid, workspace, role_map, *, create=False, lock=False):
    """Narrow the existing generic lanes; a workspace never proves native membership."""
    from clinic_ui.runtime.staff_creation_freshness import staff_direct_role_count_valid

    try:
        frappe = gateway.frappe
        if (
            workspace not in ("MGR", "ADM")
            or (frappe.session.user, frappe.session.sid) != (actor, sid)
            or any(role.strip().casefold() == SYSTEM_MANAGER.casefold()
                   for roles in role_map.values() for role in roles)
            or not gateway._staff_active_actor()
            or not eligible_role(SYSTEM_MANAGER)
        ):
            return False
        membership = {"parent": actor, "parenttype": "User", "parentfield": "roles", "role": SYSTEM_MANAGER}
        if frappe.db.get_value(
            "Has Role", membership, list(membership), as_dict=True, cache=False,
        ) != membership:
            return False
        role = frappe.get_doc("Role", SYSTEM_MANAGER, for_update=True) if lock else frappe.get_doc(
            "Role", SYSTEM_MANAGER,
        )
        role.check_permission("read")
        return (
            role.name == SYSTEM_MANAGER and role.disabled == role.is_custom == role.two_factor_auth == 0
            and role.desk_access == 1 and role.restrict_to_domain in (None, "")
            and all(
                frappe.has_permission(
                    "Has Role", ptype=permission, user=actor, parent_doctype="User",
                ) is True for permission in ("read", "write")
            )
            and (not create or (
                frappe.has_permission("User", ptype="write", user=actor) is True
                and bool(single_company(gateway))
                and gateway.staff_role_fields_potential(actor)
                and staff_direct_role_count_valid(role_edit_choices(gateway, role_map) or ())
            ))
            and (frappe.session.user, frappe.session.sid) == (actor, sid)
        )
    except Exception:
        return False


def rec_healthcare_administrator_assignable(gateway, role_map):
    """The protected name is an exception only in one exact REC lane."""
    assignable = gateway.setting("clinic_ui_owner_assignable_roles")
    role = REC_HEALTHCARE_ADMINISTRATOR
    return all(
        isinstance(mapping, Mapping)
        and all(isinstance(names, (tuple, list)) for names in mapping.values())
        and role in mapping.get("REC", ())
        and sum(isinstance(name, str) and name.casefold() == role.casefold()
                for names in mapping.values() for name in names) == 1
        for mapping in (assignable, role_map)
    )


def mgr_adm_role_assignable(gateway, role_map, code):
    """Require one exact opt-in and reject aliases even before map normalization."""
    role = MGR_ADM_GENERIC_ROLES[code]
    assignable = gateway.setting("clinic_ui_owner_assignable_roles")
    raw_map = gateway.setting("clinic_ui_production_role_map")
    return (
        isinstance(assignable, Mapping) and assignable.get(code) == [role]
        and all(
            isinstance(mapping, Mapping)
            and all(isinstance(names, (list, tuple)) for names in mapping.values())
            and role in mapping.get(code, ())
            and sum(isinstance(name, str) and name.strip().casefold() == role.casefold()
                    for names in mapping.values() for name in names) == 1
            for mapping in (assignable, raw_map, role_map)
        )
    )


def role_actor_allowed(gateway, view):
    """Bind an existing-user request to current staff and one readable company."""
    return role_actor_company(gateway, view) is not None


def profile_fields_read_allowed(gateway, doc, actor):
    """Corroborate exact identity disclosure from an unlocked User ACL snapshot."""
    return _exact_user_fields_read_allowed(gateway, doc, actor, operation="profile")


def _activation_fields_read_allowed(gateway, doc, actor):
    """Corroborate exact status disclosure, not future mutation authority."""
    return _exact_user_fields_read_allowed(gateway, doc, actor, operation="activation")


def activation_status_fields_read_allowed(gateway, doc, actor):
    """Corroborate read-only status disclosure after an independent request."""
    return _exact_user_fields_read_allowed(gateway, doc, actor, operation="activation_status")


def activation_logout_defaults_safe(gateway, actor, connection=None):
    """Delegate native logout-default locking without weakening the guard."""
    try:
        from clinic_ui.runtime import staff_activation as activation

        return activation.activation_logout_defaults_safe(
            gateway, actor, connection=connection,
        ) is True
    except Exception:
        return False


def activation_write_ready(gateway, connection, *, target=None, desired=None):
    """Delegate deployment and exact native target qualification."""
    try:
        from clinic_ui.runtime import staff_activation as activation

        return activation.activation_write_ready(
            gateway, connection, target=target, desired=desired,
        ) is True
    except Exception:
        return False


def _reset_fields_read_allowed(gateway, doc, actor):
    """Corroborate exact disclosure and parent write, not reset authority."""
    return _exact_user_fields_read_allowed(gateway, doc, actor, operation="reset")


def _reset_fields_write_allowed(gateway, doc, actor):
    """Veto missing reset field evidence; caller still needs exact target eligibility."""
    return _exact_user_fields_read_allowed(gateway, doc, actor, operation="reset_write")


def _exact_user_fields_read_allowed(gateway, doc, actor, *, operation):
    from clinic_ui.runtime.staff_creation_freshness import (
        _acl_projection, _IMPLICIT_ROLES, _role_set, _supports_custom_overlay,
    )

    if operation == "profile":
        write_fields = _PROFILE_FIELDS
    elif operation == "activation":
        write_fields = _ACTIVATION_FIELDS
    elif operation in {"reset", "reset_write", "activation_status"}:
        write_fields = ()
    else:
        return False
    read_fields = ("enabled", "email", "modified") if operation in {
        "reset", "reset_write", "activation_status",
    } else (
        *write_fields, "email", "modified",
    )

    try:
        frappe = gateway.frappe
        if frappe.session.user != actor or doc.doctype != "User" or not is_valid_text(doc.owner):
            return False
        native_roles = _role_set(frappe.get_roles(actor))
        stored_roles = _role_set(gateway.fresh_user_roles(actor))
        if native_roles.intersection(AUTOMATIC_FRAMEWORK_ROLES) != _IMPLICIT_ROLES or (
            native_roles != stored_roles | _IMPLICIT_ROLES
        ):
            return False

        meta = frappe.get_meta("User")
        masked = gateway._staff_user_masked_fieldnames(meta)
        # Native Meta loads DocPerms and applies any Custom DocPerm overlay
        # without replacing shared metadata. The native mask list may be cached.
        current = gateway._staff_user_meta_snapshot()
        if (current is meta or meta.name != "User" or current.name != "User"
                or not _supports_custom_overlay(frappe, "User", current)
                or not isinstance(current.permissions, (tuple, list))):
            return False
        rows = [native_permission_mapping(row) for row in current.permissions]
        if any(row is None or row.get("parent") != "User" for row in rows):
            return False
        acl = _acl_projection(rows, native_roles)
        if not masked.isdisjoint(read_fields):
            return False

        # Email is also identity evidence: name/email equality must not echo a
        # masked email. Standard modified keeps its exact-document read rule.
        required = {"read": {0}, "write": set() if operation == "activation_status" else {0},
                    "mask": set()}
        for name in read_fields:
            field, observed = meta.get_field(name), current.get_field(name)
            if name == "modified" and field is None and observed is None:
                continue
            for definition in (field, observed):
                if (definition is None or definition.fieldname != name
                        or type(definition.permlevel) is not int or definition.permlevel < 0
                        or type(definition.mask) not in (int, bool) or definition.mask not in (0, 1)):
                    return False
                if name == "enabled" and (
                    definition.fieldtype != "Check" or definition.options not in (None, "")
                    or (operation in {"activation", "activation_status"} and (
                        type(definition.read_only) not in (int, bool) or definition.read_only != 1
                    ))
                ):
                    return False
            level = field.permlevel
            if (level, field.mask) != (observed.permlevel, observed.mask):
                return False
            required["read"].add(level)
            if name in write_fields:
                required["write"].add(level)
            if field.mask:
                required["mask"].add(level)

        if operation == "reset_write":
            # Same snapshot as R2 disclosure. Inspect only definitions and add
            # Write, never Read or Mask, at each field's actual level.
            for name, fieldtype in (
                ("reset_password_key", "Data"),
                ("last_reset_password_key_generated_on", "Datetime"),
            ):
                field, observed = meta.get_field(name), current.get_field(name)
                if name in masked:
                    return False
                for definition in (field, observed):
                    if (definition is None or definition.fieldname != name
                            or definition.fieldtype != fieldtype or definition.options not in (None, "")
                            or type(definition.permlevel) is not int or definition.permlevel < 0
                            or any(
                                type(flag) not in (int, bool) or flag != expected
                                for flag, expected in (
                                    (definition.hidden, 1), (definition.read_only, 1),
                                    (definition.mask, 0), (definition.is_virtual, 0),
                                )
                            )):
                        return False
                if field.permlevel != observed.permlevel:
                    return False
                required["write"].add(field.permlevel)

        available = {permission: set() for permission in required}
        for _, level, if_owner, read, _, write, mask, _ in acl:
            if not if_owner or doc.owner == actor:
                for permission, granted in (("read", read), ("write", write), ("mask", mask)):
                    if granted:
                        available[permission].add(level)
        for permission, levels in required.items():
            if not levels:
                continue
            native = meta.get_permlevel_access(permission, user=actor)
            if (not isinstance(native, (list, tuple, set))
                    or any(type(level) is not int or level < 0 for level in native)
                    or not levels.issubset(native) or not levels.issubset(available[permission])):
                return False
            # Desk unlocks the read-only Check for elevated User write, not
            # necessarily at the roles field's level. Require matching evidence.
            if operation == "activation" and permission == "write" and not any(
                level > 0 and level in available["write"] for level in native
            ):
                return False
        return True
    except Exception:
        return False


def role_actor_company(gateway, view):
    try:
        session = gateway.frappe.session
        if session.user == view.user and session.sid == view.sid and gateway._staff_active_actor():
            return single_company(gateway)
    except Exception:
        pass
    return None


def reviewed_user_rules_unrestricted(rows):
    """Reviewed grants cannot proceed under global or User-scoped rules."""
    return isinstance(rows, (tuple, list)) and all(
        isinstance(row, Mapping)
        and isinstance(scope := row.get("applicable_for"), str)
        and bool(scope) and scope == scope.strip() and scope.casefold() != "user"
        for row in rows
    )


def reviewed_user_permission_cache_unrestricted(frappe, actor):
    cached = frappe.permissions.get_user_permissions(actor)
    return isinstance(cached, Mapping) and all(
        isinstance(allow, str) and bool(allow) and allow == allow.strip()
        and reviewed_user_rules_unrestricted(rows)
        for allow, rows in cached.items()
    )


def reviewed_actor_rules_unrestricted(frappe, actor):
    rows = frappe.db.get_all(
        "User Permission", filters={"user": actor}, fields=["applicable_for"], limit=129,
    )
    return (
        reviewed_user_rules_unrestricted(rows) and len(rows) <= 128
        and reviewed_user_permission_cache_unrestricted(frappe, actor)
    )


def role_edit_choices(gateway, role_map):
    choices = gateway.owner_role_choices(role_map, create=False, effective_edit=True)
    if choices is None:
        return None
    # Leave supplemental roles to their reviewed grant lanes.
    reserved = PROTECTED_ROLE_NAMES | {"Accounts User"} | {
        definition["role"] for definition in REVIEWED_CATALOG.values() if definition
    }
    if rec_healthcare_administrator_assignable(gateway, role_map):
        reserved = reserved - {REC_HEALTHCARE_ADMINISTRATOR}
    reserved = {role.casefold() for role in reserved}
    mapped = [{role.casefold() for role in names} for names in role_map.values()]
    mgr_adm_choices = {
        role for code, role in MGR_ADM_GENERIC_ROLES.items()
        if role in choices and mgr_adm_role_assignable(gateway, role_map, code)
    }
    choices = tuple(
        role for role in choices if role.casefold() not in reserved and eligible_role(role)
        and sum(role.casefold() in names for names in mapped) == 1
        and (role in mgr_adm_choices or
             not any(role in role_map.get(code, ()) for code in MGR_ADM_GENERIC_ROLES))
    )
    try:
        return choices if choices and gateway.staff_role_edit_effects_safe(choices) else None
    except OverflowError:
        return None


def create_available(gateway, view, role_map):
    return (
        gateway.frappe.session.user == view.user
        and gateway.frappe.session.sid == view.sid
        and staff_allowed(gateway, "create")
        and gateway.staff_create_stock_ready() is True
        and bool(create_choices(gateway, role_map))
    )


def role_modes_available(gateway, view, get_role_map):
    """Advertise target-free potential; neither path depends on directory access."""
    modes = []

    def reviewed_available():
        return (
            bool(gateway.owner_assignment_actor_authorized(view))
            and gateway.owner_assignment_catalog_deployment_ready()
        )

    def discover():
        connection = gateway.frappe.db._conn
        if connection is None or not safe_discovery_probe(
            gateway, lambda: role_actor_allowed(gateway, view)
        ):
            return False

        if safe_discovery_probe(gateway, lambda: (
            gateway.staff_role_fields_potential(view.user)
            and bool(role_edit_choices(gateway, get_role_map()))
            and gateway.staff_role_edit_deployment_ready(connection)
        )):
            modes.append("generic")
        if gateway.frappe.db._conn is connection and safe_discovery_probe(gateway, reviewed_available):
            modes.append("reviewed")

        # Share only the identical automation proof on this bootstrap connection.
        return (
            bool(modes)
            and gateway.frappe.db._conn is connection
            and gateway._assignment_user_automation_safe() is True
            and gateway.frappe.db._conn is connection
        )

    return modes if safe_discovery_probe(gateway, discover) else []


def _level_zero_write_potential(frappe, doctype, actor):
    """Native Write, or a level-0 ``if_owner`` Write, without a target document.

    Pinned Frappe returns generic Write false when Write is owner-conditional.
    That is target-free potential only: the exact document checks in
    ``staff_allowed`` and the locked fence still decide each target.
    """
    try:
        if frappe.has_permission(doctype, ptype="write", user=actor) is True:
            return True
        rows = frappe.get_meta(doctype).permissions
        if not isinstance(rows, (list, tuple)) or not rows:
            return False
        roles = set(frappe.get_roles(actor))
        for row in rows:
            # Meta custom rows and native standard children are Documents.
            mapped = native_permission_mapping(row)
            if mapped is None:
                return False
            role, level = mapped.get("role"), mapped.get("permlevel")
            write, owner = mapped.get("write", 0), mapped.get("if_owner", 0)
            if (not isinstance(role, str) or not role or type(level) is not int or level < 0
                    or type(write) not in (int, bool) or write not in (0, 1)
                    or type(owner) not in (int, bool) or owner not in (0, 1)):
                return False
            if role in roles and level == 0 and write == 1 and owner == 1:
                return True
        return False
    except Exception:
        return False


def staff_allowed(gateway, action: str, *, target=None, fields=(), roles=(), target_doc=None) -> bool:
    """Authorize discovery or a specifically evidenced native operation."""
    if action not in {"list", "create", "edit", "roles", "activation", "reset",
                      "practitioner", "schedule"}:
        return False
    # No verified, separate reset/activation grant exists; role changes are
    # intentionally not a generic User/Has Role write capability.
    if action in {"roles", "activation", "reset"} or (target_doc is not None and action != "edit"):
        return False
    try:
        frappe = gateway.frappe
        actor = frappe.session.user
        if (not isinstance(actor, str) or not actor or not isinstance(frappe.session.sid, str)
                or not frappe.session.sid or not gateway._staff_active_actor()):
            return False

        if action == "list":
            return (
                target is None and not roles and tuple(fields) == _DIRECTORY_FIELDS
                and frappe.has_permission("User", ptype="read", user=actor)
                and frappe.has_permission(
                    "Has Role", ptype="read", user=actor, parent_doctype="User"
                )
                and gateway._staff_fields_authorized(
                    "User", "read", _DIRECTORY_FIELDS, user=actor
                )
                and gateway._staff_fields_authorized(
                    "Has Role", "read", ("role",), user=actor, parenttype="User"
                )
            )

        if action == "create":
            if target is not None:
                return False
            # Raw discovery is not a decision to offer role-bearing onboarding.
            if not roles and not fields:
                return frappe.has_permission("User", ptype="create", user=actor) is True
            if (
                not isinstance(roles, (list, tuple)) or not roles
                or any(not isinstance(role, str) or not role for role in roles)
                or len(roles) != len(set(roles))
                or not gateway.owner_staff_create_authorized(actor)
                or not gateway._staff_create_fields_authorized(fields, user=actor)
                or not directory_company_scoped(gateway)
            ):
                return False

            from frappe.core.doctype.user.user import get_all_roles

            # Stock eligibility and the site grant safeguards narrow the roles;
            # neither can substitute for the caller's native write authority.
            eligible = get_all_roles()
            if (
                not isinstance(eligible, list)
                or any(not isinstance(role, str) or not role for role in eligible)
                or not set(roles).issubset(eligible)
            ):
                return False
            role_map = gateway._staff_role_map()
            if role_map is None:
                return False
            choices = gateway.owner_role_choices(role_map, create=True)
            # Keep the existing Cashier create-effect proof for mixed grants.
            return (
                choices is not None and set(roles).issubset(choices)
                and ("Clinic Cashier" not in roles or
                     gateway.owner_cashier_create_role(role_map) == "Clinic Cashier")
            )

        if action == "edit":
            if (not isinstance(target, str) or not target
                    or roles or not fields or not set(fields).issubset(_PROFILE_FIELDS)):
                return False
            if not frappe.has_permission("User", ptype="write", user=actor):
                return False
            if target_doc is None and not frappe.has_permission(
                "User", ptype="write", user=actor, doc=target
            ):
                return False
            role_map = gateway._staff_role_map()
            if role_map is None:
                return False
            if not gateway.staff_user_target(target, actor, role_map, doc=target_doc):
                return False
            return gateway._staff_fields_authorized(
                "User", "write", fields, user=actor
            )

        from clinic_ui.core import doctor_hours, owner_doctor_profile

        if action == "practitioner":
            if fields or roles or (
                target is not None and (not isinstance(target, str) or not target)
            ):
                return False
            if not (
                frappe.has_permission("Healthcare Practitioner", ptype="read", user=actor) is True
                and frappe.has_permission("Medical Department", ptype="read", user=actor) is True
                and frappe.has_permission("Healthcare Practitioner", ptype="create", user=actor) is True
            ):
                return False
            owner_doctor_profile.check_draft_create_field_authority(frappe)
            return target is None or gateway.staff_target("Medical Department", target) is True

        if action == "schedule":
            if fields or roles:
                return False
            if not (
                _level_zero_write_potential(frappe, "Healthcare Practitioner", actor)
                and all(frappe.has_permission(doctype, ptype=access, user=actor) is True
                        for doctype, access in (
                            ("Healthcare Practitioner", "read"),
                            ("Healthcare Service Unit", "read"), ("Practitioner Schedule", "read"),
                            ("Practitioner Schedule", "create"),
                        ))
            ):
                return False
            doctor_hours.check_staging_field_authority(frappe)
            if target is None:
                return True
            if (not isinstance(target, dict) or set(target) != {"practitioner", "service_unit"}
                    or not all(isinstance(name, str) and name for name in target.values())):
                return False
            company = single_company(gateway)
            if company is None:
                return False
            practitioner = doctor_hours.exact_doc(frappe, "Healthcare Practitioner", target["practitioner"])
            unit = doctor_hours.exact_doc(frappe, "Healthcare Service Unit", target["service_unit"])
            return (
                doctor_hours.practitioner_stage_allowed(frappe, practitioner)
                and doctor_hours.unit_read_allowed(frappe, unit)
                and doctor_hours.eligible_practitioner(practitioner)
                and doctor_hours.eligible_unit(unit, company)
            )
        return False
    except Exception:
        return False
