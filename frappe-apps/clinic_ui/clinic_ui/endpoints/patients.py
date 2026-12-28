"""``GET /api/method/clinic_ui.api.patients.view``.

Reads the allowlisted display fields of one record. The client supplies a
workspace identifier: a configured static alias, a historical sealed alias, or
a native ``Patient`` docname returned by the converted create lane. The native
docname is accepted only after the current user's own native Patient read
permission check.

``genders`` is the sibling read used by the patient form: the site's own
readable ``Gender`` master names, never a built-in list. It serves enrolled
Reception and the approved development site.

Gate order is the shared one: no-store, session validity, site configuration,
clinic role, then the native read permission check for the *current* user on
the exact Patient. A refused native check, a missing or malformed identifier and
a malformed record all end as the framework's generic 403; nothing partial is
returned. REC holds no Patient permission on the isolated site, so a REC view
is denied even though the clinic role gate admits the role code.

The detail includes the authoritative ``modified`` token so an edit can submit
``base_modified``. It is read only after the same field-level read permission
checks as every other detail field.

A DOC or NUR caller may read another clinician's historical created Patient, but
only when a terminal committed create receipt re-derives to the exact alias and
the current user separately passes the native read check. The response carries
``editable``: ``False`` by default and for every non-creator created alias, and
``True`` only when the current actor's own actor-bound write resolution and the
native Patient write authority both permit the edit. This flag never grants or
widens write authority; it is a display decision computed after the read.
"""

from clinic_ui.core import dto, patient_alias, patient_write
from clinic_ui.core.policy import PATIENT_VIEW_ROLE_CODES, PATIENT_WRITE_ROLE_CODES
from clinic_ui.core.text import (
    is_valid_identifier,
    is_valid_text,
    normalize_identifier,
)
from clinic_ui.endpoints import aliases, common

# Hard bound on the gender option list. A clinical Gender master is a short
# curated list; the cap only stops an unexpectedly large or looping read.
MAX_GENDER_OPTIONS = 100


def _is_editable(gateway, settings, actor, role, alias, resolved):
    """Compute the display-only edit flag; any uncertainty stays ``False``."""

    if role not in PATIENT_WRITE_ROLE_CODES:
        return False
    if resolved.source == aliases.SOURCE_CREATED and resolved.creator != actor:
        return False
    try:
        write_native_patient_id = aliases.resolve_write(
            gateway, settings, actor, alias
        )
        if write_native_patient_id != resolved.native_patient_id:
            return False
        return gateway.native_patient_can_write(write_native_patient_id) is True
    except (
        patient_write.WriteLocked,
        patient_write.WriteConflict,
        patient_write.StoreUnavailable,
        patient_write.WriteUncertain,
        patient_alias.AliasError,
    ):
        return False


def view(gateway, workspace_patient_id):
    from clinic_ui.endpoints import production_read
    from clinic_ui.endpoints.patient_registration_gate import U1_SITE
    from clinic_ui.runtime import production_patient_edit

    production = production_read.authorize_if_selected(
        gateway, PATIENT_VIEW_ROLE_CODES, include_roles=True
    )
    if production is not None:
        _, session, role, fresh_roles = production
        patient_id, creation = production_patient_edit.resolve_readable(gateway, workspace_patient_id)
        detail = gateway.native_patient_view(patient_id)
        if detail is None:
            gateway.deny()
        explicit_reception = (
            role in production_patient_edit.ROLE_CODES
            # The gate already validated workspace, epoch, and cookie if
            # supplied. A no-header single-role fallback only grants read.
            and gateway.frappe.local.request.headers.get("X-Clinic-Workspace") == role
        )
        editable = (
            explicit_reception
            and production_patient_edit.writable_fields(gateway, session.user, fresh_roles, patient_id) is not None
        )
        try:
            result = dto.patient_detail(workspace_patient_id, detail, editable=editable)
        except ValueError:
            gateway.deny()
        if explicit_reception and gateway.site != U1_SITE:
            contacts = production_patient_edit.read_contacts(
                gateway, session.user, fresh_roles, patient_id, creation, result["modified"],
            )
            result.update(contacts)
            if editable and contacts:
                writable = production_patient_edit.writable_contact_fields(gateway, session.user)
                result["editable_contact_fields"] = [field for field in contacts if field in writable]
        gateway.strip_message_channels()
        return result
    settings, session, role = common.authorize(gateway, PATIENT_VIEW_ROLE_CODES)

    alias = normalize_identifier(workspace_patient_id)
    if not is_valid_identifier(alias) or not is_valid_text(alias, 256):
        gateway.deny()

    try:
        resolved = aliases.resolve_read(
            gateway, settings, session.user, role, alias
        )
    except (
        patient_write.WriteLocked,
        patient_write.WriteConflict,
        patient_write.StoreUnavailable,
        patient_write.WriteUncertain,
    ):
        gateway.deny()

    detail = gateway.native_patient_view(resolved.native_patient_id)
    if detail is None:
        gateway.deny()

    editable = _is_editable(
        gateway, settings, session.user, role, alias, resolved
    )

    try:
        return dto.patient_detail(alias, detail, editable=editable)
    except ValueError:
        gateway.deny()


def genders(gateway):
    """Return the site's own readable ``Gender`` master names.

    The response is ``{"items": [string, ...]}``: exact master names the
    current user may read, never a built-in or inferred list. The surface uses
    no-store, session, site-configuration and clinic-role gates. A missing
    role-level Gender read authority, a failed read or an unexpected shape
    is the framework's generic 403.
    """

    from clinic_ui.endpoints import production_read
    from clinic_ui.runtime import production_patient_edit

    if production_read.authorize_if_selected(
        gateway, production_patient_edit.ROLE_CODES, strict_selection=True
    ) is None:
        common.authorize(gateway, PATIENT_VIEW_ROLE_CODES)

        if not aliases.native_read_scope_enabled(gateway):
            gateway.deny()

    items = gateway.native_gender_options(MAX_GENDER_OPTIONS)
    if not isinstance(items, (list, tuple)):
        gateway.deny()

    return {"items": list(items)}
