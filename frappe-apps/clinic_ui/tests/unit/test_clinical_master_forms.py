import base64
import hashlib
import importlib.util
import json
import re
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, call, patch
from clinic_ui.core.epoch import session_epoch
from clinic_ui.core.policy import ADMIN_ROLE_CODES, SessionView
from clinic_ui.core.write_fence import LATCH_ACTOR

from clinic_ui.endpoints import clinical_master_forms
from clinic_ui.runtime.clinical_master_forms import (
    ClinicalMasterOperationConflict,
    ClinicalMasterStaleVersion,
    ClinicalMasterWriteUncertain,
)
from clinic_ui.runtime.frappe_gateway import Gateway
from clinic_ui.runtime.procedure_template_setup import SearchUnavailable


class Denied(Exception):
    pass


class Invalid(Exception):
    pass


class Conflict(Exception):
    pass


class ClinicalMasterFormsTests(unittest.TestCase):
    def setUp(self):
        self.frappe = SimpleNamespace(
            PermissionError=Denied,
            ValidationError=Invalid,
            DoesNotExistError=Denied,
            throw=lambda message, exc: (_ for _ in ()).throw(exc(message)),
        )
        self.gateway = SimpleNamespace(
            frappe=self.frappe,
            site="site.example.test",
            setting={
                "clinic_ui_production_clinical_master_write_enabled": True,
                "clinic_ui_production_clinical_master_write_site": "site.example.test",
            }.get,
            csrf_token_valid=Mock(return_value=True),
            deny=Mock(side_effect=Denied),
            mark_no_store=Mock(),
            rollback=Mock(),
            suppress_traceback=Mock(),
            respond_write=Mock(side_effect=lambda status, body: {"status": status, **body}),
            native_admin_install_problem=Mock(return_value=None),
            native_admin_can_write=Mock(return_value=True),
            clinical_master_practitioner=Mock(return_value={
                "name": "P-1", "modified": "2026-12-08 12:00:00", "item": "CONSULT", "rate": 300,
            }),
            save_clinical_master_practitioner=Mock(return_value={"name": "P-1"}),
            create_clinical_master_lab=Mock(return_value={"name": "External lab"}),
            search_clinical_master_procedure_items=Mock(
                return_value={"items": [], "has_more": False}
            ),
            search_clinical_master_procedure_groups=Mock(
                return_value={"items": [], "has_more": False}
            ),
            create_clinical_master_procedure_template=Mock(
                return_value={"name": "Wound dressing"}
            ),
            strip_message_channels=Mock(),
        )
        self.enrollment = patch(
            "clinic_ui.endpoints.production_read.authorize_if_selected",
            return_value=(
                SimpleNamespace(), SimpleNamespace(user="adm@example.test", roles=("Item Manager",)),
                "ADM", ("Item Manager",),
            ),
        )
        self.enrollment.start()
        self.addCleanup(self.enrollment.stop)

    def test_practitioner_projects_only_consultation_item_and_rate(self):
        result = clinical_master_forms.practitioner(self.gateway, {"name": "P-1"}, "csrf")
        self.assertEqual(result, {
            "name": "P-1", "modified": "2026-12-08 12:00:00", "item": "CONSULT", "rate": 300,
        })
        self.gateway.clinical_master_practitioner.assert_called_once_with("P-1")

    def test_practitioner_rejects_extra_fields_and_non_adm_without_native_read(self):
        with self.assertRaises(Invalid):
            clinical_master_forms.practitioner(self.gateway, {"name": "P-1", "user_id": "x"}, "csrf")
        self.gateway.clinical_master_practitioner.assert_not_called()

    def test_save_is_strict_and_delegates_stale_version_guard(self):
        payload = {"name": "P-1", "modified": "v1", "item": "CONSULT-2", "rate": 450}
        result = clinical_master_forms.save_practitioner(self.gateway, payload, "csrf")
        self.assertEqual(result, {"name": "P-1"})
        self.gateway.save_clinical_master_practitioner.assert_called_once_with(
            "P-1", "v1", "CONSULT-2", 450
        )
        with self.assertRaises(Invalid):
            clinical_master_forms.save_practitioner(self.gateway, {**payload, "other": "x"}, "csrf")

    def test_prewrite_stale_version_is_specific_conflict_not_permission_denial(self):
        self.gateway.save_clinical_master_practitioner.side_effect = ClinicalMasterStaleVersion()
        result = clinical_master_forms.save_practitioner(
            self.gateway,
            {"name": "P-1", "modified": "old", "item": "CONSULT-2", "rate": 450},
            "csrf",
        )
        self.assertEqual(result, {"status": 409, "code": "STALE_VERSION"})
        self.gateway.deny.assert_not_called()

    def test_prewrite_scope_conflict_is_safe_no_commit_response(self):
        self.gateway.save_clinical_master_practitioner.side_effect = ClinicalMasterOperationConflict()
        result = clinical_master_forms.save_practitioner(
            self.gateway,
            {"name": "P-1", "modified": "v1", "item": "CONSULT-2", "rate": 450},
            "csrf",
        )
        self.assertEqual(result, {"status": 409, "code": "OPERATION_CONFLICT"})
        self.gateway.deny.assert_not_called()

    def test_known_lab_duplicate_is_operation_conflict_only(self):
        payload = {
            "name": "External lab", "item_code": "EXT-1", "item_group": "Services",
            "department": "Pathology", "rate": 425.5,
        }
        self.gateway.create_clinical_master_lab.side_effect = ClinicalMasterOperationConflict()
        result = clinical_master_forms.create_lab(self.gateway, payload, "csrf")
        self.assertEqual(result, {"status": 409, "code": "OPERATION_CONFLICT"})
        self.gateway.deny.assert_not_called()

    def test_uncertain_postwrite_outcome_is_safe_conflict_not_denial_or_success(self):
        payload = {
            "name": "External lab", "item_code": "EXT-1", "item_group": "Services",
            "department": "Pathology", "rate": 425.5,
        }
        self.gateway.create_clinical_master_lab.side_effect = ClinicalMasterWriteUncertain()
        result = clinical_master_forms.create_lab(self.gateway, payload, "csrf")
        self.assertEqual(result, {"status": 409, "code": "WRITE_UNCERTAIN"})
        self.gateway.deny.assert_not_called()

    def test_malformed_postwrite_readback_rolls_back_and_reports_uncertain(self):
        payload = {
            "name": "External lab", "item_code": "EXT-1", "item_group": "Services",
            "department": "Pathology", "rate": 425.5,
        }
        self.gateway.create_clinical_master_lab.return_value = {}
        result = clinical_master_forms.create_lab(self.gateway, payload, "csrf")
        self.assertEqual(result, {"status": 409, "code": "WRITE_UNCERTAIN"})
        self.gateway.rollback.assert_called_once_with()
        self.gateway.deny.assert_not_called()

    def test_native_permission_denial_remains_permission_denial(self):
        self.gateway.clinical_master_practitioner.side_effect = Denied()
        with self.assertRaises(Denied):
            clinical_master_forms.practitioner(self.gateway, {"name": "P-1"}, "csrf")
        self.gateway.respond_write.assert_not_called()

    def test_missing_enrollment_and_non_adm_role_deny_before_native_read(self):
        with patch(
            "clinic_ui.endpoints.production_read.authorize_if_selected",
            return_value=None,
        ):
            with self.assertRaises(Denied):
                clinical_master_forms.practitioner(self.gateway, {"name": "P-1"}, "csrf")
        self.gateway.clinical_master_practitioner.assert_not_called()

        with patch(
            "clinic_ui.endpoints.production_read.authorize_if_selected",
            return_value=(SimpleNamespace(), SimpleNamespace(user="adm@example.test"), "MGR", ()),
        ):
            with self.assertRaises(Denied):
                clinical_master_forms.practitioner(self.gateway, {"name": "P-1"}, "csrf")
        self.gateway.clinical_master_practitioner.assert_not_called()

    def test_native_practitioner_save_preserves_unrelated_fields(self):
        permitted_fields = Mock(return_value=[
            "op_consulting_charge_item", "op_consulting_charge", "user_id",
            "first_name", "last_name", "practitioner_name", "is_stock_item",
        ])
        doc = SimpleNamespace(
            doctype="Healthcare Practitioner",
            name="P-1",
            modified="v1",
            op_consulting_charge_item="OLD",
            op_consulting_charge=300,
            first_name="Ada",
            last_name="Lovelace",
            practitioner_name="Ada Lovelace",
            user_id=None,
            department="Pathology",
            save=Mock(),
            check_permission=Mock(),
        )
        doc.save.side_effect = lambda: setattr(doc, "modified", "v2")
        item_doc = SimpleNamespace(name="NEW", is_stock_item=0)
        f = SimpleNamespace(
            session=SimpleNamespace(user="adm@example.test"),
            has_permission=Mock(return_value=True),
            get_meta=Mock(return_value=SimpleNamespace(
                has_field=Mock(return_value=True),
                get_permitted_fieldnames=permitted_fields,
            )),
            get_doc=Mock(side_effect=lambda doctype, *_args, **_kwargs: (
                item_doc if doctype == "Item" else doc
            )),
            db=SimpleNamespace(get_value=Mock(return_value=None)),
            PermissionError=Denied,
            ValidationError=Invalid,
        )
        result = Gateway(f).save_clinical_master_practitioner("P-1", "v1", "NEW", 450)
        self.assertEqual(result, {"name": "P-1"})
        self.assertEqual((doc.op_consulting_charge_item, doc.op_consulting_charge), ("NEW", 450))
        self.assertEqual(
            (doc.first_name, doc.last_name, doc.practitioner_name, doc.department),
            ("Ada", "Lovelace", "Ada Lovelace", "Pathology"),
        )
        doc.save.assert_called_once_with()
        self.assertEqual(f.get_doc.call_args_list[0].kwargs, {"for_update": True})
        self.assertEqual(permitted_fields.call_args_list[0].kwargs, {
            "user": "adm@example.test", "permission_type": "write",
        })
        self.assertEqual(permitted_fields.call_args_list[1].kwargs, {
            "user": "adm@example.test", "permission_type": "read",
        })

    def test_native_practitioner_stale_guard_runs_before_save(self):
        doc = SimpleNamespace(
            doctype="Healthcare Practitioner", name="P-1", modified="newer",
            op_consulting_charge_item="OLD", op_consulting_charge=300,
            save=Mock(), check_permission=Mock(),
        )
        f = SimpleNamespace(
            session=SimpleNamespace(user="adm@example.test"),
            has_permission=Mock(return_value=True),
            get_meta=Mock(return_value=SimpleNamespace(
                has_field=Mock(return_value=True),
                get_permitted_fieldnames=Mock(return_value=[
                    "op_consulting_charge_item", "op_consulting_charge", "user_id",
                    "first_name", "last_name", "practitioner_name",
                ])
            )),
            get_doc=Mock(return_value=doc),
            db=SimpleNamespace(get_value=Mock()),
            PermissionError=Denied,
            ValidationError=Invalid,
        )
        with self.assertRaises(ClinicalMasterStaleVersion):
            Gateway(f).save_clinical_master_practitioner("P-1", "old", "NEW", 450)
        doc.save.assert_not_called()

    def test_unlinked_user_permission_side_effect_refuses_before_save_without_mutation(self):
        doc = SimpleNamespace(
            doctype="Healthcare Practitioner", name="P-1", modified="v1",
            op_consulting_charge_item="OLD", op_consulting_charge=300,
            first_name="Ada", last_name="", practitioner_name="Ada",
            user_id="doctor@example.test", save=Mock(), check_permission=Mock(),
        )
        user_doc = SimpleNamespace(name="doctor@example.test")
        f = SimpleNamespace(
            session=SimpleNamespace(user="adm@example.test"),
            has_permission=Mock(side_effect=lambda doctype, **_: doctype != "User"),
            get_meta=Mock(return_value=SimpleNamespace(
                has_field=Mock(return_value=True),
                get_permitted_fieldnames=Mock(return_value=[
                    "op_consulting_charge_item", "op_consulting_charge", "user_id",
                    "first_name", "last_name", "practitioner_name", "is_stock_item",
                ])
            )),
            get_doc=Mock(side_effect=lambda doctype, *_args, **_kwargs: (
                user_doc if doctype == "User" else doc
            )),
            db=SimpleNamespace(get_value=Mock(side_effect=lambda doctype, *_args, **_kwargs: (
                "doctor@example.test" if doctype == "Healthcare Practitioner" else None
            ))),
            PermissionError=Denied,
            ValidationError=Invalid,
        )
        with self.assertRaises(ClinicalMasterOperationConflict):
            Gateway(f).save_clinical_master_practitioner("P-1", "v1", "NEW", 450)
        doc.save.assert_not_called()
        self.assertEqual(f.db.get_value.call_args_list[-1].args[0], "User Permission")
        self.assertNotIn("User", [call.args[0] for call in f.get_doc.call_args_list])

    def _linked_practitioner_with_native_permission(self, stored_user_id):
        doc = SimpleNamespace(
            doctype="Healthcare Practitioner", name="P-1", modified="v1",
            op_consulting_charge_item="OLD", op_consulting_charge=300,
            first_name="Ada", last_name="", practitioner_name="Ada",
            user_id="doctor@example.test", save=Mock(),
        )
        doc.save.side_effect = lambda: setattr(doc, "modified", "v2")
        documents = {
            "Healthcare Practitioner": doc,
            "User": SimpleNamespace(name=doc.user_id),
            "Item": SimpleNamespace(name="NEW", is_stock_item=0),
        }
        f = SimpleNamespace(
            session=SimpleNamespace(user="adm@example.test"),
            has_permission=Mock(side_effect=lambda doctype, **_: doctype != "User"),
            get_meta=Mock(return_value=SimpleNamespace(
                has_field=Mock(return_value=True),
                get_permitted_fieldnames=Mock(return_value=[
                    "op_consulting_charge_item", "op_consulting_charge", "user_id",
                    "first_name", "last_name", "practitioner_name", "is_stock_item",
                ]),
            )),
            get_doc=Mock(side_effect=lambda doctype, *_args, **_kwargs: documents[doctype]),
            db=SimpleNamespace(get_value=Mock(side_effect=lambda doctype, *_args, **_kwargs: (
                stored_user_id if doctype == "Healthcare Practitioner" else "existing-permission"
            ))),
            cache=SimpleNamespace(hdel=Mock()),
            PermissionError=Denied,
            ValidationError=Invalid,
        )
        return doc, f

    def test_two_field_save_requires_no_user_read_when_link_and_permission_are_stable(self):
        doc, f = self._linked_practitioner_with_native_permission("doctor@example.test")
        hook_lookup = Mock(return_value=True)
        with patch.dict("sys.modules", {
            "frappe.core.doctype.user_permission.user_permission": SimpleNamespace(
                user_permission_exists=hook_lookup,
            ),
        }):
            result = Gateway(f).save_clinical_master_practitioner("P-1", "v1", "NEW", 500)
        self.assertEqual(result, {"name": "P-1"})
        self.assertEqual((doc.op_consulting_charge_item, doc.op_consulting_charge), ("NEW", 500))
        self.assertEqual(doc.user_id, "doctor@example.test")
        doc.save.assert_called_once_with()
        self.assertNotIn("User", [c.args[0] for c in f.get_doc.call_args_list])
        self.assertNotIn("User", [c.args[0] for c in f.has_permission.call_args_list])
        self.assertEqual(f.db.get_value.call_args_list, [
            call("Healthcare Practitioner", "P-1", "user_id",
                 cache=False, for_update=True, wait=False),
            call("User Permission", {
                "user": "doctor@example.test", "allow": "Healthcare Practitioner",
                "for_value": "P-1", "applicable_for": None,
            }, "name", cache=False, for_update=True, wait=False),
        ])
        f.cache.hdel.assert_called_once_with("user_permissions", "doctor@example.test")
        hook_lookup.assert_called_once_with("doctor@example.test", "Healthcare Practitioner", "P-1")

    def test_drifting_locked_practitioner_link_refuses_before_save(self):
        doc, f = self._linked_practitioner_with_native_permission("different@example.test")
        with self.assertRaises(ClinicalMasterOperationConflict):
            Gateway(f).save_clinical_master_practitioner("P-1", "v1", "NEW", 500)
        doc.save.assert_not_called()
        self.assertEqual(f.db.get_value.call_count, 1)
        f.cache.hdel.assert_not_called()

    def test_lab_duplicate_is_proven_before_any_document_creation(self):
        f = SimpleNamespace(
            session=SimpleNamespace(user="adm@example.test"),
            has_permission=Mock(return_value=True),
            get_meta=Mock(return_value=SimpleNamespace(
                has_field=Mock(side_effect=lambda field: field not in {
                    "is_service_item", "show_in_website", "is_pro_applicable",
                }),
                get_permitted_fieldnames=Mock(return_value=[
                    "lab_test_name", "lab_test_code", "lab_test_group", "department",
                    "lab_test_template_type", "is_billable", "lab_test_rate",
                    "link_existing_item", "disabled", "item", "sample", "sample_uom", "sample_qty",
                    "item_code", "item_name", "item_group", "description", "is_sales_item",
                    "is_purchase_item", "is_stock_item", "include_item_in_manufacturing",
                    "disabled", "stock_uom", "price_list", "price_list_rate", "valid_from",
                    "uom", "currency",
                ])
            )),
            db=SimpleNamespace(
                exists=Mock(side_effect=lambda doctype, name: doctype == "Lab Test Template"),
            ),
            get_doc=Mock(),
            PermissionError=Denied,
            ValidationError=Invalid,
        )
        with self.assertRaises(ClinicalMasterOperationConflict):
            Gateway(f).create_clinical_master_lab({
                "name": "External lab", "item_code": "EXT-1", "item_group": "Services",
                "department": "Pathology", "rate": 425.5,
            })
        f.get_doc.assert_not_called()
        permission_types = {
            call.kwargs["permission_type"]
            for call in f.get_meta.return_value.get_permitted_fieldnames.call_args_list
        }
        self.assertIn("create", permission_types)
        self.assertIn("read", permission_types)

    def test_pinned_item_schema_contains_only_reviewed_persisted_effects(self):
        # Field inventory from the Item DocType in pinned image
        # sha256:34a07ae588ca1c3400bf707b3ba3cff57269e0d3be88ec20f5b49deecd3fb849
        # (healthcare 16.6.1, dda107b26e3a0fe1dbd65c7257371235de054a04).
        persisted = {
            "item_code", "item_name", "item_group", "stock_uom", "disabled",
            "is_stock_item", "is_purchase_item", "is_sales_item",
            "include_item_in_manufacturing", "description",
        }
        not_persisted = {"is_service_item", "show_in_website", "is_pro_applicable"}
        controller_assigned = {
            "item_code", "item_name", "item_group", "description", "is_sales_item",
            "is_purchase_item", "is_stock_item", "include_item_in_manufacturing",
            "disabled", "stock_uom",
        }
        self.assertTrue(controller_assigned.issubset(persisted))
        self.assertTrue(persisted.isdisjoint(not_persisted))

    def test_concrete_item_and_price_create_permissions_precede_native_ignored_inserts(self):
        payload = {
            "name": "External lab", "item_code": "EXT-1", "item_group": "Services",
            "department": "Pathology", "rate": 425.5,
        }
        permitted = [
            "lab_test_name", "lab_test_code", "lab_test_group", "department",
            "lab_test_template_type", "is_billable", "lab_test_rate",
            "link_existing_item", "disabled", "item", "sample", "sample_uom", "sample_qty",
            "item_code", "item_name", "item_group", "description", "is_sales_item",
            "is_purchase_item", "is_stock_item", "include_item_in_manufacturing",
            "disabled", "stock_uom", "price_list", "price_list_rate", "valid_from",
            "uom", "currency", "is_group", "selling", "enabled",
        ]
        for denied_doctype in ("Item", "Item Price"):
            with self.subTest(denied_doctype=denied_doctype):
                docs = []

                def get_doc(target, name=None, **_kwargs):
                    if isinstance(target, dict):
                        doctype = target["doctype"]
                        doc = SimpleNamespace(
                            **target,
                            name=None,
                            check_permission=Mock(
                                side_effect=Denied if doctype == denied_doctype else None
                            ),
                            _get_missing_mandatory_fields=Mock(return_value=[]),
                        )
                    else:
                        values = {
                            "Item Group": {"is_group": 0},
                            "Price List": {"selling": 1, "enabled": 1, "currency": "THB"},
                        }.get(target, {})
                        doc = SimpleNamespace(
                            **values, name=name, check_permission=Mock(),
                        )
                    docs.append((target, doc))
                    return doc

                f = SimpleNamespace(
                    session=SimpleNamespace(user="adm@example.test"),
                    has_permission=Mock(return_value=True),
                    get_meta=Mock(return_value=SimpleNamespace(
                        has_field=Mock(side_effect=lambda field: field not in {
                            "is_service_item", "show_in_website", "is_pro_applicable",
                        }),
                        get_permitted_fieldnames=Mock(return_value=permitted),
                    )),
                    get_doc=Mock(side_effect=get_doc),
                    db=SimpleNamespace(
                        exists=Mock(side_effect=lambda doctype, name: (
                            doctype == "UOM" and name == "Unit"
                        )),
                        get_single_value=Mock(return_value="Standard Selling"),
                        get_value=Mock(return_value=None),
                        rollback=Mock(),
                    ),
                    utils=SimpleNamespace(today=lambda: "2026-12-08"),
                    PermissionError=Denied,
                    ValidationError=Invalid,
                )
                with self.assertRaises(Denied):
                    Gateway(f).create_clinical_master_lab(payload)
                checked = [
                    target["doctype"] for target, _doc in docs
                    if isinstance(target, dict)
                ]
                self.assertEqual(checked, ["Item"] if denied_doctype == "Item" else ["Item", "Item Price"])
                self.assertTrue(all(doc.check_permission.called for target, doc in docs if isinstance(target, dict)))
                f.db.rollback.assert_not_called()

    def test_added_persisted_controller_pseudo_field_fails_closed_before_duplicate_probe(self):
        permitted = [
            "lab_test_name", "lab_test_code", "lab_test_group", "department",
            "lab_test_template_type", "is_billable", "lab_test_rate",
            "link_existing_item", "item", "sample", "sample_uom", "sample_qty",
            "item_code", "item_name", "item_group", "description", "is_sales_item",
            "is_purchase_item", "is_stock_item", "include_item_in_manufacturing",
            "disabled", "stock_uom", "price_list", "price_list_rate", "valid_from", "uom",
            "currency",
        ]
        meta = SimpleNamespace(
            has_field=lambda _field: True,
            get_permitted_fieldnames=lambda **_: permitted,
        )
        f = SimpleNamespace(
            session=SimpleNamespace(user="adm@example.test"),
            has_permission=Mock(return_value=True),
            get_meta=Mock(return_value=meta),
            db=SimpleNamespace(exists=Mock()),
            get_doc=Mock(),
            PermissionError=Denied,
            ValidationError=Invalid,
        )
        with self.assertRaises(Denied):
            Gateway(f).create_clinical_master_lab({
                "name": "External lab", "item_code": "EXT-1", "item_group": "Services",
                "department": "Pathology", "rate": 425.5,
            })
        f.db.exists.assert_not_called()
        f.get_doc.assert_not_called()

    def test_lab_requires_exact_department_and_native_no_result_setup(self):
        payload = {
            "name": "External lab", "item_code": "EXT-1", "item_group": "Services",
            "department": "Pathology", "rate": 425.5,
        }
        self.assertEqual(
            clinical_master_forms.create_lab(self.gateway, payload, "csrf"),
            {"name": "External lab"},
        )
        self.gateway.create_clinical_master_lab.assert_called_once_with(payload)
        with self.assertRaises(Invalid):
            clinical_master_forms.create_lab(self.gateway, {**payload, "department": ""}, "csrf")

    def test_csrf_failure_denies_before_native_operations(self):
        self.gateway.csrf_token_valid.return_value = False
        with self.assertRaises(Denied):
            clinical_master_forms.create_lab(self.gateway, {}, "bad")
        self.gateway.create_clinical_master_lab.assert_not_called()

    def test_procedure_items_passthrough_and_strict_search_fields(self):
        expected = {
            "items": [{"name": "PROC-1", "label": "Wound dressing", "item_group": "Services"}],
            "has_more": False,
        }
        self.gateway.search_clinical_master_procedure_items.return_value = expected
        result = clinical_master_forms.search_procedure_items(
            self.gateway, {"query": "dress", "page": 51}, "csrf"
        )
        self.assertEqual(result, expected)
        self.gateway.search_clinical_master_procedure_items.assert_called_once_with("dress", 51)
        self.gateway.strip_message_channels.assert_called_once_with()
        for payload in (
            {"query": "dress"},
            {"query": "dress", "page": 1, "extra": "x"},
            {"query": "", "page": 1},
            {"query": "dress", "page": True},
            {"query": "dress", "page": 0},
            {"query": "dress", "page": 1.0},
            {"query": "a" * 141, "page": 1},
        ):
            with self.subTest(payload=payload):
                with self.assertRaises(Invalid):
                    clinical_master_forms.search_procedure_items(self.gateway, payload, "csrf")

    def test_procedure_groups_passthrough_and_search_unavailable_is_sanitized(self):
        self.gateway.search_clinical_master_procedure_groups.return_value = {
            "items": [{"name": "Services", "label": "Services"}], "has_more": False,
        }
        self.assertEqual(
            clinical_master_forms.search_procedure_groups(
                self.gateway, {"query": "serv", "page": 1}, "csrf"
            ),
            {"items": [{"name": "Services", "label": "Services"}], "has_more": False},
        )
        self.gateway.search_clinical_master_procedure_groups.side_effect = SearchUnavailable()
        self.gateway.strip_message_channels.reset_mock()
        self.assertEqual(
            clinical_master_forms.search_procedure_groups(
                self.gateway, {"query": "serv", "page": 1}, "csrf"
            ),
            {"status": 503, "code": "UNAVAILABLE"},
        )
        self.gateway.strip_message_channels.assert_called_once_with()

    def test_procedure_search_native_denial_is_preserved(self):
        self.gateway.search_clinical_master_procedure_items.side_effect = Denied()
        with self.assertRaises(Denied):
            clinical_master_forms.search_procedure_items(
                self.gateway, {"query": "dress", "page": 1}, "csrf"
            )

    def test_create_procedure_template_is_strict_and_returns_native_identity_only(self):
        payload = {
            "name": "Wound dressing", "description": "Clean and dress wound",
            "item": "PROC-1", "item_group": "Services",
        }
        self.assertEqual(
            clinical_master_forms.create_procedure_template(self.gateway, payload, "csrf"),
            {"name": "Wound dressing"},
        )
        self.gateway.create_clinical_master_procedure_template.assert_called_once_with(payload)
        self.assertNotIn("rate", self.gateway.create_clinical_master_procedure_template.call_args.args[0])
        for invalid in (
            payload | {"extra": "x"},
            payload | {"name": ""},
            payload | {"description": ""},
            payload | {"description": " \r\n\t "},
            payload | {"description": "A\x00B"},
            payload | {"description": "<b>Bold</b>"},
            payload | {"description": '<br title="size < 5">'},
            payload | {"description": "Wound </strong>"},
            payload | {"description": "Wound<!-- note -->"},
            payload | {"description": "Wound <!DOCTYPE html>"},
            payload | {"description": "Wound <?note?>"},
            payload | {"name": "<script>"},
            payload | {"item": "a" * 141},
            payload | {"item_group": " Services "},
        ):
            with self.subTest(invalid=invalid):
                with self.assertRaises(Invalid):
                    clinical_master_forms.create_procedure_template(self.gateway, invalid, "csrf")

    def test_procedure_create_preserves_native_name_but_rejects_wire_unsafe_names(self):
        payload = {
            "name": "Wound care + dressing / wrap (25%)",
            "description": "Clean and dress wound", "item": "PROC-1", "item_group": "Services",
        }
        self.gateway.create_clinical_master_procedure_template.side_effect = (
            lambda submitted: {"name": submitted["name"]}
        )
        self.assertEqual(clinical_master_forms.create_procedure_template(
            self.gateway, payload, "csrf"
        ), {"name": payload["name"]})
        self.gateway.create_clinical_master_procedure_template.assert_called_once_with(payload)
        self.gateway.create_clinical_master_procedure_template.reset_mock()
        for name in ("Wound\u200bcare", "Wound\x85care", "Wound\ue000care", "𐐀" * 141):
            with self.subTest(name=name), self.assertRaisesRegex(
                Invalid, r"^Invalid procedure template fields\.$",
            ):
                clinical_master_forms.create_procedure_template(
                    self.gateway, payload | {"name": name}, "csrf"
                )
        self.gateway.create_clinical_master_procedure_template.assert_not_called()

    def test_procedure_description_accepts_multiline_small_text(self):
        payload = {
            "name": "Wound dressing",
            "description": "Wound > 5 cm\nSize < 5 cm\n" + "Review dressing instructions. " * 6 + "Done.",
            "item": "PROC-1",
            "item_group": "Services",
        }
        self.assertEqual(clinical_master_forms.create_procedure_template(
            self.gateway, payload, "csrf"
        ), {"name": payload["name"]})
        self.gateway.create_clinical_master_procedure_template.assert_called_once_with(payload)

    def test_procedure_description_accepts_plain_comparisons_between_words(self):
        payload = {
            "name": "Wound dressing", "description": "dose < threshold and pulse > 90",
            "item": "PROC-1", "item_group": "Services",
        }
        self.assertEqual(clinical_master_forms.create_procedure_template(
            self.gateway, payload, "csrf"
        ), {"name": payload["name"]})
        self.gateway.create_clinical_master_procedure_template.assert_called_once_with(payload)

    def test_direct_procedure_rpc_trims_surrounding_description_whitespace(self):
        path = Path(clinical_master_forms.__file__).parents[1] / "api" / "clinical_master_forms.py"
        spec = importlib.util.spec_from_file_location("_procedure_template_rpc_test", path)
        api = importlib.util.module_from_spec(spec)
        with patch.dict("sys.modules", {
            "frappe": SimpleNamespace(whitelist=lambda **_: lambda fn: fn),
            "clinic_ui.api.patients": SimpleNamespace(
                _body=lambda form: {k: v for k, v in form.items() if k != "csrf_token"},
                _csrf_token=lambda form: form.get("csrf_token"),
            ),
        }):
            spec.loader.exec_module(api)
        api.Gateway = lambda: self.gateway
        payload = {
            "name": "Wound dressing", "description": "Wound > 5 cm\nSize < 5 cm",
            "item": "PROC-1", "item_group": "Services",
        }
        self.assertEqual(api.create_procedure_template(
            **(payload | {"description": f" \t{payload['description']}\n ", "csrf_token": "csrf"})
        ), {"name": payload["name"]})
        self.gateway.create_clinical_master_procedure_template.assert_called_once_with(payload)

    def test_create_procedure_template_conflict_uncertain_and_malformed_readback(self):
        payload = {
            "name": "Wound dressing", "description": "Clean and dress wound",
            "item": "PROC-1", "item_group": "Services",
        }
        self.gateway.create_clinical_master_procedure_template.side_effect = (
            ClinicalMasterOperationConflict()
        )
        self.assertEqual(
            clinical_master_forms.create_procedure_template(self.gateway, payload, "csrf"),
            {"status": 409, "code": "OPERATION_CONFLICT"},
        )
        self.gateway.create_clinical_master_procedure_template.side_effect = (
            ClinicalMasterWriteUncertain()
        )
        self.assertEqual(
            clinical_master_forms.create_procedure_template(self.gateway, payload, "csrf"),
            {"status": 409, "code": "WRITE_UNCERTAIN"},
        )
        self.assertEqual(self.gateway.strip_message_channels.call_count, 2)
        self.gateway.create_clinical_master_procedure_template.side_effect = None
        self.gateway.create_clinical_master_procedure_template.return_value = {
            "name": "Wound dressing", "rate": 500,
        }
        self.assertEqual(
            clinical_master_forms.create_procedure_template(self.gateway, payload, "csrf"),
            {"status": 409, "code": "WRITE_UNCERTAIN"},
        )
        self.gateway.rollback.assert_called_once_with()
        self.gateway.deny.assert_not_called()


