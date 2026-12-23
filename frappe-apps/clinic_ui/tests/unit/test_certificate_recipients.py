import unittest
from types import SimpleNamespace
from unittest.mock import Mock

from clinic_ui.runtime.certificate_access import UnverifiedAccess
from clinic_ui.runtime import certificate_recipients
from clinic_ui.runtime.certificate_recipients import resolve_recipients
from clinic_ui.runtime.frappe_gateway import Gateway


class Missing(Exception):
    pass


class CertificateRecipientsTests(unittest.TestCase):
    def setUp(self):
        self.a = "cashier-a@example.test"
        self.b = "cashier-b@example.test"
        self.company = SimpleNamespace(name="Clinic", is_group=0)
        self.group = {"doctype": "User Group", "name": "Clinic Cashier",
                      "user_group_members": [self.member(self.b), self.member(self.a)]}
        self.roles = {
            self.a: [("User", "roles", "Clinic Cashier")],
            self.b: [("User", "roles", "Clinic Cashier"), ("User", "roles", "Pharmacist")],
        }
        self.accounts = {
            user: {"name": user, "enabled": 1, "user_type": "System User", "follow_shared_documents": 0}
            for user in self.roles
        }
        self.cache = dict.fromkeys(self.roles, 0)
        self.denied = set()
        self.masked = set()
        self.fields = {
            "Company": {"is_group": SimpleNamespace(fieldname="is_group", permlevel=0)},
            "User Group": {"user_group_members": SimpleNamespace(
                fieldname="user_group_members", fieldtype="Table MultiSelect",
                options="User Group Member", permlevel=0,
            )},
            "User Group Member": {"user": SimpleNamespace(
                fieldname="user", fieldtype="Link", options="User", permlevel=0,
            )},
        }
        self.frappe = SimpleNamespace(
            session=SimpleNamespace(user="doctor@example.test"),
            db=SimpleNamespace(count=Mock(return_value=1), get_value=self.get_value, get_values=self.get_values),
            get_doc=self.get_doc, get_list=lambda *_, **__: [self.company],
            get_all=self.get_all, get_meta=self.get_meta, get_cached_value=self.get_cached_value,
            has_permission=self.has_permission,
            permissions=SimpleNamespace(has_permission=self.has_permission),
            DoesNotExistError=Missing, PermissionError=PermissionError,
        )
        self.gateway = Mock(frappe=self.frappe, site="clinic.test")
        self.gateway.setting.return_value = {
            "CAS": ["Accounts User", "Clinic Cashier"], "PHA": ["Pharmacist"],
        }
        for method in ("_clinical_master_permission", "_fields_readable", "_staff_fields_authorized"):
            getattr(self.gateway, method).side_effect = getattr(Gateway, method).__get__(self.gateway)

    def member(self, user):
        return {"doctype": "User Group Member", "parent": "Clinic Cashier", "parenttype": "User Group",
                "parentfield": "user_group_members", "user": user}

    def get_doc(self, doctype, name):
        self.assertIn(doctype, ("Company", "User Group"))
        if (doctype, name) == ("Company", "Clinic"):
            return self.company
        if (doctype, name) == ("User Group", "Clinic Cashier") and self.group:
            return self.group
        raise Missing

    def get_meta(self, doctype):
        fields = self.fields[doctype]
        return SimpleNamespace(
            get_field=fields.get, istable=int(doctype == "User Group Member"),
            get_permlevel_access=lambda *_args, **_kwargs: (0,),
            get_masked_fields=lambda **_: [
                field for name, field in fields.items() if (doctype, name) in self.masked
            ],
        )

    def has_permission(self, doctype, *, ptype, doc=None, parent_doctype=None, user=None, **_):
        self.assertNotEqual(doctype, "User")
        self.assertEqual(ptype, "read")
        if doctype == "User Group Member":
            self.assertEqual(parent_doctype, "User Group")
            if doc is not None and doc["user"] in self.denied:
                return False
        return doctype not in self.denied and (doctype, user) not in self.denied

    def get_all(self, doctype, **_):
        if doctype == "Company":
            return [{"name": "Clinic", "is_group": 0}]
        self.assertEqual(doctype, "User Permission")
        return []

    def get_value(self, doctype, user, fields, *, as_dict=False, cache):
        self.assertEqual((doctype, as_dict, cache), ("User", True, False))
        account = self.accounts.get(user)
        if account:
            return {field: account[field] for field in fields}
        return None

    def get_values(self, doctype, filters, fields, *, cache):
        self.assertEqual((doctype, cache), ("Has Role", False))
        fields = [fields] if isinstance(fields, str) else fields
        rows = []
        for parenttype, parentfield, role in self.roles[filters["parent"]]:
            row = dict(parent=filters["parent"], parenttype=parenttype, parentfield=parentfield, role=role)
            if all(row[key].casefold() == value.casefold() for key, value in filters.items()):
                rows.append(tuple(row[field] for field in fields))
        return rows

    def get_cached_value(self, doctype, user, field):
        self.assertEqual((doctype, field), ("User", "follow_shared_documents"))
        return self.cache.get(user)

    def resolve(self, company="Clinic"):
        return resolve_recipients(self.gateway, company)

    def assert_unverified(self, company="Clinic"):
        with self.assertRaises(UnverifiedAccess) as failure:
            self.resolve(company)
        self.assertNotIn(self.a, str(failure.exception))
        self.assertNotIn(self.b, str(failure.exception))

    def test_returns_complete_sorted_roster_with_mixed_cas_map_and_dual_workspace_cashier(self):
        self.assertEqual(self.resolve(), (self.a, self.b))

    def test_doctor_without_company_read_resolves_verified_cashiers(self):
        self.denied.add(("Company", self.frappe.session.user))
        self.frappe.get_list = Mock(return_value=[])
        self.assertEqual(self.resolve(), (self.a, self.b))
        self.frappe.get_list.assert_not_called()
        self.frappe.db.count.assert_called_once_with("Company", {"is_group": 0})

    def test_requires_exact_encounter_company_even_without_doctor_company_read(self):
        self.denied.add(("Company", self.frappe.session.user))
        self.assertEqual(self.resolve(), (self.a, self.b))
        self.assert_unverified("Another Clinic")

    def test_requires_one_operating_company(self):
        for count in (0, 2, True, 1.0, "1", None):
            with self.subTest(count=count):
                self.frappe.db.count.return_value = count
                self.assert_unverified()

    def test_company_count_failure_is_unverified(self):
        self.frappe.db.count.side_effect = RuntimeError("count unavailable")
        self.assert_unverified()

    def test_rechecks_cashiers_native_company_read_after_drift(self):
        self.denied.add(("Company", self.frappe.session.user))
        self.assertEqual(self.resolve(), (self.a, self.b))
        self.denied.add(("Company", self.b))
        self.assert_unverified()

    def test_rejects_missing_or_wrong_group(self):
        self.group["name"] = "Another Group"
        self.assert_unverified()
        self.group = None
        self.assert_unverified()

    def test_rejects_unreadable_parent_children_or_masked_fields(self):
        for denied in ("User Group", "User Group Member", self.b):
            with self.subTest(denied=denied):
                self.denied = {denied}
                self.assert_unverified()
        self.denied.clear()
        for field in (("User Group", "user_group_members"), ("User Group Member", "user")):
            with self.subTest(field=field):
                self.masked = {field}
                self.assert_unverified()

    def test_rejects_wrong_child_link_metadata_and_wrong_parent(self):
        child = self.fields["User Group Member"]["user"]
        child.options = "Role"
        self.assert_unverified()
        child.options = "User"
        self.group["user_group_members"][0]["parent"] = "Another Group"
        self.assert_unverified()

    def test_rejects_empty_duplicate_missing_and_everyone_members(self):
        self.roles["Everyone"] = self.roles[self.a]
        self.accounts["Everyone"] = {**self.accounts[self.a], "name": "Everyone"}
        self.cache["Everyone"] = 0
        for rows in ([], [self.member(self.a), self.member(self.a)], [self.member("")],
                     [self.member("Everyone")]):
            with self.subTest(rows=rows):
                self.group["user_group_members"] = rows
                self.assert_unverified()

    def test_existing_evidence_rejects_disabled_missing_and_non_system_user(self):
        account = self.accounts[self.b]
        self.accounts[self.b] = {**account, "enabled": 0}
        self.assert_unverified()
        self.accounts[self.b] = {**account, "user_type": "Website User"}
        self.assert_unverified()
        del self.accounts[self.b]
        self.assert_unverified()

    def test_exact_direct_cashier_role_needed_even_if_other_cas_role_qualifies(self):
        other_role = ("User", "roles", "Accounts User")
        for rows in (
            [other_role],
            [other_role, ("User", "wrong_field", "Clinic Cashier")],
            [other_role, ("Role Profile", "roles", "Clinic Cashier")],
            [other_role, ("User", "Roles", "Clinic Cashier")],
            [("User", "roles", "Clinic Cashier")] * 2,
        ):
            with self.subTest(rows=rows):
                self.roles[self.b] = rows
                self.assert_unverified()

    def test_requires_clinic_cashier_role_in_cas_map_and_native_finance_read(self):
        self.gateway.setting.return_value = {"CAS": ["Accounts User"]}
        self.assert_unverified()
        self.gateway.setting.return_value = {"CAS": ["Accounts User", "Clinic Cashier"]}
        self.denied = {"Sales Invoice"}
        self.assert_unverified()

    def test_stored_and_cached_follow_must_both_be_off(self):
        self.accounts[self.b]["follow_shared_documents"] = 1
        self.assert_unverified()
        self.accounts[self.b]["follow_shared_documents"] = 0
        for cached in (1, None):
            with self.subTest(cached=cached):
                self.cache[self.b] = cached
                self.assert_unverified()

    def test_reprint_actor_ignores_follow_and_other_members_eligibility_but_not_row_access(self):
        self.frappe.session.user = self.b
        self.cache[self.b] = 1
        self.accounts[self.b]["follow_shared_documents"] = 1
        self.accounts[self.a]["enabled"] = 0
        self.assertEqual(certificate_recipients.authorize_reprint_actor(self.gateway, self.b), "Clinic")
        self.denied.add(self.a)
        with self.assertRaises(UnverifiedAccess):
            certificate_recipients.authorize_reprint_actor(self.gateway, self.b)

    def test_reprint_actor_still_requires_permission_filtered_company_list(self):
        self.frappe.session.user = self.b
        self.frappe.get_list = Mock(return_value=[])
        with self.assertRaises(UnverifiedAccess):
            certificate_recipients.authorize_reprint_actor(self.gateway, self.b)

    def test_reprint_actor_must_match_session_and_have_current_direct_cashier_role_and_membership(self):
        with self.assertRaises(UnverifiedAccess):
            certificate_recipients.authorize_reprint_actor(self.gateway, self.b)
        self.frappe.session.user = self.b
        self.roles[self.b] = [("User", "roles", "Accounts User")]
        with self.assertRaises(UnverifiedAccess):
            certificate_recipients.authorize_reprint_actor(self.gateway, self.b)
        self.roles[self.b] = [("User", "roles", "Clinic Cashier")]
        self.group["user_group_members"] = [self.member(self.a)]
        with self.assertRaises(UnverifiedAccess):
            certificate_recipients.authorize_reprint_actor(self.gateway, self.b)
