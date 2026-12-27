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


_EMPTY_TEXT_FIELDS = ("options", "default", "fetch_from", "mandatory_depends_on")
_EXPOSURE_FLAGS = ("hidden", "print_hide", "report_hide")
_ABSENT_FLAGS = (
    "hidden", "unique", "in_list_view", "in_standard_filter",
    "in_global_search", "in_preview", "search_index", "ignore_xss_filter",
    "allow_on_submit", "fetch_if_empty", "print_hide", "report_hide",
    "is_virtual", "mask",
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
    if any(not _zero_or_none(_value(field, key, 0)) for key in _EXPOSURE_FLAGS):
        return None, "Clinical Note.note visibility is restricted"
    return permlevel, None


def _referenced_names(value):
    if value in (None, ""):
        return set()
    if isinstance(value, str):
        parts = value.replace("\n", ",").split(",")
    elif isinstance(value, (list, tuple, set)):
        parts = value
    else:
        return None
    names = set()
    for part in parts:
        if not isinstance(part, str):
            return None
        name = part.strip()
        if name:
            names.add(name)
    return names


def _exposure_problem(meta):
    for attr in ("title_field", "search_fields"):
        names = _referenced_names(_value(meta, attr))
        if names is None:
            return f"Clinical Note.{attr} configuration invalid"
        if names.intersection(_FIELDS_BY_NAME):
            return f"Clinical Note.{attr} references certificate fields"
    return None


def _table_columns(frappe):
    db = getattr(frappe, "db", None)
    describe = getattr(db, "describe", None)
    if not callable(describe):
        return None, "Clinical Note table columns unavailable"
    try:
        rows = describe(CLINICAL_NOTE)
    except Exception:
        return None, "Clinical Note table columns unavailable"
    if not isinstance(rows, (list, tuple)):
        return None, "Clinical Note table columns invalid"
    names = set()
    for row in rows:
        if isinstance(row, str) and row:
            names.add(row)
        elif (
            isinstance(row, (list, tuple)) and row
            and isinstance(row[0], str) and row[0]
        ):
            names.add(row[0])
        else:
            return None, "Clinical Note table columns invalid"
    return names, None


def _common_matches(record, definition):
    if (
        _value(record, "fieldname") != definition["fieldname"]
        or _value(record, "label") != definition["label"]
        or _value(record, "fieldtype") != definition["fieldtype"]
    ):
        return False
    if any(_value(record, key) not in (None, "") for key in _EMPTY_TEXT_FIELDS):
        return False
    if any(
        not _flag_matches(_value(record, key), definition[key])
        for key in ("reqd", "read_only", "no_copy")
    ):
        return False
    level = _value(record, "permlevel")
    if type(level) is not int or level != definition["permlevel"]:
        return False
    if any(not _zero_or_none(_value(record, key, 0)) for key in _ABSENT_FLAGS):
        return False
    return True


def _custom_row_matches(row, definition):
    return (
        _value(row, "dt") == CLINICAL_NOTE
        and _common_matches(row, definition)
    )


def _effective_matches(field, definition, masked):
    return (
        field is not None
        and _common_matches(field, definition)
        and definition["fieldname"] not in masked
    )


def inspect_fields(frappe):
    """Classify approved fields against stored, effective and physical metadata."""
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
    exposure_problem = _exposure_problem(meta)
    if exposure_problem is not None:
        return unavailable(exposure_problem)
    columns, column_problem = _table_columns(frappe)
    if columns is None:
        return unavailable(column_problem)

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
        has_column = name in columns
        if not custom and not system and effective is None and name not in property_names:
            if has_column:
                incompatible.append(name)
                reasons[name] = "Physical column exists without approved metadata"
            else:
                missing.append(name)
            continue
        metadata_matches = (
            not system
            and name not in property_names
            and len(custom) == 1
            and _custom_row_matches(custom[0], definition)
            and _effective_matches(effective, definition, masked)
        )
        if metadata_matches and has_column:
            matching.append(name)
        else:
            incompatible.append(name)
            reasons[name] = (
                "Physical column missing for stored metadata"
                if metadata_matches
                else "Existing metadata differs from the approved definition"
            )
    return {
        "note_permlevel": permlevel,
        "missing": missing,
        "matching": matching,
        "incompatible": incompatible,
        "reasons": reasons,
    }


def certificate_fields_ready(frappe):
    """True only when every approved field matches effective and physical metadata."""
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
