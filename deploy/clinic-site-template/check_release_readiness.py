"""Read-only Clinic release check and derived configuration plan.

This entrypoint never applies settings or provisions accounts/roles. A valid
configuration plan is not a qualification; unresolved hook proof keeps the
release NOT_READY.
"""

import argparse
import hashlib
import importlib
import json
import os
import re
import stat
import tempfile
from pathlib import Path

from validate_manifest import EXPECTED

INPUT_KEYS = {"site", "company", "service_unit", "owner"}
FINISH_PREFIX = "clinic_ui_owner_doctor_finish"
PROFILE_PREFIX = "clinic_ui_owner_doctor_profile"
HOURS_PREFIX = "clinic_ui_owner_doctor_hours"
INVITATION_PREFIX = "clinic_ui_owner_doctor_invitation"
OWNER_ROLES = {"System Manager", "Healthcare Administrator",
               "Clinic Owner Practitioner Editor"}
OWNER_PERMISSIONS = (
    ("Healthcare Practitioner", "read"),
    ("Healthcare Practitioner", "write"),
    ("Healthcare Practitioner", "create"),
    ("Practitioner Schedule", "read"),
    ("Practitioner Schedule", "create"),
    ("Healthcare Service Unit", "read"),
    ("Practitioner Availability", "read"),
    ("User Permission", "read"),
    ("User Permission", "create"),
)
INSTALLED_APPS = {"frappe", "erpnext", "healthcare", "clinic_ui", "clinic_photos"}
APP_VERSIONS = EXPECTED["reference_18093"]["observed_versions"]
IDENTIFIER = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.@ -]{0,139}\Z")
FORBIDDEN_ROLE_WORDS = ("admin", "manager", "system")
PROFILE_ID = "owner-doctor-create-disabled-stage-independent-finish-doc-v1"
CONFIG_REMEDIABLE_CHECKS = {
    "desired_config", "profile_gate", "hours_gate", "finish_gate",
    "invitation_disabled",
}
SHA256 = re.compile(r"[0-9a-f]{64}\Z")


def validate_inputs(value, actual_site):
    if not isinstance(value, dict) or set(value) != INPUT_KEYS:
        raise ValueError("Input must contain exactly site, company, service_unit, owner")
    for key in INPUT_KEYS:
        item = value[key]
        if not isinstance(item, str) or not item or item != item.strip() or not IDENTIFIER.fullmatch(item):
            raise ValueError(f"Invalid {key} input")
    site = value["site"]
    if site != actual_site:
        raise ValueError("Input site does not match the connected site")
    if "/" in site or "\\" in site or site in {".", ".."}:
        raise ValueError("Invalid site input")
    return {key: value[key] for key in ("site", "company", "service_unit", "owner")}


def desired_config(inputs):
    """Return gate settings without inferring native hook qualification."""
    return {
        "settings": {
            PROFILE_PREFIX + "_enabled": True,
            PROFILE_PREFIX + "_site": inputs["site"],
            HOURS_PREFIX + "_enabled": True,
            HOURS_PREFIX + "_company": inputs["company"],
            FINISH_PREFIX + "_enabled": True,
            FINISH_PREFIX + "_site": inputs["site"],
            FINISH_PREFIX + "_company": inputs["company"],
            FINISH_PREFIX + "_role": "Physician",
            INVITATION_PREFIX + "_enabled": False,
        },
        "invitation_enabled": False,
    }


def _role_map_is_doc_only(role_map):
    if not isinstance(role_map, dict) or role_map.get("DOC") != ["Physician"]:
        return False
    return all(
        isinstance(roles, list) and "Physician" not in roles
        for code, roles in role_map.items() if code != "DOC"
    )


def _expected_role(role):
    return (isinstance(role, dict) and role.get("name") == "Physician"
            and role.get("exists") is True
            and role.get("count") == 1 and role.get("disabled") is False
            and role.get("desk_access") is True
            and role.get("is_custom") is False
            and isinstance(role.get("name", "Physician"), str)
            and not any(word in role.get("name", "Physician").casefold()
                        for word in FORBIDDEN_ROLE_WORDS))