class ClinicalMasterProductionAuthorizationTests(unittest.TestCase):
    def _gateway(self, site="clinic-18093-uat.local"):
        root = tempfile.TemporaryDirectory()
        self.addCleanup(root.cleanup)
        private = Path(root.name) / "sites" / site / "private"
        private.mkdir(parents=True)
        marker = Path(root.name) / "enrollment.json"
        raw = json.dumps({
            "site": site, "private_path": str(private.resolve()), "version": 1,
            "installation_id": "1" * 64,
        }).encode()
        marker.write_bytes(raw)
        marker.chmod(0o600)
        with_env = patch.dict("os.environ", {"CLINIC_UI_PRODUCTION_MARKER_PATH": str(marker.resolve())})
        with_env.start()
        self.addCleanup(with_env.stop)
        secret = "s" * 40
        role = "Clinic Clinical Master Maintainer"
        user, sid = "adm@example.test", "browser-sid"
        settings = {
            "clinic_ui_production_read_enabled": True,
            "clinic_ui_production_site": site,
            "clinic_ui_production_marker_sha256": hashlib.sha256(raw).hexdigest(),
            "clinic_ui_production_role_map": {"ADM": ["Item Manager"]},
            "clinic_ui_production_epoch_secret": secret,
            "clinic_ui_production_patient_ref_key": base64.urlsafe_b64encode(
                b"r" * 64
            ).decode().rstrip("="),
        }
        request = SimpleNamespace(headers={
            "X-Clinic-Workspace": "ADM",
            "X-Clinic-Session-Epoch": session_epoch(secret.encode(), site, sid),
        }, cookies={"sid": sid})
        db = SimpleNamespace(
            get_value=Mock(return_value={"name": user, "enabled": 1, "user_type": "System User"}),
            get_values=Mock(return_value=[("Item Manager",), (role,)]),
        )
        gw = SimpleNamespace(
            deny=Mock(side_effect=Denied), mark_no_store=Mock(), suppress_traceback=Mock(),
            setting=settings.get, site=site,
            current_session=SessionView(sid, user, "Synthetic ADM", True, ("Item Manager", role)),
            fresh_user_roles=Mock(return_value=("Item Manager", role)),
            csrf_token_valid=lambda token: token == "csrf",
            frappe=SimpleNamespace(
                local=SimpleNamespace(site=site, request=request),
                get_site_path=lambda _: str(private.resolve()), db=db,
            ),
            clinical_master_practitioner=Mock(return_value={"name": "P-1"}),
            save_clinical_master_practitioner=Mock(return_value={"name": "P-1"}),
            create_clinical_master_lab=Mock(return_value={"name": "LAB-1"}),
            search_clinical_master_procedure_items=Mock(
                return_value={"items": [], "has_more": False}
            ),
            search_clinical_master_procedure_groups=Mock(
                return_value={"items": [], "has_more": False}
            ),
            create_clinical_master_procedure_template=Mock(
                return_value={"name": "Wound dressing"}
            ),
            strip_message_channels=Mock(),
        )
        return gw, settings

    def _operations(self, gw):
        return (
            (clinical_master_forms.save_practitioner, {
                "name": "P-1", "modified": "v1", "item": "CONSULT", "rate": 500,
            }, gw.save_clinical_master_practitioner),
            (clinical_master_forms.create_lab, {
                "name": "LAB-1", "item_code": "LAB-1", "item_group": "Services",
                "department": "Pathology", "rate": 300,
            }, gw.create_clinical_master_lab),
        )

    def _opt_in(self, settings, site):
        settings.update(
            clinic_ui_production_clinical_master_write_enabled=True,
            clinic_ui_production_clinical_master_write_site=site,
        )

    def _procedure_create_context(self):
        gw, settings = self._gateway()
        self._opt_in(settings, gw.site)
        roles = (*gw.current_session.roles, "System Manager")
        gw.current_session = replace(gw.current_session, roles=roles)
        gw.frappe.db.get_values.return_value = [(role,) for role in roles]
        gw.frappe.ValidationError = Invalid
        gw.frappe.throw = Mock(side_effect=Invalid)
        payload = {
            "name": "Wound dressing", "description": "Clean and dress wound",
            "item": "PROC-1", "item_group": "Services",
        }
        return gw, settings, payload

    def test_procedure_create_allows_qualified_adm_with_system_manager(self):
        gw, _, payload = self._procedure_create_context()
        self.assertEqual(
            clinical_master_forms.create_procedure_template(gw, payload, "csrf"),
            {"name": payload["name"]},
        )
        gw.create_clinical_master_procedure_template.assert_called_once_with(payload)
        gw.frappe.db.get_values.assert_called_once_with(
            "Has Role", {"parent": gw.current_session.user, "parenttype": "User"}, "role",
            cache=False, for_update=True, wait=False,
        )
        for endpoint, body, native in self._operations(gw):
            with self.assertRaises(Denied):
                endpoint(gw, body, "csrf")
            native.assert_not_called()

    def test_system_manager_coexistence_leaves_procedure_create_gates_intact(self):
        for case in ("workspace", "epoch", "cookie", "csrf", "stale_roles", "no_adm", "disabled_consent",
                     "wrong_consent_site", "administrator", "administrator_role", "latch"):
            with self.subTest(case=case):
                gw, settings, payload = self._procedure_create_context()
                csrf = "csrf"
                request = gw.frappe.local.request
                if case == "workspace":
                    settings["clinic_ui_production_role_map"]["DOC"] = ["Clinic Clinical Master Maintainer"]
                    request.headers["X-Clinic-Workspace"] = "DOC"
                elif case == "epoch":
                    request.headers["X-Clinic-Session-Epoch"] = "stale"
                elif case == "cookie":
                    request.cookies["sid"] = "different"
                elif case == "csrf":
                    csrf = "wrong"
                elif case == "stale_roles":
                    gw.current_session = replace(gw.current_session, roles=("Item Manager", "System Manager"))
                elif case == "no_adm":
                    gw.current_session = replace(gw.current_session, roles=("System Manager",))
                    gw.frappe.db.get_values.return_value = [("System Manager",)]
                elif case == "disabled_consent":
                    settings["clinic_ui_production_clinical_master_write_enabled"] = False
                elif case == "wrong_consent_site":
                    settings["clinic_ui_production_clinical_master_write_site"] = "other.example.test"
                elif case == "administrator_role":
                    gw.frappe.db.get_values.return_value.append(("Administrator",))
                    gw.current_session = replace(
                        gw.current_session, roles=(*gw.current_session.roles, "Administrator"),
                    )
                else:
                    user = "Administrator" if case == "administrator" else LATCH_ACTOR
                    gw.current_session = replace(gw.current_session, user=user)
                    gw.frappe.db.get_value.return_value["name"] = user
                with self.assertRaises(Denied):
                    clinical_master_forms.create_procedure_template(gw, payload, csrf)
                gw.create_clinical_master_procedure_template.assert_not_called()

    def test_qualified_system_manager_cannot_override_native_procedure_create_denial(self):
        gw, _, payload = self._procedure_create_context()
        denial = Denied("native create denied")
        gw.create_clinical_master_procedure_template.side_effect = denial
        with self.assertRaises(Denied) as error:
            clinical_master_forms.create_procedure_template(gw, payload, "csrf")
        self.assertIs(error.exception, denial)
        gw.create_clinical_master_procedure_template.assert_called_once_with(payload)

    def test_procedure_create_mode_cannot_be_supplied_in_payload(self):
        gw, _, payload = self._procedure_create_context()
        with self.assertRaises(Invalid):
            clinical_master_forms.create_procedure_template(gw, dict(payload, procedure_create=True), "csrf")
        gw.create_clinical_master_procedure_template.assert_not_called()
        for endpoint, body, native in self._operations(gw):
            with self.assertRaises(Denied):
                endpoint(gw, dict(body, procedure_create=True), "csrf")
            native.assert_not_called()

    def test_procedure_create_mode_requires_write_and_strict_current_adm(self):
        gw, _, _ = self._procedure_create_context()
        with self.assertRaises(Denied):
            clinical_master_forms._authorize(gw, "csrf", procedure_create=True)
        for codes, options in (
            (ADMIN_ROLE_CODES, {"current_actor": False}),
            (ADMIN_ROLE_CODES, {"strict_selection": False}),
            (ADMIN_ROLE_CODES, {"bootstrap": True}),
            (frozenset({"ADM", "DOC"}), {}),
        ):
            with self.subTest(codes=codes, options=options), self.assertRaises(Denied):
                clinical_master_forms.production_read.authorize_if_selected(
                    gw, codes, **dict(
                        {"procedure_create": True, "current_actor": True, "strict_selection": True},
                        **options,
                    ),
                )
        gw.frappe.db.get_values.assert_not_called()
        gw.create_clinical_master_procedure_template.assert_not_called()

    def test_practitioner_read_uses_production_only_enrollment_without_write_consent(self):
        gw, _ = self._gateway()
        self.assertEqual(clinical_master_forms.practitioner(gw, {"name": "P-1"}, "csrf"), {"name": "P-1"})
        gw.clinical_master_practitioner.assert_called_once_with("P-1")
        gw.frappe.db.get_values.assert_not_called()

    def test_both_writes_require_explicit_opt_in_and_fresh_ordinary_admin_roles(self):
        for site in ("clinic-18093-uat.local", "other-enrolled.example.test"):
            with self.subTest(site=site):
                gw, settings = self._gateway(site)
                self._opt_in(settings, site)
                for endpoint, body, native in self._operations(gw):
                    self.assertEqual(endpoint(gw, body, "csrf"), {"name": body["name"]})
                    native.assert_called_once()
                self.assertEqual(gw.frappe.db.get_values.call_count, 2)
                self.assertIs(gw.frappe.db.get_values.call_args.kwargs["for_update"], True)
                self.assertIs(gw.frappe.db.get_values.call_args.kwargs["wait"], False)

    def test_write_denies_absent_or_wrong_site_or_non_boolean_consent(self):
        for consent in ({}, {"enabled": True, "site": "another.example.test"},
                        {"enabled": "true", "site": "clinic-18093-uat.local"}):
            with self.subTest(consent=consent):
                gw, settings = self._gateway()
                settings.update({
                    "clinic_ui_production_clinical_master_write_" + key: value
                    for key, value in consent.items()
                })
                for endpoint, body, native in self._operations(gw):
                    with self.assertRaises(Denied):
                        endpoint(gw, body, "csrf")
                    native.assert_not_called()

    def test_both_writes_deny_missing_or_mismatched_enrollment(self):
        for mismatch in ("missing_marker", "wrong_site"):
            with self.subTest(mismatch=mismatch):
                gw, settings = self._gateway()
                self._opt_in(settings, gw.site)
                if mismatch == "missing_marker":
                    settings.pop("clinic_ui_production_marker_sha256")
                else:
                    settings["clinic_ui_production_site"] = "copied.example.test"
                for endpoint, body, native in self._operations(gw):
                    with self.assertRaises(Denied):
                        endpoint(gw, body, "csrf")
                    native.assert_not_called()
                with self.assertRaises(Denied):
                    clinical_master_forms.practitioner(gw, {"name": "P-1"}, "csrf")
                gw.clinical_master_practitioner.assert_not_called()

    def test_both_writes_deny_revoked_admin_even_with_cached_role_and_valid_epoch(self):
        gw, settings = self._gateway()
        self._opt_in(settings, gw.site)
        gw.frappe.db.get_values.return_value = [("Clinic Clinical Master Maintainer",)]
        for endpoint, body, native in self._operations(gw):
            with self.assertRaises(Denied):
                endpoint(gw, body, "csrf")
            native.assert_not_called()

    def test_both_writes_deny_stale_native_roles_even_when_admin_remains_enrolled(self):
        gw, settings = self._gateway()
        self._opt_in(settings, gw.site)
        gw.frappe.db.get_values.return_value = [("Item Manager",)]
        for endpoint, body, native in self._operations(gw):
            with self.assertRaises(Denied):
                endpoint(gw, body, "csrf")
            native.assert_not_called()

    def test_existing_writes_deny_system_manager_even_with_current_adm_scope(self):
        gw, settings = self._gateway()
        self._opt_in(settings, gw.site)
        view = gw.current_session
        gw.current_session = SessionView(
            view.sid, view.user, view.full_name, view.enabled, ("Item Manager", "System Manager"),
        )
        gw.frappe.db.get_values.return_value = [("Item Manager",), ("System Manager",)]
        for endpoint, body, native in self._operations(gw):
            with self.assertRaises(Denied):
                endpoint(gw, body, "csrf")
            native.assert_not_called()

    def test_ordinary_admin_native_denial_is_not_overridden_by_write_consent(self):
        gw, settings = self._gateway()
        self._opt_in(settings, gw.site)
        for endpoint, body, native in self._operations(gw):
            native.side_effect = Denied()
            with self.assertRaises(Denied):
                endpoint(gw, body, "csrf")
            native.assert_called_once()

    def test_procedure_setup_reuses_enrollment_write_consent_and_active_workspace(self):
        gw, settings = self._gateway()
        payload = {
            "name": "Wound dressing", "description": "Clean and dress wound",
            "item": "PROC-1", "item_group": "Services",
        }
        self.assertEqual(
            clinical_master_forms.search_procedure_items(
                gw, {"query": "wound", "page": 1}, "csrf"
            ),
            {"items": [], "has_more": False},
        )
        gw.search_clinical_master_procedure_items.assert_called_once_with("wound", 1)
        with self.assertRaises(Denied):
            clinical_master_forms.create_procedure_template(gw, payload, "csrf")
        gw.create_clinical_master_procedure_template.assert_not_called()
        self._opt_in(settings, gw.site)
        self.assertEqual(
            clinical_master_forms.create_procedure_template(gw, payload, "csrf"),
            {"name": "Wound dressing"},
        )
        gw.create_clinical_master_procedure_template.assert_called_once_with(payload)

        gw2, settings2 = self._gateway()
        self._opt_in(settings2, gw2.site)
        gw2.frappe.local.request.headers["X-Clinic-Workspace"] = "DOC"
        for endpoint, body, native in (
            (clinical_master_forms.search_procedure_items, {"query": "wound", "page": 1},
             gw2.search_clinical_master_procedure_items),
            (clinical_master_forms.create_procedure_template, payload,
             gw2.create_clinical_master_procedure_template),
        ):
            with self.assertRaises(Denied):
                endpoint(gw2, body, "csrf")
            native.assert_not_called()

        gw3, settings3 = self._gateway()
        self._opt_in(settings3, gw3.site)
        gw3.frappe.db.get_values.return_value = [("Clinic Clinical Master Maintainer",)]
        with self.assertRaises(Denied):
            clinical_master_forms.create_procedure_template(gw3, payload, "csrf")
        gw3.create_clinical_master_procedure_template.assert_not_called()

    def test_procedure_search_denies_stale_cached_native_roles(self):
        gw, _ = self._gateway()
        gw.fresh_user_roles.return_value = ("Item Manager",)
        with self.assertRaises(Denied):
            clinical_master_forms.search_procedure_groups(
                gw, {"query": "Services", "page": 1}, "csrf"
            )
        gw.search_clinical_master_procedure_groups.assert_not_called()


