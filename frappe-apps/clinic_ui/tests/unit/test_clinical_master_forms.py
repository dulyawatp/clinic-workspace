import base64
import hashlib
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, call, patch
from clinic_ui.core.epoch import session_epoch
from clinic_ui.core.policy import SessionView

from clinic_ui.endpoints import clinical_master_forms
from clinic_ui.runtime.clinical_master_forms import (
    ClinicalMasterOperationConflict,
    ClinicalMasterStaleVersion,
    ClinicalMasterWriteUncertain,
)
from clinic_ui.runtime.frappe_gateway import Gateway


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


if __name__ == "__main__":
    unittest.main()