def _same_config_value(left, right):
    return type(left) is type(right) and left == right


def _config_diff(expected, actual):
    if not isinstance(actual, dict):
        actual = {}
    return {
        key: {"current": actual.get(key), "desired": value}
        for key, value in expected.items()
        if not _same_config_value(actual.get(key), value)
    }


def _evaluate(inputs, observations):
    """Evaluate verified observations. Runtime observations are gathered by CLI."""
    reasons = []
    checks = {}
    config = desired_config(inputs)

    checks["site"] = observations.get("site") == inputs["site"]
    if not checks["site"]:
        reasons.append("Connected site does not match the private release input.")

    company = observations.get("company")
    checks["company"] = isinstance(company, dict) and company.get("exists") is True
    if not checks["company"]:
        reasons.append("Selected Company is absent or not readable.")

    unit = observations.get("service_unit")
    checks["service_unit"] = (
        isinstance(unit, dict) and unit.get("exists") is True
        and unit.get("company") == inputs["company"]
        and unit.get("is_group") is False
        and unit.get("allow_appointments") is True
    )
    if not checks["service_unit"]:
        reasons.append("Selected service unit must be readable, appointment-enabled, non-group, and linked to the selected Company.")

    checks["role_map"] = _role_map_is_doc_only(observations.get("role_map"))
    if not checks["role_map"]:
        reasons.append("Production role map must map DOC only to native Physician.")

    checks["native_role"] = _expected_role(observations.get("native_role"))
    if not checks["native_role"]:
        reasons.append("Native Physician Role must exist exactly once, be enabled, Desk-accessible, and non-administrative.")

    owner = observations.get("owner")
    owner_valid = (
        isinstance(owner, dict) and owner.get("exists") is True
        and owner.get("enabled") is True and owner.get("user_type") == "System User"
        and owner.get("role_profile_name") in (None, "")
        and not owner.get("role_profiles")
        and OWNER_ROLES.issubset(set(owner.get("roles", ())))
    )
    checks["owner"] = owner_valid
    if not owner_valid:
        reasons.append("Named Owner must be an enabled System User with required native Owner roles and no role profile.")
    missing_permissions = [
        f"{doctype} {permission}"
        for doctype, permission in OWNER_PERMISSIONS
        if not isinstance(owner, dict)
        or owner.get("permissions", {}).get((doctype, permission)) is not True
    ]
    checks["owner_permissions"] = not missing_permissions
    if missing_permissions:
        reasons.append("Named Owner lacks verified native permissions: " + ", ".join(missing_permissions) + ".")

    checks["installed_apps"] = (
        isinstance(observations.get("installed_apps"), (list, tuple))
        and set(observations["installed_apps"]) == INSTALLED_APPS
        and len(observations["installed_apps"]) == len(INSTALLED_APPS)
        and observations.get("app_versions") == APP_VERSIONS
    )
    if not checks["installed_apps"]:
        reasons.append("Installed application set or pinned version tuple does not match the reviewed Clinic release.")
    checks["required_fields"] = observations.get("required_fields") is True
    if not checks["required_fields"]:
        reasons.append("Required practitioner, schedule, availability, and User Permission fields are missing or unreadable.")

    actual_settings = observations.get("desired_settings", {})
    diff = _config_diff(config["settings"], actual_settings)
    checks["desired_config"] = not diff
    profile_keys = {PROFILE_PREFIX + "_enabled", PROFILE_PREFIX + "_site"}
    hours_keys = {HOURS_PREFIX + "_enabled", HOURS_PREFIX + "_company"}
    finish_keys = {FINISH_PREFIX + "_enabled", FINISH_PREFIX + "_site",
                   FINISH_PREFIX + "_company", FINISH_PREFIX + "_role"}
    if profile_keys & set(diff):
        checks["profile_gate"] = False
        reasons.append("Owner Doctor profile gate settings are missing or differ from the derived release profile.")
    else:
        checks["profile_gate"] = True
    if hours_keys & set(diff):
        checks["hours_gate"] = False
        reasons.append("Owner Doctor hours gate settings are missing or differ from the selected Company.")
    else:
        checks["hours_gate"] = True
    if finish_keys & set(diff):
        checks["finish_gate"] = False
        reasons.append("Owner Doctor Finish gate settings are missing or differ from the derived release profile.")
    else:
        checks["finish_gate"] = True

    checks["invitation_disabled"] = (
        observations.get("invitation_enabled") is False
        and (actual_settings.get(INVITATION_PREFIX + "_enabled") is None
             or actual_settings.get(INVITATION_PREFIX + "_enabled") is False)
    )
    if not checks["invitation_disabled"]:
        reasons.append("Doctor invitation is enabled or its current state cannot be verified; disable it for this release profile.")

    checks["staff_create_authorized"] = observations.get("staff_create_authorized") is True
    if not checks["staff_create_authorized"]:
        reasons.append("The named Owner does not satisfy the live native owner_staff_create_authorized check.")
    for name, reason in (
        ("profile_fields_writable_as_owner",
         "Owner Doctor profile field read/write authority is not verified as the named Owner."),
        ("hours_fields_writable_as_owner",
         "Owner Doctor hours field read/write authority is not verified as the named Owner."),
    ):
        checks[name] = observations.get(name) is True
        if not checks[name]:
            reasons.append(reason)

    qualified = observations.get("hook_qualification") is True
    checks["hook_qualification"] = qualified
    if not qualified:
        reasons.append("Native Finish hook qualification is not independently verified for this exact site; release proof is outstanding.")

    return {
        "status": "READY" if all(checks.values()) else "NOT_READY",
        "checks": checks,
        "reasons": reasons,
        "remediable_differences": sorted(diff),
        "safety_blockers": sorted(
            key for key, value in checks.items()
            if value is not True and key not in CONFIG_REMEDIABLE_CHECKS
        ),
        "config_change_set": {
            "settings": diff,
            "invitation_enabled": False,
        },
        "profile": {
            "doctor_role": "Physician",
            "practitioner_mode": "create_disabled_new",
            "schedule_mode": "stage_new_independent",
            "finish_mode": "new_ordinary_doc_user",
            "invitation_enabled": False,
        },
        "invitation_state": (
            "enabled" if observations.get("invitation_enabled") is True
            else "disabled" if checks["invitation_disabled"] else "invalid_or_unverified"
        ),
    }