class _ProcedureMeta:
    def __init__(self, fields, masked=(), permitted=None):
        self.fields = set(fields)
        self.masked = set(masked)
        self.permitted = dict(permitted or {})

    def has_field(self, field):
        return field in self.fields

    def get_permitted_fieldnames(self, **kwargs):
        permission_type = kwargs.get("permission_type")
        if permission_type in self.permitted:
            return sorted(self.permitted[permission_type])
        return sorted(self.fields)

    def get_masked_fields(self):
        return [SimpleNamespace(fieldname=field) for field in sorted(self.masked)]

    def get_field(self, field):
        if field not in self.fields:
            return None
        return SimpleNamespace(is_virtual=0)


class _FakeProcedureDoc:
    def __init__(self, doctype, values, frappe):
        self.doctype = doctype
        self.frappe = frappe
        self.name = values.get("name")
        self.check_permission = Mock()
        self._get_missing_mandatory_fields = Mock(return_value=[])
        self.insert = Mock(side_effect=self._insert)
        self.rate = values.get("rate", 0)
        for key, value in values.items():
            setattr(self, key, value)

    def _insert(self):
        self.name = self.template
        all_prices = sorted(
            self.frappe.prices + self.frappe.hidden_prices,
            key=lambda row: str(row.get("valid_from") or ""),
            reverse=True,
        )
        if getattr(self, "link_existing_item", 0) and getattr(self, "item", None):
            if all_prices:
                self.rate = all_prices[0].get("price_list_rate")
        self.frappe.db.set_value("Item", self.item, "disabled", 0)
        if self.name in self.frappe.templates or self.frappe.late_collision:
            raise Conflict("Native duplicate name details")
        self.frappe.templates[self.name] = self
        self.frappe.insert_count += 1
        if self.frappe.template_insert_hook is not None:
            self.frappe.template_insert_hook(self)


