import hashlib
import io
import json
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from clinic_ui.core.patient_write_ledger import _OPERATION_DDL


SITE = "target.example.invalid"
TARGET = "reception@example.invalid"
ROLE = "Clinic Reception"
VERSIONS = ("16.54.0", "16.52.1", "16.6.1")
DDL = "fake server-reported DDL"
PRIVATE_ERROR = f"{SITE} {TARGET} SID-secret +1234567890"
RECEIPT_COLUMNS = {
    "site", "actor", "kind", "operation_key", "payload_digest", "state", "native_patient_id",
    "patient_creation", "receipt_modified", "creation", "modified",
}
RECEIPT_COLUMNS_SQL = (
    "SELECT COLUMN_NAME FROM information_schema.COLUMNS "
    "WHERE TABLE_SCHEMA=DATABASE() AND TABLE_NAME=%s"
)


def digest(value):
    return hashlib.sha256(value.encode()).hexdigest()


class FakeFrappe:
    """Only read probes and lifecycle exposed; unknown DB operations fail."""

    def __init__(self):
        self.calls = []
        self.local = SimpleNamespace(site=SITE)
        self.conf = {
            "db_type": "mariadb",
            "clinic_ui_production_read_enabled": True,
            "clinic_ui_production_site": SITE,
            "clinic_ui_production_marker_sha256": "a" * 64,
            "clinic_ui_production_role_map": {"REC": [ROLE]},
            "clinic_ui_patient_registration_hooks_sha256": digest(
                '{"*":{},"Contact":{},"Customer":{},"Patient":{}}'
            ),
            "clinic_ui_patient_registration_schema_sha256": digest(DDL),
        }
        self.user = {"name": TARGET, "user_type": "System User", "enabled": 1}
        self.direct_roles = [ROLE]
        self.native = {"read": True, "create": True}
        self.acl = [{"role": ROLE, "permlevel": 0, "if_owner": 0, "read": 1, "create": 1}]
        self.user_permissions = []
        self.ddl = DDL
        self.receipt_columns = RECEIPT_COLUMNS.copy()
        self.settings = {
            "patient_name_by": "Naming Series",
            "collect_registration_fee": 0,
            "send_registration_msg": 0,
            "link_customer_to_patient": 1,
        }
        self.db = SimpleNamespace(
            sql=self.sql, get_value=self.get_value, get_single_value=self.get_single_value,
            has_column=lambda doctype, field: (doctype, field) == ("Patient", "custom_nickname"),
            exists=lambda doctype, filters: None,
            rollback=lambda: self.calls.append("rollback"),
            _conn=SimpleNamespace(cursor=self.cursor),
        )
        self.indexes = [
            {"Key_name": f"clinic_patient_{field}_idx", "Column_name": field,
             "Non_unique": 1, "Seq_in_index": 1, "Sub_part": None, "Index_type": "BTREE",
             "Ignored": "NO"}
            for field in ("mobile", "email")
        ]

    def init(self, **kwargs):
        self.calls.append("init")
        assert kwargs["site"] == SITE

    def connect(self):
        self.calls.append("connect")

    def destroy(self):
        self.calls.append("destroy")

    def get_site_path(self, name):
        return f"/sites/{SITE}/{name}"

    def sql(self, query, params=(), *, as_dict=False):
        self.calls.append(query)
        if query == "START TRANSACTION READ ONLY":
            return ()
        if query == "SHOW INDEX FROM `tabPatient`" and as_dict:
            return self.indexes
        if query == RECEIPT_COLUMNS_SQL and as_dict:
            assert params == ("clinic_ui_operation",)
            return [{"COLUMN_NAME": name} for name in self.receipt_columns]
        raise AssertionError(query)

    def cursor(self):
        def execute(query, params):
            assert query == "SHOW CREATE TABLE `clinic_ui_operation`"
            assert not params
            self.calls.append(query)
            if self.ddl is None:
                raise RuntimeError(PRIVATE_ERROR)

        return SimpleNamespace(
            execute=execute, rowcount=1, fetchall=lambda: [("clinic_ui_operation", self.ddl)],
            close=lambda: self.calls.append("close cursor"),
        )

    def get_value(self, doctype, target, fields, *, as_dict, cache):
        assert (doctype, target, as_dict, cache) == ("User", TARGET, True, False)
        return self.user

    def get_all(self, doctype, *, filters, fields, **kwargs):
        if doctype == "Has Role":
            assert filters["parent"] == TARGET
            return [{"role": role} for role in self.direct_roles]
        if doctype == "User Permission":
            assert filters["user"] == TARGET
            return [row for row in self.user_permissions if row["allow"] == filters.get("allow")]
        assert doctype in {"User Role Profile", "Document Naming Rule"}
        return []

    def get_roles(self, user):
        assert user == TARGET
        return [*self.direct_roles, "All", "Desk User"]

    def get_meta(self, doctype, cached=True):
        if doctype == "Healthcare Settings":
            return SimpleNamespace(get_field=lambda name: SimpleNamespace(fieldtype="Check"))
        assert doctype == "Patient"
        fields = {
            "custom_nickname": SimpleNamespace(fieldtype="Data", reqd=0, permlevel=0),
            "naming_series": SimpleNamespace(fieldtype="Select", options="PAT-.YYYY.-"),
        }
        return SimpleNamespace(autoname="naming_series:", get_field=fields.get, permissions=self.acl)

    def get_single_value(self, doctype, field, *, cache):
        assert (doctype, cache) == ("Healthcare Settings", False)
        return self.settings[field]

    def get_hooks(self, hook, *, default):
        assert hook == "doc_events"
        return {}

    def has_permission(self, doctype, right, *, user, ignore_share_permissions):
        assert (doctype, user, ignore_share_permissions) == ("Patient", TARGET, True)
        return self.native.get(right, False)