def _read_regular_file(path):
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_CLOEXEC", 0)
    descriptor = os.open(path, flags)
    try:
        details = os.fstat(descriptor)
        if not stat.S_ISREG(details.st_mode):
            raise ValueError("Input is not a regular file")
        chunks = []
        while True:
            chunk = os.read(descriptor, 1024 * 1024)
            if not chunk:
                break
            chunks.append(chunk)
        return b"".join(chunks), stat.S_IMODE(details.st_mode)
    finally:
        os.close(descriptor)


def _decode_config(raw):
    try:
        value = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique_object)
    except (UnicodeError, ValueError, RecursionError):
        raise ValueError("Invalid site config") from None
    if not isinstance(value, dict):
        raise ValueError("Invalid site config")
    return value


def _proof_context_digest(inputs, source_digest, observations):
    owner = observations.get("owner")
    permissions = []
    if isinstance(owner, dict):
        for key, value in (owner.get("permissions") or {}).items():
            if isinstance(key, tuple) and len(key) == 2:
                permissions.append([key[0], key[1], value is True])
    normalized_owner = {
        "exists": owner.get("exists") is True if isinstance(owner, dict) else False,
        "enabled": owner.get("enabled") is True if isinstance(owner, dict) else False,
        "user_type": owner.get("user_type") if isinstance(owner, dict) else None,
        "roles": sorted(owner.get("roles", ())) if isinstance(owner, dict) else [],
        "role_profile_name": owner.get("role_profile_name") if isinstance(owner, dict) else None,
        "has_role_profiles": bool(owner.get("role_profiles")) if isinstance(owner, dict) else False,
        "permissions": sorted(permissions),
    }
    context = {
        "site": inputs["site"],
        "company": inputs["company"],
        "service_unit": inputs["service_unit"],
        "owner": inputs["owner"],
        "profile": PROFILE_ID,
        "source_config_sha256": source_digest,
        "company_readable": observations.get("company"),
        "service_unit_readable": observations.get("service_unit"),
        "role_map": observations.get("role_map"),
        "native_role": observations.get("native_role"),
        "owner_state": normalized_owner,
        "installed_apps": sorted(observations.get("installed_apps", ())),
        "app_versions": observations.get("app_versions"),
        "required_fields": observations.get("required_fields") is True,
        "staff_create_authorized": observations.get("staff_create_authorized") is True,
        "profile_fields_writable_as_owner":
            observations.get("profile_fields_writable_as_owner") is True,
        "hours_fields_writable_as_owner":
            observations.get("hours_fields_writable_as_owner") is True,
        "desired_settings": observations.get("desired_settings"),
    }
    encoded = json.dumps(
        context, sort_keys=True, separators=(",", ":"), ensure_ascii=True,
        allow_nan=False,
    ).encode("ascii")
    return hashlib.sha256(encoded).hexdigest()