class _ProcedureFakeFrappe:
    def __init__(self):
        self.PermissionError = Denied
        self.ValidationError = Invalid
        self.DoesNotExistError = Denied
        self.local = SimpleNamespace(site="site.example.test")
        self.session = SimpleNamespace(user="adm@example.test")
        self.items = {
            "PROC-1": SimpleNamespace(
                name="PROC-1", item_code="PROC-1", item_name="Wound dressing",
                item_group="Services", description="Dressing item", disabled=0,
                is_stock_item=0, is_sales_item=1, is_purchase_item=0,
                include_item_in_manufacturing=0, stock_uom="Unit",
            ),
        }
        self.groups = {
            "Services": SimpleNamespace(
                name="Services", item_group_name="Clinical Services", is_group=0,
            ),
        }
        self.prices = [{
            "name": "PRICE-1", "item_code": "PROC-1", "price_list": "Standard Selling",
            "price_list_rate": 300, "valid_from": "2026-12-01", "valid_upto": None,
            "currency": "THB", "uom": "Unit", "selling": 1,
        }]
        self.hidden_prices = []
        self.templates = {}
        self.hidden_templates = set()
        self.deny_template_document_create = False
        self.late_collision = False
        self.insert_count = 0
        self.template_insert_hook = None
        self.denied_permissions = set()
        self.masked_fields = {}
        self.denied_fields = {}
        self.meta = {
            "Item": _ProcedureMeta(
                ("item_code", "item_name", "item_group", "description", "disabled",
                 "is_stock_item", "is_sales_item", "is_purchase_item",
                 "include_item_in_manufacturing", "stock_uom"),
            ),
            "Item Group": _ProcedureMeta(("is_group", "item_group_name")),
            "Item Price": _ProcedureMeta(
                ("item_code", "price_list", "price_list_rate", "valid_from",
                 "valid_upto", "currency", "uom", "selling"),
            ),
            "Clinical Procedure Template": _ProcedureMeta(
                ("template", "description", "item", "item_group", "item_code",
                 "link_existing_item", "is_billable", "consume_stock", "disabled",
                 "rate"),
            ),
        }
        self.permission_calls = []
        self.db = SimpleNamespace(
            exists=Mock(side_effect=self._exists),
            count=Mock(side_effect=lambda doctype, filters: sum(
                row["item_code"] == filters["item_code"]
                for row in self.prices + self.hidden_prices
            )),
            set_value=Mock(side_effect=self._set_value),
            rollback=Mock(),
            get_value=Mock(),
        )
        self.template_probes = []
        self.list_calls = []

    def get_meta(self, doctype):
        meta = self.meta[doctype]
        if doctype in self.masked_fields:
            meta.masked = set(self.masked_fields[doctype])
        if doctype in self.denied_fields:
            meta.permitted = dict(self.denied_fields[doctype])
        return meta

    def _exists(self, doctype, name):
        if doctype == "Clinical Procedure Template":
            return name in self.templates
        if doctype == "Item":
            return name in self.items
        return None

    def _set_value(self, doctype, name, field, value=None, **kwargs):
        if doctype == "Item":
            doc = self.items.get(name)
            if doc is not None:
                if isinstance(field, dict):
                    for key, item_value in field.items():
                        setattr(doc, key, item_value)
                else:
                    setattr(doc, field, value)
            return
        if doctype == "Item Price":
            for row in self.prices:
                if row.get("name") == name:
                    if isinstance(field, dict):
                        row.update(field)
                    else:
                        row[field] = value
                    return
        raise AssertionError(f"unexpected set_value {doctype} {name} {field}")

    def has_permission(self, doctype, ptype="read", doc=None, user=None, **kwargs):
        self.permission_calls.append((doctype, ptype, doc, user))
        if (doctype, ptype) in self.denied_permissions:
            return False
        if doc is not None and (doctype, ptype, getattr(doc, "name", None)) in self.denied_permissions:
            return False
        return True

    def get_doc(self, target, name=None, **kwargs):
        if isinstance(target, dict):
            assert target.get("doctype") == "Clinical Procedure Template"
            probe = _FakeProcedureDoc(target["doctype"], target, self)
            if self.deny_template_document_create:
                probe.check_permission.side_effect = Denied
            self.template_probes.append(probe)
            return probe
        if target == "Item":
            if name not in self.items:
                raise self.DoesNotExistError()
            return self.items[name]
        if target == "Item Group":
            if name not in self.groups:
                raise self.DoesNotExistError()
            return self.groups[name]
        if target == "Item Price":
            return SimpleNamespace(**next(row for row in self.prices if row["name"] == name))
        if target == "Clinical Procedure Template":
            if name not in self.templates:
                raise self.DoesNotExistError()
            return self.templates[name]
        raise AssertionError(f"unexpected get_doc {target} {name}")

    def _select(self, rows, fields, filters, limit_start, limit_page_length):
        selected = []
        for row in rows:
            values = row if isinstance(row, dict) else row.__dict__
            if any(values.get(key) != expected for key, expected in (filters or {}).items()):
                continue
            selected.append({
                field: values.get(field) if field != "name" else values.get("name")
                for field in fields
            })
        start = limit_start or 0
        if limit_page_length:
            return selected[start:start + limit_page_length]
        return selected[start:]

    def get_list(self, doctype, **query):
        self.list_calls.append((doctype, query))
        fields = list(query.get("fields") or ["name"])
        filters = query.get("filters") or {}
        limit_start = query.get("limit_start") or 0
        limit_page_length = query.get("limit_page_length")
        if doctype == "Item":
            rows = sorted(self.items.values(), key=lambda doc: doc.name)
        elif doctype == "Item Group":
            rows = sorted(self.groups.values(), key=lambda doc: doc.name)
        elif doctype == "Item Price":
            rows = sorted(self.prices, key=lambda row: row.get("name"))
        elif doctype == "Clinical Procedure Template":
            rows = [doc for name, doc in self.templates.items() if name not in self.hidden_templates]
        else:
            raise AssertionError(f"unexpected get_list {doctype}")
        if query.get("or_filters"):
            def matches(doc, field, pattern):
                literal = re.sub(r"\\(.)", r"\1", pattern[1:-1]).casefold()
                return literal in getattr(doc, field).casefold()

            rows = [
                row for row in rows if any(
                    matches(row, field, pattern)
                    for field, operator, pattern in query["or_filters"] if operator == "like"
                )
            ]
        result = self._select(rows, fields, filters, limit_start, limit_page_length)
        if doc_doctype_denied(self, doctype):
            raise self.PermissionError()
        return result


