"""Approved native Clinical Note fields for applied certificate layouts."""


CLINICAL_NOTE = "Clinical Note"
NOTE_FIELD = "note"
PREFIX = "custom_clinic_certificate_"

CERTIFICATE_FIELDS = (
    {"fieldname": PREFIX + "number", "label": "Certificate number", "fieldtype": "Data"},
    {"fieldname": PREFIX + "license", "label": "Medical license number", "fieldtype": "Data"},
    {"fieldname": PREFIX + "opinion", "label": "Medical opinion", "fieldtype": "Small Text"},
    {"fieldname": PREFIX + "issued_on", "label": "Date issued", "fieldtype": "Date"},
    {"fieldname": PREFIX + "visit_on", "label": "Visit date", "fieldtype": "Date"},
    {"fieldname": PREFIX + "leave_from", "label": "Leave start date", "fieldtype": "Date"},
    {"fieldname": PREFIX + "leave_to", "label": "Leave end date", "fieldtype": "Date"},
)
FIELD_NAMES = tuple(field["fieldname"] for field in CERTIFICATE_FIELDS)
_FIELDS_BY_NAME = {field["fieldname"]: field for field in CERTIFICATE_FIELDS}


def field_definition(fieldname, permlevel):
    """Return the reviewed Custom Field definition for one approved fieldname."""
    field = _FIELDS_BY_NAME[fieldname]
    return {
        "dt": CLINICAL_NOTE,
        "fieldname": field["fieldname"],
        "label": field["label"],
        "fieldtype": field["fieldtype"],
        "options": "",
        "reqd": 0,
        "read_only": 1,
        "no_copy": 1,
        "permlevel": permlevel,
    }


def _value(record, key, default=None):
    if isinstance(record, dict):
        return record.get(key, default)
    getter = getattr(record, "get", None)
    if callable(getter):
        try:
            return getter(key, default)
        except TypeError:
            pass
    return getattr(record, key, default)


def _fresh_meta(frappe):
    getter = getattr(frappe, "get_attr", None)
    if getter is not None:
        return getter("frappe.model.meta.Meta")(CLINICAL_NOTE)
    return frappe.get_meta(CLINICAL_NOTE, cached=False)


def _flag_matches(value, expected):
    return type(value) in (int, bool) and value == expected


_ABSENT_FLAGS = (
    "hidden", "unique", "in_list_view", "in_standard_filter",
    "in_global_search", "in_preview", "search_index", "ignore_xss_filter",
    "allow_on_submit", "fetch_if_empty",
)


def _zero_or_none(value):
    return value is None or (type(value) in (int, bool) and value == 0)


def _is_unmasked(value):
    return _zero_or_none(value)


def _masked_names(meta):
    getter = getattr(meta, "get_masked_fields", None)
    if not callable(getter):
        return None, "Masked field metadata missing"
    try:
        masked = getter()
    except Exception:
        return None, "Masked field metadata unavailable"
    if not isinstance(masked, (list, tuple)):
        return None, "Masked field metadata invalid"
    names = set()
    for item in masked:
        name = item if isinstance(item, str) else _value(item, "fieldname")
        if not isinstance(name, str) or not name:
            return None, "Masked field metadata invalid"
        names.add(name)
    return names, None


def _note_scope(meta, masked):
    field = meta.get_field(NOTE_FIELD) if meta is not None else None
    if field is None:
        return None, "Clinical Note.note field missing"
    permlevel = _value(field, "permlevel")
    if type(permlevel) is not int or permlevel < 0:
        return None, "Clinical Note.note permission level invalid"
    if not _is_unmasked(_value(field, "mask", 0)) or NOTE_FIELD in masked:
        return None, "Clinical Note.note is masked"
    return permlevel, None