def _verified_receipt(verifier, inputs, source_digest, context_digest, observations):
    verify = getattr(verifier, "verify_behavioral_release", None)
    if not callable(verify):
        return None
    try:
        receipt = verify(
            inputs=inputs, profile=PROFILE_ID,
            source_config_sha256=source_digest,
            proof_context_sha256=context_digest,
            observations=observations,
        )
    except Exception:
        return None
    if receipt is None or isinstance(receipt, bool) or isinstance(receipt, dict):
        return None
    if (
        getattr(receipt, "site", None) != inputs["site"]
        or getattr(receipt, "profile", None) != PROFILE_ID
        or getattr(receipt, "source_config_sha256", None) != source_digest
        or getattr(receipt, "proof_context_sha256", None) != context_digest
        or not isinstance(getattr(receipt, "behavior_digest", None), str)
        or SHA256.fullmatch(receipt.behavior_digest) is None
    ):
        return None
    return receipt


def _artifact_report(status, blockers, *, artifact_created=False, artifact_path=None,
                     source_digest=None, change_keys=()):
    return {
        "status": status,
        "applied": False,
        "artifact_created": artifact_created,
        "artifact_path": str(artifact_path) if artifact_path is not None else None,
        "source_config_sha256": source_digest,
        "change_keys": sorted(change_keys),
        "blockers": sorted(set(blockers)),
    }


