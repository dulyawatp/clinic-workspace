"""Focused offline tests for the native Clinical Note certificate fields."""

import copy
import importlib.util
from pathlib import Path
import sys
from types import SimpleNamespace
import unittest


APP = Path(__file__).resolve().parents[2] / "frappe-apps/clinic_ui"
SCRIPT = Path(__file__).with_name("provision_certificate_fields.py")
RUNTIME = APP / "clinic_ui/runtime/certificate_fields.py"
if str(APP) not in sys.path:
    sys.path.insert(0, str(APP))

SITE = "clinic.example"
SPECS = (
    ("custom_clinic_certificate_number", "Data", "Certificate number"),
    ("custom_clinic_certificate_license", "Data", "Medical license number"),
    ("custom_clinic_certificate_opinion", "Small Text", "Medical opinion"),
    ("custom_clinic_certificate_issued_on", "Date", "Date issued"),
    ("custom_clinic_certificate_visit_on", "Date", "Visit date"),
    ("custom_clinic_certificate_leave_from", "Date", "Leave start date"),
    ("custom_clinic_certificate_leave_to", "Date", "Leave end date"),
)
FIELD_NAMES = tuple(spec[0] for spec in SPECS)
PERMISSION_TABLES = ("DocPerm", "Custom DocPerm", "Role", "Has Role", "Property Setter")
DOC_RIGHTS = (
    "read", "write", "create", "delete", "print", "email", "report", "export",
    "share", "import", "select", "cancel", "amend", "mask",
)
CUSTOM_FIELD_CHECK_FLAGS = (
    "reqd", "read_only", "no_copy", "hidden", "unique", "in_list_view",
    "in_standard_filter", "in_global_search", "in_preview", "search_index",
    "ignore_xss_filter", "allow_on_submit", "fetch_if_empty", "print_hide",
    "report_hide", "is_virtual", "mask",
)
MANAGER = "manager@example.test"
DOCTOR = "doctor@example.test"
CASHIER = "cashier@example.test"


class Field(dict):
    def __getattr__(self, name):
        try:
            return self[name]
        except KeyError as exc:
            raise AttributeError(name) from exc

    def __setattr__(self, name, value):
        self[name] = value


class Meta:
    def __init__(self, fields, permissions, masked_extra=(),
                 title_field=None, search_fields=None):
        self.name = "Clinical Note"
        self.istable = 0
        self.title_field = title_field
        self.search_fields = search_fields
        self.fields = [Field(field) for field in fields]
        self.permissions = [dict(row) for row in permissions]
        self.masked_extra = tuple(masked_extra)

    def get_field(self, fieldname):
        return next((f for f in self.fields if f.get("fieldname") == fieldname), None)

    def has_field(self, fieldname):
        return self.get_field(fieldname) is not None

    def get_masked_fields(self, parenttype=None, user=None):
        return [
            field for field in self.fields
            if field.get("mask") or field.get("fieldname") in self.masked_extra
        ]


def doc_field(fieldname, label, fieldtype, options=""):
    row = {
        "parent": "Clinical Note", "fieldname": fieldname, "label": label,
        "fieldtype": fieldtype, "options": options,
        "default": "", "fetch_from": "", "mandatory_depends_on": None,
        "permlevel": 0,
    }
    row.update({flag: 0 for flag in CUSTOM_FIELD_CHECK_FLAGS})
    return row


def system_fields():
    return [
        doc_field("patient", "Patient", "Link", "Patient"),
        doc_field("practitioner", "Practitioner", "Link", "Healthcare Practitioner"),
        doc_field("note", "Note", "Text Editor"),
        doc_field("reference_doc", "Reference Doc", "Link", "DocType"),
        doc_field("reference_name", "Reference Name", "Dynamic Link", "reference_doc"),
    ]


def note_row(fake):
    return next(
        row for row in fake.rows["DocField"]
        if row.get("fieldname") == "note"
    )


