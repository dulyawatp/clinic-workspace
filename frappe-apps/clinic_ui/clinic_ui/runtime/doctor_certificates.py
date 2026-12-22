"""Permissioned, explicitly shared native certificate options."""

from clinic_ui.runtime import certificate_formats as formats


def _named_read_shares(doctype, actor):
    from frappe import share

    # get_shared includes public grants by default; require both predicates.
    return share.get_shared(
        doctype, user=actor, rights=["read"],
        filters=[["user", "=", actor], ["everyone", "=", 0]],
    )


def _has_exact_share(doctype, name, actor):
    from frappe import share

    # Compare native evidence exactly, independently of database collation.
    return any(
        row.get("share_doctype") == doctype and row.get("share_name") == name
        and row.get("user") == actor and row.get("read") == 1 and row.get("everyone") == 0
        for row in share.get_users(doctype, name)
    )


def list_formats(gateway, actor, page, query):
    f = gateway.frappe
    note_type, certificate, field = "Clinical Note Type", "Medical Certificate", "clinical_note_type"
    if not _has_exact_share(note_type, certificate, actor):
        raise f.PermissionError
    formats._require(gateway, note_type, "read", (field,))
    if gateway._clinical_master_readable(note_type, certificate).get(field) != certificate:
        raise f.PermissionError

    names = _named_read_shares(formats._DOCTYPE, actor)
    if not names:
        return [], False
    formats._require(gateway, formats._DOCTYPE, "read", formats._FIELDS)
    items = []
    skip = (page - 1) * formats._PAGE_SIZE
    needle = query.casefold()
    for name in sorted(set(names)):
        if not name.startswith(formats._PREFIX) or needle not in name.casefold():
            continue
        try:
            doc = gateway._clinical_master_readable(formats._DOCTYPE, name)
            item = formats._item(doc.as_dict())
            if item is None or not _has_exact_share(formats._DOCTYPE, name, actor):
                continue
        except (f.DoesNotExistError, f.PermissionError):
            continue
        if skip:
            skip -= 1
            continue
        if len(items) == formats._PAGE_SIZE:
            return items, True
        items.append(item)
    return items, False