def prepare_config_artifact(
    *, source_path, output_dir, inputs, actual_site, observations,
    trusted_verifier, expected_source_sha256,
):
    """Publish an immutable planned config artifact; never edit site config.

    The coordinator must supply the installed trusted verifier, which returns
    an object bound to the site, profile, source-config digest, and proof-context
    digest. A boolean/site flag is not proof. The artifact is content-addressed,
    atomically linked into a separate release-artifact directory, and not
    applied to a running site.
    """
    try:
        inputs = validate_inputs(inputs, actual_site)
        source_arg = Path(source_path).absolute()
        output_arg = Path(output_dir).absolute()
        if source_arg.is_symlink() or output_arg.is_symlink():
            return _artifact_report("BLOCKED", ["SYMLINK_PATH_UNSUPPORTED"])
        source = source_arg.resolve(strict=True)
        output = output_arg.resolve(strict=True)
        if (
            not output.is_dir() or output == source.parent
            or source.parent in output.parents or output in source.parents
        ):
            return _artifact_report("BLOCKED", ["OUTPUT_DIRECTORY_NOT_SEPARATE"])
        raw, mode = _read_regular_file(source)
        source_digest = hashlib.sha256(raw).hexdigest()
        if not isinstance(expected_source_sha256, str) or not SHA256.fullmatch(
            expected_source_sha256
        ) or source_digest != expected_source_sha256:
            return _artifact_report("BLOCKED", ["STALE_SOURCE_CONFIG"])
        current_config = _decode_config(raw)
        actual_settings = observations.get("desired_settings", {})
        desired = desired_config(inputs)["settings"]
        # Reconcile the file bytes with the read-only runtime observation for
        # target keys before proposing an artifact.
        for key in desired:
            if key in current_config and not _same_config_value(
                actual_settings.get(key), current_config[key],
            ):
                return _artifact_report("BLOCKED", ["RUNTIME_CONFIG_SNAPSHOT_STALE"])

        evaluation = _evaluate(inputs, observations)
        remediable_keys = set(evaluation["remediable_differences"])
        blockers = set(evaluation["safety_blockers"]) - {"hook_qualification"}
        if blockers:
            return _artifact_report(
                "BLOCKED", blockers, source_digest=source_digest,
                change_keys=remediable_keys,
            )
        if trusted_verifier is None:
            return _artifact_report(
                "BLOCKED", ["TRUSTED_BEHAVIORAL_PROOF_UNAVAILABLE"],
                source_digest=source_digest, change_keys=remediable_keys,
            )
        context_digest = _proof_context_digest(inputs, source_digest, observations)
        receipt = _verified_receipt(
            trusted_verifier, inputs, source_digest, context_digest, observations,
        )
        if receipt is None:
            return _artifact_report(
                "BLOCKED", ["TRUSTED_BEHAVIORAL_PROOF_INVALID"],
                source_digest=source_digest, change_keys=remediable_keys,
            )

        result = dict(current_config)
        result.update({
            key: change["desired"]
            for key, change in evaluation["config_change_set"]["settings"].items()
        })
        artifact_bytes = (
            json.dumps(result, sort_keys=True, indent=2, ensure_ascii=False) + "\n"
        ).encode("utf-8")
        artifact_digest = hashlib.sha256(artifact_bytes).hexdigest()
        artifact = output / f"site-config.{source_digest}.{artifact_digest}.json"

        # Re-read before publication. A changed source is never silently
        # overwritten or treated as an applied configuration.
        source_after, mode_after = _read_regular_file(source)
        if (
            hashlib.sha256(source_after).hexdigest() != source_digest
            or mode_after != mode
        ):
            return _artifact_report(
                "BLOCKED", ["STALE_SOURCE_CONFIG"],
                source_digest=source_digest, change_keys=remediable_keys,
            )
        if artifact.exists() or artifact.is_symlink():
            try:
                existing, existing_mode = _read_regular_file(artifact)
            except (OSError, ValueError):
                return _artifact_report(
                    "BLOCKED", ["ARTIFACT_PATH_CONFLICT"],
                    source_digest=source_digest, change_keys=remediable_keys,
                )
            if existing != artifact_bytes or existing_mode != mode:
                return _artifact_report(
                    "BLOCKED", ["ARTIFACT_PATH_CONFLICT"],
                    source_digest=source_digest, change_keys=remediable_keys,
                )
            return _artifact_report(
                "PLANNED", (), artifact_path=artifact, source_digest=source_digest,
                change_keys=remediable_keys, artifact_created=False,
            )

        descriptor, temporary_name = tempfile.mkstemp(
            dir=output, prefix=".site-config.", suffix=".tmp",
        )
        created = False
        try:
            os.fchmod(descriptor, mode)
            with os.fdopen(descriptor, "wb") as stream:
                stream.write(artifact_bytes)
                stream.flush()
                os.fsync(stream.fileno())
            # A hard link publishes without replacing any concurrent artifact.
            try:
                os.link(temporary_name, artifact)
                created = True
            except FileExistsError:
                existing, existing_mode = _read_regular_file(artifact)
                if existing != artifact_bytes or existing_mode != mode:
                    return _artifact_report(
                        "BLOCKED", ["ARTIFACT_PATH_CONFLICT"],
                        source_digest=source_digest, change_keys=remediable_keys,
                    )
            if created:
                directory_fd = os.open(output, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
                try:
                    os.fsync(directory_fd)
                finally:
                    os.close(directory_fd)
        except Exception:
            if created:
                try:
                    os.unlink(artifact)
                except OSError:
                    pass
            return _artifact_report(
                "BLOCKED", ["ARTIFACT_PUBLISH_FAILED"],
                source_digest=source_digest, change_keys=remediable_keys,
            )
        finally:
            try:
                os.unlink(temporary_name)
            except OSError:
                pass
        return _artifact_report(
            "PLANNED", (), artifact_created=created, artifact_path=artifact,
            source_digest=source_digest, change_keys=remediable_keys,
        )
    except (OSError, ValueError, TypeError, RecursionError):
        return _artifact_report("BLOCKED", ["CONFIG_ARTIFACT_INPUT_INVALID"])


def _release_audit_fields_authorized(frappe, actor, checks, *, permissions=()):
    """Check one release authority without borrowing the request's identity."""
    try:
        for doctype, access in permissions:
            if frappe.has_permission(doctype, ptype=access, user=actor) is not True:
                return False
        for doctype, fields, access, parenttype in checks:
            meta = frappe.get_meta(doctype)
            if parenttype is not None and meta.istable != 1:
                return False
            levels = meta.get_permlevel_access(access, parenttype=parenttype, user=actor)
            # Frappe get_masked_fields uses session.user (and skips Administrator).
            # Apply its DocField rule with the audited actor's native mask levels.
            unmasked = meta.get_permlevel_access("mask", parenttype=parenttype, user=actor)
            if any(not isinstance(values, (list, tuple))
                   or any(type(level) is not int or level < 0 for level in values)
                   for values in (levels, unmasked)):
                return False
            for name, expected in fields.items():
                field = meta.get_field(name)
                if field is None or field.fieldname != name:
                    return False
                level, mask = field.permlevel, field.get("mask")
                if (type(level) is not int or level < 0
                        or type(mask) not in (int, bool) or mask not in (0, 1)
                        or level not in levels or (mask and level not in unmasked)):
                    return False
                if expected is not None:
                    fieldtype, options = expected
                    if field.fieldtype != fieldtype or (options is not None and field.options != options):
                        return False
        return True
    except Exception:
        return False
def _release_audit_owner_authorities(frappe, actor):
    from clinic_ui.core import doctor_hours, owner_doctor_profile
    practitioner = "Healthcare Practitioner"
    schedule = "Practitioner Schedule"
    hours_schedule_fields = (
        (schedule, doctor_hours._SCHEDULE, None),
        ("Practitioner Service Unit Schedule", doctor_hours._ATTACHMENT, practitioner),
        ("Healthcare Schedule Time Slot", doctor_hours._SLOT, schedule),
    )
    hours_read = (
        (practitioner, doctor_hours._PRACTITIONER, None),
        ("Healthcare Service Unit", doctor_hours._UNIT, None),
        *hours_schedule_fields,
    )
    hours_write = (
        (practitioner, {"practitioner_schedules": doctor_hours._PRACTITIONER["practitioner_schedules"]}, None),
        *hours_schedule_fields,
    )
    return {
        "staff_create_authorized": _release_audit_fields_authorized(frappe, actor, (
            ("User", dict.fromkeys(("email", "roles", "enabled", "user_type")), "read", None),
            ("Has Role", {"role": None}, "read", "User"),
        ), permissions=(("User", "create"), ("User", "read"))),
        "hours_fields_writable_as_owner": _release_audit_fields_authorized(frappe, actor, (
            (doctype, fields, access, parenttype)
            for access, specs in (("read", hours_read), ("write", hours_write))
            for doctype, fields, parenttype in specs
        )),
        "profile_fields_writable_as_owner": _release_audit_fields_authorized(frappe, actor, (
            (practitioner, owner_doctor_profile._PRACTITIONER, "read", None),
            ("Medical Department", owner_doctor_profile._DEPARTMENT, "read", None),
            (practitioner, owner_doctor_profile._PRACTITIONER, "write", None),
        )),
    }
def _runtime_observations(frappe, inputs):
    from clinic_ui.core import config

    site = frappe.local.site
    if site != inputs["site"]:
        raise ValueError("Connected site does not match the private release input")
    conf = frappe.conf
    role_map = conf.get("clinic_ui_production_role_map")
    parsed = config._role_map(role_map)
    normalized_map = dict(parsed) if parsed else None
    if normalized_map:
        normalized_map = {key: list(value) for key, value in normalized_map.items()}

    company = {"exists": bool(frappe.db.exists("Company", inputs["company"]))}
    unit = frappe.get_value(
        "Healthcare Service Unit", inputs["service_unit"],
        ["company", "is_group", "allow_appointments"], as_dict=True,
    )
    unit_observation = {"exists": bool(unit)}
    if unit:
        unit_observation.update(
            company=unit.get("company"),
            is_group=bool(unit.get("is_group")),
            allow_appointments=bool(unit.get("allow_appointments")),
        )

    role_rows = frappe.get_all(
        "Role", filters={"name": "Physician"},
        fields=["name", "disabled", "desk_access", "is_custom"],
    )
    role = {"exists": bool(role_rows), "count": len(role_rows)}
    if len(role_rows) == 1:
        role.update(name=role_rows[0].get("name"),
                    disabled=bool(role_rows[0].get("disabled")),
                    desk_access=bool(role_rows[0].get("desk_access")),
                    is_custom=bool(role_rows[0].get("is_custom")))

    owner = frappe.get_doc("User", inputs["owner"]) if frappe.db.exists("User", inputs["owner"]) else None
    owner_observation = {"exists": owner is not None}
    if owner:
        roles = {row.role for row in owner.roles}
        owner_observation.update(
            enabled=bool(owner.enabled), user_type=owner.user_type,
            roles=sorted(roles), role_profile_name=owner.role_profile_name or None,
            role_profiles=list(owner.role_profiles or []), permissions={},
        )
        for doctype, permission in OWNER_PERMISSIONS:
            try:
                owner_observation["permissions"][(doctype, permission)] = bool(
                    frappe.has_permission(doctype, permission, user=inputs["owner"])
                )
            except Exception:
                owner_observation["permissions"][(doctype, permission)] = False
        owner_observation.update(_release_audit_owner_authorities(frappe, inputs["owner"]))
    else:
        owner_observation.update(
            staff_create_authorized=False,
            hours_fields_writable_as_owner=False,
            profile_fields_writable_as_owner=False,
        )

    expected = desired_config(inputs)["settings"]
    current = {key: conf.get(key) for key in expected}
    import erpnext
    import healthcare
    import clinic_ui
    import clinic_photos
    return {
        "site": site,
        "company": company,
        "service_unit": unit_observation,
        "role_map": normalized_map,
        "native_role": role,
        "owner": owner_observation,
        "installed_apps": frappe.get_installed_apps(),
        "app_versions": {
            "frappe": frappe.__version__,
            "erpnext": erpnext.__version__,
            "healthcare": healthcare.__version__,
            "clinic_ui": clinic_ui.__version__,
            "clinic_photos": clinic_photos.__version__,
        },
        "required_fields": (
            owner_observation.get("hours_fields_writable_as_owner") is True
            and owner_observation.get("profile_fields_writable_as_owner") is True
        ),
        "desired_settings": current,
        "invitation_enabled": conf.get(INVITATION_PREFIX + "_enabled") is True,
        "staff_create_authorized": owner_observation.get("staff_create_authorized") is True,
        "hours_fields_writable_as_owner": owner_observation.get("hours_fields_writable_as_owner") is True,
        "profile_fields_writable_as_owner": owner_observation.get("profile_fields_writable_as_owner") is True,
        # This runtime observer does not independently verify native hook proof.
        "hook_qualification": False,
    }


def _load_inputs(path):
    try:
        with Path(path).open(encoding="utf-8") as source:
            value = json.load(source, object_pairs_hook=_unique_object)
    except (OSError, UnicodeError, ValueError, RecursionError):
        raise ValueError("Invalid private release input") from None
    return value


def _load_trusted_behavior_verifier():
    """Load only the release verifier shipped in the installed trusted app."""
    try:
        module = importlib.import_module(
            "clinic_ui.runtime.owner_doctor_release_verifier"
        )
        verifier = module.get_verifier()
    except Exception:
        return None
    if (
        type(verifier).__module__ != module.__name__
        or not callable(getattr(verifier, "verify_behavioral_release", None))
    ):
        return None
    return verifier


def _unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("Duplicate input key")
        result[key] = value
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", required=True, type=Path,
                        help="Private JSON input with site, company, service_unit, owner")
    parser.add_argument("--sites-path", default="sites", type=Path)
    parser.add_argument(
        "--prepare-config-artifact-dir", type=Path,
        help="Prepare a protected immutable config artifact when trusted behavioral proof is available",
    )
    args = parser.parse_args()
    try:
        import frappe
        inputs = _load_inputs(args.input)
        # First validate structure/site shape before importing or connecting.
        if not isinstance(inputs, dict) or set(inputs) != INPUT_KEYS:
            raise ValueError("Input must contain exactly site, company, service_unit, owner")
        site = inputs.get("site")
        if not isinstance(site, str) or not IDENTIFIER.fullmatch(site):
            raise ValueError("Invalid site input")
        inputs = validate_inputs(inputs, site)
        frappe.init(site=site, sites_path=str(args.sites_path.resolve(strict=True)))
        frappe.connect()
        if frappe.local.site != site:
            raise ValueError("Connected site does not match the private release input")
        observations = _runtime_observations(frappe, inputs)
        report = _evaluate(inputs, observations)
        output = {
            "readiness_status": report["status"],
            "checks": {key: value is True for key, value in report["checks"].items()},
            "reasons": report["reasons"],
            "remediable_differences": report["remediable_differences"],
            "safety_blockers": report["safety_blockers"],
            "config_change_keys": sorted(report["config_change_set"]["settings"]),
        }
        if args.prepare_config_artifact_dir is not None:
            config_path = Path(frappe.get_site_path("site_config.json"))
            raw, _ = _read_regular_file(config_path)
            artifact = prepare_config_artifact(
                source_path=config_path,
                output_dir=args.prepare_config_artifact_dir,
                inputs=inputs,
                actual_site=frappe.local.site,
                observations=observations,
                trusted_verifier=_load_trusted_behavior_verifier(),
                expected_source_sha256=hashlib.sha256(raw).hexdigest(),
            )
            output["configuration_artifact"] = {
                "status": artifact["status"].lower(),
                "created": artifact["artifact_created"],
                "applied": False,
                "artifact_name": (
                    Path(artifact["artifact_path"]).name
                    if artifact["artifact_path"] is not None else None
                ),
                "next_action": (
                    "review_then_replace_immutable_mount"
                    if artifact["status"] == "PLANNED" else None
                ),
                "change_keys": artifact["change_keys"],
                "blockers": artifact["blockers"],
            }
            print(json.dumps(output, sort_keys=True))
            return 0 if artifact["status"] == "PLANNED" else 1
        print(json.dumps(output, sort_keys=True))
        return 0 if report["status"] == "READY" else 1
    except Exception:
        print("NOT_READY: release readiness check could not verify required site state")
        return 1
    finally:
        if "frappe" in locals() and getattr(frappe, "local", None):
            try:
                frappe.destroy()
            except Exception:
                pass


if __name__ == "__main__":
    raise SystemExit(main())