def baseline_permissions():
    base = {right: 0 for right in DOC_RIGHTS}
    base.update({"if_owner": 0, "permlevel": 0})
    manager_rights = {"read", "write", "create", "print", "report", "share"}
    physician_rights = {"read", "write", "create"}
    return [
        {**base, "parent": "Clinical Note", "role": "System Manager",
         **{right: int(right in manager_rights) for right in DOC_RIGHTS}},
        {**base, "parent": "Clinical Note", "role": "Physician",
         **{right: int(right in physician_rights) for right in DOC_RIGHTS}},
    ]


class FakeFrappe:
    """Database + effective metadata boundary with native Custom Field helper."""

    def __init__(self):
        self.rows = {
            "Custom Field": [],
            "DocField": system_fields(),
            "DocPerm": baseline_permissions(),
            "Custom DocPerm": [],
            "Property Setter": [],
            "Role": [{"name": role} for role in ("System Manager", "Physician", "Clinic Cashier")],
            "Has Role": [
                {"parent": MANAGER, "parenttype": "User", "parentfield": "roles", "role": "System Manager"},
                {"parent": DOCTOR, "parenttype": "User", "parentfield": "roles", "role": "Physician"},
                {"parent": CASHIER, "parenttype": "User", "parentfield": "roles", "role": "Clinic Cashier"},
            ],
            "Clinical Note": [],
        }
        self.committed = copy.deepcopy(self.rows)
        self.local = SimpleNamespace(site=SITE)
        self.session = SimpleNamespace(user="admin@example.test")
        self.flags = SimpleNamespace(in_setup_wizard=False, in_create_custom_fields=False)
        self.after_commit = []
        self.db = SimpleNamespace(
            after_commit=SimpleNamespace(add=self.after_commit.append),
            commit=self.commit, rollback=self.rollback, describe=self.describe,
        )
        self.cache = None
        self.effective_overrides = {}
        self.masked_extra = ()
        self.title_field = None
        self.search_fields = None
        self.table_columns = [row["fieldname"] for row in self.rows["DocField"]]
        self.skip_columns = False
        self.describe_error = None
        self.can_create_custom_field = True
        self.permission_checks = []
        self.events = []
        self.create_calls = []
        self.schema_updates = []
        self.observed_create_flags = []
        self.describe_calls = 0

    def describe(self, doctype):
        assert doctype == "Clinical Note"
        self.describe_calls += 1
        if self.describe_error is not None:
            raise self.describe_error
        return [
            (name, "text", "YES", "", None, "")
            for name in self.table_columns
        ]

    def get_all(self, doctype, filters=None, fields=None, **kwargs):
        assert doctype in self.rows, f"Unexpected query: {doctype}"
        filters = filters or {}
        rows = [
            copy.deepcopy(row) for row in self.rows[doctype]
            if all(row.get(key) == value for key, value in filters.items())
        ]
        if fields and fields != ["*"]:
            rows = [{key: row.get(key) for key in fields} for row in rows]
        return rows

    def get_meta(self, doctype, cached=True, **kwargs):
        assert doctype == "Clinical Note"
        if not cached:
            return self._build_meta()
        if self.cache is None:
            self.cache = self._build_meta()
        return self.cache

    def get_attr(self, path):
        if path == "frappe.model.meta.Meta":
            return lambda doctype: self.get_meta(doctype, cached=False)
        if path == "frappe.custom.doctype.custom_field.custom_field.create_custom_fields":
            return self.create_custom_fields
        raise AssertionError(f"Unexpected attribute: {path}")

    def _effective_field(self, row):
        field = {
            "fieldname": row.get("fieldname"),
            "label": row.get("label"),
            "fieldtype": row.get("fieldtype"),
            "options": row.get("options", ""),
            "default": row.get("default", ""),
            "fetch_from": row.get("fetch_from", ""),
            "mandatory_depends_on": row.get("mandatory_depends_on"),
            "permlevel": row.get("permlevel", 0),
        }
        for key in CUSTOM_FIELD_CHECK_FLAGS:
            field[key] = row.get(key, 0)
        return field

    def _build_meta(self):
        fields = [
            self._effective_field(row)
            for row in self.rows["DocField"] if row.get("parent") == "Clinical Note"
        ] + [
            self._effective_field(row)
            for row in self.rows["Custom Field"] if row.get("dt") == "Clinical Note"
        ]
        for field in fields:
            field.update(self.effective_overrides.get(field["fieldname"], {}))
        custom = [r for r in self.rows["Custom DocPerm"] if r.get("parent") == "Clinical Note"]
        permissions = custom or [r for r in self.rows["DocPerm"] if r.get("parent") == "Clinical Note"]
        return Meta(
            fields, permissions, self.masked_extra,
            self.title_field, self.search_fields,
        )

    def create_custom_fields(self, custom_fields, ignore_validate=False, update=False):
        self.create_calls.append({
            "custom_fields": copy.deepcopy(custom_fields),
            "ignore_validate": ignore_validate,
            "update": update,
        })
        self.events.append("create_custom_fields")
        previous = self.flags.in_create_custom_fields
        self.flags.in_create_custom_fields = True
        try:
            for doctype, definitions in custom_fields.items():
                assert doctype == "Clinical Note" and isinstance(definitions, list)
                for definition in definitions:
                    assert definition.get("dt", doctype) == doctype
                    self.observed_create_flags.append(self.flags.in_create_custom_fields)
                    existing = [
                        row for row in self.rows["Custom Field"]
                        if row.get("dt") == doctype
                        and row.get("fieldname") == definition.get("fieldname")
                    ]
                    if existing:
                        continue
                    row = {
                        "dt": doctype,
                        "name": f"{doctype}-{definition['fieldname']}",
                        "doctype": "Custom Field",
                        "fieldname": definition["fieldname"],
                        "label": definition["label"],
                        "fieldtype": definition["fieldtype"],
                        "options": definition.get("options", ""),
                        "default": definition.get("default", ""),
                        "fetch_from": definition.get("fetch_from", ""),
                        "mandatory_depends_on": definition.get("mandatory_depends_on"),
                        "permlevel": definition.get("permlevel", 0),
                    }
                    for key in CUSTOM_FIELD_CHECK_FLAGS:
                        row[key] = definition.get(key, 0)
                    self.rows["Custom Field"].append(row)
                    self.schema_updates.append((doctype, definition["fieldname"]))
                    if not self.skip_columns:
                        self.table_columns.append(definition["fieldname"])
                self.cache = None
        finally:
            self.flags.in_create_custom_fields = previous

    def has_permission(self, doctype, ptype, **kwargs):
        self.permission_checks.append((doctype, ptype))
        if (doctype, ptype) == ("Custom Field", "create"):
            return self.can_create_custom_field
        return False

    def clear_cache(self, doctype=None, **kwargs):
        self.events.append(("clear_cache", doctype))
        if doctype in (None, "Clinical Note"):
            self.cache = None

    def commit(self):
        self.committed = copy.deepcopy(self.rows)
        callbacks, self.after_commit = self.after_commit, []
        for callback in callbacks:
            callback()

    def rollback(self):
        self.events.append("rollback")
        self.rows = copy.deepcopy(self.committed)
        self.after_commit.clear()

    def matching_row(self, fieldname):
        spec = next(spec for spec in SPECS if spec[0] == fieldname)
        row = {
            "name": f"Clinical Note-{fieldname}", "dt": "Clinical Note",
            "doctype": "Custom Field",
            "fieldname": fieldname, "label": spec[2], "fieldtype": spec[1],
            "options": "", "default": "", "fetch_from": "",
            "mandatory_depends_on": None, "permlevel": 0,
        }
        for flag in CUSTOM_FIELD_CHECK_FLAGS:
            row[flag] = 0
        row.update({"read_only": 1, "no_copy": 1})
        return row

    def add_custom_row(self, row):
        self.rows["Custom Field"].append(row)
        if row["fieldname"] not in self.table_columns:
            self.table_columns.append(row["fieldname"])

    def add_matching(self, *fieldnames):
        for fieldname in fieldnames:
            self.add_custom_row(self.matching_row(fieldname))


