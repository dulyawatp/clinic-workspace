from types import SimpleNamespace
import unittest
from unittest.mock import patch

from clinic_ui.core import owner_clinic_role_assignment as assignment
from clinic_ui.core.policy import is_supplemental_only_role
from clinic_ui.runtime import owner_assignment_freshness, staff_creation_freshness
from clinic_ui.runtime.frappe_gateway import Gateway


ACTOR = "custom@example.test"
TARGET = "worker@example.test"
ACTOR_ROLE = "Custom Staff Editor"
BATCH_READER = "Clinic Pharmacy Batch Reader"
PAYMENT_METHOD_SELECTOR = "Clinic Pharmacy Payment Method Selector"
ACCOUNT_READER = "Clinic Pharmacy Account Reader"
DISPENSING_KEY = "PHA_DISPENSING_LINK"
DISPENSING_ROLE = "Clinic Pharmacy Dispensing Link"
DISPENSING_DEFINITION = {
    "role": DISPENSING_ROLE, "desk_access": 0, "permlevel": 0, "if_owner": True,
    "permissions": {"Delivery Note": {"read": True}},
    "additional_permissions": [{
        "doctype": "Delivery Note", "permlevel": 2, "if_owner": False,
        "read": True, "write": True,
    }],
}
OWN_SUBMIT_KEY = "DOC_OWN_MEDICATION_SUBMITTER"
OWN_SUBMIT_ROLE = "Clinic Doctor Own Medication Submitter"
OWN_SUBMIT_DEFINITION = {
    "role": OWN_SUBMIT_ROLE, "desk_access": 0, "permlevel": 0, "if_owner": True,
    "permissions": {"Medication Request": {"read": True, "write": True, "submit": True}},
}


def _dispensing_release(**kwargs):
    return assignment.release_catalog_definition(
        include_creator=True, include_pharmacy=True, include_batch_reader=True,
        include_payment_method_selector=True, include_account_reader=True,
        include_customer_selector=True, include_item_reader=True,
        include_account_selector=True, include_cashier_posting=True,
        include_medication_catalog=True, **kwargs,
    )


def _pharmacy_release(*, include_batch_reader, include_payment_method_selector=False, include_account_reader=False):
    release = assignment.release_catalog_definition(include_creator=True)
    reviewed = assignment.site_catalog_definition()
    release.update({key: reviewed[key] for key in ("PHA_BATCH_CREATOR", "PHA_PURCHASING")})
    if include_batch_reader:
        release["PHA_BATCH_READER"] = {
            "role": BATCH_READER, "desk_access": 0, "permlevel": 0,
            "permissions": {"Batch": {"read": True}},
        }
    if include_payment_method_selector:
        release["PHA_PAYMENT_METHOD_SELECTOR"] = {
            "role": PAYMENT_METHOD_SELECTOR, "desk_access": 0, "permlevel": 0,
            "permissions": {"Mode of Payment": {"select": True}},
        }
    if include_account_reader:
        release["PHA_ACCOUNT_READER"] = {
            "role": ACCOUNT_READER, "desk_access": 0, "permlevel": 0,
            "permissions": {"Account": {"read": True}},
        }
    return release


class _Meta:
    def __init__(self, fields, permissions=()):
        self.fields = fields
        self.permissions = permissions

    def get_field(self, name):
        return self.fields[name]

    def get_permlevel_access(self, ptype, parenttype=None, *, user):
        return (0, 1) if user == ACTOR else ()


