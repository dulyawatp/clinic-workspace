import importlib.util
import re
import sys
import unittest
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, PropertyMock, patch

from clinic_ui.endpoints import clinical_master_forms
from clinic_ui.runtime.frappe_gateway import Gateway
from . import test_clinical_master_forms as master_tests


class NativeValidation(Exception):
    pass


class NativeDuplicate(Exception):
    pass


class NativeUnique(Exception):
    pass


class ClinicalNoteTypesTests(unittest.TestCase):
    _gateway = master_tests.ClinicalMasterProductionAuthorizationTests._gateway

    def setUp(self):
        auth, self.settings = self._gateway()
        self.frappe = auth.frappe
        self.frappe.session = SimpleNamespace(user=auth.current_session.user)
        self.frappe.local.flags = SimpleNamespace()
        self.frappe.local.response = {}
        self.frappe.local.message_log = []
        self.frappe.PermissionError = master_tests.Denied
        self.frappe.ValidationError = NativeValidation
        self.frappe.DuplicateEntryError = NativeDuplicate
        self.frappe.UniqueValidationError = NativeUnique
        self.frappe.db.rollback = Mock(side_effect=self._rollback)
        self.doc_grants = {"read", "create"}
        self.field_grants = {"read", "create"}
        self.masked = []
        self.frappe.has_permission = Mock(side_effect=self._has_permission)
        self.frappe.get_meta = Mock(return_value=SimpleNamespace(
            has_field=lambda field: field == "clinical_note_type",
            get_permitted_fieldnames=lambda *, user, permission_type: (
                ["clinical_note_type"] if permission_type in self.field_grants else []
            ),
            get_masked_fields=lambda: self.masked,
        ))
        self.rows = {}
        self.pending = {}
        self.hidden = set()
        self.frappe.get_list = Mock(side_effect=self._get_list)
        self.frappe.get_doc = Mock(side_effect=self._get_doc)
        self.check_create = Mock()
        self.insert = Mock(side_effect=self._insert)
        self.gateway = Gateway(self.frappe)
        session = patch.object(Gateway, "current_session", new_callable=PropertyMock,
                               return_value=auth.current_session)
        self.session = session.start()
        self.addCleanup(session.stop)
        for override in (
            patch.object(Gateway, "setting", side_effect=self.settings.get),
            patch.object(Gateway, "csrf_token_valid", side_effect=auth.csrf_token_valid),
        ):
            override.start()
            self.addCleanup(override.stop)
        self._enable_write()

        self.registered = {}

        def whitelist(**options):
            def decorate(fn):
                self.registered[fn.__name__] = options
                return fn
            return decorate

        path = Path(clinical_master_forms.__file__).parents[1] / "api" / "clinical_master_forms.py"
        spec = importlib.util.spec_from_file_location("_clinical_note_type_rpc_test", path)
        self.api = importlib.util.module_from_spec(spec)
        with patch.dict(sys.modules, {
            "frappe": SimpleNamespace(whitelist=whitelist),
            "clinic_ui.api.patients": SimpleNamespace(
                _body=lambda form: {k: v for k, v in form.items() if k != "csrf_token"},
                _csrf_token=lambda form: form.get("csrf_token"),
            ),
        }):
            spec.loader.exec_module(self.api)
        self.api.Gateway = lambda: self.gateway
        self.assertEqual({k: v for k, v in self.registered.items() if k in {
            "list_note_types", "create_note_type",
        }}, {
            "list_note_types": {"methods": ["POST"]},
            "create_note_type": {"methods": ["POST"]},
        })

    def _enable_write(self):
        self.settings["clinic_ui_production_clinical_master_write_enabled"] = True
        self.settings["clinic_ui_production_clinical_master_write_site"] = self.frappe.local.site

    def _has_permission(self, doctype, *, ptype, doc=None, user):
        self.assertEqual(doctype, "Clinical Note Type")
        self.assertEqual(user, self.frappe.session.user)
        return ptype in self.doc_grants

    def _get_list(self, doctype, *, fields, filters=None, order_by=None,
                  limit_start=0, limit_page_length):
        self.assertEqual(doctype, "Clinical Note Type")
        rows = [
            {"name": name, "clinical_note_type": value}
            for name, value in (self.rows | self.pending).items() if name not in self.hidden
        ]
        if filters:
            for field, value in filters.items():
                if isinstance(value, tuple) and value[0] == "like":
                    tokens = re.findall(r"\\.|.", value[1])
                    pattern = "".join(
                        ".*" if token == "%" else "." if token == "_"
                        else re.escape(token[-1]) for token in tokens
                    )
                    rows = [row for row in rows if re.fullmatch(pattern, row[field])]
                else:
                    rows = [row for row in rows if row[field] == value]
        if order_by == "clinical_note_type asc, name asc":
            rows.sort(key=lambda row: (row["clinical_note_type"], row["name"]))
        return [
            {field: row[field] for field in fields}
            for row in rows[limit_start:limit_start + limit_page_length]
        ]

    def _get_doc(self, values):
        self.assertEqual(values.keys(), {"doctype", "clinical_note_type"})
        self.assertEqual(values["doctype"], "Clinical Note Type")
        doc = SimpleNamespace(clinical_note_type=values["clinical_note_type"],
                              check_permission=self.check_create)
        doc.insert = lambda: self.insert(doc)
        return doc

    def _insert(self, doc):
        name = doc.clinical_note_type
        self.frappe.local.message_log.append("native notice")
        if name in self.rows:
            raise NativeDuplicate("native details")
        doc.name = name
        self.pending[name] = name

    def _rollback(self):
        self.pending.clear()

    def _list(self, page=1, csrf_token="csrf", **extra):
        return self.api.list_note_types(page=page, csrf_token=csrf_token, **extra)

    def _create(self, name="Consult", csrf_token="csrf", **extra):
        return self.api.create_note_type(name=name, csrf_token=csrf_token, **extra)

    def test_post_lists_sorted_visible_pages_with_one_lookahead(self):
        self.rows = {f"Type {i:02}": f"Type {i:02}" for i in range(22, -1, -1)}
        self.hidden = {"Type 00"}
        self.assertEqual(self._list(), {
            "items": [f"Type {i:02}" for i in range(1, 21)],
            "hasNext": True, "canCreate": True,
        })
        self.assertEqual(self._list(2), {
            "items": ["Type 21", "Type 22"], "hasNext": False, "canCreate": True,
        })
        self.assertEqual(self.frappe.get_list.call_args.kwargs["limit_page_length"], 21)
        self.frappe.get_doc.assert_not_called()

    def test_search_filters_visible_names_before_paging_and_matches_wildcards_literally(self):
        self.rows = {
            **{f"noted-{i}": f"บันทึก {i:02} %_\\ consult" for i in range(23)},
            "noted-23": "บันทึก 23 X_\\ consult",
            "noted-24": "บันทึก 24 %X\\ consult",
            "noted-25": "บันทึก 25 %_ consult",
            "%_\\ consult": "บันทึก 26",
        }
        self.hidden = {"noted-0"}
        self.assertEqual(self._list(query=" %_\\ "), {
            "items": [f"บันทึก {i:02} %_\\ consult" for i in range(1, 21)],
            "hasNext": True, "canCreate": True,
        })
        self.assertEqual(self._list(2, query="%_\\"), {
            "items": ["บันทึก 21 %_\\ consult", "บันทึก 22 %_\\ consult"],
            "hasNext": False, "canCreate": True,
        })

    def test_search_accepts_bounded_text_and_blank_query_means_unfiltered(self):
        self.rows = {"Note": "Note", "Long": "a" * 140}
        self.assertEqual(self._list(query="a" * 140), {
            "items": ["a" * 140], "hasNext": False, "canCreate": True,
        })
        for query in ("", "  "):
            with self.subTest(query=query):
                self.assertEqual(self._list(query=query)["items"], ["Note", "a" * 140])
                self.assertNotIn("filters", self.frappe.get_list.call_args.kwargs)

    def test_rejects_malformed_search_query_without_native_lookup(self):
        for query in (None, 0, False, [], {}, "a" * 141, "Note\t", "No\x00te", "<Note>"):
            with self.subTest(query=query):
                self.assertEqual(self._list(query=query), {"code": "VALIDATION"})
                self.assertEqual(self.frappe.local.response["http_status_code"], 422)
        self.frappe.get_list.assert_not_called()

    def test_filtered_and_unfiltered_lists_keep_lookahead_past_page_50(self):
        self.rows = {str(i): f"Note {i:04}" for i in range(1021)}
        for params in ({}, {"query": "Note"}):
            with self.subTest(params=params):
                self.assertEqual(self._list(50, **params), {
                    "items": [f"Note {i:04}" for i in range(980, 1000)],
                    "hasNext": True, "canCreate": True,
                })
                self.assertEqual(self._list(51, **params), {
                    "items": [f"Note {i:04}" for i in range(1000, 1020)],
                    "hasNext": True, "canCreate": True,
                })
                self.assertEqual(self._list(52, **params), {
                    "items": ["Note 1020"], "hasNext": False, "canCreate": True,
                })

    def test_list_can_create_requires_site_consent_and_native_create_grants(self):
        for source in ("site", "doctype", "field"):
            with self.subTest(source=source):
                self._enable_write()
                self.doc_grants.add("create")
                self.field_grants.add("create")
                if source == "site":
                    self.settings["clinic_ui_production_clinical_master_write_site"] = "other"
                elif source == "doctype":
                    self.doc_grants.remove("create")
                else:
                    self.field_grants.remove("create")
                self.assertEqual(self._list(), {"items": [], "hasNext": False, "canCreate": False})
                with self.assertRaises(master_tests.Denied):
                    self._create()
        self.insert.assert_not_called()

    def _set_roles(self, *roles):
        self.session.return_value = replace(self.session.return_value, roles=roles)
        self.frappe.db.get_values.return_value = [(role,) for role in roles]

    def test_selected_adm_with_system_manager_can_list_create_and_verify_duplicate(self):
        self._set_roles("Item Manager", "System Manager")
        self.assertEqual(self._list(), {"items": [], "hasNext": False, "canCreate": True})
        self.assertEqual(self._create(), {"name": "Consult"})
        self.rows.update(self.pending)
        self.pending.clear()
        self.assertEqual(self._create(), {"code": "OPERATION_CONFLICT"})
        self.assertEqual(self.frappe.db.get_values.call_count, 4)
        self.assertIs(self.frappe.db.get_values.call_args.kwargs["for_update"], True)

    def test_system_manager_does_not_replace_adm_selection_or_role_cache_parity(self):
        self.settings["clinic_ui_production_role_map"]["DOC"] = ["Doctor"]
        request = self.frappe.local.request
        for denial in ("unmapped", "workspace", "stale", "csrf"):
            with self.subTest(denial=denial):
                self._set_roles("Item Manager", "System Manager", "Doctor")
                request.headers["X-Clinic-Workspace"] = "ADM"
                if denial == "unmapped":
                    self._set_roles("System Manager")
                elif denial == "workspace":
                    request.headers["X-Clinic-Workspace"] = "DOC"
                elif denial == "stale":
                    self.frappe.db.get_values.return_value.pop()
                for operation in (self._list, self._create):
                    with self.assertRaises(master_tests.Denied):
                        operation(csrf_token="wrong" if denial == "csrf" else "csrf")
        self.frappe.get_list.assert_not_called()
        self.insert.assert_not_called()

    def test_note_types_reject_administrator_role_and_identity(self):
        self._set_roles("Item Manager", "System Manager", "Administrator")
        for operation in (self._list, self._create):
            with self.assertRaises(master_tests.Denied):
                operation()
        self._set_roles("Item Manager", "System Manager")
        self.session.return_value = replace(self.session.return_value, user="Administrator")
        self.frappe.session.user = "Administrator"
        self.frappe.db.get_value.return_value["name"] = "Administrator"
        for operation in (self._list, self._create):
            with self.assertRaises(master_tests.Denied):
                operation()
        self.frappe.get_list.assert_not_called()
        self.insert.assert_not_called()

    def test_both_require_fresh_actor_workspace_epoch_and_csrf_before_native_lookup(self):
        request = self.frappe.local.request
        original = request.headers.copy()
        for denial in ("roles", "user", "workspace", "epoch", "csrf"):
            with self.subTest(denial=denial):
                self.frappe.db.get_values.return_value = [
                    ("Item Manager",), ("Clinic Clinical Master Maintainer",),
                ]
                self.frappe.db.get_value.return_value["enabled"] = 1
                request.headers = original.copy()
                if denial == "roles":
                    self.frappe.db.get_values.return_value = [("Item Manager",)]
                elif denial == "user":
                    self.frappe.db.get_value.return_value["enabled"] = 0
                elif denial == "workspace":
                    request.headers["X-Clinic-Workspace"] = "DOC"
                elif denial == "epoch":
                    request.headers.pop("X-Clinic-Session-Epoch")
                csrf = "wrong" if denial == "csrf" else "csrf"
                for operation in (self._list, self._create):
                    with self.assertRaises(master_tests.Denied):
                        operation(csrf_token=csrf)
        self.frappe.get_list.assert_not_called()
        self.insert.assert_not_called()

    def test_both_deny_missing_native_read_doctype_or_field_rights(self):
        for source in ("doctype", "field", "mask"):
            with self.subTest(source=source):
                self.doc_grants.add("read")
                self.field_grants.add("read")
                self.masked.clear()
                if source == "doctype":
                    self.doc_grants.remove("read")
                elif source == "field":
                    self.field_grants.remove("read")
                else:
                    self.masked.append(SimpleNamespace(fieldname="clinical_note_type"))
                for operation in (self._list, self._create):
                    with self.assertRaises(master_tests.Denied):
                        operation()
        self.frappe.get_list.assert_not_called()
        self.insert.assert_not_called()

    def test_rejects_invalid_payloads_with_422(self):
        for page in (0, "1", True, 1.5, None):
            with self.subTest(page=page):
                self.assertEqual(self._list(page), {"code": "VALIDATION"})
                self.assertEqual(self.frappe.local.response["http_status_code"], 422)
        for name in (" ", 2, "x" * 141, "Consult\nOther", "Consult\u202e", "<Consult>"):
            with self.subTest(name=name):
                self.assertEqual(self._create(name), {"code": "VALIDATION"})
                self.assertEqual(self.frappe.local.response["http_status_code"], 422)
        self.assertEqual(self._create(doctype="Other"), {"code": "VALIDATION"})
        self.assertEqual(self._list(limit=100), {"code": "VALIDATION"})
        self.frappe.get_list.assert_not_called()
        self.insert.assert_not_called()

    def test_post_trims_then_inserts_and_returns_exact_persisted_name(self):
        name = "x" * 140
        self.assertEqual(self._create(f"  {name}  "), {"name": name})
        self.assertEqual(self.pending, {name: name})
        self.check_create.assert_called_once_with("create")
        self.frappe.db.rollback.assert_not_called()
        self.assertEqual(self.frappe.local.message_log, [])

    def test_create_native_validation_is_422_and_rolls_back(self):
        def invalid(doc):
            self._insert(doc)
            raise NativeValidation("native validation details")

        self.insert.side_effect = invalid
        self.assertEqual(self._create(), {"code": "VALIDATION"})
        self.assertEqual(self.frappe.local.response["http_status_code"], 422)
        self.assertEqual(self.pending, {})
        self.assertEqual(self.frappe.local.message_log, [])
        self.frappe.db.rollback.assert_called_once_with()

    def test_native_document_create_denial_rolls_back_and_remains_forbidden(self):
        self.check_create.side_effect = master_tests.Denied("native permission details")
        with self.assertRaises(master_tests.Denied) as error:
            self._create()
        self.assertNotIn("native permission details", str(error.exception))
        self.insert.assert_not_called()
        self.frappe.db.rollback.assert_called_once_with()

    def test_only_verified_duplicate_gets_operation_conflict(self):
        self.rows["Consult"] = "Consult"
        self.assertEqual(self._create(), {"code": "OPERATION_CONFLICT"})
        self.assertEqual(self.frappe.local.response["http_status_code"], 409)
        self.frappe.db.rollback.assert_called_once_with()
        self.hidden.add("Consult")
        self.assertEqual(self._create(), {"code": "WRITE_UNCERTAIN"})
        self.assertEqual(self.frappe.local.message_log, [])

    def test_duplicate_exception_cannot_verify_its_own_partial_insert(self):
        def partial(doc):
            self._insert(doc)
            raise NativeUnique("not a verified duplicate")

        self.insert.side_effect = partial
        self.assertEqual(self._create(), {"code": "WRITE_UNCERTAIN"})
        self.assertEqual(self.pending, {})

    def test_nonexact_persisted_value_is_uncertain_and_rolled_back(self):
        def changed(doc):
            self._insert(doc)
            self.pending[doc.name] = "Renamed"

        self.insert.side_effect = changed
        self.assertEqual(self._create(), {"code": "WRITE_UNCERTAIN"})
        self.assertEqual(self.pending, {})
        self.frappe.db.rollback.assert_called_once_with()