def document_rights(fake, user):
    roles = {
        row["role"] for row in fake.rows["Has Role"]
        if row.get("parent") == user and row.get("parenttype") == "User"
        and row.get("parentfield") == "roles"
    }
    custom = [r for r in fake.rows["Custom DocPerm"] if r.get("parent") == "Clinical Note"]
    rows = custom or [r for r in fake.rows["DocPerm"] if r.get("parent") == "Clinical Note"]
    rights = set()
    for row in rows:
        if row.get("role") in roles and row.get("permlevel") == 0 and not row.get("if_owner"):
            rights.update(right for right in DOC_RIGHTS if row.get(right))
    return rights


def field_readable(fake, user, fieldname):
    if "read" not in document_rights(fake, user):
        return False
    field = fake.get_meta("Clinical Note", cached=False).get_field(fieldname)
    if field is None or field.get("permlevel") != 0:
        return False
    if field.get("mask") and "mask" not in document_rights(fake, user):
        return False
    return True


class ProvisionTests(unittest.TestCase):
    def setUp(self):
        self.assertTrue(SCRIPT.is_file(), "Certificate fields provisioner missing")
        self.assertTrue(RUNTIME.is_file(), "Runtime certificate field metadata missing")
        spec = importlib.util.spec_from_file_location("provision_certificate_fields", SCRIPT)
        self.provision = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.provision)
        spec = importlib.util.spec_from_file_location(
            "test_certificate_fields_runtime", RUNTIME,
        )
        self.fields = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.fields)
        self.assertTrue(hasattr(self.fields, "certificate_fields_ready"))

    def test_missing_then_repeat(self):
        fake = FakeFrappe()
        before = copy.deepcopy(fake.rows)
        initial = self.provision.reconcile(fake)
        self.assertEqual(initial["status"], "pending")
        self.assertEqual(initial["missing"], list(FIELD_NAMES))
        self.assertEqual(initial["matching"], [])
        self.assertEqual(initial["incompatible"], [])
        self.assertEqual(initial["created"], [])
        self.assertEqual(fake.rows, before)
        self.assertEqual(fake.create_calls, [])
        self.assertFalse(self.fields.certificate_fields_ready(fake))

        applied = self.provision.reconcile(fake, apply=True)
        self.assertEqual(applied["status"], "ready")
        self.assertEqual(applied["missing"], [])
        self.assertEqual(applied["matching"], list(FIELD_NAMES))
        self.assertEqual(applied["incompatible"], [])
        self.assertEqual(applied["created"], list(FIELD_NAMES))
        self.assertEqual(len(fake.create_calls), 1)
        call = fake.create_calls[0]
        self.assertIs(call["ignore_validate"], False)
        self.assertIs(call["update"], False)
        self.assertEqual(list(call["custom_fields"]), ["Clinical Note"])
        definitions = call["custom_fields"]["Clinical Note"]
        self.assertEqual([df["fieldname"] for df in definitions], list(FIELD_NAMES))
        for df, (name, fieldtype, label) in zip(definitions, SPECS, strict=True):
            self.assertEqual(df, {
                "dt": "Clinical Note", "fieldname": name, "label": label,
                "fieldtype": fieldtype, "options": "", "reqd": 0,
                "read_only": 1, "no_copy": 1, "permlevel": 0,
            })
        self.assertEqual(
            [row["name"] for row in fake.rows["Custom Field"]],
            [f"Clinical Note-{name}" for name in FIELD_NAMES],
        )
        for row in fake.rows["Custom Field"]:
            for flag in CUSTOM_FIELD_CHECK_FLAGS:
                expected = 1 if flag in {"read_only", "no_copy"} else 0
                self.assertEqual(row[flag], expected, f"{row['fieldname']} {flag}")
            self.assertIn(row.get("default"), (None, ""))
            self.assertIn(row.get("fetch_from"), (None, ""))
            self.assertIsNone(row.get("mandatory_depends_on"))
        self.assertEqual(
            fake.schema_updates, [("Clinical Note", name) for name in FIELD_NAMES],
        )
        self.assertEqual(fake.observed_create_flags, [True] * len(FIELD_NAMES))
        self.assertFalse(fake.flags.in_create_custom_fields)
        self.assertTrue(self.fields.certificate_fields_ready(fake))

        ready_rows = copy.deepcopy(fake.rows)
        second = self.provision.reconcile(fake, apply=True)
        self.assertEqual(second["created"], [])
        self.assertEqual(second["matching"], list(FIELD_NAMES))
        self.assertEqual(second["status"], "ready")
        self.assertEqual(len(fake.create_calls), 1)
        self.assertEqual(fake.rows, ready_rows)

        fake.effective_overrides[FIELD_NAMES[0]] = {"fieldtype": "Int"}
        self.assertEqual(len(fake.rows["Custom Field"]), len(FIELD_NAMES))
        self.assertFalse(self.fields.certificate_fields_ready(fake))
        check = self.provision.reconcile(fake)
        self.assertEqual(check["incompatible"], [FIELD_NAMES[0]])
        self.assertEqual(check["created"], [])
        self.assertEqual(fake.rows, ready_rows)
        self.assertEqual(len(fake.create_calls), 1)

    def test_conflict_before_first_insert(self):
        def custom_conflict(fake):
            fake.add_custom_row(fake.matching_row(FIELD_NAMES[0]))
            row = fake.matching_row(FIELD_NAMES[-1])
            row["read_only"] = 0
            fake.add_custom_row(row)
            return [FIELD_NAMES[-1]]

        def system_collision(fake):
            row = fake.matching_row(FIELD_NAMES[3])
            system_row = doc_field(row["fieldname"], row["label"], "Date")
            fake.rows["DocField"].append(system_row)
            return [FIELD_NAMES[3]]

        def duplicate_custom(fake):
            fake.add_custom_row(fake.matching_row(FIELD_NAMES[-1]))
            fake.add_custom_row(fake.matching_row(FIELD_NAMES[-1]))
            return [FIELD_NAMES[-1]]

        def stored_mandatory(fake):
            row = fake.matching_row(FIELD_NAMES[1])
            row["mandatory_depends_on"] = "eval:doc.patient"
            fake.add_custom_row(row)
            return [FIELD_NAMES[1]]

        def stored_virtual(fake):
            row = fake.matching_row(FIELD_NAMES[2])
            row["is_virtual"] = 1
            fake.add_custom_row(row)
            return [FIELD_NAMES[2]]

        def stored_print_hide(fake):
            row = fake.matching_row(FIELD_NAMES[3])
            row["print_hide"] = 1
            fake.add_custom_row(row)
            return [FIELD_NAMES[3]]

        def stored_report_hide(fake):
            row = fake.matching_row(FIELD_NAMES[4])
            row["report_hide"] = 1
            fake.add_custom_row(row)
            return [FIELD_NAMES[4]]

        def effective_drift(fake):
            fake.add_matching(*FIELD_NAMES)
            fake.effective_overrides[FIELD_NAMES[4]] = {"permlevel": 1}
            return [FIELD_NAMES[4]]

        def effective_mandatory(fake):
            fake.add_matching(*FIELD_NAMES)
            fake.effective_overrides[FIELD_NAMES[1]] = {
                "mandatory_depends_on": "eval:doc.patient",
            }
            return [FIELD_NAMES[1]]

        def effective_virtual(fake):
            fake.add_matching(*FIELD_NAMES)
            fake.effective_overrides[FIELD_NAMES[2]] = {"is_virtual": 1}
            return [FIELD_NAMES[2]]

        def effective_print_hide(fake):
            fake.add_matching(*FIELD_NAMES)
            fake.effective_overrides[FIELD_NAMES[6]] = {"print_hide": 1}
            return [FIELD_NAMES[6]]

        def field_mask(fake):
            fake.add_matching(*FIELD_NAMES)
            fake.effective_overrides[FIELD_NAMES[5]] = {"mask": 1}
            return [FIELD_NAMES[5]]

        def note_mask(fake):
            fake.masked_extra = ("note",)
            return list(FIELD_NAMES)

        def note_print_hide(fake):
            note_row(fake)["print_hide"] = 1
            return list(FIELD_NAMES)

        def note_report_hide(fake):
            note_row(fake)["report_hide"] = 1
            return list(FIELD_NAMES)

        def note_hidden(fake):
            note_row(fake)["hidden"] = 1
            return list(FIELD_NAMES)

        def title_field(fake):
            fake.title_field = FIELD_NAMES[0]
            return list(FIELD_NAMES)

        def search_fields(fake):
            fake.search_fields = f"patient\n{FIELD_NAMES[2]}"
            return list(FIELD_NAMES)

        def property_setter(fake):
            fake.add_custom_row(fake.matching_row(FIELD_NAMES[0]))
            fake.rows["Property Setter"].append({
                "doc_type": "Clinical Note", "field_name": FIELD_NAMES[-1],
                "property": "read_only", "value": "0",
            })
            return [FIELD_NAMES[-1]]

        for label, configure in (
            ("custom conflict", custom_conflict),
            ("system collision", system_collision),
            ("duplicate custom", duplicate_custom),
            ("stored mandatory depends on", stored_mandatory),
            ("stored virtual field", stored_virtual),
            ("stored print hide", stored_print_hide),
            ("stored report hide", stored_report_hide),
            ("effective drift", effective_drift),
            ("effective mandatory depends on", effective_mandatory),
            ("effective virtual field", effective_virtual),
            ("effective print hide", effective_print_hide),
            ("field mask", field_mask),
            ("note mask", note_mask),
            ("note print hide", note_print_hide),
            ("note report hide", note_report_hide),
            ("note hidden", note_hidden),
            ("doctype title field", title_field),
            ("doctype search fields", search_fields),
            ("property setter", property_setter),
        ):
            with self.subTest(label=label):
                fake = FakeFrappe()
                incompatible = configure(fake)
                before = copy.deepcopy(fake.rows)
                report = self.provision.reconcile(fake)
                self.assertEqual(report["incompatible"], incompatible)
                self.assertEqual(report["created"], [])
                self.assertEqual(fake.rows, before)
                self.assertEqual(fake.create_calls, [])
                self.assertFalse(self.fields.certificate_fields_ready(fake))
                with self.assertRaises(ValueError):
                    self.provision.reconcile(fake, apply=True)
                self.assertEqual(fake.rows, before)
                self.assertEqual(fake.create_calls, [])

    def test_partial_ddl_is_not_ready(self):
        fake = FakeFrappe()
        fake.add_matching(*FIELD_NAMES)
        fake.table_columns.remove(FIELD_NAMES[3])
        before = copy.deepcopy(fake.rows)
        columns_before = list(fake.table_columns)
        report = self.provision.reconcile(fake)
        self.assertEqual(report["incompatible"], [FIELD_NAMES[3]])
        self.assertEqual(
            report["matching"],
            [name for name in FIELD_NAMES if name != FIELD_NAMES[3]],
        )
        self.assertEqual(report["created"], [])
        self.assertFalse(self.fields.certificate_fields_ready(fake))
        self.assertEqual(fake.rows, before)
        self.assertEqual(fake.table_columns, columns_before)
        with self.assertRaises(ValueError):
            self.provision.reconcile(fake, apply=True)
        self.assertEqual(fake.table_columns, columns_before)
        self.assertEqual(fake.create_calls, [])

        fake = FakeFrappe()
        fake.table_columns.append(FIELD_NAMES[5])
        report = self.provision.reconcile(fake)
        self.assertEqual(report["incompatible"], [FIELD_NAMES[5]])
        self.assertEqual(
            report["missing"],
            [name for name in FIELD_NAMES if name != FIELD_NAMES[5]],
        )
        self.assertFalse(self.fields.certificate_fields_ready(fake))
        with self.assertRaises(ValueError):
            self.provision.reconcile(fake, apply=True)
        self.assertEqual(fake.create_calls, [])

        fake = FakeFrappe()
        fake.skip_columns = True
        with self.assertRaises(self.provision.VerificationError):
            self.provision.reconcile(fake, apply=True)
        self.assertEqual(len(fake.create_calls), 1)
        self.assertFalse(self.fields.certificate_fields_ready(fake))
        self.assertEqual(
            fake.table_columns,
            [row["fieldname"] for row in system_fields()],
        )

        fake = FakeFrappe()
        fake.describe_error = RuntimeError("table metadata unavailable")
        report = self.provision.reconcile(fake)
        self.assertEqual(report["incompatible"], list(FIELD_NAMES))
        self.assertFalse(self.fields.certificate_fields_ready(fake))
        with self.assertRaises(ValueError):
            self.provision.reconcile(fake, apply=True)
        self.assertEqual(fake.create_calls, [])

    def test_ordinary_note_unchanged(self):
        fake = FakeFrappe()
        fake.rows["Clinical Note"] = [
            {"name": "NOTE-1", "note": "<p>Ordinary visit note</p>", "patient": "PAT-1",
             "practitioner": "HP-1", "clinical_note_type": "Progress Note"},
            {"name": "NOTE-2", "note": "", "patient": "PAT-2",
             "practitioner": "HP-1", "clinical_note_type": "Progress Note"},
        ]
        system_before = copy.deepcopy(fake.rows["DocField"])
        notes_before = copy.deepcopy(fake.rows["Clinical Note"])
        self.provision.reconcile(fake, apply=True)
        self.assertEqual(fake.rows["DocField"], system_before)
        self.assertEqual(fake.rows["Clinical Note"], notes_before)
        self.assertEqual(fake.events.count("create_custom_fields"), 1)
        for row in fake.rows["Custom Field"]:
            self.assertEqual(row["reqd"], 0)
            self.assertEqual(row["read_only"], 1)
            self.assertEqual(row["no_copy"], 1)
            self.assertIn(row.get("default"), (None, ""))
            self.assertEqual(row["mask"], 0)
        note = fake.get_meta("Clinical Note", cached=False).get_field("note")
        self.assertEqual((note["read_only"], note["reqd"]), (0, 0))

    def test_no_permission_delta(self):
        fake = FakeFrappe()
        permission_before = {
            table: copy.deepcopy(fake.rows[table]) for table in PERMISSION_TABLES
        }
        rights_before = {
            user: document_rights(fake, user) for user in (MANAGER, DOCTOR, CASHIER)
        }
        self.assertEqual(
            rights_before[MANAGER],
            {"read", "write", "create", "print", "report", "share"},
        )
        self.assertEqual(rights_before[DOCTOR], {"read", "write", "create"})
        self.assertEqual(rights_before[CASHIER], set())
        self.assertTrue(field_readable(fake, MANAGER, "note"))
        self.assertTrue(field_readable(fake, DOCTOR, "note"))
        self.assertFalse(field_readable(fake, CASHIER, "note"))

        self.assertIs(self.provision.reconcile(fake, apply=True)["status"], "ready")
        for table in PERMISSION_TABLES:
            self.assertEqual(fake.rows[table], permission_before[table])
        self.assertEqual(
            {user: document_rights(fake, user) for user in (MANAGER, DOCTOR, CASHIER)},
            rights_before,
        )
        note = fake.get_meta("Clinical Note", cached=False).get_field("note")
        for name in FIELD_NAMES:
            field = fake.get_meta("Clinical Note", cached=False).get_field(name)
            for key in ("permlevel", "hidden", "print_hide", "report_hide", "mask"):
                self.assertEqual(field[key], note[key], f"{name} {key}")
            for user in (MANAGER, DOCTOR):
                self.assertEqual(
                    field_readable(fake, user, name), field_readable(fake, user, "note"),
                )
            self.assertFalse(field_readable(fake, CASHIER, name))
        self.assertFalse(
            any(row.get("role") == "Clinic Cashier" for row in fake.rows["DocPerm"])
            or any(row.get("role") == "Clinic Cashier" for row in fake.rows["Custom DocPerm"])
        )

    def test_apply_requires_native_create_and_refuses_setup_wizard(self):
        fake = FakeFrappe()
        fake.can_create_custom_field = False
        before = copy.deepcopy(fake.rows)
        with self.assertRaises(ValueError):
            self.provision.reconcile(fake, apply=True)
        self.assertEqual(fake.rows, before)
        self.assertEqual(fake.create_calls, [])
        self.assertEqual(fake.permission_checks, [("Custom Field", "create")])

        fake = FakeFrappe()
        fake.flags.in_setup_wizard = True
        before = copy.deepcopy(fake.rows)
        with self.assertRaises(ValueError):
            self.provision.reconcile(fake, apply=True)
        self.assertEqual(fake.rows, before)
        self.assertEqual(fake.create_calls, [])


if __name__ == "__main__":
    unittest.main()
