import math
import types
import unittest
from datetime import datetime
from unittest import mock

from clinic_ui.endpoints import purchase_order_actions
from clinic_ui.runtime.frappe_gateway import Gateway
from .fake_gateway import (
    Denied,
    FakeGateway,
    NativePermissionDenied,
    NativeValidationError,
    session_view,
)


class FakeRow:
    def __init__(self, **values):
        self.__dict__.update(values)


class NativeDocStatus(int):
    """Frappe stores Document.docstatus as an int subclass."""


class FakeOrder:
    def __init__(
        self,
        *,
        docstatus=NativeDocStatus(0),
        modified=datetime(2026, 12, 1, 10, 0, 0, 123456),
    ):
        self.doctype = "Purchase Order"
        self.name = "PO-TEST-1"
        self.modified = modified
        self.docstatus = docstatus
        self.status = "Draft" if docstatus == 0 else "To Receive and Bill"
        self.supplier = "SUP-1"
        self.company = "Company A"
        self.items = [
            FakeRow(
                name="POI-1", parent=self.name, parenttype=self.doctype,
                parentfield="items", item_code="ITEM-1", qty=2.0, rate=3.0,
            ),
            FakeRow(
                name="POI-2", parent=self.name, parenttype=self.doctype,
                parentfield="items", item_code="ITEM-2", qty=4.0, rate=5.0,
            ),
        ]
        self.permission_denials = set()
        self.masked_fields = set()
        self.save_calls = 0
        self.submit_calls = 0
        self.save_error = None
        self.submit_error = None
        self.permission_calls = []
    def check_permission(self, action):
        self.permission_calls.append(action)
        if action in self.permission_denials:
            raise NativePermissionDenied(action)

    def apply_fieldlevel_read_permissions(self):
        for field in self.masked_fields:
            setattr(self, field, "XXXXXXXX")

    def save(self):
        self.save_calls += 1
        if self.save_error:
            raise self.save_error
        self.modified = datetime(2026, 12, 1, 10, 1, 0, 234567)

    def submit(self):
        self.submit_calls += 1
        if self.submit_error:
            raise self.submit_error
        self.docstatus = NativeDocStatus(1)
        self.status = "To Receive and Bill"
        self.modified = datetime(2026, 12, 1, 10, 2, 0, 345678)


def prepared_gateway(order=None):
    fake = FakeGateway(
        site="clinic.production",
        current_session=session_view(sid="sid-purchase"),
    )
    fake.setting = lambda key: (
        True if key == "clinic_ui_production_purchase_write_enabled" else None
    )
    fake.native_purchase_boundary_problem = lambda: None
    fake.native_purchase_draft_install_problem = lambda: None
    fake.csrf_token_valid = lambda token: token == "csrf-token-value"
    fake_order = order or FakeOrder()
    fake_docs = []
    fake.purchase_order_lifecycle_calls = []

    def save_locked_purchase_order_draft(doc):
        fake.purchase_order_lifecycle_calls.append(("save", tuple(doc.permission_calls)))
        doc.save()

    def submit_locked_purchase_order(doc):
        fake.purchase_order_lifecycle_calls.append(("submit", tuple(doc.permission_calls)))
        doc.submit()

    fake.save_locked_purchase_order_draft = save_locked_purchase_order_draft
    fake.submit_locked_purchase_order = submit_locked_purchase_order

    def get_doc(doctype, name, **kwargs):
        fake_docs.append((doctype, name, kwargs))
        return fake_order

    fake._frappe = types.SimpleNamespace(
        get_doc=get_doc,
        has_permission=lambda doctype, ptype=None: (
            doctype == "Purchase Order" and ptype in {"read", "write", "submit"}
        ),
        PermissionError=NativePermissionDenied,
        ValidationError=NativeValidationError,
    )
    fake.frappe = fake._frappe
    return fake, fake_order, fake_docs


