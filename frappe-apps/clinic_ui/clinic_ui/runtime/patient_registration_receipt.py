"""Read-only sealed Patient route reference for a committed registration receipt."""

from datetime import datetime

from clinic_ui.core import production_patient_ref
from clinic_ui.core.text import is_valid_text
from clinic_ui.endpoints import production_read
from clinic_ui.runtime.production_read_gateway import exact_readable, patient_creation


def read_receipt_reference(gateway, *, native_patient_id, saved_creation) -> str | None:
    """Return only a sealed reference, or None when identity cannot be verified.

    Caller must already establish strict selected-site REC authorization and
    resolve the exact committed operation receipt for the current actor/session.
    This helper does not authorize or look up receipts.
    """
    try:
        if not is_valid_text(native_patient_id, 140):
            return None
        if not isinstance(saved_creation, datetime) or saved_creation.tzinfo is not None:
            return None
        if not exact_readable(gateway, "Patient", native_patient_id):
            return None
        if gateway.native_patient_can_read(native_patient_id) is not True:
            return None
        creation = patient_creation(gateway, native_patient_id)
        if creation is None or creation != saved_creation:
            return None
        if gateway.native_patient_view(native_patient_id) is None:
            return None
        return production_patient_ref.encode(
            production_read.patient_ref_key(gateway), gateway.site, native_patient_id, creation
        )
    except Exception:
        return None