class PreflightTests(unittest.TestCase):
    def check(self, frappe, *, enrolled=True, versions=VERSIONS):
        from clinic_ui.core import production_enrollment

        self.assertIsNotNone(import_preflight, "read-only registration preflight missing")
        with patch.object(production_enrollment, "verify_production_enrollment", return_value=enrolled):
            return import_preflight.run(frappe, site=SITE, target=TARGET, sites_path=Path("."),
                                        versions=versions)

    def test_pass_means_preflight_only_and_never_mutates(self):
        frappe = FakeFrappe()
        report = self.check(frappe)
        self.assertEqual(report["status"], "pass")
        self.assertTrue(all(value == "pass" for value in report["checks"].values()))
        self.assertIn("does not enable", report["scope"])
        self.assertEqual(frappe.calls, [
            "init", "connect", "START TRANSACTION READ ONLY", "SHOW INDEX FROM `tabPatient`",
            "SHOW CREATE TABLE `clinic_ui_operation`", "close cursor", RECEIPT_COLUMNS_SQL,
            "rollback", "destroy",
        ])

    def test_missing_or_excess_native_grant_fails(self):
        for right, value in (("create", False), ("read", False), ("export", True),
                             ("write", True), ("delete", True)):
            with self.subTest(right=right):
                frappe = FakeFrappe()
                frappe.native[right] = value
                report = self.check(frappe)
                self.assertEqual(report["status"], "fail")
                self.assertEqual(report["checks"]["patient_permissions"], "fail")

    def test_native_numeric_permission_flags_match_bool_semantics(self):
        frappe = FakeFrappe()
        frappe.native = {"read": 1, "create": 1, "write": 0, "delete": 0, "export": 0}
        self.assertEqual(self.check(frappe)["checks"]["patient_permissions"], "pass")

    def test_editor_requires_exact_write_without_weakening_registration_check(self):
        editor = "Clinic Reception Patient Editor"
        for changes, extra_grants, native_write, expected in (
            ({}, [], True, "pass"),
            ({"permlevel": 1}, [], True, "fail"),
            ({"if_owner": 1}, [], True, "fail"),
            ({"create": 1}, [], True, "fail"),
            ({"read": 1}, [], True, "fail"),
            ({}, [{"role": ROLE, "permlevel": 0, "if_owner": 0, "write": 1}], True, "fail"),
            ({}, [], False, "fail"),
        ):
            with self.subTest(changes=changes, extra_grants=extra_grants, native_write=native_write):
                frappe = FakeFrappe()
                frappe.direct_roles.append(editor)
                frappe.native["write"] = native_write
                frappe.acl.extend([
                    {"parent": "Patient", "role": editor, "permlevel": 0, "if_owner": 0, "write": 1,
                     **changes},
                    *extra_grants,
                ])
                self.assertEqual(self.check(frappe)["checks"]["patient_permissions"], expected)

    def test_editor_registration_handles_native_permission_document_and_verifies_parent(self):
        class DocPerm:
            def __init__(self, **fields):
                self.fields = fields

            def get(self, key):
                return self.fields.get(key)

            def as_dict(self, *, no_private_properties):
                assert no_private_properties
                return self.fields.copy()

        editor = "Clinic Reception Patient Editor"
        for parent, expected in (("Patient", "pass"), ("Customer", "fail"), (None, "fail")):
            with self.subTest(parent=parent):
                frappe = FakeFrappe()
                frappe.direct_roles.append(editor)
                frappe.native["write"] = True
                frappe.acl.append(DocPerm(parent=parent, role=editor, permlevel=0, if_owner=0, write=1))
                self.assertEqual(self.check(frappe)["checks"]["patient_permissions"], expected)

    def test_owner_only_read_denied_even_with_broad_native_read_result(self):
        frappe = FakeFrappe()
        frappe.acl[0]["if_owner"] = 1
        self.assertEqual(self.check(frappe)["checks"]["patient_permissions"], "fail")

    def test_patient_user_permission_restriction_denied_without_blocking_unrelated_entries(self):
        for allow, applies_to, expected in (
            ("Patient", None, "fail"), ("Patient", "Patient", "fail"),
            ("Patient", "Patient Appointment", "pass"), ("Company", None, "pass"),
            ("Account", "Patient", "pass"),
        ):
            with self.subTest(allow=allow, applies_to=applies_to):
                frappe = FakeFrappe()
                frappe.user_permissions.append({
                    "allow": allow, "applicable_for": applies_to,
                    "apply_to_all_doctypes": int(applies_to is None),
                })
                self.assertEqual(self.check(frappe)["checks"]["patient_permissions"], expected)

    def test_unsupported_site_skips_database_probes(self):
        frappe = FakeFrappe()
        report = self.check(frappe, enrolled=False)
        self.assertEqual(report["status"], "fail")
        self.assertEqual(report["checks"]["site_enrollment"], "fail")
        self.assertEqual(report["checks"]["reception_account"], "unavailable")
        self.assertEqual(frappe.calls, ["init", "destroy"])

    def test_missing_or_wrong_receipt_table_fails_attestation(self):
        for ddl in (None, "mismatched DDL"):
            with self.subTest(ddl=ddl):
                frappe = FakeFrappe()
                frappe.ddl = ddl
                report = self.check(frappe)
                self.assertEqual(report["status"], "fail")
                self.assertEqual(report["checks"]["receipt_schema"], "fail")
                self.assertNotIn(PRIVATE_ERROR, json.dumps(report))

    def test_missing_receipt_pin_is_unavailable(self):
        frappe = FakeFrappe()
        del frappe.conf["clinic_ui_patient_registration_schema_sha256"]
        report = self.check(frappe)
        self.assertEqual(report["status"], "unavailable")
        self.assertEqual(report["checks"]["receipt_schema"], "unavailable")

    def test_correct_pin_for_historical_or_alias_shaped_schema_does_not_pass(self):
        for ddl, columns in (
            (_OPERATION_DDL, RECEIPT_COLUMNS - {"patient_creation"} | {"workspace_patient_id"}),
            (_OPERATION_DDL.replace("receipt_modified DATETIME(6) NULL,",
                                    "patient_creation DATETIME(6) NULL,\n    receipt_modified DATETIME(6) NULL,"),
             RECEIPT_COLUMNS | {"workspace_patient_id"}),
            (DDL, RECEIPT_COLUMNS - {"patient_creation"}),
        ):
            with self.subTest(columns=columns):
                frappe = FakeFrappe()
                frappe.ddl = ddl
                frappe.receipt_columns = columns
                frappe.conf["clinic_ui_patient_registration_schema_sha256"] = digest(ddl)
                self.assertEqual(self.check(frappe)["checks"]["receipt_schema"], "fail")

    def test_other_accounts_do_not_receive_permissions_probe(self):
        frappe = FakeFrappe()
        frappe.conf["clinic_ui_production_role_map"]["DOC"] = ["Other Role"]
        frappe.direct_roles.append("Other Role")
        report = self.check(frappe)
        self.assertEqual(report["checks"]["reception_account"], "fail")
        self.assertEqual(report["checks"]["patient_permissions"], "unavailable")

    def test_fresh_acl_refuses_stale_cached_create_and_owner_only_write(self):
        for change in ({"create": 0}, {"if_owner": 1, "write": 1}):
            with self.subTest(change=change):
                frappe = FakeFrappe()
                frappe.acl[0].update(change)
                report = self.check(frappe)
                self.assertEqual(report["checks"]["patient_permissions"], "fail")

    def test_rollback_failure_cannot_report_pass(self):
        frappe = FakeFrappe()

        def rollback():
            raise RuntimeError(PRIVATE_ERROR)

        frappe.db.rollback = rollback
        report = self.check(frappe)
        self.assertEqual(report["status"], "unavailable")
        self.assertEqual(report["checks"]["database_read_only"], "unavailable")
        self.assertEqual(frappe.calls[-1], "destroy")

    def test_version_flags_and_malformed_index_are_independent_failures(self):
        frappe = FakeFrappe()
        frappe.settings["send_registration_msg"] = 1
        frappe.indexes[0]["Sub_part"] = 4
        report = self.check(frappe, versions=("unexpected", *VERSIONS[1:]))
        self.assertEqual(report["checks"]["reviewed_versions"], "fail")
        self.assertEqual(report["checks"]["healthcare_flags"], "fail")
        self.assertEqual(report["checks"]["contact_indexes"], "fail")

    def test_cli_status_exit_codes_and_redaction(self):
        self.assertIsNotNone(import_preflight, "read-only registration preflight missing")
        for status, expected_exit in (("pass", 0), ("fail", 1), ("unavailable", 1), (None, 1)):
            with self.subTest(status=status):
                def run(*args, **kwargs):
                    print(PRIVATE_ERROR)
                    print(PRIVATE_ERROR, file=sys.stderr)
                    if status is None:
                        raise RuntimeError(PRIVATE_ERROR)
                    return {"status": status}

                stdout, stderr = io.StringIO(), io.StringIO()
                framework = SimpleNamespace(__version__=VERSIONS[0])
                apps = {"frappe": framework, "erpnext": SimpleNamespace(__version__=VERSIONS[1]),
                        "healthcare": SimpleNamespace(__version__=VERSIONS[2])}
                with patch.dict(sys.modules, apps), patch.object(import_preflight, "run", run):
                    with redirect_stdout(stdout), redirect_stderr(stderr):
                        code = import_preflight.main(["--site", SITE, "--target", TARGET])
                self.assertEqual(code, expected_exit)
                self.assertEqual(json.loads(stdout.getvalue())["status"], status or "unavailable")
                self.assertEqual(stderr.getvalue(), "")


try:
    import check_reception_registration as import_preflight
except ModuleNotFoundError as error:
    if error.name != "check_reception_registration":
        raise
    import_preflight = None