def twenty_one_line_order():
    order = FakeOrder()
    order.items.extend(
        FakeRow(
            name=f"POI-{index}", parent=order.name, parenttype=order.doctype,
            parentfield="items", item_code=f"ITEM-{index}", qty=2.0, rate=3.0,
        )
        for index in range(3, 22)
    )
    return order


class EnrolledReadTests(unittest.TestCase):
    def test_draft_status_requires_integer_not_boolean_or_coercion(self):
        for status in (False, 0.0, "0", None, NativeDocStatus(1)):
            with self.subTest(status=status):
                self.assertIsNone(purchase_order_actions._read_form(
                    FakeOrder(docstatus=status), "PO-TEST-1",
                ))
        for status in (0, NativeDocStatus(0)):
            with self.subTest(status=status):
                self.assertIsNotNone(purchase_order_actions._read_form(
                    FakeOrder(docstatus=status), "PO-TEST-1",
                ))

    def test_form_returns_only_permission_checked_order_edit_fields(self):
        fake, order, docs = prepared_gateway()
        with mock.patch(
            "clinic_ui.endpoints.production_read.authorize_if_selected",
            return_value=(object(), fake.current_session, "PHA"),
        ) as authorize:
            result = purchase_order_actions.form(fake, "PO-TEST-1")
        authorize.assert_called_once_with(
            fake,
            purchase_order_actions.PO_ROLE_CODES,
            strict_selection=True,
            current_actor=False,
        )
        self.assertEqual(
            result,
            {
                "purchase_order": "PO-TEST-1",
                "modified": "2026-12-01 10:00:00.123456",
                "docstatus": 0,
                "supplier": "SUP-1",
                "items": [
                    {"line_id": "POI-1", "item_code": "ITEM-1", "qty": 2.0, "rate": 3.0},
                    {"line_id": "POI-2", "item_code": "ITEM-2", "qty": 4.0, "rate": 5.0},
                ],
            },
        )
        self.assertEqual(docs[0][:2], ("Purchase Order", "PO-TEST-1"))
        self.assertEqual(order.permission_denials, set())

    def test_form_returns_the_final_line_of_a_twenty_one_line_order(self):
        fake, order, _ = prepared_gateway(twenty_one_line_order())
        with mock.patch(
            "clinic_ui.endpoints.production_read.authorize_if_selected",
            return_value=(object(), fake.current_session, "PHA"),
        ):
            result = purchase_order_actions.form(fake, order.name)
        self.assertEqual([row["line_id"] for row in result["items"]],
                         [row.name for row in order.items])
        self.assertEqual(
            result["items"][-1],
            {"line_id": "POI-21", "item_code": "ITEM-21", "qty": 2.0, "rate": 3.0},
        )
        self.assertEqual(order.permission_calls, ["read"])

    def test_form_requires_selected_production_authorization_without_legacy_fallback(self):
        fake, _, docs = prepared_gateway()
        with mock.patch(
            "clinic_ui.endpoints.production_read.authorize_if_selected",
            return_value=None,
        ), mock.patch(
            "clinic_ui.endpoints.common.authorize",
            side_effect=AssertionError("new actions must not use legacy auth"),
        ) as legacy:
            with self.assertRaises(Denied):
                purchase_order_actions.form(fake, "PO-TEST-1")
        legacy.assert_not_called()
        self.assertEqual(docs, [])

    def test_form_refuses_a_fieldlevel_mask(self):
        fake, order, _ = prepared_gateway()
        order.masked_fields.add("supplier")
        with mock.patch(
            "clinic_ui.endpoints.production_read.authorize_if_selected",
            return_value=(object(), fake.current_session, "MGR"),
        ):
            with self.assertRaises(Denied):
                purchase_order_actions.form(fake, "PO-TEST-1")

    def test_form_refuses_native_document_read_denial(self):
        fake, order, _ = prepared_gateway()
        order.permission_denials.add("read")
        with mock.patch(
            "clinic_ui.endpoints.production_read.authorize_if_selected",
            return_value=(object(), fake.current_session, "PHA"),
        ):
            with self.assertRaises(Denied):
                purchase_order_actions.form(fake, "PO-TEST-1")