def _custom_row_matches(row, definition):
    if _value(row, "dt") != CLINICAL_NOTE:
        return False
    for key in ("fieldname", "label", "fieldtype"):
        if _value(row, key) != definition[key]:
            return False
    if _value(row, "options") not in (None, ""):
        return False
    for key in ("reqd", "read_only", "no_copy", "permlevel"):
        if not _flag_matches(_value(row, key), definition[key]):
            return False
    if _value(row, "default") not in (None, "") or _value(row, "fetch_from") not in (None, ""):
        return False
    if any(not _zero_or_none(_value(row, key, 0)) for key in _ABSENT_FLAGS):
        return False
    if not _is_unmasked(_value(row, "mask", 0)):
        return False
    return True


def _effective_matches(field, definition, permlevel, masked):
    if field is None or _value(field, "fieldname") != definition["fieldname"]:
        return False
    if (
        _value(field, "fieldtype") != definition["fieldtype"]
        or _value(field, "label") != definition["label"]
        or _value(field, "options") not in (None, "")
        or _value(field, "default") not in (None, "")
        or _value(field, "fetch_from") not in (None, "")
    ):
        return False
    if any(
        not _flag_matches(_value(field, key), definition[key])
        for key in ("reqd", "read_only", "no_copy")
    ):
        return False
    field_level = _value(field, "permlevel")
    if type(field_level) is not int or field_level != permlevel:
        return False
    if any(not _zero_or_none(_value(field, key, 0)) for key in _ABSENT_FLAGS):
        return False
    if (
        not _is_unmasked(_value(field, "mask", 0))
        or definition["fieldname"] in masked
    ):
        return False
    return True


def inspect_fields(frappe):
    """Classify approved fields against stored and effective native metadata."""
    def unavailable(reason):
        return {
            "note_permlevel": None,
            "missing": [],
            "matching": [],
            "incompatible": list(FIELD_NAMES),
            "reasons": {name: reason for name in FIELD_NAMES},
        }

    meta = _fresh_meta(frappe)
    masked, mask_problem = _masked_names(meta)
    if masked is None:
        return unavailable(mask_problem)
    permlevel, scope_problem = _note_scope(meta, masked)
    if scope_problem is not None:
        return unavailable(scope_problem)

    custom_rows = frappe.get_all(
        "Custom Field", filters={"dt": CLINICAL_NOTE}, fields=["*"],
    )
    system_rows = frappe.get_all(
        "DocField", filters={"parent": CLINICAL_NOTE}, fields=["*"],
    )
    property_rows = frappe.get_all(
        "Property Setter", filters={"doc_type": CLINICAL_NOTE}, fields=["*"],
    )
    property_names = {
        _value(row, "field_name") for row in property_rows
        if _value(row, "field_name") in _FIELDS_BY_NAME
    }
    custom_by_name = {}
    for row in custom_rows:
        name = _value(row, "fieldname")
        if name in _FIELDS_BY_NAME:
            custom_by_name.setdefault(name, []).append(row)
    system_by_name = {}
    for row in system_rows:
        name = _value(row, "fieldname")
        if name in _FIELDS_BY_NAME:
            system_by_name.setdefault(name, []).append(row)

    missing, matching, incompatible, reasons = [], [], [], {}
    for field in CERTIFICATE_FIELDS:
        name = field["fieldname"]
        definition = field_definition(name, permlevel)
        custom = custom_by_name.get(name, [])
        system = system_by_name.get(name, [])
        effective = meta.get_field(name)
        if not custom and not system and effective is None and name not in property_names:
            missing.append(name)
            continue
        if (
            system
            or name in property_names
            or len(custom) != 1
            or not _custom_row_matches(custom[0], definition)
            or not _effective_matches(effective, definition, permlevel, masked)
        ):
            incompatible.append(name)
            reasons[name] = "Existing metadata differs from the approved definition"
        else:
            matching.append(name)
    return {
        "note_permlevel": permlevel,
        "missing": missing,
        "matching": matching,
        "incompatible": incompatible,
        "reasons": reasons,
    }


def certificate_fields_ready(frappe):
    """True only when every approved field is exact in effective metadata."""
    try:
        report = inspect_fields(frappe)
    except Exception:
        return False
    return (
        report["note_permlevel"] is not None
        and not report["missing"]
        and not report["incompatible"]
        and report["matching"] == list(FIELD_NAMES)
    )
