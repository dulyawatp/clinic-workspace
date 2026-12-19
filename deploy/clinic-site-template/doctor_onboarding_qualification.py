"""Fail-closed comparison for reviewed doctor-onboarding release evidence.

No site access or mutation occurs here. The adjacent JSON pins only reviewed
source bytes. It intentionally contains no behavioral expectations, so matching
source can never imply onboarding qualification.
"""

import hashlib
import json
from pathlib import Path
import re


_PIN_PATH = Path(__file__).with_name("doctor_onboarding_source_pins.json")
try:
    SOURCE_MANIFEST = json.loads(_PIN_PATH.read_text(encoding="utf-8"))
except (OSError, ValueError):
    SOURCE_MANIFEST = None

_REQUIRED_SOURCES = frozenset({
    "apps/frappe/frappe/core/doctype/user/user.py",
    "apps/frappe/frappe/contacts/doctype/contact/contact.py",
    "apps/frappe/frappe/desk/doctype/notification_settings/notification_settings.py",
    "apps/frappe/frappe/integrations/doctype/webhook/webhook.py",
    "apps/frappe/frappe/core/doctype/server_script/server_script.py",
    "apps/frappe/frappe/email/doctype/notification/notification.py",
    "apps/healthcare/healthcare/healthcare/doctype/healthcare_practitioner/healthcare_practitioner.py",
    "apps/healthcare/healthcare/healthcare/doctype/practitioner_schedule/practitioner_schedule.py",
    "apps/healthcare/healthcare/healthcare/doctype/healthcare_schedule_time_slot/healthcare_schedule_time_slot.py",
    "apps/frappe/frappe/hooks.py",
    "apps/healthcare/healthcare/hooks.py",
    "apps/erpnext/erpnext/hooks.py",
})
_HASH = re.compile(r"^[0-9a-f]{64}$")


def qualify(evidence):
    """Match required source bytes; behavioral qualification remains unreviewed."""
    reasons = set()
    manifest_available = isinstance(SOURCE_MANIFEST, dict) and SOURCE_MANIFEST.get("kind") == "source-only"
    if not manifest_available:
        reasons.add("SOURCE_PIN_MANIFEST_UNAVAILABLE")
    if (
        not isinstance(evidence, dict)
        or set(evidence) - {"source_bytes", "inventories"}
        or not isinstance(evidence.get("source_bytes"), dict)
    ):
        reasons.add("EVIDENCE_MALFORMED")
        sources = None
    else:
        sources = evidence.get("source_bytes")
    pins = SOURCE_MANIFEST.get("files") if isinstance(SOURCE_MANIFEST, dict) else None
    source_matched = False
    if (
        not isinstance(sources, dict)
        or not isinstance(pins, dict)
        or not _REQUIRED_SOURCES
        or set(sources) != _REQUIRED_SOURCES
        or set(pins) != _REQUIRED_SOURCES
    ):
        reasons.add("SOURCE_INVENTORY_MISMATCH")
    elif any(
        not isinstance(entry, dict)
        or set(entry) != {"origin", "sha256"}
        or not isinstance(entry["origin"], str)
        or not entry["origin"]
        or not isinstance(entry["sha256"], str)
        or not _HASH.fullmatch(entry["sha256"])
        or not isinstance(sources[path], bytes)
        or hashlib.sha256(sources[path]).hexdigest() != entry["sha256"]
        for path, entry in pins.items()
    ):
        reasons.add("SOURCE_BYTES_MISMATCH")
    else:
        source_matched = manifest_available
    reasons.add("BEHAVIORAL_EXPECTATIONS_NOT_REVIEWED")
    return {
        "source_matched": source_matched,
        "qualified": False,
        "status": "source_matched" if source_matched else "not_ready",
        "reason_codes": sorted(reasons),
    }