def doc_doctype_denied(frappe, doctype):
    return (doctype, "list") in frappe.denied_permissions


class ProcedureTemplateSetupGatewayTests(unittest.TestCase):
    def setUp(self):
        self.payload = {
            "name": "Wound dressing",
            "description": "Clean and dress wound",
            "item": "PROC-1",
            "item_group": "Services",
        }

    def _gateway(self):
        f = _ProcedureFakeFrappe()
        gateway = Gateway(f)
        return f, gateway

    def test_search_procedure_items_uses_authorized_enabled_non_stock_sales_items(self):
        f, gateway = self._gateway()
        f.items["PROC-2"] = SimpleNamespace(
            name="PROC-2", item_code="PROC-2", item_name="Wound review",
            item_group="Services", description="", disabled=0,
            is_stock_item=0, is_sales_item=1, is_purchase_item=0,
            include_item_in_manufacturing=0, stock_uom="Unit",
        )
        f.items["PROC-3"] = SimpleNamespace(
            name="PROC-3", item_code="PROC-3", item_name="Wound stock",
            item_group="Services", description="", disabled=0,
            is_stock_item=1, is_sales_item=1, is_purchase_item=0,
            include_item_in_manufacturing=0, stock_uom="Unit",
        )
        f.items["PROC-4"] = SimpleNamespace(
            name="PROC-4", item_code="PROC-4", item_name="Wound not sales",
            item_group="Services", description="", disabled=0,
            is_stock_item=0, is_sales_item=0, is_purchase_item=0,
            include_item_in_manufacturing=0, stock_uom="Unit",
        )
        f.items["PROC-5"] = SimpleNamespace(
            name="PROC-5", item_code="PROC-5", item_name="Wound disabled",
            item_group="Services", description="", disabled=1,
            is_stock_item=0, is_sales_item=1, is_purchase_item=0,
            include_item_in_manufacturing=0, stock_uom="Unit",
        )
        f.items["OTHER-1"] = SimpleNamespace(
            name="OTHER-1", item_code="OTHER-1", item_name="Unrelated service",
            item_group="Services", description="", disabled=0,
            is_stock_item=0, is_sales_item=1, is_purchase_item=0,
            include_item_in_manufacturing=0, stock_uom="Unit",
        )
        result = gateway.search_clinical_master_procedure_items("wound", 1)
        self.assertEqual(result, {
            "items": [
                {"name": "PROC-1", "label": "Wound dressing", "item_group": "Services"},
                {"name": "PROC-2", "label": "Wound review", "item_group": "Services"},
            ],
            "has_more": False,
        })
        self.assertNotIn("rate", result["items"][0])

    def test_search_procedure_items_pages_by_name_and_label(self):
        f, gateway = self._gateway()
        for index in range(25):
            name = f"PROC-{index:03d}"
            f.items[name] = SimpleNamespace(
                name=name, item_code=name, item_name=f"Service {index}",
                item_group="Services", description="", disabled=0,
                is_stock_item=0, is_sales_item=1, is_purchase_item=0,
                include_item_in_manufacturing=0, stock_uom="Unit",
            )
        first = gateway.search_clinical_master_procedure_items("Service", 1)
        second = gateway.search_clinical_master_procedure_items("Service", 2)
        self.assertEqual(len(first["items"]), 20)
        self.assertTrue(first["has_more"])
        self.assertEqual(len(second["items"]), 5)
        self.assertFalse(second["has_more"])
        by_name = gateway.search_clinical_master_procedure_items("PROC-004", 1)
        self.assertEqual([row["name"] for row in by_name["items"]], ["PROC-004"])

    def test_search_procedure_groups_returns_authorized_group_options_including_roots(self):
        f, gateway = self._gateway()
        f.groups["All Item Groups"] = SimpleNamespace(
            name="All Item Groups", item_group_name="All Item Groups", is_group=1,
        )
        result = gateway.search_clinical_master_procedure_groups("all", 1)
        self.assertEqual(result, {
            "items": [{"name": "All Item Groups", "label": "All Item Groups"}],
            "has_more": False,
        })
        self.assertEqual(gateway.search_clinical_master_procedure_groups("clinical", 1), {
            "items": [{"name": "Services", "label": "Clinical Services"}],
            "has_more": False,
        })

    def test_native_search_pages_past_50_without_skipping_eligible_items(self):
        f, gateway = self._gateway()
        for index in range(1003):
            name = f"SERV-{index:04d}"
            f.items[name] = SimpleNamespace(
                name=name, item_name="A 10%_service", item_group="Services",
                disabled=0, is_stock_item=0, is_sales_item=1,
            )
        f.items["SERV-0999"].is_stock_item = 1
        first = gateway.search_clinical_master_procedure_items("10%_", 50)
        self.assertEqual(first["items"][-1]["name"], "SERV-1000")
        self.assertTrue(first["has_more"])
        result = gateway.search_clinical_master_procedure_items("10%_", 51)
        self.assertEqual([row["name"] for row in result["items"]], ["SERV-1001", "SERV-1002"])
        self.assertFalse(result["has_more"])
        self.assertEqual(len(f.list_calls), 2)
        self.assertEqual(f.list_calls[-1], ("Item", {
            "filters": {"disabled": 0, "is_stock_item": 0, "is_sales_item": 1},
            "or_filters": [["name", "like", r"%10\%\_%"], ["item_name", "like", r"%10\%\_%"]],
            "fields": ["name"],
            "order_by": "name asc",
            "limit_start": 1000,
            "limit_page_length": 21,
        }))

    def test_search_rejects_masked_projection_fields(self):
        f, gateway = self._gateway()
        f.masked_fields["Item"] = {"item_name"}
        with self.assertRaises(Denied):
            gateway.search_clinical_master_procedure_items("wound", 1)

    def test_search_fails_closed_when_list_and_document_permissions_disagree(self):
        f, gateway = self._gateway()
        f.denied_permissions.add(("Item", "read", "PROC-1"))
        with self.assertRaises(SearchUnavailable):
            gateway.search_clinical_master_procedure_items("wound", 1)

    def test_linked_template_preserves_item_and_prices(self):
        f, gateway = self._gateway()
        item_before = dict(f.items["PROC-1"].__dict__)
        prices_before = [dict(row) for row in f.prices]
        result = gateway.create_clinical_master_procedure_template(self.payload)
        self.assertEqual(result, {"name": "Wound dressing"})
        self.assertNotIn("rate", result)
        template = f.templates["Wound dressing"]
        self.assertEqual(template.template, self.payload["name"])
        self.assertEqual(template.description, self.payload["description"])
        self.assertEqual(template.item, "PROC-1")
        self.assertEqual(template.item_code, "PROC-1")
        self.assertEqual(template.item_group, "Services")
        self.assertEqual(
            (template.link_existing_item, template.is_billable, template.consume_stock),
            (1, 1, 0),
        )
        self.assertEqual(template.rate, 300)
        self.assertEqual(f.items["PROC-1"].__dict__, item_before)
        self.assertEqual(f.prices, prices_before)
        self.assertEqual(f.insert_count, 1)
        self.assertEqual(f.prices[0]["price_list_rate"], 300)
        self.assertNotIn(
            "Item Price", [call.args[0] for call in f.db.set_value.call_args_list]
        )

    def test_denied_item_write_does_not_insert_template(self):
        f, gateway = self._gateway()
        f.denied_permissions.add(("Item", "write", "PROC-1"))
        self.assertEqual(len(gateway.search_clinical_master_procedure_items("wound", 1)["items"]), 1)
        with self.assertRaises(Denied):
            gateway.create_clinical_master_procedure_template(self.payload)
        self.assertEqual(f.insert_count, 0)
        self.assertEqual(f.templates, {})
        self.assertTrue(all(probe.insert.call_count == 0 for probe in f.template_probes))

    def test_no_insert_on_disabled_stock_or_non_sales_item(self):
        for field, value in (
            ("disabled", 1), ("is_stock_item", 1), ("is_sales_item", 0),
        ):
            with self.subTest(field=field):
                f, gateway = self._gateway()
                setattr(f.items["PROC-1"], field, value)
                with self.assertRaises(Invalid):
                    gateway.create_clinical_master_procedure_template(self.payload)
                self.assertEqual(f.insert_count, 0)
                self.assertTrue(all(probe.insert.call_count == 0 for probe in f.template_probes))

    def test_no_insert_when_group_is_missing_or_unauthorized(self):
        f, gateway = self._gateway()
        with self.assertRaises(Denied):
            gateway.create_clinical_master_procedure_template({**self.payload, "item_group": "Missing"})
        f.denied_permissions.add(("Item Group", "read"))
        with self.assertRaises(Denied):
            gateway.create_clinical_master_procedure_template(self.payload)
        self.assertEqual(f.insert_count, 0)

    def test_no_insert_when_template_create_denied_or_masked(self):
        f, gateway = self._gateway()
        f.denied_permissions.add(("Clinical Procedure Template", "create"))
        with self.assertRaises(Denied):
            gateway.create_clinical_master_procedure_template(self.payload)
        self.assertEqual(f.insert_count, 0)
        f, gateway = self._gateway()
        f.masked_fields["Clinical Procedure Template"] = {"description"}
        with self.assertRaises(Denied):
            gateway.create_clinical_master_procedure_template(self.payload)
        self.assertEqual(f.insert_count, 0)

    def test_absent_price_is_not_a_template_create_failure(self):
        f, gateway = self._gateway()
        f.prices = []
        result = gateway.create_clinical_master_procedure_template(self.payload)
        self.assertEqual(result, {"name": "Wound dressing"})
        self.assertEqual(f.templates["Wound dressing"].rate, 0)

    def test_hidden_zero_price_never_looks_like_no_prices(self):
        f, gateway = self._gateway()
        f.hidden_prices = [dict(f.prices[0], price_list_rate=0)]
        f.prices = []
        with self.assertRaises(Denied):
            gateway.create_clinical_master_procedure_template(self.payload)
        self.assertEqual(f.insert_count, 0)

    def test_hidden_price_appearing_after_insert_rolls_back_template(self):
        f, gateway = self._gateway()
        f.template_insert_hook = lambda _doc: f.hidden_prices.append({
            "name": "PRICE-HIDDEN", "item_code": "PROC-1", "price_list": "Hidden",
            "price_list_rate": 777, "valid_from": "2026-12-20", "valid_upto": None,
            "currency": "THB", "uom": "Unit", "selling": 1,
        })
        with self.assertRaises(ClinicalMasterWriteUncertain):
            gateway.create_clinical_master_procedure_template(self.payload)
        f.db.rollback.assert_called_once_with()

    def test_older_visible_rate_is_not_evidence_but_tied_latest_rate_is(self):
        f, gateway = self._gateway()
        f.prices.extend([
            dict(f.prices[0], name="PRICE-2", valid_from="2026-12-03", price_list_rate=400),
            dict(f.prices[0], name="PRICE-3", valid_from="2026-12-03", price_list_rate=500),
        ])
        f.template_insert_hook = lambda doc: setattr(doc, "rate", 300)
        with self.assertRaises(ClinicalMasterWriteUncertain):
            gateway.create_clinical_master_procedure_template(self.payload)
        f.db.rollback.assert_called_once_with()

        f.templates.clear()
        f.template_insert_hook = lambda doc: setattr(doc, "rate", 500)
        self.assertEqual(
            gateway.create_clinical_master_procedure_template(self.payload),
            {"name": self.payload["name"]},
        )

    def test_distinct_authorized_group_not_required_to_match_items_group(self):
        f, gateway = self._gateway()
        f.groups["Other"] = SimpleNamespace(name="Other", item_group_name="Other", is_group=1)
        gateway.create_clinical_master_procedure_template(self.payload | {"item_group": "Other"})
        self.assertEqual(f.templates[self.payload["name"]].item_group, "Other")
        self.assertEqual(f.items["PROC-1"].item_group, "Services")

    def test_controller_price_or_item_change_rolls_back_uncertain(self):
        f, gateway = self._gateway()
        f.template_insert_hook = lambda _doc: f.prices[0].update(price_list_rate=999)
        with self.assertRaises(ClinicalMasterWriteUncertain):
            gateway.create_clinical_master_procedure_template(self.payload)
        f.db.rollback.assert_called_once_with()

        f, gateway = self._gateway()
        f.template_insert_hook = lambda _doc: setattr(f.items["PROC-1"], "item_name", "Changed")
        with self.assertRaises(ClinicalMasterWriteUncertain):
            gateway.create_clinical_master_procedure_template(self.payload)
        f.db.rollback.assert_called_once_with()

    def test_template_readback_rejects_different_native_fields(self):
        for field, value in (
            ("name", "Other template"), ("item_code", "OTHER"), ("consume_stock", 1),
        ):
            with self.subTest(field=field):
                f, gateway = self._gateway()
                f.template_insert_hook = lambda doc: setattr(doc, field, value)
                with self.assertRaises(ClinicalMasterWriteUncertain):
                    gateway.create_clinical_master_procedure_template(self.payload)
                f.db.rollback.assert_called_once_with()

    def test_existing_template_is_operation_conflict_before_insert(self):
        f, gateway = self._gateway()
        f.templates[self.payload["name"]] = SimpleNamespace(name=self.payload["name"])
        with self.assertRaises(ClinicalMasterOperationConflict):
            gateway.create_clinical_master_procedure_template(self.payload)
        self.assertEqual(f.insert_count, 0)
        f.template_probes[0].check_permission.assert_called_once_with("create")
        f.template_probes[0].insert.assert_not_called()
        f.db.exists.assert_not_called()

    def test_denied_existing_template_is_not_an_operation_conflict(self):
        for denial in ("list", "document", "late"):
            with self.subTest(denial=denial):
                f, gateway = self._gateway()
                doctype, name = "Clinical Procedure Template", self.payload["name"]
                if denial != "late":
                    f.templates[name] = SimpleNamespace(name=name)
                if denial == "list":
                    f.hidden_templates.add(name)
                elif denial == "document":
                    f.denied_permissions.add((doctype, "read", name))
                else:
                    f.late_collision = True
                with self.assertRaises(ClinicalMasterWriteUncertain):
                    gateway.create_clinical_master_procedure_template(self.payload)
                self.assertEqual(f.insert_count, 0)
                f.template_probes[0].insert.assert_called_once_with()
                f.db.rollback.assert_called_once_with()
                f.db.exists.assert_not_called()

    def test_concrete_template_create_denial_precedes_duplicate_lookup(self):
        f, gateway = self._gateway()
        f.templates[self.payload["name"]] = SimpleNamespace(name=self.payload["name"])
        f.deny_template_document_create = True
        with self.assertRaises(Denied):
            gateway.create_clinical_master_procedure_template(self.payload)
        f.template_probes[0].insert.assert_not_called()
        self.assertNotIn("Clinical Procedure Template", [doctype for doctype, _ in f.list_calls])
        f.db.exists.assert_not_called()

    def test_unreadable_price_or_item_price_fields_deny_before_insert(self):
        f, gateway = self._gateway()
        f.denied_permissions.add(("Item Price", "read", "PRICE-1"))
        with self.assertRaises(Denied):
            gateway.create_clinical_master_procedure_template(self.payload)
        self.assertEqual(f.insert_count, 0)
        f, gateway = self._gateway()
        f.denied_fields["Item Price"] = {"read": ["item_code", "valid_from"]}
        with self.assertRaises(Denied):
            gateway.create_clinical_master_procedure_template(self.payload)
        self.assertEqual(f.insert_count, 0)
        f, gateway = self._gateway()
        f.masked_fields["Item Price"] = {"price_list_rate"}
        with self.assertRaises(Denied):
            gateway.create_clinical_master_procedure_template(self.payload)
        self.assertEqual(f.insert_count, 0)


if __name__ == "__main__":
    unittest.main()
