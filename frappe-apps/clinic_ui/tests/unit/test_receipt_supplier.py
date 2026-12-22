"""Socket-free tests for the narrow native receipt Supplier write boundary."""

import unittest
from unittest.mock import Mock, patch

from clinic_ui.endpoints import production_read, purchase_receipts, receipt_supplier
from clinic_ui.runtime.frappe_gateway import Gateway


class Row(dict):
    __getattr__ = dict.get
    __setattr__ = dict.__setitem__


class Denied(Exception):
    pass


class Invalid(Exception):
    pass


class Duplicate(Exception):
    pass


class Missing(Exception):
    pass


PAYLOAD = {"supplier_name": "Med Supply", "supplier_type": "Company"}
RESULT = {"name": "Med Supply", "supplier_name": "Med Supply"}


class ReceiptSupplierTest(unittest.TestCase):
    def setUp(self):
        self.frappe = Mock(PermissionError=Denied, ValidationError=Invalid,
                           DuplicateEntryError=Duplicate, DoesNotExistError=Missing)
        self.frappe.local.response = {}
        self.frappe.local.flags = Row()
        self.frappe.local.message_log = []
        self.frappe.session.user = "pha@example.test"
        self.frappe.throw.side_effect = lambda text, exc: self.fail_with(exc(text))
        self.frappe.has_permission.return_value = True
        self.frappe.permissions.get_role_permissions.return_value = {"read": 1, "if_owner": {}}
        self.frappe.permissions.has_user_permission.return_value = True
        self.frappe.permissions.get_user_permissions.return_value = {}
        self.frappe.get_hooks.return_value = {}
        self.frappe.defaults.get_global_default.return_value = "Supplier Name"
        self.frappe.db.exists.return_value = None
        self.frappe.db.get_value.return_value = None
        self.frappe.db.get_single_value.return_value = None
        self.frappe.get_list.side_effect = self.list_rows
        self.frappe.get_doc.side_effect = self.get_doc
        self.fields = {
            "supplier_name": Row(fieldname="supplier_name", fieldtype="Data", permlevel=0, reqd=1),
            "supplier_type": Row(fieldname="supplier_type", fieldtype="Select", permlevel=0, reqd=1,
                                 options="Company\nIndividual\nPartnership"),
            "supplier_group": Row(fieldname="supplier_group", fieldtype="Link", permlevel=0,
                                  options="Supplier Group"),
            "naming_series": Row(fieldname="naming_series", fieldtype="Select"),
            "hold_type": Row(fieldname="hold_type", fieldtype="Select"),
            "disabled": Row(fieldname="disabled", fieldtype="Check"),
            "is_internal_supplier": Row(fieldname="is_internal_supplier", fieldtype="Check"),
        }
        self.meta = Mock(autoname="naming_series:", fields=list(self.fields.values()))
        self.meta.get_field.side_effect = self.fields.get
        self.meta.get_permitted_fieldnames.return_value = list(self.fields)
        self.meta.get_masked_fields.return_value = []
        self.frappe.get_meta.side_effect = lambda dt: self.meta if dt == "Supplier" else Mock(
            **{"get_permitted_fieldnames.return_value": ["currency"],
               "get_masked_fields.return_value": [],
               "get_field.return_value": Row(permlevel=0)},
        )
        self.defaults = Row(supplier_type="Company", naming_series="SUP-.YYYY.-", hold_type="All")
        self.frappe.new_doc.side_effect = self.new_doc
        self.native = Mock()
        self.saved = None
        self.saved_choices = [Row(name="Saved Supplier")]
        self.linked_docs = {}
        self.hidden_supplier_names = set()
        self.visible = True
        self.group_visible = True
        self.supplier_groups = [Row(name="Default Group", is_group=0), Row(name="Parent Group", is_group=1)]
        self.native.insert.side_effect = self.insert
        self.gateway = Gateway(self.frappe)
        self.gateway.mark_no_store = Mock()
        self.gateway.csrf_token_valid = lambda token: token == "token"
        auth = patch.object(production_read, "authorize_if_selected", return_value=(None, None, "PHA"))
        self.auth = auth.start()
        self.addCleanup(auth.stop)

    @staticmethod
    def fail_with(exc):
        raise exc

    def list_rows(self, doctype, *, filters, fields, **kwargs):
        if doctype == "Supplier":
            if fields != ["name"]:
                raise AssertionError(fields)
            if isinstance(filters, list):
                def matches(row, field, op, value):
                    actual = row.get(field, 0)
                    if op == "in":
                        return actual.casefold() in {candidate.casefold() for candidate in value}
                    if op == "like":
                        return actual.casefold().startswith(value.removesuffix("%").casefold())
                    if field == "name":
                        return actual.casefold() == value.casefold()
                    return actual == value

                rows = self.saved_choices + ([self.saved] if self.saved and self.visible else [])
                start = kwargs.get("limit_start", 0)
                length = kwargs.get("limit_page_length", kwargs.get("limit"))
                return [
                    Row(name=row.name) for row in sorted(rows, key=lambda row: row.name)
                    if row.name not in self.hidden_supplier_names
                    and all(matches(row, *condition) for condition in filters)
                ][start:start + length]
            if not filters or "name" not in filters:
                return self.saved_choices
            if filters["name"] in self.linked_docs:
                return [Row(name=filters["name"])]
            if self.saved and self.visible and all(self.saved.get(key) == value for key, value in filters.items()):
                return [Row(name=self.saved.name)]
            return []
        if doctype == "Supplier Group":
            return [
                Row({field: row[field] for field in fields})
                for row in self.supplier_groups if self.group_visible
                and all(row.get(key) == value for key, value in filters.items())
            ]
        return []

    def get_doc(self, doctype, name):
        self.assertEqual(doctype, "Supplier")
        if name in self.linked_docs:
            return self.linked_docs[name]
        if not self.saved or self.saved.name != name:
            raise Missing("private missing record message")
        return self.saved

    def new_doc(self, _doctype):
        self.data = Row(self.defaults, owner=self.frappe.session.user, doctype="Supplier")
        self.native.get.side_effect = self.data.get
        self.native.set.side_effect = self.data.__setitem__
        return self.native

    def insert(self):
        self.saved = Row(self.data, name=self.data["supplier_name"], disabled=0, is_internal_supplier=0)
        self.frappe.db.get_value.return_value = self.saved.name
        return self.saved

    def create(self, payload=None, token="token"):
        return receipt_supplier.create_supplier(self.gateway, PAYLOAD if payload is None else payload, token)

    def options(self, payload=None):
        return purchase_receipts.options(self.gateway, {} if payload is None else payload, "token")

    def search(self, payload, token="token"):
        return receipt_supplier.search_suppliers(self.gateway, payload, token)

    def test_uses_native_type_choices_and_default_without_inserting(self):
        self.defaults.supplier_type = "Partnership"
        self.assertEqual(self.options()["supplier_creation"], {
            "supplier_types": ["Company", "Individual", "Partnership"],
            "default_supplier_type": "Partnership",
        })
        self.native.insert.assert_not_called()

    def test_options_do_not_advertise_incompatible_supplier_types(self):
        self.fields["supplier_type"].options += "\nCompany\u200d"
        self.saved_choices.append(Row(name="Legacy\u200d Supplier"))
        options = self.options()
        self.assertIsNone(options["supplier_creation"])
        self.assertEqual(options["suppliers"], [{"name": "Saved Supplier"}, {"name": "Legacy\u200d Supplier"}])
        self.assertTrue(options["can_create"])

    def test_supplier_options_bound_is_opt_in_with_native_lookahead(self):
        self.saved_choices = [Row(name=f"Supply {i:02}") for i in range(31)]
        legacy = self.options()
        self.assertNotIn("suppliers_has_more", legacy)
        self.assertEqual(len(legacy["suppliers"]), 31)
        limited = self.options({"supplier_limit": 2})
        self.assertEqual(limited["suppliers"], [{"name": "Supply 00"}, {"name": "Supply 01"}])
        self.assertTrue(limited["suppliers_has_more"])
        calls = [call for call in self.frappe.get_list.call_args_list if call.args == ("Supplier",)]
        self.assertEqual([call.kwargs.get("limit", call.kwargs.get("limit_page_length")) for call in calls], [0, 3])
        for limit in (0, 26, True, "2", None):
            with self.subTest(limit=limit), self.assertRaises(Invalid):
                self.options({"supplier_limit": limit})

    def test_search_prefix_scopes_native_lookahead_to_receipt_selectable_ids(self):
        self.saved_choices = [Row(name=f"Supply {i:02}") for i in range(31)]
        self.saved_choices += [
            Row(name="Supply A", disabled=1), Row(name="Supply B", is_internal_supplier=1),
            Row(name="No Prefix", supplier_name="Supply"),
        ]
        self.hidden_supplier_names.add("Supply 00")
        scoped = [Row(doc=row.name, applicable_for="Purchase Receipt")
                  for row in self.saved_choices if row.name != "Supply 01"]
        self.frappe.permissions.get_user_permissions.return_value = {
            "Supplier": scoped + [Row(doc="Supply 01", applicable_for="Purchase Order")],
        }
        self.frappe.permissions.get_allowed_docs_for_doctype.side_effect = (
            lambda rows, doctype: [row.doc for row in rows if row.applicable_for == doctype]
        )
        result = self.search({"query": "Supply"})
        self.assertEqual(result["suppliers"], [{"name": f"Supply {i:02}"} for i in range(2, 27)])
        self.assertTrue(result["has_more"])
        call = self.frappe.get_list.call_args
        self.assertEqual(call.args, ("Supplier",))
        self.assertEqual(call.kwargs["fields"], ["name"])
        self.assertEqual(call.kwargs["limit"], 26)
        self.assertIn(["name", "like", "Supply%"], call.kwargs["filters"])
        self.frappe.get_doc.assert_not_called()

    def test_exact_search_returns_only_canonical_id_beyond_first_page(self):
        self.saved_choices = [Row(name=f"Supply {i:02}") for i in range(31)]
        self.assertEqual(self.search({"query": "Supply 30", "exact": True}), {
            "suppliers": [{"name": "Supply 30"}], "has_more": False,
        })
        self.assertEqual(self.frappe.get_list.call_args.kwargs["limit"], 1)
        self.assertEqual(self.search({"query": "supply 30", "exact": True}), {"suppliers": [], "has_more": False})
        self.native.insert.assert_not_called()

    def test_paged_search_counts_only_selectable_ids_and_readable_projected_titles(self):
        def add(name, title, *, permlevel=0, masked=False, **fields):
            data = Row(name=name, supplier_name=title)
            doc = Mock()
            doc.get.side_effect = data.get
            doc.get_permlevel_access.return_value = [0]
            doc.meta.get_field.return_value = Row(permlevel=permlevel)
            doc.meta.get_masked_fields.return_value = [Row(fieldname="supplier_name")] if masked else []
            self.saved_choices.append(Row(name=name, **fields))
            self.linked_docs[name] = doc

        self.saved_choices = []
        for i in range(60):
            add(f"SUP-{i:02}", "Other" if i % 2 else "Straße %_\\ Medical")
        add("SUP-HIDDEN", "Straße %_\\ Medical", masked=True)
        add("SUP-LEVEL", "Straße %_\\ Medical", permlevel=1)
        add("SUP-SELECT", "Straße %_\\ Medical")
        add("SUP-STALE", "Straße %_\\ Medical")
        add("SUP-USER", "Straße %_\\ Medical")
        add("SUP-DISABLED", "Straße %_\\ Medical", disabled=1)
        add("SUP-INTERNAL", "Straße %_\\ Medical", is_internal_supplier=1)
        add("SUP-NOT-LISTED", "Straße %_\\ Medical")
        self.hidden_supplier_names.add("SUP-NOT-LISTED")
        allowed = [row.name for row in self.saved_choices if row.name != "SUP-STALE"] + ["sup-stale"]
        self.frappe.permissions.get_user_permissions.return_value = {"Supplier": allowed}
        self.frappe.permissions.get_allowed_docs_for_doctype.return_value = allowed
        self.frappe.has_permission.side_effect = (
            lambda dt, ptype, doc=None, **kw: doc is None or doc.get("name") != "SUP-SELECT"
        )
        self.frappe.permissions.has_user_permission.side_effect = (
            lambda doc, **kw: doc.get("name") != "SUP-USER"
        )
        for query in ("STRASSE", "%", "_", "\\"):
            with self.subTest(query=query):
                first = self.search({"query": query, "offset": 0})
                self.assertEqual([row["name"] for row in first["suppliers"]], [
                    f"SUP-{i:02}" for i in range(0, 50, 2)
                ])
                self.assertTrue(first["has_more"])
                self.assertEqual(self.search({"query": query, "offset": 25}), {
                    "suppliers": [{"name": f"SUP-{i:02}", "supplier_name": "Straße %_\\ Medical"}
                                  for i in range(50, 60, 2)],
                    "has_more": False,
                })
        self.assertEqual(self.search({"query": "sup-select", "offset": 0}), {
            "suppliers": [{"name": "SUP-SELECT"}], "has_more": False,
        })

    def test_paged_search_treats_id_wildcards_as_literal_prefix(self):
        self.saved_choices = [Row(name=name) for name in ("A%_\\", "A%_\\ More", "Another")]
        self.assertEqual(self.search({"query": "a%_\\", "offset": 0}), {
            "suppliers": [{"name": "A%_\\"}, {"name": "A%_\\ More"}], "has_more": False,
        })
        self.assertEqual(self.search({"query": "More", "offset": 0}), {
            "suppliers": [], "has_more": False,
        })

    def test_bounded_supplier_allowlist_requires_exact_python_membership_after_sql_in(self):
        visible = [f"Supply {i:02}" for i in range(25)]
        self.saved_choices = [Row(name=name) for name in (*visible, "Supply 99")]
        allowed = [*visible, "supply 99"]
        self.frappe.permissions.get_user_permissions.return_value = {
            "Supplier": [Row(doc=name, applicable_for="Purchase Receipt") for name in allowed],
        }
        self.frappe.permissions.get_allowed_docs_for_doctype.return_value = allowed
        page = self.options({"supplier_limit": 25})
        self.assertEqual(page["suppliers"], [{"name": name} for name in visible])
        self.assertFalse(page["suppliers_has_more"])
        self.assertEqual(self.search({"query": "Supply"}), {
            "suppliers": [{"name": name} for name in visible], "has_more": False,
        })
        self.assertEqual(self.search({"query": "Supply 99", "exact": True}), {"suppliers": [], "has_more": False})
        calls = [call for call in self.frappe.get_list.call_args_list if call.args == ("Supplier",)]
        self.assertEqual([call.kwargs["limit"] for call in calls], [26, 26, 1])

    def test_search_wildcard_characters_use_exact_match_not_patterns(self):
        self.saved_choices = [Row(name=name) for name in ("A%_\\", "A%_\\ More", "Another")]
        for query, expected in (("A%_\\", [{"name": "A%_\\"}]), ("%", []), ("_", []), ("\\", [])):
            with self.subTest(query=query):
                self.assertEqual(self.search({"query": query}), {"suppliers": expected, "has_more": False})
                self.assertIn(["name", "=", query], self.frappe.get_list.call_args.kwargs["filters"])

    def test_search_requires_strict_pha_csrf_receipt_read_and_valid_body(self):
        with self.assertRaises(Denied):
            self.search({"query": "Supply"}, token="wrong")
        self.auth.assert_called_with(self.gateway, ("PHA",), begun=True, strict_selection=True)
        self.frappe.has_permission.side_effect = lambda dt, ptype, **_: (dt, ptype) != ("Purchase Receipt", "read")
        with self.assertRaises(Denied):
            self.search({"query": "Supply"})
        self.frappe.has_permission.side_effect = None
        for payload in ({}, {"query": " "}, {"query": "Med\u200d"}, {"query": "S", "exact": 1},
                        {"query": "S", "limit": 26}, {"query": "S", "offset": False},
                        {"query": "S", "offset": -25}, {"query": "S", "offset": 1},
                        {"query": "S", "offset": "25"}, {"query": "S", "offset": None},
                        {"query": "S", "offset": 0, "exact": True}):
            with self.subTest(payload=payload), self.assertRaises(Invalid):
                self.search(payload)
        self.frappe.get_list.assert_not_called()

    def test_search_native_supplier_list_denial_returns_no_rows(self):
        self.frappe.get_list.side_effect = Denied("private supplier permission")
        self.assertEqual(self.search({"query": "Supply"}), {"suppliers": [], "has_more": False})
        self.assertEqual(self.frappe.local.message_log, [])

    def test_no_supplier_create_or_read_preserves_selection_but_denies_creation(self):
        for denied in ("create", "read"):
            with self.subTest(denied=denied):
                self.frappe.has_permission.side_effect = (
                    lambda dt, ptype, **_: (dt, ptype) != ("Supplier", denied)
                )
                options = self.options()
                self.assertIsNone(options["supplier_creation"])
                self.assertEqual(options["suppliers"], [{"name": "Saved Supplier"}])
                with self.assertRaises(Denied):
                    self.create()
        self.native.insert.assert_not_called()

    def test_owner_only_supplier_read_cannot_probe_collisions_with_inline_create(self):
        self.frappe.permissions.get_role_permissions.return_value = {
            "read": 1, "create": 1, "has_if_owner_enabled": True, "if_owner": {"read": 0},
        }
        options = self.options()
        self.assertIsNone(options["supplier_creation"])
        self.assertEqual(options["suppliers"], [{"name": "Saved Supplier"}])
        self.assertEqual(self.search({"query": "Saved Supplier", "exact": True})["suppliers"],
                         [{"name": "Saved Supplier"}])
        with self.assertRaises(Denied):
            self.create()
        self.frappe.db.get_value.assert_not_called()
        self.native.insert.assert_not_called()

    def test_unrestricted_supplier_read_allows_creation_with_other_owner_only_rights(self):
        self.frappe.permissions.get_role_permissions.return_value = {
            "read": 1, "create": 1, "has_if_owner_enabled": True, "if_owner": {"write": 0},
        }
        self.assertIsNotNone(self.options()["supplier_creation"])
        self.assertEqual(self.create(), {"status": "created", "supplier": RESULT})
        self.frappe.permissions.get_role_permissions.assert_called_with(
            self.meta, user="pha@example.test", is_owner=False,
        )

    def test_applicable_user_permission_on_linked_doctype_blocks_creation(self):
        self.frappe.permissions.get_user_permissions.return_value = {
            "Supplier Group": [Row(doc="Default Group", applicable_for="Supplier")],
        }
        self.frappe.permissions.get_allowed_docs_for_doctype.return_value = ["Default Group"]
        self.assertIsNone(self.options()["supplier_creation"])
        with self.assertRaises(Denied):
            self.create()
        self.frappe.db.get_value.assert_not_called()
        self.native.insert.assert_not_called()

    def test_unknown_supplier_or_wildcard_permission_hooks_disable_inline_creation(self):
        for hook, target in (("has_permission", "Supplier"), ("has_permission", "*"),
                             ("permission_query_conditions", "Supplier"), ("permission_query_conditions", "*"),
                             ("override_doctype_class", "Supplier"), ("extend_doctype_class", "Supplier")):
            with self.subTest(hook=hook, target=target):
                self.frappe.get_hooks.side_effect = lambda name, **_: (
                    {target: ["a.custom.permission"]} if name == hook else {}
                )
                self.assertIsNone(self.options()["supplier_creation"])
                with self.assertRaises(Denied):
                    self.create()
        self.frappe.db.get_value.assert_not_called()
        self.native.insert.assert_not_called()

    def test_supplier_permission_query_server_script_disables_inline_creation(self):
        self.frappe.db.exists.side_effect = lambda doctype, filters: (
            "Private Supplier Script" if doctype == "Server Script" and filters == {
                "reference_doctype": "Supplier", "script_type": "Permission Query", "disabled": 0,
            } else None
        )
        self.assertIsNone(self.options()["supplier_creation"])
        with self.assertRaises(Denied):
            self.create()
        self.frappe.db.get_value.assert_not_called()
        self.native.insert.assert_not_called()

    def test_requires_strict_selected_pha_and_csrf_before_native_checks(self):
        with self.assertRaises(Denied):
            self.create(token="wrong")
        self.auth.assert_called_once_with(self.gateway, ("PHA",), begun=True, strict_selection=True)
        self.auth.return_value = None
        with self.assertRaises(Denied):
            self.create()
        self.frappe.has_permission.assert_not_called()

    def test_denies_extra_fields_untyped_values_and_non_native_type(self):
        for bad in (dict(PAYLOAD, name="injected ID"), dict(PAYLOAD, email_id="user@example.test"),
                    dict(PAYLOAD, supplier_type="not an option"), {"supplier_name": "X"},
                    dict(PAYLOAD, supplier_name=42), dict(PAYLOAD, supplier_name="x\nz")):
            with self.subTest(bad=bad), self.assertRaises(Invalid):
                self.create(bad)
        self.native.insert.assert_not_called()

    def test_native_reserved_names_are_sanitized_validation_before_supplier_lookup(self):
        self.native.insert.side_effect = Invalid("native name error with private details")
        for name in ("Supplier", "New Supplier", "New Suppliers Wholesale", "New Supplier-1"):
            with self.subTest(name=name):
                with self.assertRaises(Invalid) as caught:
                    self.create(dict(PAYLOAD, supplier_name=name))
                self.assertNotIn(name, str(caught.exception))
                self.assertNotIn("private details", str(caught.exception))
                self.frappe.db.get_value.assert_not_called()
                self.native.insert.assert_not_called()

    def test_native_reserved_name_rules_do_not_reject_valid_case_or_other_prefix(self):
        for name in ("Supplier Wholesale", "new Supplier"):
            with self.subTest(name=name):
                self.frappe.db.get_value.return_value = None
                self.assertEqual(self.create(dict(PAYLOAD, supplier_name=name)), {
                    "status": "created", "supplier": {"name": name, "supplier_name": name},
                })

    def test_unicode_other_categories_are_validation_errors_before_supplier_lookup(self):
        for char in ("\u200b", "\u200c", "\u200d", "\u2066", "\u0085", "\ufeff", "\ue000", "\ud800", "\u0378"):
            with self.subTest(char=ascii(char)):
                self.frappe.db.get_value.return_value = None
                with self.assertRaises(Invalid):
                    self.create(dict(PAYLOAD, supplier_name=f"Med{char}Supply"))
                self.frappe.db.get_value.assert_not_called()
                self.native.insert.assert_not_called()

    def test_thai_supplier_title_preserves_combining_marks(self):
        title = "ร้านยากรุงเทพ"
        self.assertEqual(self.create(dict(PAYLOAD, supplier_name=title)), {
            "status": "created", "supplier": {"name": title, "supplier_name": title},
        })

    def test_supplier_name_native_limit_counts_non_bmp_code_points(self):
        title = "\U00020000" * 140
        self.assertEqual(self.create(dict(PAYLOAD, supplier_name=title))["supplier"]["name"], title)
        with self.assertRaises(Invalid):
            self.create(dict(PAYLOAD, supplier_name=title + "X"))
        self.native.insert.assert_called_once_with()

    def test_field_access_blocks_creation_when_masked_or_not_writable(self):
        self.meta.get_masked_fields.return_value = [self.fields["supplier_name"]]
        self.assertIsNone(self.options()["supplier_creation"])
        self.meta.get_masked_fields.return_value = []
        self.fields["supplier_type"].permlevel = 1
        self.meta.get_permitted_fieldnames.side_effect = lambda *, permission_type: (
            list(self.fields) if permission_type == "read" else []
        )
        self.assertIsNone(self.options()["supplier_creation"])

    def test_unsupported_settings_preserve_supplier_selection(self):
        for mode in ("Naming Series", "Auto Name", None):
            with self.subTest(mode=mode):
                self.frappe.defaults.get_global_default.return_value = mode
                options = self.options()
                self.assertIsNone(options["supplier_creation"])
                self.assertEqual(options["suppliers"], [{"name": "Saved Supplier"}])
        self.frappe.defaults.get_global_default.return_value = "Supplier Name"
        self.frappe.db.exists.side_effect = lambda doctype, _filters: (
            "custom naming rule" if doctype == "Document Naming Rule" else None
        )
        self.assertIsNone(self.options()["supplier_creation"])

    def test_custom_requirement_and_side_effectful_defaults_block_creation(self):
        custom = Row(fieldname="custom_tax_reference", fieldtype="Data", reqd=1, default="secret")
        self.meta.fields.append(custom)
        self.assertIsNone(self.options()["supplier_creation"])
        self.meta.fields.remove(custom)
        self.meta.fields.append(Row(fieldname="email_id", fieldtype="Data"))
        self.defaults.email_id = "someone@example.test"
        self.assertIsNone(self.options()["supplier_creation"])
        self.native.insert.assert_not_called()

    def test_custom_zero_default_is_not_silently_applied(self):
        self.meta.fields.append(Row(fieldname="custom_setting", fieldtype="Check", default="0"))
        self.defaults.custom_setting = 0
        self.assertIsNone(self.options()["supplier_creation"])

    def test_required_group_needs_an_accessible_native_default(self):
        self.fields["supplier_group"].reqd = 1
        self.assertIsNone(self.options()["supplier_creation"])
        self.defaults.supplier_group = "Default Group"
        self.group_visible = False
        self.assertIsNone(self.options()["supplier_creation"])
        self.group_visible = True
        self.assertIsNotNone(self.options()["supplier_creation"])
        self.assertEqual(self.create(), {"status": "created", "supplier": RESULT})
        self.assertEqual(self.saved.supplier_group, "Default Group")

    def test_parent_supplier_group_default_blocks_creation_not_saved_selection(self):
        self.defaults.supplier_group = "Parent Group"
        options = self.options()
        self.assertIsNone(options["supplier_creation"])
        self.assertEqual(options["suppliers"], [{"name": "Saved Supplier"}])
        self.assertTrue(options["can_create"])
        with self.assertRaises(Denied):
            self.create()
        self.native.insert.assert_not_called()

    def test_group_default_is_rechecked_on_mutation(self):
        self.defaults.supplier_group = "Default Group"
        self.assertIsNotNone(self.options()["supplier_creation"])
        self.supplier_groups[0].is_group = 1
        with self.assertRaises(Denied):
            self.create()
        self.native.insert.assert_not_called()

    def test_inserts_supplier_as_session_user_without_receipt_or_stock_mutation(self):
        self.assertEqual(self.create(), {"status": "created", "supplier": RESULT})
        self.native.insert.assert_called_once_with()
        self.assertEqual(self.saved.owner, "pha@example.test")
        self.assertNotIn("name", self.data)
        self.assertEqual(self.frappe.get_doc.call_args.args, ("Supplier", "Med Supply"))
        self.frappe.db.commit.assert_not_called()
        self.frappe.db.rollback.assert_not_called()

    def test_effective_document_create_and_user_permission_are_required(self):
        self.frappe.has_permission.side_effect = (
            lambda dt, ptype, doc=None, **_: (dt, ptype) != ("Supplier", "create") or doc is None
        )
        self.assertIsNone(self.options()["supplier_creation"])
        self.frappe.has_permission.side_effect = None
        self.frappe.permissions.has_user_permission.return_value = False
        with self.assertRaises(Denied):
            self.create()
        self.native.insert.assert_not_called()

    def test_options_require_effective_supplier_document_read(self):
        self.frappe.has_permission.side_effect = (
            lambda dt, ptype, doc=None, **_: (dt, ptype) != ("Supplier", "read") or doc is None
        )
        self.assertIsNone(self.options()["supplier_creation"])
        with self.assertRaises(Denied):
            self.create()
        self.native.insert.assert_not_called()

    def test_supplier_allowlist_for_receipts_keeps_saved_selection_only(self):
        permissions = [Row(doc="Saved Supplier", applicable_for="Purchase Receipt")]
        self.frappe.permissions.get_user_permissions.return_value = {"Supplier": permissions}
        self.frappe.permissions.get_allowed_docs_for_doctype.return_value = {"Saved Supplier"}
        options = self.options()
        self.assertEqual(options["suppliers"], [{"name": "Saved Supplier"}])
        self.assertIsNone(options["supplier_creation"])
        with self.assertRaises(Denied):
            self.create()
        self.native.insert.assert_not_called()

    def test_retry_returns_authorized_existing_supplier_not_created(self):
        self.assertEqual(self.create(), {"status": "created", "supplier": RESULT})
        self.assertEqual(self.create(), {"status": "existing", "supplier": RESULT})
        self.native.insert.assert_called_once_with()

    def test_collision_with_unreadable_existing_supplier_uses_generic_denial(self):
        self.create()
        self.visible = False
        with self.assertRaises(Denied) as caught:
            self.create()
        self.assertNotIn("Med Supply", str(caught.exception))
        self.native.insert.assert_called_once_with()

    def test_disabled_or_internal_collisions_are_not_receipt_selections(self):
        self.create()
        for field in ("disabled", "is_internal_supplier"):
            with self.subTest(field=field), patch.dict(self.saved, {field: 1}), self.assertRaises(Denied):
                self.create()
        self.native.insert.assert_called_once_with()

    def test_existing_match_requires_effective_supplier_document_read(self):
        self.create()
        self.frappe.has_permission.side_effect = (
            lambda dt, ptype, doc=None, **_: (dt, ptype) != ("Supplier", "read") or doc is None
        )
        with self.assertRaises(Denied):
            self.create()
        self.native.insert.assert_called_once_with()

    def test_duplicate_race_rolls_back_before_rechecking_and_never_reinserts(self):
        def collide():
            self.frappe.local.message_log.append("private native duplicate message")
            raise Duplicate("private native duplicate message")

        self.native.insert.side_effect = collide

        def winner_after_rollback():
            self.saved = Row(RESULT, disabled=0, is_internal_supplier=0)
            self.frappe.db.get_value.return_value = self.saved.name

        self.frappe.db.rollback.side_effect = winner_after_rollback
        self.assertEqual(self.create(), {"status": "existing", "supplier": RESULT})
        self.native.insert.assert_called_once_with()
        self.frappe.db.rollback.assert_called_once_with()
        self.assertEqual(self.frappe.local.message_log, [])

    def test_unavailable_after_insert_and_unexpected_native_id_do_not_succeed(self):
        self.visible = False
        with self.assertRaises(Denied):
            self.create()
        self.frappe.db.rollback.assert_called_once_with()
        self.frappe.db.get_value.return_value = None
        self.visible = True
        self.native.insert.side_effect = lambda: Row(name="SUP-0001", supplier_name="Med Supply")
        with self.assertRaises(Denied):
            self.create()
        self.assertEqual(self.frappe.db.rollback.call_count, 2)

    def test_native_insert_exception_rolls_back_and_discards_native_message(self):
        def fail():
            self.insert()
            self.frappe.local.message_log.append("private account name")
            raise Invalid("private account name")

        self.native.insert.side_effect = fail
        self.frappe.db.rollback.side_effect = lambda: setattr(self, "saved", None)
        with self.assertRaises(RuntimeError) as caught:
            self.create()
        self.assertIsNone(self.saved)
        self.assertNotIn("private account name", str(caught.exception))
        self.assertEqual(self.frappe.local.message_log, [])
        self.frappe.db.rollback.assert_called_once_with()

    def test_native_insert_permission_failure_rolls_back_and_stays_generic(self):
        self.native.insert.side_effect = Denied("private supplier")
        with self.assertRaises(Denied) as caught:
            self.create()
        self.assertNotIn("private supplier", str(caught.exception))
        self.frappe.db.rollback.assert_called_once_with()

    def test_duplicate_with_no_accessible_winner_rolls_back_and_stays_generic(self):
        self.native.insert.side_effect = Duplicate("private supplier")
        with self.assertRaises(Denied) as caught:
            self.create()
        self.assertNotIn("private supplier", str(caught.exception))
        self.frappe.db.rollback.assert_called_once_with()
        self.native.insert.assert_called_once_with()