class NativeOwnerAssignmentPolicyTests(unittest.TestCase):
    def setUp(self):
        role = {"role": ACTOR_ROLE, "permlevel": 0, "if_owner": 0,
                "read": 1, "write": 1}
        field_grant = dict(role, permlevel=1)
        self.locked = {
            "database_facts_match": True, "actor": ACTOR, "target": TARGET,
            "actor_roles": (ACTOR_ROLE,), "target_roles": (),
            "catalog": {key: (definition["role"],)
                        for key, definition in assignment.release_catalog_definition().items()},
            "user_permissions": (role, field_grant),
        }
        self.policy = {
            "user_permission_rules": (), "custom_permission_types": (),
            "employee_linked": False, "portal_linked": False, "role_fields_match": True,
        }
        self.user_meta = _Meta({
            "roles": SimpleNamespace(fieldtype="Table", options="Has Role",
                                     permlevel=1, read_only=1),
        }, (role.copy(), field_grant.copy()))
        self.role_meta = _Meta({
            "role": SimpleNamespace(fieldtype="Link", options="Role",
                                    permlevel=0, read_only=0),
        })
        self.doc = SimpleNamespace(
            doctype="User", name=TARGET, email=TARGET, roles=[], meta=self.user_meta,
            get_all_children=lambda **kwargs: [],
        )
        self.user_permissions = {}
        self.permission_types = {}
        self.native_roles = [ACTOR_ROLE, "All", "Guest", "Desk User"]
        self.native_rights = {"read": 1, "write": 1}
        self.permission_calls = []
        self.share_only = False
        self.impersonate_share = False
        self.has_role_denied = False
        self.actor = SimpleNamespace(user=ACTOR)
        self.gateway = Gateway(SimpleNamespace(
            session=self.actor,
            db=SimpleNamespace(
                _conn=SimpleNamespace(cursor=lambda: SimpleNamespace(close=lambda: None)),
                get_value=lambda *args: None,
            ),
            get_meta=lambda doctype: {"User": self.user_meta, "Has Role": self.role_meta}[doctype],
            get_doc=lambda *args, **kwargs: self.doc,
            get_roles=lambda user: self.native_roles if user == ACTOR else ["All", "Guest", "Desk User"],
            has_permission=self._has_permission,
            permissions=SimpleNamespace(
                get_role_permissions=lambda *args, **kwargs: self.native_rights,
                get_user_permissions=lambda user: self.user_permissions,
                get_doctype_ptype_map=lambda: self.permission_types,
            ),
        ))

    def _has_permission(self, doctype, /, **kwargs):
        self.assertLessEqual(set(kwargs), {
            "ptype", "doc", "user", "parent_doctype", "ignore_share_permissions",
        })
        self.permission_calls.append((doctype, kwargs))
        if doctype == "Has Role":
            return not self.has_role_denied and kwargs.get("parent_doctype") == "User"
        if kwargs["ptype"] == "impersonate":
            return self.impersonate_share
        return not (self.share_only and kwargs.get("ignore_share_permissions"))

    def assert_attested(self, expected):
        with (
            patch.object(owner_assignment_freshness, "lock_assignment_native_policy_facts",
                         return_value=self.policy, create=True),
            patch.object(staff_creation_freshness, "staff_reviewed_assignment_user_permissions_current",
                         return_value=True),
        ):
            result = self.gateway.owner_assignment_native_policy_attested(
                self.locked, actor=ACTOR, target=TARGET
            )
        self.assertIs(result, expected)

    def test_requires_direct_user_and_native_child_permissions_as_session_actor(self):
        self.assert_attested(True)
        for ptype in ("read", "write"):
            self.assertIn(("User", {
                "ptype": ptype, "doc": self.doc, "user": ACTOR,
                "ignore_share_permissions": True,
            }), self.permission_calls)
            self.assertIn(("Has Role", {
                "ptype": ptype, "parent_doctype": "User", "user": ACTOR,
            }), self.permission_calls)

    def test_denies_share_only_even_when_child_check_can_fall_back_to_shares(self):
        self.share_only = True
        self.assert_attested(False)

    def test_denies_missing_native_child_permission(self):
        self.has_role_denied = True
        self.assert_attested(False)

    def test_denies_mismatched_session(self):
        self.actor.user = TARGET
        self.assert_attested(False)
        self.assertEqual(self.permission_calls, [])

    def test_denies_cached_role_or_permission_discrepancy(self):
        self.native_roles.append("Stale Role")
        self.assert_attested(False)
        self.native_roles.pop()
        self.native_rights["write"] = 0
        self.assert_attested(False)
        self.native_rights["write"] = 1
        self.user_meta.permissions[1]["write"] = 0
        self.assert_attested(False)

    def test_denies_missing_locked_direct_role_field_grant(self):
        self.user_meta.permissions = self.locked["user_permissions"][:1]
        self.locked["user_permissions"] = self.user_meta.permissions
        self.assert_attested(False)

    def test_denies_cached_roles_field_when_locked_definition_disagrees(self):
        self.policy["role_fields_match"] = False
        self.assert_attested(False)

    def test_denies_db_or_cached_applicable_user_permission(self):
        self.policy["user_permission_rules"] = ({"allow": "User", "applicable_for": None},)
        self.assert_attested(False)
        self.policy["user_permission_rules"] = ()
        self.user_permissions["User"] = [{"doc": TARGET, "applicable_for": None}]
        self.assert_attested(False)

    def test_denies_db_or_cached_custom_permission_type(self):
        self.policy["custom_permission_types"] = ("User",)
        self.assert_attested(False)
        self.policy["custom_permission_types"] = ()
        self.permission_types["Has Role"] = ["custom"]
        self.assert_attested(False)

    def _reviewed_impersonate_definition(self):
        self.policy["custom_permission_types"] = (("user_impersonate", "User", "impersonate", 0),)
        self.permission_types["User"] = ["impersonate"]
        self.native_rights["impersonate"] = 0
        for row in (*self.locked["user_permissions"], *self.user_meta.permissions):
            row["impersonate"] = 0

    def test_accepts_only_reviewed_impersonate_definition_with_zero_effective_grants(self):
        self._reviewed_impersonate_definition()
        self.assert_attested(True)

    def test_denies_enabled_or_malformed_impersonate_for_owner_target_or_release_roles(self):
        self._reviewed_impersonate_definition()
        self.locked["target_roles"] = ("Item Manager",)
        self.doc.roles = [SimpleNamespace(role="Item Manager")]
        self.gateway.frappe.get_roles = lambda user: (
            self.native_roles if user == ACTOR else ["Item Manager", "All", "Guest", "Desk User"]
        )
        self.assert_attested(True)
        original = self.locked["user_permissions"]
        for role in (ACTOR_ROLE, "Item Manager", "Clinic Reception Patient Reader"):
            for value in (1, "0", None):
                with self.subTest(role=role, value=value):
                    row = dict(original[0], role=role, impersonate=value)
                    self.locked["user_permissions"] = (*original, row)
                    self.user_meta.permissions = self.locked["user_permissions"]
                    self.assert_attested(False)

    def test_denies_permission_type_cache_mismatch_or_cached_impersonate_grant(self):
        self._reviewed_impersonate_definition()
        self.permission_types.clear()
        self.assert_attested(False)
        self.permission_types["User"] = ["impersonate"]
        self.native_rights["impersonate"] = 1
        self.assert_attested(False)
        self.native_rights["impersonate"] = 0
        self.user_meta.permissions[0]["impersonate"] = 1
        self.assert_attested(False)

    def test_screens_creator_for_impersonation_only_in_opted_in_release(self):
        self._reviewed_impersonate_definition()
        creator = "Clinic Reception Patient Creator"
        self.user_meta.permissions += ({"role": creator, "impersonate": 1},)
        self.assert_attested(True)
        self.locked["catalog"]["REC_PATIENT_CREATOR"] = (creator,)
        self.assert_attested(False)

    def test_reception_target_requires_exact_mapping_and_safe_effects(self):
        role = "Healthcare Administrator"
        self.doc.roles = [SimpleNamespace(role=role)]
        self.doc.enabled, self.doc.user_type = 1, "System User"
        for field in ("role_profile_name", "role_profiles", "user_emails",
                      "user_image", "banner_image", "social_logins"):
            setattr(self.doc, field, None)
        conf = {
            "clinic_ui_owner_role_assignment_catalog": assignment.release_catalog_definition(include_creator=True),
            "clinic_ui_production_role_map": {"REC": [role]},
            "clinic_ui_owner_assignable_roles": {"REC": [role]},
        }
        rows = [{"role": role, "parent": "Patient", "read": 1}]
        self.gateway.frappe.permissions.get_all_perms = lambda name: rows
        self.gateway.frappe.permissions.get_rights = lambda doctype: ["read"]
        with (
            patch.object(self.gateway, "setting", side_effect=conf.get),
            patch.object(self.gateway, "_staff_role_document", return_value=self.doc),
            patch.object(self.gateway, "owner_roles_keep_desk", return_value=True),
            patch.object(staff_creation_freshness, "staff_role_edit_native_effects_safe", return_value=True),
        ):
            role_map = {"REC": (role,)}
            self.assertEqual(
                self.gateway.owner_assignment_target(TARGET, ACTOR, role_map, lock=True),
                (self.doc, [role]),
            )
            for mapping in (
                {"REC": [role], "ADM": [role.lower()]},
                {"REC": [role + " "]},
                {"CAS": [role]},
            ):
                conf["clinic_ui_owner_assignable_roles"] = mapping
                with self.assertRaises(ValueError):
                    self.gateway.owner_assignment_target(TARGET, ACTOR, role_map, lock=True)
            conf["clinic_ui_owner_assignable_roles"] = {"REC": [role]}
            conf["clinic_ui_production_role_map"]["ADM"] = [role.lower()]
            with self.assertRaises(ValueError):
                self.gateway.owner_assignment_target(TARGET, ACTOR, role_map, lock=True)
            conf["clinic_ui_production_role_map"].pop("ADM")
            with self.assertRaises(ValueError):
                self.gateway.owner_assignment_target(ACTOR, ACTOR, role_map, lock=True)
            rows[0]["parent"] = "User Permission"
            with self.assertRaises(ValueError):
                self.gateway.owner_assignment_target(TARGET, ACTOR, role_map, lock=True)

    def test_pharmacy_target_requires_exact_mappings_in_five_key_release(self):
        self._assert_pharmacy_target_mappings(include_batch_reader=False)

    def test_pharmacy_target_requires_exact_mappings_in_reader_release(self):
        self._assert_pharmacy_target_mappings(include_batch_reader=True)

    def test_pharmacy_target_requires_exact_mappings_in_payment_method_selector_release(self):
        self._assert_pharmacy_target_mappings(include_batch_reader=True, include_payment_method_selector=True)

    def test_pharmacy_target_requires_exact_mappings_in_account_reader_release(self):
        self._assert_pharmacy_target_mappings(
            include_batch_reader=True, include_payment_method_selector=True, include_account_reader=True,
        )

    def _assert_pharmacy_target_mappings(
        self, *, include_batch_reader, include_payment_method_selector=False, include_account_reader=False,
    ):
        role = "Stock Manager"
        supplement = "Clinic Pharmacy Batch Creator"
        valid_roles = [role, supplement]
        if include_batch_reader:
            valid_roles.append(BATCH_READER)
        if include_payment_method_selector:
            valid_roles.append(PAYMENT_METHOD_SELECTOR)
        if include_account_reader:
            valid_roles.append(ACCOUNT_READER)
        self.doc.enabled, self.doc.user_type = 1, "System User"
        for field in ("role_profile_name", "role_profiles", "user_emails",
                      "user_image", "banner_image", "social_logins"):
            setattr(self.doc, field, None)
        production = "clinic_ui_production_role_map"
        assignable = "clinic_ui_owner_assignable_roles"
        conf = {
            "clinic_ui_owner_role_assignment_catalog": _pharmacy_release(
                include_batch_reader=include_batch_reader,
                include_payment_method_selector=include_payment_method_selector,
                include_account_reader=include_account_reader,
            ),
            production: {"PHA": [role]},
            assignable: {"PHA": [role]},
        }
        self.gateway.frappe.permissions.get_all_perms = lambda name: []
        with (
            patch.object(self.gateway, "setting", side_effect=conf.get),
            patch.object(self.gateway, "_staff_role_document", return_value=self.doc),
            patch.object(self.gateway, "owner_roles_keep_desk", return_value=True),
            patch.object(staff_creation_freshness, "staff_role_edit_native_effects_safe", return_value=True),
        ):
            for lock in (False, True):
                with self.subTest(lock=lock):
                    self.doc.roles = [SimpleNamespace(role=name) for name in valid_roles]
                    self.assertEqual(
                        self.gateway.owner_assignment_target(TARGET, ACTOR, {"PHA": (role,)}, lock=lock),
                        (self.doc, valid_roles),
                    )
                    for setting in (production, assignable, None):
                        for mapping in (
                            {"CAS": [role]},
                            {"PHA": [role.lower()]},
                            {"PHA": [role], "CAS": [role.lower()]},
                            {"PHA": [role], "CAS": [supplement.lower()]},
                            {"PHA": [role], "CAS": [BATCH_READER]},
                            {"PHA": [role], "CAS": [BATCH_READER.lower()]},
                            {"PHA": [role], "CAS": [PAYMENT_METHOD_SELECTOR.lower()]},
                            {"PHA": [role, PAYMENT_METHOD_SELECTOR]},
                            {"PHA": [role], "CAS": [ACCOUNT_READER.lower()]},
                            {"PHA": [role, ACCOUNT_READER]},
                            {"PHA": [role, "Reception"]},
                        ):
                            with self.subTest(setting=setting, mapping=mapping):
                                if setting is not None:
                                    conf[setting] = mapping
                                with self.assertRaisesRegex(ValueError, "ineligible target"):
                                    self.gateway.owner_assignment_target(
                                        TARGET, ACTOR, mapping if setting is None else {"PHA": (role,)},
                                        lock=lock,
                                    )
                                if setting is not None:
                                    conf[setting] = {"PHA": [role]}
                    invalid_roles = [(role.lower(),), (role, "Reception"), (supplement,)]
                    if include_batch_reader:
                        invalid_roles.extend(((BATCH_READER,), (role, BATCH_READER.lower())))
                    for roles in invalid_roles:
                        with self.subTest(roles=roles):
                            self.doc.roles = [SimpleNamespace(role=name) for name in roles]
                            with self.assertRaisesRegex(ValueError, "ineligible target"):
                                self.gateway.owner_assignment_target(TARGET, ACTOR, {"PHA": (role,)}, lock=lock)

    def test_medication_catalog_pharmacy_target_keeps_exact_stock_manager_lane(self):
        release = assignment.release_catalog_definition(
            include_creator=True, include_pharmacy=True, include_batch_reader=True,
            include_payment_method_selector=True, include_account_reader=True,
            include_customer_selector=True, include_item_reader=True,
            include_account_selector=True, include_cashier_posting=True,
            include_medication_catalog=True,
        )
        role = "Stock Manager"
        valid_roles = [
            role, "Clinic Pharmacy Purchasing", "Clinic Pharmacy Medication Creator",
            "Clinic Pharmacy Dosage Form Reader",
        ]
        self.doc.enabled, self.doc.user_type = 1, "System User"
        for field in ("role_profile_name", "role_profiles", "user_emails",
                      "user_image", "banner_image", "social_logins"):
            setattr(self.doc, field, None)
        production = "clinic_ui_production_role_map"
        assignable = "clinic_ui_owner_assignable_roles"
        conf = {
            "clinic_ui_owner_role_assignment_catalog": release,
            production: {"PHA": [role], "DOC": ["Physician"]},
            assignable: {"PHA": [role]},
        }
        self.gateway.frappe.permissions.get_all_perms = lambda name: []
        with (
            patch.object(self.gateway, "setting", side_effect=conf.get),
            patch.object(self.gateway, "_staff_role_document", return_value=self.doc),
            patch.object(self.gateway, "owner_roles_keep_desk", return_value=True),
            patch.object(staff_creation_freshness, "staff_role_edit_native_effects_safe", return_value=True),
        ):
            for lock in (False, True):
                with self.subTest(lock=lock):
                    self.doc.roles = [SimpleNamespace(role=name) for name in valid_roles]
                    self.assertEqual(
                        self.gateway.owner_assignment_target(TARGET, ACTOR, {"PHA": (role,)}, lock=lock),
                        (self.doc, valid_roles),
                    )
                for setting in (production, assignable, None):
                    for mapping in (
                        {"PHA": [role], "DOC": ["Clinic Pharmacy Medication Creator"]},
                        {"PHA": [role, "Clinic Pharmacy Medication Creator"]},
                        {"DOC": ["Physician"], "CAS": ["Clinic Doctor Item Reader"]},
                    ):
                        with self.subTest(lock=lock, setting=setting, mapping=mapping):
                            if setting is not None:
                                conf[setting] = mapping
                            with self.assertRaisesRegex(ValueError, "ineligible target"):
                                self.gateway.owner_assignment_target(
                                    TARGET, ACTOR,
                                    mapping if setting is None else {"PHA": (role,)},
                                    lock=lock,
                                )
                            if setting is not None:
                                conf[setting] = (
                                    {"PHA": [role], "DOC": ["Physician"]}
                                    if setting == production else {"PHA": [role]}
                                )
                for target_roles in (
                    (role, "Clinic Doctor Medication Reader"),
                    (role, "Clinic Pharmacy Medication Creator", "Clinic Doctor Item Reader"),
                    ("Clinic Pharmacy Medication Creator",),
                    (role.lower(),),
                ):
                    with self.subTest(lock=lock, target_roles=target_roles):
                        self.doc.roles = [SimpleNamespace(role=name) for name in target_roles]
                        with self.assertRaisesRegex(ValueError, "ineligible target"):
                            self.gateway.owner_assignment_target(
                                TARGET, ACTOR, {"PHA": (role,)}, lock=lock,
                            )

    def test_medication_catalog_doctor_target_requires_exact_physician_mapping(self):
        release = assignment.release_catalog_definition(
            include_creator=True, include_pharmacy=True, include_batch_reader=True,
            include_payment_method_selector=True, include_account_reader=True,
            include_customer_selector=True, include_item_reader=True,
            include_account_selector=True, include_cashier_posting=True,
            include_medication_catalog=True,
        )
        physician = "Physician"
        medication_reader = "Clinic Doctor Medication Reader"
        item_reader = "Clinic Doctor Item Reader"
        self.doc.enabled, self.doc.user_type = 1, "System User"
        for field in ("role_profile_name", "role_profiles", "user_emails",
                      "user_image", "banner_image", "social_logins"):
            setattr(self.doc, field, None)
        production = "clinic_ui_production_role_map"
        assignable = "clinic_ui_owner_assignable_roles"
        conf = {
            "clinic_ui_owner_role_assignment_catalog": release,
            production: {"DOC": [physician]},
            assignable: {"PHA": ["Stock Manager"]},
        }
        self.gateway.frappe.permissions.get_all_perms = lambda name: []
        with (
            patch.object(self.gateway, "setting", side_effect=conf.get),
            patch.object(self.gateway, "_staff_role_document", return_value=self.doc),
            patch.object(self.gateway, "owner_roles_keep_desk", return_value=True),
            patch.object(staff_creation_freshness, "staff_role_edit_native_effects_safe", return_value=True),
        ):
            for lock in (False, True):
                for target_roles in (
                    [physician], [physician, medication_reader],
                    [physician, item_reader], [physician, medication_reader, item_reader],
                ):
                    with self.subTest(lock=lock, target_roles=target_roles):
                        self.doc.roles = [SimpleNamespace(role=name) for name in target_roles]
                        self.assertEqual(
                            self.gateway.owner_assignment_target(
                                TARGET, ACTOR, {"DOC": (physician,)}, lock=lock,
                            ),
                            (self.doc, target_roles),
                        )
                for setting in (production, assignable, None):
                    for mapping in (
                        {"DOC": [physician.lower()]},
                        {"DOC": [physician, "Nurse"]},
                        {"REC": [physician]},
                        {"DOC": [physician], "REC": [medication_reader]},
                        {"DOC": [physician], "PHA": [item_reader]},
                        {"DOC": [medication_reader]},
                        {"DOC": [physician], "PHA": ["Clinic Pharmacy Medication Creator"]},
                    ):
                        with self.subTest(lock=lock, setting=setting, mapping=mapping):
                            if setting is not None:
                                conf[setting] = mapping
                            with self.assertRaisesRegex(ValueError, "ineligible target"):
                                self.gateway.owner_assignment_target(
                                    TARGET, ACTOR,
                                    mapping if setting is None else {"DOC": (physician,)},
                                    lock=lock,
                                )
                            if setting is not None:
                                conf[setting] = (
                                    {"DOC": [physician]} if setting == production
                                    else {"PHA": ["Stock Manager"]}
                                )
                conf[production] = {"DOC": [physician], "PHA": ["Stock Manager"]}
                for assignable_map in (
                    {"PHA": ["Stock Manager"], "DOC": [physician]},
                    {"PHA": ["Stock Manager"], "DOC": []},
                ):
                    with self.subTest(lock=lock, assignable=assignable_map):
                        conf[assignable] = assignable_map
                        with self.assertRaisesRegex(ValueError, "ineligible target"):
                            self.gateway.owner_assignment_target(
                                TARGET, ACTOR, {"DOC": (physician,)}, lock=lock,
                            )
                conf[production] = {"DOC": [physician]}
                conf[assignable] = {"PHA": ["Stock Manager"]}
                for target_roles in (
                    (medication_reader,), ("physician",),
                    (physician, medication_reader, item_reader, "Reception"),
                    (physician, "Stock Manager"),
                    (physician, "Clinic Pharmacy Medication Reader"),
                    (physician, medication_reader, medication_reader),
                ):
                    with self.subTest(lock=lock, target_roles=target_roles):
                        self.doc.roles = [SimpleNamespace(role=name) for name in target_roles]
                        with self.assertRaisesRegex(ValueError, "ineligible target"):
                            self.gateway.owner_assignment_target(
                                TARGET, ACTOR, {"DOC": (physician,)}, lock=lock,
                            )

    def test_native_resolution_requires_exact_complete_release(self):
        conf = {
            "clinic_ui_owner_role_assignment_enabled": True,
            "clinic_ui_owner_role_assignment_site": "test.example",
            "clinic_ui_owner_role_assignment_owner_user": ACTOR,
        }
        self.gateway.frappe.local = SimpleNamespace(site="test.example")
        role_queries = []
        alias = None

        def enabled(doctype, role, field):
            self.assertEqual((doctype, field), ("Role", "disabled"))
            role_queries.append(role)
            return 0

        def get_doc(doctype, role):
            self.assertEqual(doctype, "Role")
            return SimpleNamespace(name=role.lower() if role == alias else role, desk_access=0,
                                   check_permission=lambda permission: None)

        self.gateway.frappe.db.get_value = enabled
        self.gateway.frappe.get_doc = get_doc
        self.gateway.frappe.permissions.get_rights = lambda doctype: ["read", "write", "create"]
        with patch.object(self.gateway, "setting", side_effect=conf.get):
            for opt_in in (False, True):
                catalog = assignment.release_catalog_definition(include_creator=opt_in)
                conf["clinic_ui_owner_role_assignment_catalog"] = catalog
                grants = {d["role"]: [{"parent": parent, "role": d["role"], **rights}
                                      for parent, rights in d["permissions"].items()]
                          for d in catalog.values()}
                self.gateway.frappe.permissions.get_all_perms = grants.__getitem__
                role_queries.clear()
                self.assertEqual(self.gateway.owner_assignment_role_choices(), {
                    k: (d["role"],) for k, d in catalog.items()
                })
                self.assertEqual(set(role_queries), set(grants))
            alias = "Clinic Reception Patient Creator"
            self.assertIsNone(self.gateway.owner_assignment_role_choices())

    def _assert_cashier_native_grant(
        self, *, role, drifts, include_item_reader=False, include_account_selector=False,
        include_cashier_posting=False,
    ):
        catalog = _pharmacy_release(
            include_batch_reader=True, include_payment_method_selector=True, include_account_reader=True,
        )
        catalog["CAS_CUSTOMER_SELECTOR"] = {
            "role": "Clinic Cashier Customer Selector", "desk_access": 0, "permlevel": 0,
            "permissions": {"Customer": {"select": True}},
        }
        if include_item_reader:
            catalog["CAS_ITEM_READER"] = {
                "role": "Clinic Cashier Item Reader", "desk_access": 0, "permlevel": 0,
                "permissions": {"Item": {"read": True}},
            }
        if include_account_selector:
            catalog["CAS_ACCOUNT_SELECTOR"] = {
                "role": "Clinic Cashier Account Selector", "desk_access": 0, "permlevel": 0,
                "permissions": {"Account": {"select": True}},
            }
        if include_cashier_posting:
            rights = {"read": True, "create": True, "write": True, "submit": True}
            catalog["CAS_INVOICE_POSTER"] = {
                "role": "Clinic Cashier Invoice Poster", "desk_access": 0, "permlevel": 0,
                "permissions": {"Sales Invoice": rights},
            }
            catalog["CAS_PAYMENT_POSTER"] = {
                "role": "Clinic Cashier Payment Poster", "desk_access": 0, "permlevel": 0,
                "permissions": {"Payment Entry": rights},
            }
        conf = {
            "clinic_ui_owner_role_assignment_enabled": True,
            "clinic_ui_owner_role_assignment_site": "test.example",
            "clinic_ui_owner_role_assignment_owner_user": ACTOR,
            "clinic_ui_owner_role_assignment_catalog": catalog,
        }
        self.gateway.frappe.local = SimpleNamespace(site="test.example")
        self.gateway.frappe.db.get_value = lambda *args: 0
        self.gateway.frappe.get_doc = lambda doctype, name: SimpleNamespace(
            name=name, desk_access=0, check_permission=lambda permission: None,
        )
        self.gateway.frappe.permissions.get_rights = lambda doctype: ["read", "write", "create", "submit", "select"]
        grants = {d["role"]: [{"parent": parent, "role": d["role"], **rights}
                              for parent, rights in d["permissions"].items()]
                  for d in catalog.values()}
        self.gateway.frappe.permissions.get_all_perms = grants.__getitem__
        with patch.object(self.gateway, "setting", side_effect=conf.get):
            self.assertEqual(self.gateway.owner_assignment_role_choices(), {
                key: (definition["role"],) for key, definition in catalog.items()
            })
            row, = grants[role]
            for drift in drifts:
                with self.subTest(drift=drift):
                    grants[role] = [dict(row, **drift)]
                    self.assertIsNone(self.gateway.owner_assignment_role_choices())

    def test_customer_selector_native_grant_requires_customer_select_only(self):
        self._assert_cashier_native_grant(
            role="Clinic Cashier Customer Selector",
            drifts=({"read": True}, {"permlevel": 1}, {"parent": "Supplier"}, {"select": False}),
        )

    def test_cashier_item_reader_native_grant_requires_item_read_only(self):
        self._assert_cashier_native_grant(
            role="Clinic Cashier Item Reader", include_item_reader=True,
            drifts=({"select": True}, {"write": True}, {"permlevel": 1}, {"parent": "Item Group"}, {"read": False}),
        )

    def test_cashier_account_selector_native_grant_requires_account_select_only(self):
        self._assert_cashier_native_grant(
            role="Clinic Cashier Account Selector",
            include_item_reader=True, include_account_selector=True,
            drifts=({"read": True}, {"permlevel": 1}, {"parent": "Customer"}, {"select": False}),
        )

    def test_cashier_posting_native_grants_require_exact_per_doctype_rights(self):
        for role, wrong_parent in (
            ("Clinic Cashier Invoice Poster", "Payment Entry"),
            ("Clinic Cashier Payment Poster", "Sales Invoice"),
        ):
            with self.subTest(role=role):
                self._assert_cashier_native_grant(
                    role=role, include_item_reader=True, include_account_selector=True, include_cashier_posting=True,
                    drifts=({"select": True}, {"permlevel": 1}, {"parent": wrong_parent},
                            *({right: False} for right in ("read", "create", "write", "submit"))),
                )

    def test_dispensing_release_json_is_exact_and_opt_in(self):
        prior = _dispensing_release()
        self.assertEqual(len(prior), 23)
        self.assertNotIn(DISPENSING_KEY, assignment.release_catalog_definition())
        self.assertTrue(assignment.release_catalog_matches(prior))
        self.assertTrue(assignment.release_catalog_matches(prior | {
            DISPENSING_KEY: DISPENSING_DEFINITION,
        }))
        with self.assertRaisesRegex(ValueError, "Medication Catalog"):
            assignment.release_catalog_definition(include_dispensing_link=True)
        release = _dispensing_release(include_dispensing_link=True)
        self.assertEqual(release, prior | {DISPENSING_KEY: DISPENSING_DEFINITION})
        self.assertFalse(assignment.release_catalog_matches(release | {
            DISPENSING_KEY: DISPENSING_DEFINITION | {"if_owner": 1},
        }))

    def test_dispensing_key_requires_exact_pharmacy_lane_with_mixed_roles(self):
        self.assertTrue(is_supplemental_only_role(DISPENSING_ROLE))
        prior = _dispensing_release()
        release = prior | {DISPENSING_KEY: DISPENSING_DEFINITION}
        roles = ["Stock Manager", "Clinic Pharmacy Purchasing", "Clinic Pharmacy Medication Creator"]
        pharmacy_keys = assignment.assignment_allowed_keys(roles, prior)
        self.assertTrue(pharmacy_keys)
        self.assertEqual(assignment.assignment_allowed_keys(roles, release), pharmacy_keys | {DISPENSING_KEY})
        retained = roles + [DISPENSING_ROLE]
        self.assertEqual(assignment.assignment_allowed_keys(retained, release), pharmacy_keys | {DISPENSING_KEY})
        self.assertFalse(assignment.assignment_allowed_keys(retained, prior))
        self.assertIn(DISPENSING_KEY, assignment.assignment_allowed_keys(roles + ["Clinic Cashier"], release))
        for foreign_roles in (["Clinic Cashier"], ["Physician"], [DISPENSING_ROLE]):
            with self.subTest(roles=foreign_roles):
                self.assertNotIn(DISPENSING_KEY, assignment.assignment_allowed_keys(foreign_roles, release))
        keys = pharmacy_keys | {DISPENSING_KEY}
        clean = {"PHA": ["Stock Manager"]}
        injected = clean | {"CAS": [DISPENSING_ROLE]}
        conf = {"clinic_ui_production_role_map": clean, "clinic_ui_owner_assignable_roles": clean}
        with patch.object(self.gateway, "setting", side_effect=conf.get):
            self.assertTrue(self.gateway._owner_assignment_target_mapped(keys, clean))
            self.assertFalse(self.gateway._owner_assignment_target_mapped(keys, injected))
            self.assertFalse(self.gateway._owner_assignment_target_mapped(pharmacy_keys, injected))

    def test_dispensing_native_rows_are_exact_in_preview_and_locked_comparison(self):
        catalog = _dispensing_release() | {DISPENSING_KEY: DISPENSING_DEFINITION}
        conf = {
            "clinic_ui_owner_role_assignment_enabled": True,
            "clinic_ui_owner_role_assignment_site": "test.example",
            "clinic_ui_owner_role_assignment_owner_user": ACTOR,
            "clinic_ui_owner_role_assignment_catalog": catalog,
        }
        self.gateway.frappe.local = SimpleNamespace(site="test.example")
        self.gateway.frappe.db.get_value = lambda *args: 0
        self.gateway.frappe.get_doc = lambda doctype, name: SimpleNamespace(
            name=name, desk_access=0, check_permission=lambda permission: None,
        )
        self.gateway.frappe.permissions.get_rights = lambda doctype: [
            "read", "write", "create", "submit", "select",
        ]
        rows = {
            definition["role"]: [
                {"parent": parent, "role": definition["role"], **rights}
                for parent, rights in definition["permissions"].items()
            ]
            for key, definition in catalog.items() if key != DISPENSING_KEY
        }
        previous_rows = [row for grants in rows.values() for row in grants]
        base = {"role": DISPENSING_ROLE, "parent": "Delivery Note", "permlevel": 0,
                "if_owner": 1, "read": 1, "mask": 0}
        field = dict(base, permlevel=2, if_owner=0, write=1)
        rows[DISPENSING_ROLE] = [field, base]
        self.gateway.frappe.permissions.get_all_perms = rows.__getitem__
        resolved = {key: (definition["role"],) for key, definition in catalog.items()}
        with patch.object(self.gateway, "setting", side_effect=conf.get):
            self.assertEqual(self.gateway.owner_assignment_role_choices(), resolved)
            self.assertEqual(
                owner_assignment_freshness._resolved_verified_catalog(previous_rows, [base, field], catalog),
                resolved,
            )
            for invalid in (
                [base], [field], [base, field, field],
                [base, field, dict(field, parent="Medication Request")],
                [base, field, dict(field, read=0, write=0)],
                [base, dict(field, permlevel=1)], [base, dict(field, if_owner=1)],
                [dict(base, if_owner=0), field], [dict(base, write=1), field],
                [dict(base, mask=1), field], [base, dict(field, mask=1)],
                [base, dict(field, create=1)], [base, dict(field, write=0)],
                [base, {key: value for key, value in field.items() if key != "if_owner"}],
            ):
                with self.subTest(invalid=invalid):
                    rows[DISPENSING_ROLE] = invalid
                    self.assertIsNone(self.gateway.owner_assignment_role_choices())
                    self.assertEqual(
                        owner_assignment_freshness._resolved_verified_catalog(previous_rows, invalid, catalog),
                        {},
                    )

    def test_dispensing_target_preview_accepts_retained_role_only_in_compatible_pharmacy_lane(self):
        catalog = _dispensing_release(include_dispensing_link=True)
        role = "Stock Manager"
        pharmacy_roles = [
            role, "Clinic Pharmacy Purchasing", "Clinic Pharmacy Medication Creator", DISPENSING_ROLE,
        ]
        role_map = {"PHA": (role,), "DOC": ("Physician",), "CAS": ("Clinic Cashier",)}
        conf = {
            "clinic_ui_owner_role_assignment_catalog": catalog,
            "clinic_ui_production_role_map": role_map,
            "clinic_ui_owner_assignable_roles": {"PHA": (role,)},
        }
        self.doc.enabled, self.doc.user_type = 1, "System User"
        for field in ("role_profile_name", "role_profiles", "user_emails",
                      "user_image", "banner_image", "social_logins"):
            setattr(self.doc, field, None)
        dispensing_rows = [
            {"role": DISPENSING_ROLE, "parent": "Delivery Note", "permlevel": 0,
             "if_owner": 1, "read": 1, "mask": 0},
            {"role": DISPENSING_ROLE, "parent": "Delivery Note", "permlevel": 2,
             "if_owner": 0, "read": 1, "write": 1, "mask": 0},
        ]
        self.gateway.frappe.permissions.get_all_perms = (
            lambda name: dispensing_rows if name == DISPENSING_ROLE else []
        )
        self.gateway.frappe.permissions.get_rights = lambda parent: ["read", "write"]
        with (
            patch.object(self.gateway, "setting", side_effect=conf.get),
            patch.object(self.gateway, "_staff_role_document", return_value=self.doc),
            patch.object(self.gateway, "owner_roles_keep_desk", return_value=True),
            patch.object(staff_creation_freshness, "staff_role_edit_native_effects_safe", return_value=True),
        ):
            self.doc.roles = [SimpleNamespace(role=name) for name in pharmacy_roles]
            self.assertEqual(
                self.gateway.owner_assignment_target(TARGET, ACTOR, role_map, lock=False),
                (self.doc, pharmacy_roles),
            )
            combined = pharmacy_roles + ["Physician"]
            self.doc.roles = [SimpleNamespace(role=name) for name in combined]
            self.assertEqual(self.gateway.owner_assignment_target(TARGET, ACTOR, role_map), (self.doc, combined))
            # CAS is not assignable in this site's mapping.
            for roles in (["Physician", DISPENSING_ROLE], ["Clinic Cashier", DISPENSING_ROLE],
                          pharmacy_roles + ["Clinic Cashier"]):
                with self.subTest(roles=roles):
                    self.doc.roles = [SimpleNamespace(role=name) for name in roles]
                    with self.assertRaisesRegex(ValueError, "ineligible target"):
                        self.gateway.owner_assignment_target(TARGET, ACTOR, role_map, lock=False)

    def test_own_medication_submitter_release_is_exact_and_opt_in(self):
        prior = _dispensing_release(include_dispensing_link=True)
        self.assertEqual(len(prior), 24)
        self.assertTrue(assignment.release_catalog_matches(prior))
        with self.assertRaisesRegex(ValueError, "Dispensing Link"):
            _dispensing_release(include_own_medication_submitter=True)
        self.assertTrue(assignment.release_catalog_matches(prior | {OWN_SUBMIT_KEY: OWN_SUBMIT_DEFINITION}))
        self.assertEqual(
            _dispensing_release(include_dispensing_link=True, include_own_medication_submitter=True),
            prior | {OWN_SUBMIT_KEY: OWN_SUBMIT_DEFINITION},
        )
        self.assertFalse(assignment.release_catalog_matches(prior | {
            OWN_SUBMIT_KEY: OWN_SUBMIT_DEFINITION | {"if_owner": 1},
        }))
        self.assertTrue(is_supplemental_only_role(OWN_SUBMIT_ROLE))

    def test_own_medication_submitter_exact_native_row_in_preview_and_locked_comparison(self):
        catalog = _dispensing_release(include_dispensing_link=True) | {OWN_SUBMIT_KEY: OWN_SUBMIT_DEFINITION}
        conf = {
            "clinic_ui_owner_role_assignment_enabled": True,
            "clinic_ui_owner_role_assignment_site": "test.example",
            "clinic_ui_owner_role_assignment_owner_user": ACTOR,
            "clinic_ui_owner_role_assignment_catalog": catalog,
        }
        self.gateway.frappe.local = SimpleNamespace(site="test.example")
        self.gateway.frappe.db.get_value = lambda *args: 0
        self.gateway.frappe.get_doc = lambda _, name: SimpleNamespace(
            name=name, desk_access=0, check_permission=lambda _: None,
        )
        self.gateway.frappe.permissions.get_rights = lambda _: list(assignment.KNOWN_PERMISSION_FLAGS)
        rows = {
            d["role"]: [{"parent": parent, "role": d["role"], "permlevel": d["permlevel"],
                         "if_owner": d.get("if_owner", False), "mask": 0, **rights}
                        for parent, rights in d["permissions"].items()]
            for key, d in catalog.items() if key != OWN_SUBMIT_KEY
        }
        rows[DISPENSING_ROLE].append({
            "parent": "Delivery Note", "role": DISPENSING_ROLE, "permlevel": 2,
            "if_owner": 0, "mask": 0, "read": 1, "write": 1,
        })
        old_rows = [row for grants in rows.values() for row in grants]
        self.gateway.frappe.permissions.get_all_perms = rows.__getitem__
        exact = {
            "parent": "Medication Request", "role": OWN_SUBMIT_ROLE, "permlevel": 0,
            "if_owner": 1, "mask": 0, "read": 1, "write": 1, "submit": 1,
        }
        expected = {key: (d["role"],) for key, d in catalog.items()}
        with patch.object(self.gateway, "setting", side_effect=conf.get):
            rows[OWN_SUBMIT_ROLE] = [exact]
            self.assertEqual(self.gateway.owner_assignment_role_choices(), expected)
            self.assertEqual(owner_assignment_freshness._resolved_verified_catalog(old_rows, [exact], catalog), expected)
            for invalid in (
                [], [exact, exact], [exact, dict(exact, parent="Delivery Note")],
                *([dict(exact, **drift)] for drift in (
                    {"if_owner": 0}, {"permlevel": 1}, {"mask": 1}, {"read": 0}, {"write": 0},
                    {"submit": 0}, {"submit": 1.0}, {"create": 1}, {"cancel": 1}, {"amend": 1},
                )),
            ):
                with self.subTest(invalid=invalid):
                    rows[OWN_SUBMIT_ROLE] = invalid
                    self.assertIsNone(self.gateway.owner_assignment_role_choices())
                    self.assertEqual(owner_assignment_freshness._resolved_verified_catalog(old_rows, invalid, catalog), {})

    def test_own_medication_submitter_real_doctor_target_preview_and_lock(self):
        prior = _dispensing_release(include_dispensing_link=True)
        catalog = prior | {OWN_SUBMIT_KEY: OWN_SUBMIT_DEFINITION}
        base = ["Physician", "Clinic Doctor Item Reader", "Clinic Doctor Medication Reader"]
        role_map = {"DOC": ("Physician",), "PHA": ("Stock Manager",), "CAS": ("Clinic Cashier",)}
        conf = {
            "clinic_ui_owner_role_assignment_catalog": catalog,
            "clinic_ui_production_role_map": role_map,
            "clinic_ui_owner_assignable_roles": {"PHA": ("Stock Manager",)},
        }
        self.doc.enabled, self.doc.user_type = 1, "System User"
        for field in ("role_profile_name", "role_profiles", "user_emails",
                      "user_image", "banner_image", "social_logins"):
            setattr(self.doc, field, None)
        self.gateway.frappe.permissions.get_all_perms = lambda name: [{
            "parent": "Medication Request", "role": OWN_SUBMIT_ROLE, "permlevel": 0,
            "if_owner": 1, "read": 1, "write": 1, "submit": 1,
        }] if name == OWN_SUBMIT_ROLE else []
        self.gateway.frappe.permissions.get_rights = lambda _: ["read", "write", "submit"]
        self.assertEqual(
            assignment.assignment_allowed_keys(base, catalog),
            assignment.assignment_allowed_keys(base, prior) | {OWN_SUBMIT_KEY},
        )
        for role in ("Stock Manager", "Clinic Cashier"):
            self.assertNotIn(OWN_SUBMIT_KEY, assignment.assignment_allowed_keys([role], catalog))
        with (
            patch.object(self.gateway, "setting", side_effect=conf.get),
            patch.object(self.gateway, "_staff_role_document", return_value=self.doc),
            patch.object(self.gateway, "owner_roles_keep_desk", return_value=True),
            patch.object(staff_creation_freshness, "staff_role_edit_native_effects_safe", return_value=True),
        ):
            for lock in (False, True):
                for roles in (base, base + [OWN_SUBMIT_ROLE], base + ["Stock Manager"]):
                    with self.subTest(lock=lock, roles=roles):
                        self.doc.roles = [SimpleNamespace(role=name) for name in roles]
                        self.assertEqual(
                            self.gateway.owner_assignment_target(TARGET, ACTOR, role_map, lock=lock),
                            (self.doc, roles),
                        )
                        injected = role_map | {"PHA": ("Stock Manager", OWN_SUBMIT_ROLE)}
                        with self.assertRaisesRegex(ValueError, "ineligible target"):
                            self.gateway.owner_assignment_target(TARGET, ACTOR, injected, lock=lock)
                for roles in ([OWN_SUBMIT_ROLE], base + ["Clinic Cashier"]):
                    with self.subTest(lock=lock, roles=roles):
                        self.doc.roles = [SimpleNamespace(role=name) for name in roles]
                        with self.assertRaisesRegex(ValueError, "ineligible target"):
                            self.gateway.owner_assignment_target(TARGET, ACTOR, role_map, lock=lock)

    def test_medication_catalog_native_grants_require_exact_definition(self):
        catalog = assignment.release_catalog_definition(
            include_creator=True, include_pharmacy=True, include_batch_reader=True,
            include_payment_method_selector=True, include_account_reader=True,
            include_customer_selector=True, include_item_reader=True,
            include_account_selector=True, include_cashier_posting=True,
            include_medication_catalog=True,
        )
        conf = {
            "clinic_ui_owner_role_assignment_enabled": True,
            "clinic_ui_owner_role_assignment_site": "test.example",
            "clinic_ui_owner_role_assignment_owner_user": ACTOR,
            "clinic_ui_owner_role_assignment_catalog": catalog,
        }
        self.gateway.frappe.local = SimpleNamespace(site="test.example")
        self.gateway.frappe.db.get_value = lambda *args: 0
        self.gateway.frappe.get_doc = lambda doctype, name: SimpleNamespace(
            name=name, desk_access=0, check_permission=lambda permission: None,
        )
        self.gateway.frappe.permissions.get_rights = lambda doctype: [
            "read", "write", "create", "submit", "select",
        ]
        grants = {d["role"]: [{"parent": parent, "role": d["role"], **enabled}
                              for parent, enabled in d["permissions"].items()]
                  for d in catalog.values()}
        self.gateway.frappe.permissions.get_all_perms = grants.__getitem__
        with patch.object(self.gateway, "setting", side_effect=conf.get):
            self.assertEqual(self.gateway.owner_assignment_role_choices(), {
                key: (definition["role"],) for key, definition in catalog.items()
            })
            for key, drift in (
                ("PHA_ITEM_CREATOR", {"read": True}),
                ("PHA_ITEM_PRICE_CREATOR", {"select": True}),
                ("PHA_PRICE_LIST_READER", {"write": True}),
                ("PHA_MEDICATION_READER", {"create": True}),
                ("PHA_MEDICATION_CREATOR", {"read": True}),
                ("PHA_MEDICATION_WRITER", {"create": True}),
                ("PHA_MEDICATION_CLASS_READER", {"write": True}),
                ("PHA_DOSAGE_FORM_READER", {"create": True}),
                ("DOC_MEDICATION_READER", {"write": True}),
                ("DOC_ITEM_READER", {"read": False}),
            ):
                role = catalog[key]["role"]
                row, = grants[role]
                with self.subTest(key=key, drift=drift):
                    grants[role] = [dict(row, **drift)]
                    self.assertIsNone(self.gateway.owner_assignment_role_choices())
                grants[role] = [row]

    def test_locked_reception_target_rejects_mapping_drift(self):
        role = "Healthcare Administrator"
        conf = {
            "clinic_ui_production_role_map": {"REC": [role]},
            "clinic_ui_owner_assignable_roles": {"REC": [role]},
        }

        def snapshot(*args, **kwargs):
            conf["clinic_ui_owner_assignable_roles"] = {"CAS": [role]}
            return {"database_facts_match": True, "target_roles": (role,),
                    "permission_rows": ((), ())}

        with (
            patch.object(self.gateway, "setting", side_effect=conf.get),
            patch.object(owner_assignment_freshness, "lock_assignment_database_facts", side_effect=snapshot),
            patch.object(staff_creation_freshness, "staff_reviewed_assignment_access_current",
                         return_value=True),
        ):
            facts = self.gateway.owner_assignment_lock_database_facts(
                actor=ACTOR, target=TARGET, target_version="v1", company="Clinic",
                site_catalog=assignment.release_catalog_definition(include_creator=True),
            )
        self.assertIs(facts["database_facts_match"], False)

    def test_locked_pharmacy_target_rejects_live_mapping_drift(self):
        self._assert_locked_pharmacy_target_mappings(include_batch_reader=False)

    def test_locked_pharmacy_reader_target_rejects_live_mapping_drift(self):
        self._assert_locked_pharmacy_target_mappings(include_batch_reader=True)

    def test_locked_pharmacy_selector_target_rejects_live_mapping_drift(self):
        self._assert_locked_pharmacy_target_mappings(
            include_batch_reader=True, include_payment_method_selector=True,
        )

    def test_locked_pharmacy_account_reader_target_rejects_live_mapping_drift(self):
        self._assert_locked_pharmacy_target_mappings(
            include_batch_reader=True, include_payment_method_selector=True, include_account_reader=True,
        )

    def _assert_locked_pharmacy_target_mappings(
        self, *, include_batch_reader, include_payment_method_selector=False, include_account_reader=False,
    ):
        role = "Stock Manager"
        release = _pharmacy_release(
            include_batch_reader=include_batch_reader,
            include_payment_method_selector=include_payment_method_selector,
            include_account_reader=include_account_reader,
        )
        production = "clinic_ui_production_role_map"
        assignable = "clinic_ui_owner_assignable_roles"
        conf = {production: {"PHA": [role]}, assignable: {"PHA": [role]}}

        def snapshot(*args, **kwargs):
            supplement = PAYMENT_METHOD_SELECTOR if include_payment_method_selector else BATCH_READER
            if include_account_reader:
                supplement = ACCOUNT_READER
            if drift:
                conf[drift] = {"PHA": [role], "CAS": [supplement.lower() if include_batch_reader else role.lower()]}
            roles = (role, supplement) if include_batch_reader else (role,)
            return {"database_facts_match": True, "target_roles": roles, "permission_rows": ((), ())}

        with (
            patch.object(self.gateway, "setting", side_effect=conf.get),
            patch.object(owner_assignment_freshness, "lock_assignment_database_facts", side_effect=snapshot),
            patch.object(staff_creation_freshness, "staff_reviewed_target_locked_effects_safe",
                         return_value=True),
            patch.object(staff_creation_freshness, "staff_reviewed_assignment_access_current",
                         return_value=True),
        ):
            for drift in (None, production, assignable):
                with self.subTest(drift=drift):
                    facts = self.gateway.owner_assignment_lock_database_facts(
                        actor=ACTOR, target=TARGET, target_version="v1", company="Clinic",
                        site_catalog=release,
                    )
                    self.assertIs(facts["database_facts_match"], drift is None)
                    if drift:
                        conf[drift] = {"PHA": [role]}

    def test_generic_staff_creation_rejects_supplement_in_skipped_mapping(self):
        self.gateway.frappe.local = SimpleNamespace(site="test.example")
        conf = {
            "clinic_ui_owner_staff_create_enabled": True,
            "clinic_ui_owner_staff_create_site": "test.example",
            "clinic_ui_owner_staff_create_hooks_reviewed_site": "test.example",
            "clinic_ui_owner_assignable_roles": {"CAS": ["Clinic Reception Patient Creator"]},
        }
        with patch.object(self.gateway, "setting", side_effect=conf.get):
            self.assertIsNone(self.gateway.owner_role_choices({}, create=True))

    def test_reviewed_proposal_cannot_grant_healthcare_administrator(self):
        from clinic_ui.runtime import staff_access

        with (
            patch.object(staff_access, "eligible_role", return_value=True),
            patch.object(self.gateway.frappe, "get_doc", side_effect=AssertionError) as read,
        ):
            self.assertFalse(self.gateway.owner_assignment_proposal_allowed(
                self.doc, ACTOR, {"Healthcare Administrator"},
            ))
        read.assert_not_called()

    def test_denies_unknown_or_noncanonical_impersonate_definition(self):
        self._reviewed_impersonate_definition()
        self.policy["custom_permission_types"] += (("patient_test", "Patient", "test", 0),)
        self.permission_types["Patient"] = ["test"]
        self.assert_attested(False)
        self.policy["custom_permission_types"] = (("malformed", "User", "impersonate", 0),)
        self.permission_types.pop("Patient")
        self.assert_attested(False)

    def test_denies_native_impersonate_share_fallback(self):
        self._reviewed_impersonate_definition()
        self.impersonate_share = True
        self.assert_attested(False)

    def test_denies_orphaned_impersonate_because_definition_absent_is_not_cache_proof(self):
        self.native_rights["impersonate"] = 1
        self.assert_attested(False)
        self.native_rights.pop("impersonate")
        self.locked["user_permissions"][0]["impersonate"] = 1
        self.assert_attested(False)

    def test_denies_employee_or_portal_link(self):
        self.policy["employee_linked"] = True
        self.assert_attested(False)
        self.policy["employee_linked"] = False
        self.policy["portal_linked"] = True
        self.assert_attested(False)
