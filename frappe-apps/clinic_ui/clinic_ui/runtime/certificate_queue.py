"""Permissioned, signed certificate artifacts for cashier reprints."""

import os
import re
import stat
from datetime import date as calendar_date, datetime, timedelta

from clinic_ui.core.certificate_binding import filename_key_id, validate_signing_settings, verify_filename
from clinic_ui.core.text import is_wire_safe_text
from clinic_ui.runtime import certificate_access as access, certificate_recipients

_FILE = "File"
_NOTE = "Clinical Note"
_ID = re.compile(r"[0-9a-f]{32}")
_QUERY = re.compile(r"[0-9A-Fa-f]{0,32}")
_DATE = re.compile(r"\d{4}-\d{2}-\d{2}", re.ASCII)
_TIMESTAMP = re.compile(r"\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}(?:\.\d{1,6})?", re.ASCII)
_FILE_FIELDS = (
    "is_private", "is_folder", "attached_to_doctype", "attached_to_name", "attached_to_field",
    "file_name", "file_url", "file_size",
)
_PAGE_SIZE = 20
_BATCH_SIZE = 50
_MAX_CANDIDATES = 500
_MAX_PDF_BYTES = 64 * 1024 * 1024


class QueueSearchTooBroad(Exception):
    """Request cannot be completed within the queue's verification budget."""


class QueueUnavailable(Exception):
    """Signing configuration or required key cannot support queue verification."""


class _SearchBudget:
    def __init__(self):
        self.candidates = _MAX_CANDIDATES
        self.pdf_bytes = _MAX_PDF_BYTES

    def take_candidates(self, count):
        if count > self.candidates:
            raise QueueSearchTooBroad("Certificate search too broad")
        self.candidates -= count

    def take_bytes(self, size):
        if size > self.pdf_bytes:
            raise QueueSearchTooBroad("Certificate search too broad")
        self.pdf_bytes -= size


def _is_id(value):
    return isinstance(value, str) and _ID.fullmatch(value) is not None


def _creation(value):
    if isinstance(value, str) and _TIMESTAMP.fullmatch(value):
        try:
            value = datetime.fromisoformat(value)
        except ValueError:
            return None
    return value if isinstance(value, datetime) and value.tzinfo is None else None


def _open_local(path, flags):
    return os.open(path, flags | os.O_NOFOLLOW | os.O_NONBLOCK)


def _read_local_bytes(doc, budget):
    size = doc.get("file_size")
    if type(size) is not int or size < len(b"%PDF-") or doc.is_remote_file:
        return None
    doc.validate_file_path()
    doc.validate_file_url()
    # Bound reads on the same descriptor used to inspect the regular file.
    # Unbuffered reads cannot pull extra bytes past the reserved length.
    with open(doc.get_full_path(), "rb", buffering=0, opener=_open_local) as handle:
        stored = os.fstat(handle.fileno())
        if not stat.S_ISREG(stored.st_mode) or stored.st_size != size:
            return None
        budget.take_bytes(size)
        pdf = handle.read(size)
        if len(pdf) == size and os.fstat(handle.fileno()).st_size == size:
            return pdf
    return None


def _read_pdf(gateway, actor, company, share, extra_checks, settings, budget, file_id, note, created):
    f = gateway.frappe
    try:
        doc = f.get_doc(_FILE, file_id)
        filename, owner = doc.get("file_name"), doc.get("owner")
        key_id = filename_key_id(filename, file_id=file_id)
        if (
            doc.get("doctype") != _FILE or doc.get("name") != file_id or not is_wire_safe_text(owner)
            or doc.get("is_private") != 1 or doc.get("is_folder") != 0
            or doc.get("attached_to_doctype") != _NOTE or doc.get("attached_to_name") != note
            or doc.get("attached_to_field") not in (None, "") or _creation(doc.get("creation")) != created
            or key_id is None
            or doc.get("file_url") != f"/private/files/{filename}" or doc.get("content")
            or f.has_permission(_FILE, ptype="read", doc=doc, user=actor) is not True
            or not access._share_name(share, _FILE, file_id, actor, extra_checks)
        ):
            return None
        count = f.db.count(_FILE, {"file_url": doc.get("file_url")})
        if type(count) is not int or count != 1:
            return None
        pdf = _read_local_bytes(doc, budget)
        if not isinstance(pdf, bytes) or not pdf.startswith(b"%PDF-") or len(pdf) != doc.get("file_size"):
            return None
        if key_id not in settings["keys"]:
            raise QueueUnavailable("Certificate queue unavailable")
        if verify_filename(
            settings, filename, site=gateway.site, company=company, owner=owner, note=note, file_id=file_id, pdf=pdf,
        ):
            return pdf
    except (f.DoesNotExistError, f.PermissionError, OSError, access.UnverifiedAccess, access.OperationConflict):
        pass
    return None


