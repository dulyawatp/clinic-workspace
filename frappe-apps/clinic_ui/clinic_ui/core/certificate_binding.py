"""Filename authentication for internal certificate queue PDFs."""

import hmac
import json
import re
from collections.abc import Mapping


_ID = r"[0-9a-f]{32}"
_KEY_ID = r"[A-Za-z0-9_-]{1,24}"
_HEX_256 = r"[0-9a-f]{64}"
_FILENAME = re.compile(rf"cert-v1\.({_ID})\.({_KEY_ID})\.({_HEX_256})\.pdf")


def _key(settings, key_id):
    keys = settings.get("keys") if isinstance(settings, Mapping) else None
    if not isinstance(keys, Mapping) or not isinstance(key_id, str) or not re.fullmatch(_KEY_ID, key_id):
        raise ValueError("Invalid certificate signing settings")
    secret = keys.get(key_id)
    if not isinstance(secret, str) or not re.fullmatch(_HEX_256, secret):
        raise ValueError("Invalid certificate signing key")
    return bytes.fromhex(secret)


def validate_signing_settings(settings):
    """Require a valid active key and valid retained keys before serving a queue."""
    _key(settings, settings.get("active") if isinstance(settings, Mapping) else None)
    for key_id in settings["keys"]:
        _key(settings, key_id)


def _mac(key, key_id, *, site, company, owner, note, file_id, pdf):
    if not all(isinstance(value, str) for value in (site, company, owner)):
        raise ValueError("Invalid certificate scope")
    if not all(isinstance(value, str) and re.fullmatch(_ID, value) for value in (note, file_id)):
        raise ValueError("Invalid certificate identifier")
    if not isinstance(pdf, bytes):
        raise ValueError("Certificate PDF must be bytes")

    # JSON escapes embedded newlines; the first literal LF separates metadata from raw PDF bytes.
    metadata = json.dumps(
        ["clinic-ui-certificate-queue:v1", key_id, site, company, owner, note, file_id],
        ensure_ascii=False,
        separators=(",", ":"),
    )
    try:
        encoded = (metadata + "\n").encode("utf-8")
    except UnicodeEncodeError:
        raise ValueError("Invalid certificate scope") from None
    mac = hmac.new(key, encoded, digestmod="sha256")
    mac.update(pdf)
    return mac.hexdigest()


def signed_filename(settings, *, site, company, owner, note, file_id, pdf):
    """Sign with the active key in the clinic_ui_certificate_signing config value."""
    key_id = settings.get("active") if isinstance(settings, Mapping) else None
    tag = _mac(
        _key(settings, key_id), key_id,
        site=site, company=company, owner=owner, note=note, file_id=file_id, pdf=pdf,
    )
    return f"cert-v1.{file_id}.{key_id}.{tag}.pdf"


def _filename_match(filename, file_id):
    match = _FILENAME.fullmatch(filename) if isinstance(filename, str) else None
    return match if match and match[1] == file_id else None


def filename_key_id(filename, *, file_id):
    """Return the key ID from a structurally valid filename for the exact File."""
    match = _filename_match(filename, file_id)
    return match[2] if match is not None else None


def verify_filename(settings, filename, *, site, company, owner, note, file_id, pdf):
    """Verify the exact filename and bytes with its retained key."""
    match = _filename_match(filename, file_id)
    if match is None:
        return False
    _, key_id, tag = match.groups()
    try:
        expected = _mac(
            _key(settings, key_id), key_id,
            site=site, company=company, owner=owner, note=note, file_id=file_id, pdf=pdf,
        )
    except ValueError:
        return False
    return hmac.compare_digest(tag, expected)


_REVIEW_DOMAIN = "clinic-ui-certificate-review:v1"
_REVIEW_KEYS = (
    "actor", "site", "company", "appointment", "encounter", "patient", "practitioner",
    "format", "layoutModified", "encounterModified", "layout", "license", "opinion",
    "leaveFrom", "leaveTo", "number", "patientName", "doctorName", "issuedDate", "visitDate",
)


def _review_encoded(key_id, binding):
    if not isinstance(binding, Mapping) or set(binding) != set(_REVIEW_KEYS):
        raise ValueError("Invalid certificate review binding")
    if not isinstance(binding["layout"], Mapping):
        raise ValueError("Invalid certificate review binding")
    values = []
    for key in _REVIEW_KEYS:
        value = binding[key]
        if key == "layout":
            values.append(value)
        elif isinstance(value, str):
            values.append(value)
        else:
            raise ValueError("Invalid certificate review binding")
    try:
        metadata = json.dumps(
            [_REVIEW_DOMAIN, key_id, *values],
            ensure_ascii=False, separators=(",", ":"), sort_keys=True, allow_nan=False,
        )
        return metadata.encode("utf-8")
    except (TypeError, ValueError, UnicodeEncodeError, RecursionError):
        raise ValueError("Invalid certificate review binding") from None


def review_token(settings, *, binding):
    """Sign the exact reviewed selection and inputs with a separate domain."""
    key_id = settings.get("active") if isinstance(settings, Mapping) else None
    key = _key(settings, key_id)
    return hmac.new(key, _review_encoded(key_id, binding), digestmod="sha256").hexdigest()


def verify_review_token(settings, token, *, binding):
    """Constant-time verification of a 64 lowercase hex review token."""
    if not isinstance(token, str) or re.fullmatch(_HEX_256, token) is None:
        return False
    try:
        expected = review_token(settings, binding=binding)
    except (TypeError, ValueError):
        return False
    return hmac.compare_digest(token, expected)