class EnrolledEditTests(unittest.TestCase):
    def test_save_changes_only_exact_child_qty_and_rate_without_submit(self):
        fake, order, _ = prepared_gateway()
        body = {
            "purchase_order": "PO-TEST-1",
            "modified": "2026-12-01 10:00:00.123456",
            "items": [
                {"line_id": "POI-1", "qty": 7, "rate": 8.5},
                {"line_id": "POI-2", "qty": 9, "rate": 10},
            ],
        }
        with mock.patch(
            "clinic_ui.endpoints.production_read.authorize_if_selected",
            return_value=(object(), fake.current_session, "PHA"),
        ) as authorize:
            result = purchase_order_actions.save(fake, body, "csrf-token-value")
        authorize.assert_called_once_with(
            fake,
            purchase_order_actions.PO_ROLE_CODES,
            strict_selection=True,
            current_actor=True,
        )
        self.assertEqual(result["docstatus"], 0)
        self.assertEqual((order.items[0].qty, order.items[0].rate), (7.0, 8.5))
        self.assertEqual(order.items[0].item_code, "ITEM-1")
        self.assertEqual(order.save_calls, 1)
        self.assertEqual(order.submit_calls, 0)
        self.assertEqual(
            fake.purchase_order_lifecycle_calls,
            [("save", ("read", "write"))],
        )
        self.assertEqual(fake.commit_calls, 1)
        self.assertEqual(fake.strip_calls, 1)

    def test_final_line_edit_requires_its_new_revision_for_submit(self):
        fake, order, _ = prepared_gateway(twenty_one_line_order())
        revision = {"purchase_order": order.name, "modified": str(order.modified)}
        body = {
            **revision,
            "items": [
                {"line_id": row.name, "qty": row.qty, "rate": row.rate}
                for row in order.items
            ],
        }
        body["items"][-1].update(qty=7, rate=8.5)
        with mock.patch(
            "clinic_ui.endpoints.production_read.authorize_if_selected",
            return_value=(object(), fake.current_session, "MGR"),
        ):
            saved = purchase_order_actions.save(fake, body, "csrf-token-value")
            self.assertEqual(saved.get("modified"), "2026-12-01 10:01:00.234567", saved)
            self.assertEqual(len(saved["items"]), 21)
            self.assertEqual(
                saved["items"][-1],
                {"line_id": "POI-21", "item_code": "ITEM-21", "qty": 7.0, "rate": 8.5},
            )
            self.assertEqual((order.items[-1].qty, order.items[-1].rate), (7.0, 8.5))
            stale = purchase_order_actions.submit(fake, revision, "csrf-token-value")
            self.assertEqual(stale, {"code": "STALE_VERSION"})
            self.assertEqual(fake.write_responses[-1][0], 409)
            self.assertEqual(order.submit_calls, 0)
            submitted = purchase_order_actions.submit(
                fake, {**revision, "modified": saved["modified"]}, "csrf-token-value"
            )
        self.assertEqual(
            submitted,
            {"purchase_order": order.name, "modified": "2026-12-01 10:02:00.345678",
             "docstatus": 1},
        )
        self.assertEqual(order.save_calls, 1)
        self.assertEqual(order.submit_calls, 1)
        self.assertEqual(fake.commit_calls, 2)

    def test_missing_or_duplicate_final_line_is_refused_without_mutation(self):
        for duplicate in (False, True):
            with self.subTest(duplicate=duplicate):
                fake, order, docs = prepared_gateway(twenty_one_line_order())
                edits = [
                    {"line_id": row.name, "qty": 7, "rate": 8.5}
                    for row in order.items[:-1]
                ]
                if duplicate:
                    edits.append(edits[0].copy())
                body = {"purchase_order": order.name, "modified": str(order.modified),
                        "items": edits}
                original_values = [(row.qty, row.rate) for row in order.items]
                with mock.patch(
                    "clinic_ui.endpoints.production_read.authorize_if_selected",
                    return_value=(object(), fake.current_session, "PHA"),
                ):
                    result = purchase_order_actions.save(fake, body, "csrf-token-value")
                self.assertEqual(result, {"code": "VALIDATION"})
                self.assertEqual(fake.write_responses, [(422, {"code": "VALIDATION"})])
                self.assertEqual(len(docs), 0 if duplicate else 1)
                self.assertEqual([(row.qty, row.rate) for row in order.items], original_values)
                self.assertEqual(order.save_calls, 0)
                self.assertEqual(fake.commit_calls, 0)

    def test_stale_version_refuses_before_mutation(self):
        fake, order, _ = prepared_gateway()
        body = {
            "purchase_order": "PO-TEST-1",
            "modified": "stale-version",
            "items": [{"line_id": "POI-1", "qty": 7, "rate": 8}],
        }
        with mock.patch(
            "clinic_ui.endpoints.production_read.authorize_if_selected",
            return_value=(object(), fake.current_session, "MGR"),
        ):
            result = purchase_order_actions.save(fake, body, "csrf-token-value")
        self.assertEqual(result, {"code": "STALE_VERSION"})
        self.assertEqual(order.save_calls, 0)
        self.assertEqual(fake.purchase_order_lifecycle_calls, [])
        self.assertEqual(fake.commit_calls, 0)
        self.assertEqual(fake.write_responses, [(409, {"code": "STALE_VERSION"})])

    def test_native_write_permission_denial_prevents_lifecycle_dispatch(self):
        fake, order, _ = prepared_gateway()
        order.permission_denials.add("write")
        body = {
            "purchase_order": "PO-TEST-1",
            "modified": "2026-12-01 10:00:00.123456",
            "items": [{"line_id": "POI-1", "qty": 7, "rate": 8}],
        }
        with mock.patch(
            "clinic_ui.endpoints.production_read.authorize_if_selected",
            return_value=(object(), fake.current_session, "PHA"),
        ):
            with self.assertRaises(Denied):
                purchase_order_actions.save(fake, body, "csrf-token-value")
        self.assertEqual(order.save_calls, 0)
        self.assertEqual(fake.purchase_order_lifecycle_calls, [])

    def test_submitted_order_cannot_be_edited(self):
        fake, order, _ = prepared_gateway(FakeOrder(docstatus=1))
        body = {
            "purchase_order": "PO-TEST-1",
            "modified": "2026-12-01 10:00:00.123456",
            "items": [
                {"line_id": "POI-1", "qty": 7, "rate": 8},
                {"line_id": "POI-2", "qty": 9, "rate": 10},
            ],
        }
        with mock.patch(
            "clinic_ui.endpoints.production_read.authorize_if_selected",
            return_value=(object(), fake.current_session, "PHA"),
        ):
            result = purchase_order_actions.save(fake, body, "csrf-token-value")
        self.assertEqual(result, {"code": "STALE_VERSION"})
        self.assertEqual(order.save_calls, 0)
        self.assertEqual(fake.commit_calls, 0)

    def test_foreign_child_row_refuses_without_mutation(self):
        fake, order, _ = prepared_gateway()
        body = {
            "purchase_order": "PO-TEST-1",
            "modified": "2026-12-01 10:00:00.123456",
            "items": [{"line_id": "OTHER-POI", "qty": 7, "rate": 8}],
        }
        with mock.patch(
            "clinic_ui.endpoints.production_read.authorize_if_selected",
            return_value=(object(), fake.current_session, "PHA"),
        ):
            result = purchase_order_actions.save(fake, body, "csrf-token-value")
        self.assertEqual(result, {"code": "VALIDATION"})
        self.assertEqual(order.save_calls, 0)
        self.assertEqual(fake.commit_calls, 0)

    def test_row_with_foreign_native_parent_is_never_edited(self):
        fake, order, _ = prepared_gateway()
        order.items[0].parent = "PO-OTHER"
        body = {
            "purchase_order": "PO-TEST-1",
            "modified": "2026-12-01 10:00:00.123456",
            "items": [
                {"line_id": "POI-1", "qty": 7, "rate": 8},
                {"line_id": "POI-2", "qty": 9, "rate": 10},
            ],
        }
        with mock.patch(
            "clinic_ui.endpoints.production_read.authorize_if_selected",
            return_value=(object(), fake.current_session, "PHA"),
        ):
            result = purchase_order_actions.save(fake, body, "csrf-token-value")
        self.assertEqual(result, {"code": "VALIDATION"})
        self.assertEqual(order.save_calls, 0)
        self.assertEqual(fake.commit_calls, 0)

    def test_duplicate_child_row_and_invalid_numbers_refuse_without_mutation(self):
        fake, order, _ = prepared_gateway()
        body = {
            "purchase_order": "PO-TEST-1",
            "modified": "2026-12-01 10:00:00.123456",
            "items": [
                {"line_id": "POI-1", "qty": 7, "rate": 8},
                {"line_id": "POI-1", "qty": 7, "rate": 8},
            ],
        }
        with mock.patch(
            "clinic_ui.endpoints.production_read.authorize_if_selected",
            return_value=(object(), fake.current_session, "PHA"),
        ):
            result = purchase_order_actions.save(fake, body, "csrf-token-value")
        self.assertEqual(result, {"code": "VALIDATION"})
        self.assertEqual(order.save_calls, 0)

    def test_nonfinite_quantity_is_rejected_without_mutation(self):
        fake, order, _ = prepared_gateway()
        body = {
            "purchase_order": "PO-TEST-1",
            "modified": "2026-12-01 10:00:00.123456",
            "items": [
                {"line_id": "POI-1", "qty": math.inf, "rate": 8},
                {"line_id": "POI-2", "qty": 9, "rate": 10},
            ],
        }
        with mock.patch(
            "clinic_ui.endpoints.production_read.authorize_if_selected",
            return_value=(object(), fake.current_session, "PHA"),
        ):
            result = purchase_order_actions.save(fake, body, "csrf-token-value")
        self.assertEqual(result, {"code": "VALIDATION"})
        self.assertEqual(order.save_calls, 0)

    def test_native_validation_failure_rolls_back_without_reporting_success(self):
        fake, order, _ = prepared_gateway()
        order.save_error = NativeValidationError("native reject")
        body = {
            "purchase_order": "PO-TEST-1",
            "modified": "2026-12-01 10:00:00.123456",
            "items": [
                {"line_id": "POI-1", "qty": 7, "rate": 8},
                {"line_id": "POI-2", "qty": 9, "rate": 10},
            ],
        }
        with mock.patch(
            "clinic_ui.endpoints.production_read.authorize_if_selected",
            return_value=(object(), fake.current_session, "PHA"),
        ):
            result = purchase_order_actions.save(fake, body, "csrf-token-value")
        self.assertEqual(result, {"code": "VALIDATION"})
        self.assertEqual(fake.rollback_calls, 1)
        self.assertEqual(fake.commit_calls, 0)

    def test_failed_rollback_escapes_instead_of_returning_an_error_envelope(self):
        fake, order, _ = prepared_gateway()
        order.save_error = RuntimeError("native save failed after mutation")

        def rollback_failure():
            fake.rollback_calls += 1
            raise RuntimeError("rollback unavailable")

        fake.rollback = rollback_failure
        body = {
            "purchase_order": "PO-TEST-1",
            "modified": "2026-12-01 10:00:00.123456",
            "items": [
                {"line_id": "POI-1", "qty": 7, "rate": 8},
                {"line_id": "POI-2", "qty": 9, "rate": 10},
            ],
        }
        with mock.patch(
            "clinic_ui.endpoints.production_read.authorize_if_selected",
            return_value=(object(), fake.current_session, "PHA"),
        ):
            with self.assertRaises(RuntimeError):
                purchase_order_actions.save(fake, body, "csrf-token-value")
        self.assertEqual(fake.rollback_calls, 1)
        self.assertEqual(fake.write_responses, [])
        self.assertEqual(fake.commit_calls, 0)

    def test_commit_validation_exception_is_uncertain_after_native_mutation(self):
        fake, order, _ = prepared_gateway()
        body = {
            "purchase_order": "PO-TEST-1",
            "modified": "2026-12-01 10:00:00.123456",
            "items": [
                {"line_id": "POI-1", "qty": 7, "rate": 8},
                {"line_id": "POI-2", "qty": 9, "rate": 10},
            ],
        }

        def commit_validation_error():
            fake.commit_calls += 1
            raise NativeValidationError("after-commit callback failed")

        fake.commit = commit_validation_error
        with mock.patch(
            "clinic_ui.endpoints.production_read.authorize_if_selected",
            return_value=(object(), fake.current_session, "PHA"),
        ):
            result = purchase_order_actions.save(fake, body, "csrf-token-value")
        self.assertEqual(result, {"code": "WRITE_UNCERTAIN"})
        self.assertEqual(order.save_calls, 1)
        self.assertEqual(fake.rollback_calls, 1)
        self.assertEqual(fake.commit_calls, 1)