def _verified_files(gateway, actor, company, settings, budget, *, query="", refs=(), day=None, excluded=()):
    from frappe import share

    f = gateway.frappe
    if not gateway._fields_readable(f.get_meta(_FILE), _FILE_FIELDS):
        raise access.UnverifiedAccess
    extra_checks = {
        field.fieldname for field in f.get_meta("DocShare").fields if field.fieldtype == "Check"
    }.difference(access._READ_ONLY, {"notify_by_email"})
    filters = [["is_private", "=", 1], ["is_folder", "=", 0], ["attached_to_doctype", "=", _NOTE],
               ["file_name", "like", "cert-v1.%"]]
    if refs:
        filters.append(["attached_to_name", "in", list(refs)])
    elif query:
        filters.append(["attached_to_name", "like", f"%{query}%"])
    if day is not None:
        filters.append(["creation", ">=", f"{day} 00:00:00"])
        if day != calendar_date.max:
            filters.append(["creation", "<", f"{day + timedelta(days=1)} 00:00:00"])
    if excluded:
        filters.append(["name", "not in", sorted(excluded)])
    seen = set()
    start = 0
    while True:
        # One extra metadata row distinguishes true exhaustion from end of scan.
        limit = min(_BATCH_SIZE, budget.candidates + 1)
        rows = f.get_list(
            _FILE, fields=["name", "attached_to_name", "creation"], filters=filters,
            order_by="creation desc, name desc", limit_start=start, limit_page_length=limit,
        )
        if not isinstance(rows, list) or len(rows) > limit:
            raise access.UnverifiedAccess
        budget.take_candidates(len(rows))
        batch = {}
        for row in rows:
            file_id, note = row.get("name"), row.get("attached_to_name")
            created = _creation(row.get("creation"))
            if not _is_id(file_id) or not _is_id(note) or created is None:
                continue
            if file_id in seen:
                raise access.UnverifiedAccess
            seen.add(file_id)
            if (
                file_id not in excluded and (day is None or created.date() == day)
                and (note in refs if refs else query in note)
            ):
                batch[file_id] = (note, created)
        if batch:
            named = share.get_shared(
                _FILE, user=actor, rights=["read"], limit=len(batch) + 1,
                filters=[["user", "=", actor], ["everyone", "=", 0], ["share_name", "in", list(batch)]],
            )
            if not isinstance(named, list) or len(named) > len(batch) or any(name not in batch for name in named):
                raise access.UnverifiedAccess
            # Native share lookup does not preserve the File query order.
            named = set(named)
            for file_id, (note, created) in batch.items():
                if file_id not in named:
                    continue
                pdf = _read_pdf(gateway, actor, company, share, extra_checks, settings, budget, file_id, note, created)
                if pdf is not None:
                    yield note, created, file_id, pdf
        if len(rows) < limit:
            return
        start += len(rows)


def _signing_settings(gateway):
    try:
        settings = gateway.setting("clinic_ui_certificate_signing")
        validate_signing_settings(settings)
        return settings
    except Exception:
        raise QueueUnavailable("Certificate queue unavailable") from None


def list_queue(gateway, actor, page, query, date):
    try:
        if (
            type(page) is not int or page < 1 or not isinstance(query, str) or not _QUERY.fullmatch(query)
            or not isinstance(date, str) or (date and not _DATE.fullmatch(date))
        ):
            raise access.UnverifiedAccess
        day = calendar_date.fromisoformat(date) if date else None
        company = certificate_recipients.authorize_reprint_actor(gateway, actor)
        settings, budget = _signing_settings(gateway), _SearchBudget()
        start = (page - 1) * _PAGE_SIZE
        seen, shown, items = set(), {}, []
        has_next = False
        for note, created, file_id, _ in _verified_files(
            gateway, actor, company, settings, budget, query=query.lower(), day=day,
        ):
            if note in seen:
                raise access.UnverifiedAccess
            seen.add(note)
            if len(seen) <= start:
                continue
            if len(items) == _PAGE_SIZE:
                has_next = True
                break
            shown[note] = file_id
            items.append({"certificate": note, "releasedAt": created.isoformat(sep=" ", timespec="seconds")})
        # Reprints resolve without a date filter. Probe only other files that
        # could make the displayed references ambiguous; skip their known files.
        if shown and next(_verified_files(
            gateway, actor, company, settings, budget, refs=tuple(shown), excluded=frozenset(shown.values()),
        ), None) is not None:
            raise access.UnverifiedAccess
        return {"page": page, "items": items, "hasNext": has_next}
    except (QueueSearchTooBroad, QueueUnavailable):
        raise
    except Exception:
        raise access.UnverifiedAccess("Certificate queue unavailable") from None


def open_pdf(gateway, actor, certificate):
    try:
        if not _is_id(certificate):
            raise access.UnverifiedAccess
        company = certificate_recipients.authorize_reprint_actor(gateway, actor)
        settings, budget = _signing_settings(gateway), _SearchBudget()
        result = None
        for _, _, file_id, pdf in _verified_files(gateway, actor, company, settings, budget, refs=(certificate,)):
            if result is not None:
                raise access.UnverifiedAccess
            result = (file_id, pdf)
        if result is None:
            raise access.UnverifiedAccess
        return result
    except (QueueSearchTooBroad, QueueUnavailable):
        raise
    except Exception:
        raise access.UnverifiedAccess("Certificate reprint unavailable") from None
