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


def verify_filename(settings, filename, *, site, company, owner, note, file_id, pdf):
    """Verify the exact filename and bytes with its retained key."""
    match = _FILENAME.fullmatch(filename) if isinstance(filename, str) else None
    if not match or match[1] != file_id:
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