class EnrolledSubmitTests(unittest.TestCase):
    def test_submit_uses_existing_locked_draft_and_returns_confirmed_native_version(self):
        fake, order, docs = prepared_gateway()
        body = {
            "purchase_order": "PO-TEST-1",
            "modified": "2026-12-01 10:00:00.123456",
        }
        with mock.patch(
            "clinic_ui.endpoints.production_read.authorize_if_selected",
            return_value=(object(), fake.current_session, "MGR"),
        ):
            result = purchase_order_actions.submit(fake, body, "csrf-token-value")
        self.assertEqual(
            result,
            {
                "purchase_order": "PO-TEST-1",
                "modified": "2026-12-01 10:02:00.345678",
                "docstatus": 1,
            },
        )
        self.assertEqual(order.submit_calls, 1)
        self.assertEqual(order.save_calls, 0)
        self.assertEqual(
            fake.purchase_order_lifecycle_calls,
            [("submit", ("read", "write", "submit"))],
        )
        self.assertTrue(docs[0][2].get("for_update"))
        self.assertEqual(fake.commit_calls, 1)
        self.assertEqual(fake.strip_calls, 1)

    def test_submit_replay_of_stale_version_does_not_submit_again(self):
        fake, order, _ = prepared_gateway()
        body = {
            "purchase_order": "PO-TEST-1",
            "modified": "2026-12-01 10:00:00.123456",
        }
        with mock.patch(
            "clinic_ui.endpoints.production_read.authorize_if_selected",
            return_value=(object(), fake.current_session, "MGR"),
        ):
            purchase_order_actions.submit(fake, body, "csrf-token-value")
            result = purchase_order_actions.submit(fake, body, "csrf-token-value")
        self.assertEqual(result, {"code": "STALE_VERSION"})
        self.assertEqual(order.submit_calls, 1)
        self.assertEqual(
            fake.purchase_order_lifecycle_calls,
            [("submit", ("read", "write", "submit"))],
        )
        self.assertEqual(fake.commit_calls, 1)

    def test_submit_rejects_boolean_docstatus_readback(self):
        fake, order, _ = prepared_gateway()

        def submit_with_boolean_docstatus():
            order.submit_calls += 1
            order.docstatus = True
            order.modified = datetime(2026, 12, 1, 10, 2, 0, 345678)

        order.submit = submit_with_boolean_docstatus
        body = {
            "purchase_order": "PO-TEST-1",
            "modified": "2026-12-01 10:00:00.123456",
        }
        with mock.patch(
            "clinic_ui.endpoints.production_read.authorize_if_selected",
            return_value=(object(), fake.current_session, "MGR"),
        ):
            result = purchase_order_actions.submit(fake, body, "csrf-token-value")
        self.assertEqual(result, {"code": "WRITE_UNCERTAIN"})
        self.assertEqual(fake.rollback_calls, 1)
        self.assertEqual(fake.commit_calls, 0)

    def test_native_submit_permission_denial_prevents_lifecycle_dispatch(self):
        fake, order, _ = prepared_gateway()
        order.permission_denials.add("submit")
        body = {
            "purchase_order": "PO-TEST-1",
            "modified": "2026-12-01 10:00:00.123456",
        }
        with mock.patch(
            "clinic_ui.endpoints.production_read.authorize_if_selected",
            return_value=(object(), fake.current_session, "MGR"),
        ):
            with self.assertRaises(Denied):
                purchase_order_actions.submit(fake, body, "csrf-token-value")
        self.assertEqual(order.submit_calls, 0)
        self.assertEqual(fake.commit_calls, 0)
        self.assertEqual(fake.purchase_order_lifecycle_calls, [])

    def test_capability_readiness_uses_action_specific_native_permissions(self):
        fake, _, _ = prepared_gateway()
        permissions = {"read": True, "write": True, "submit": False}
        fake.frappe.has_permission = lambda doctype, ptype=None: permissions.get(
            ptype, False
        )
        self.assertTrue(
            purchase_order_actions.enrolled_actions_enabled(fake, "PHA", "edit")
        )
        self.assertFalse(
            purchase_order_actions.enrolled_actions_enabled(fake, "PHA", "submit")
        )
        self.assertFalse(
            purchase_order_actions.enrolled_actions_enabled(fake, "REC", "edit")
        )

    def test_uncertain_native_submit_is_rolled_back_and_not_retried(self):
        fake, order, _ = prepared_gateway()
        order.submit_error = RuntimeError("failure after submit dispatch")
        body = {
            "purchase_order": "PO-TEST-1",
            "modified": "2026-12-01 10:00:00.123456",
        }
        with mock.patch(
            "clinic_ui.endpoints.production_read.authorize_if_selected",
            return_value=(object(), fake.current_session, "MGR"),
        ):
            result = purchase_order_actions.submit(fake, body, "csrf-token-value")
        self.assertEqual(result, {"code": "WRITE_UNCERTAIN"})
        self.assertEqual(fake.rollback_calls, 1)
        self.assertEqual(fake.commit_calls, 0)
        self.assertEqual(order.submit_calls, 1)
        self.assertEqual(
            fake.purchase_order_lifecycle_calls,
            [("submit", ("read", "write", "submit"))],
        )


class NativePurchaseOrderLifecycleAdapterTests(unittest.TestCase):
    def test_gateway_save_adapter_calls_only_native_document_save_once(self):
        doc = types.SimpleNamespace(save=mock.Mock(), submit=mock.Mock())
        Gateway(types.SimpleNamespace()).save_locked_purchase_order_draft(doc)
        doc.save.assert_called_once_with()
        doc.submit.assert_not_called()

    def test_gateway_submit_adapter_calls_only_native_document_submit_once(self):
        doc = types.SimpleNamespace(save=mock.Mock(), submit=mock.Mock())
        Gateway(types.SimpleNamespace()).submit_locked_purchase_order(doc)
        doc.submit.assert_called_once_with()
        doc.save.assert_not_called()


if __name__ == "__main__":
    unittest.main()
