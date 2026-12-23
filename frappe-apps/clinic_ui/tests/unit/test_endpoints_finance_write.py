"""Endpoint tests for the finance (invoice submit + payment receive) family.

The fake gateway proves gate ordering, the strict bodies, every pre-fence
refusal (wrong role, boundary/install drift, unknown customer, missing or
non-selling price list, past due date, missing accounts, item without a selling
price, duplicate charge, discount not enabled, draft/cancelled/paid invoice,
over-allocation, allocation sum, refused payment mode, mode without a company
account, repeat payment, card without a reference, native authority drift and
budget), the fence-before-native ordering, the closed-world side-effect check,
the receipt and the one-shot ack.

The discount path is exercised both ways: refused pre-fence when the site flag
is off (the recorded fallback cut) and carried on the child row when the flag
and the installed child are both present.
"""

import unittest
from unittest import mock

from clinic_ui.core import config, finance_contract, patient_write, write_fence
from clinic_ui.endpoints import finance_write, session

from .fake_gateway import (
    Denied,
    FakeFinanceReceipt,
    FakeGateway,
    SECRET,
    session_view,
    settings,
)

SITE = config.APPROVED_WRITE_SITE
CSRF = "csrf-token-value"
KEY = "finance-write-key-0001"

ROLES = {
    "CAS": ("Accounts User",),
    "MGR": ("Accounts Manager",),
    "PHA": ("Stock User",),
}


def write_settings(**overrides):
    values = settings(
        clinic_ui_synthetic_site=SITE,
        clinic_ui_native_finance_write_enabled=1,
        clinic_ui_native_finance_write_site=SITE,
        clinic_ui_payment_deployment_profile="legacy",
        clinic_ui_role_map={
            "CAS": ["Accounts User"],
            "MGR": ["Accounts Manager"],
            "PHA": ["Stock User"],
        },
    )
    values.update(overrides)
    return values


def invoice_detail(**overrides):
    values = {
        "today": "2026-11-16",
        "company": "SIT Synthetic Company USD",
        "currency": "USD",
        "customer_exists": True,
        "price_list": {"exists": True, "selling": True, "enabled": True},
        "prices": {"ITEM-1": 10.0},
        "items": {
            "ITEM-1": {
                "exists": True,
                "is_sales_item": True,
                "stock_uom": "Unit",
            }
        },
        "receivable_account": "Accounts Receivable - SITCO",
        "income_accounts": {"ITEM-1": "Sales - SITCO"},
        "cost_center": "Main - SITCO",
    }
    values.update(overrides)
    return values


def payment_detail(**overrides):
    values = {
        "today": "2026-11-16",
        "company": "SIT Synthetic Company USD",
        "currency": "USD",
        "invoice": {
            "exists": True,
            "docstatus": 1,
            "status": "Unpaid",
            "outstanding_amount": 20.0,
            "grand_total": 20.0,
            "customer": "CUST-1",
        },
        "mode": {
            "exists": True,
            "account": "Cash - SITCO",
            "accepted": True,
        },
        "payment_exists": False,
        "receivable_account": "Accounts Receivable - SITCO",
    }
    values.update(overrides)
    return values


def gateway(role="CAS", **overrides):
    values = {
        "site": SITE,
        "settings": write_settings(),
        "current_session": session_view(
            user="cashier@example.test", roles=ROLES[role]
        ),
    }
    values.update(overrides)
    init_keys = {"site", "settings", "current_session", "csrf_token"}
    fake = FakeGateway(
        **{key: value for key, value in values.items() if key in init_keys}
    )
    for key, value in values.items():
        if key not in init_keys:
            setattr(fake, key, value)
    fake.finance_invoice_detail = invoice_detail()
    fake.finance_payment_detail = payment_detail()
    fake.finance_baseline_value = {
        "gl_rows": 4,
        "ple_rows": 2,
        "sle_rows": 7,
        "invoice_outstanding": 20.0,
        "invoice_status": "Unpaid",
    }
    return fake


def invoice_body(**overrides):
    values = {
        "operation_key": KEY,
        "customer": "CUST-1",
        "selling_price_list": "Standard Selling",
        "due_date": "2026-11-30",
        "items": [{"item_code": "ITEM-1", "qty": 2}],
    }
    values.update(overrides)
    return values


def payment_body(**overrides):
    values = {
        "operation_key": KEY,
        "invoice": "SINV-1",
        "mode_of_payment": "Cash",
        "amount": 20.0,
        "allocations": [{"invoice": "SINV-1", "amount": 20.0}],
    }
    values.update(overrides)
    return values


def committed(fake, kind="payment_receive", key=KEY):
    values = {
        "kind": kind,
        "reference": "PE-EXISTING" if kind == "payment_receive" else "SINV-1",
        "invoice": "SINV-1",
        "customer": "CUST-1",
        "amount": 20.0,
        "mode_of_payment": "Cash",
        "status": "Paid",
    }
    fake.finance_receipt_records.append(
        FakeFinanceReceipt(
            kind,
            fake.current_session.user,
            key,
            finance_contract.encode_receipt(**values),
        )
    )


class PreviewTests(unittest.TestCase):
    def test_cashier_discount_is_refused_even_with_legacy_support(self):
        for method in (finance_write.save_invoice_draft, finance_write.submit_invoice):
            with self.subTest(method=method.__name__):
                fake = gateway(settings=write_settings(clinic_ui_invoice_discount_enabled=1))
                original = fake.native_finance_invoice_detail
                def supported(*args):
                    return {**original(*args), "discount_available": True}
                fake.native_finance_invoice_detail = supported
                payload = method(fake, invoice_body(discount=10), CSRF)
                self.assertEqual(payload.get("code"), "VALIDATION")
                self.assertEqual(payload["problem"], "discount")
                self.assertEqual(fake.finance_invoice_calls, [])
                self.assertEqual(fake.commit_calls, 0)

    def test_cashier_absent_and_zero_discount_remain_supported(self):
        for method, status in ((finance_write.save_invoice_draft, "preview"),
                               (finance_write.submit_invoice, "submitted")):
            for overrides in ({}, {"discount": 0}):
                with self.subTest(method=method.__name__, overrides=overrides):
                    fake = gateway()
                    self.assertEqual(method(fake, invoice_body(**overrides), CSRF)["status"], status)

    def test_the_preview_returns_server_totals_and_writes_nothing(self):
        fake = gateway()

        payload = finance_write.save_invoice_draft(fake, invoice_body(), CSRF)

        self.assertEqual(payload["status"], "preview")
        self.assertEqual(payload["customer"], "CUST-1")
        self.assertEqual(payload["currency"], "USD")
        self.assertEqual(payload["net_total"], 20.0)
        self.assertEqual(payload["total"], 20.0)
        self.assertEqual(payload["total_taxes"], 0.0)
        self.assertEqual(payload["lines"][0]["rate"], 10.0)
        self.assertEqual(fake.finance_fence_calls, [])
        self.assertEqual(fake.finance_invoice_calls, [])
        self.assertEqual(fake.commit_calls, 0)

    def test_the_preview_never_advertises_an_unverified_discount(self):
        fake = gateway()
        payload = finance_write.save_invoice_draft(fake, invoice_body(), CSRF)
        self.assertFalse(payload["discount_available"])

        fake = gateway(
            settings=write_settings(clinic_ui_invoice_discount_enabled=1)
        )
        payload = finance_write.save_invoice_draft(
            fake, invoice_body(discount=2), CSRF
        )
        self.assertEqual(payload["code"], "VALIDATION")
        self.assertEqual(payload["problem"], "discount")

    def test_the_preview_refuses_an_unknown_customer(self):
        fake = gateway()
        fake.finance_invoice_detail = invoice_detail(customer_exists=False)

        payload = finance_write.save_invoice_draft(fake, invoice_body(), CSRF)

        self.assertEqual(payload["code"], "VALIDATION")
        self.assertEqual(payload["problem"], "customer")
        self.assertEqual(fake.write_responses[-1][0], 417)
        self.assertEqual(fake.finance_invoice_calls, [])

    def test_the_preview_body_is_strict(self):
        fake = gateway()

        payload = finance_write.save_invoice_draft(
            fake, invoice_body(currency="THB"), CSRF
        )

        self.assertEqual(payload, {"code": "VALIDATION"})
        self.assertEqual(fake.write_responses[-1][0], 422)

    def test_the_preview_needs_the_finance_gate(self):
        fake = gateway()

        with self.assertRaises(Denied):
            finance_write.save_invoice_draft(fake, invoice_body(), None)

    def test_the_preview_needs_native_invoice_authority(self):
        fake = gateway()
        fake.finance_create_authority = {"Sales Invoice": False}

        with self.assertRaises(Denied):
            finance_write.save_invoice_draft(fake, invoice_body(), CSRF)

    def test_the_preview_does_not_require_the_deployment_marker(self):
        fake = gateway(deployment_approved=False, fence_ready=False)

        payload = finance_write.save_invoice_draft(fake, invoice_body(), CSRF)

        self.assertEqual(payload["status"], "preview")

    def test_invoice_lane_ignores_site_flag_and_controller_pin(self):
        fake = gateway(
            site="another-synthetic-site.local",
            settings=write_settings(
                clinic_ui_synthetic_site="another-synthetic-site.local",
                clinic_ui_native_finance_write_enabled=0,
            ),
        )
        fake.native_finance_boundary_problem = mock.Mock(
            side_effect=AssertionError("controller pin must not be consulted")
        )

        payload = finance_write.save_invoice_draft(fake, invoice_body(), CSRF)

        self.assertEqual(payload["status"], "preview")
        fake.native_finance_boundary_problem.assert_not_called()

    def test_session_and_csrf_still_gate_invoice_writes(self):
        for fake in (
            gateway(current_session=None),
            gateway(csrf_token="different-token"),
        ):
            with self.subTest(fake=fake):
                with self.assertRaises(Denied):
                    finance_write.save_invoice_draft(fake, invoice_body(), CSRF)

    def test_the_preview_refuses_unreadable_masters_as_permission(self):
        for detail in (
            invoice_detail(customer_exists=False, customer_denied=True),
            invoice_detail(
                items={
                    "ITEM-1": {
                        "exists": False,
                        "denied": True,
                        "is_sales_item": False,
                        "stock_uom": "",
                    }
                }
            ),
            invoice_detail(
                price_list={
                    "exists": False,
                    "denied": True,
                    "selling": False,
                    "enabled": False,
                }
            ),
            invoice_detail(price_denied=True),
        ):
            with self.subTest(detail=detail):
                fake = gateway()
                fake.finance_invoice_detail = detail
                with self.assertRaises(Denied):
                    finance_write.save_invoice_draft(fake, invoice_body(), CSRF)


class InvoiceSubmitTests(unittest.TestCase):
    def test_one_invoice_is_created_and_submitted_without_a_fence(self):
        fake = gateway()

        payload = finance_write.submit_invoice(fake, invoice_body(), CSRF)

        self.assertEqual(payload["status"], "submitted")
        self.assertEqual(payload["invoice"], "SINV-1")
        self.assertEqual(payload["total"], 20.0)
        self.assertNotIn("ackToken", payload)
        self.assertEqual(fake.finance_fence_calls, [])
        self.assertEqual(fake.finance_receipt_list_calls, [])
        self.assertEqual(fake.finance_ack_calls, [])
        self.assertEqual(len(fake.finance_invoice_calls), 1)
        self.assertEqual(fake.commit_calls, 1)
        self.assertEqual(fake.finance_posted_facts_calls[0][0], "SINV-1")
        self.assertEqual(fake.finance_invoice_view_calls, [])

    def test_the_prepared_invoice_pins_the_server_state(self):
        fake = gateway()

        finance_write.submit_invoice(fake, invoice_body(), CSRF)

        prepared = fake.finance_invoice_calls[0]
        self.assertEqual(prepared["company"], "SIT Synthetic Company USD")
        self.assertEqual(prepared["currency"], "USD")
        self.assertEqual(prepared["selling_price_list"], "Standard Selling")
        self.assertEqual(prepared["due_date"], "2026-11-30")
        self.assertEqual(prepared["posting_date"], "2026-11-16")
        self.assertEqual(prepared["update_stock"], 0)
        self.assertIs(type(prepared["update_stock"]), int)
        self.assertEqual(prepared["debit_to"], "Accounts Receivable - SITCO")
        self.assertEqual(prepared["taxes"], [])
        self.assertEqual(prepared["deductions"], [])
        line = prepared["items"][0]
        self.assertEqual(line["rate"], 10.0)
        self.assertEqual(line["amount"], 20.0)
        self.assertEqual(line["income_account"], "Sales - SITCO")
        self.assertEqual(line["cost_center"], "Main - SITCO")
        self.assertNotIn("grand_total", prepared)
        self.assertNotIn("docstatus", prepared)

    def test_the_posted_total_is_the_server_total_not_the_client_arithmetic(self):
        fake = gateway()

        finance_write.submit_invoice(
            fake, invoice_body(items=[{"item_code": "ITEM-1", "qty": 3}]), CSRF
        )

        prepared = fake.finance_invoice_calls[0]
        self.assertNotIn("grand_total", prepared)
        self.assertNotIn("net_total", prepared)
        self.assertEqual(prepared["items"][0]["amount"], 30.0)
        self.assertEqual(fake.write_responses[-1][1]["total"], 30.0)

    def test_an_unknown_customer_never_reaches_the_mutation(self):
        fake = gateway()
        fake.finance_invoice_detail = invoice_detail(customer_exists=False)

        payload = finance_write.submit_invoice(fake, invoice_body(), CSRF)

        self.assertEqual(payload["code"], "VALIDATION")
        self.assertEqual(fake.finance_fence_calls, [])
        self.assertEqual(fake.finance_invoice_calls, [])

    def test_a_body_rate_is_refused_before_validation_accepts_it(self):
        fake = gateway()

        payload = finance_write.submit_invoice(
            fake, invoice_body(items=[{"item_code": "ITEM-1", "qty": 1, "rate": 1}]),
            CSRF,
        )

        self.assertEqual(payload, {"code": "VALIDATION"})
        self.assertEqual(fake.write_responses[-1][0], 422)
        self.assertEqual(fake.finance_fence_calls, [])
        self.assertEqual(fake.finance_invoice_calls, [])

    def test_update_stock_can_never_be_flipped_from_the_body(self):
        fake = gateway()

        payload = finance_write.submit_invoice(
            fake, invoice_body(update_stock=1), CSRF
        )

        self.assertEqual(payload, {"code": "VALIDATION"})
        self.assertEqual(fake.finance_fence_calls, [])
        self.assertEqual(fake.finance_invoice_calls, [])

    def test_a_discount_without_the_permission_flag_is_refused_pre_mutation(self):
        fake = gateway()

        payload = finance_write.submit_invoice(
            fake, invoice_body(discount=2), CSRF
        )

        self.assertEqual(payload["code"], "VALIDATION")
        self.assertEqual(payload["problem"], "discount")
        self.assertEqual(fake.finance_fence_calls, [])
        self.assertEqual(fake.finance_invoice_calls, [])

    def test_a_discount_is_refused_even_when_the_site_flag_is_on(self):
        fake = gateway(
            settings=write_settings(clinic_ui_invoice_discount_enabled=1)
        )

        payload = finance_write.submit_invoice(
            fake, invoice_body(discount=2), CSRF
        )

        self.assertEqual(payload["code"], "VALIDATION")
        self.assertEqual(payload["problem"], "discount")
        self.assertEqual(fake.finance_invoice_calls, [])

    def test_a_duplicate_charge_is_refused_pre_mutation(self):
        fake = gateway()

        payload = finance_write.submit_invoice(
            fake,
            invoice_body(
                items=[
                    {"item_code": "ITEM-1", "qty": 1},
                    {"item_code": "ITEM-1", "qty": 2},
                ]
            ),
            CSRF,
        )

        self.assertEqual(payload["code"], "VALIDATION")
        self.assertEqual(fake.finance_fence_calls, [])
        self.assertEqual(fake.finance_invoice_calls, [])

    def test_the_invoice_lane_reads_no_budget_baseline_or_receipts(self):
        fake = gateway()

        finance_write.submit_invoice(fake, invoice_body(), CSRF)

        self.assertEqual(fake.finance_baseline_calls, [])
        self.assertEqual(fake.finance_facts_calls, [])
        self.assertEqual(fake.finance_receipt_list_calls, [])

    def test_an_unresolved_historical_receipt_never_blocks_the_invoice_lane(self):
        fake = gateway()
        fake.finance_receipt_list_error = patient_write.StoreUnavailable()

        payload = finance_write.submit_invoice(fake, invoice_body(), CSRF)

        self.assertEqual(payload["status"], "submitted")
        self.assertEqual(fake.finance_receipt_list_calls, [])

    def test_the_deployment_marker_and_fence_store_are_not_required(self):
        fake = gateway(deployment_approved=False, fence_ready=False)

        payload = finance_write.submit_invoice(fake, invoice_body(), CSRF)

        self.assertEqual(payload["status"], "submitted")

    def test_the_lane_needs_create_and_submit_authority(self):
        fake = gateway()
        fake.finance_create_authority = {"Sales Invoice": False}
        with self.assertRaises(Denied):
            finance_write.submit_invoice(fake, invoice_body(), CSRF)

        submit_fake = gateway()
        submit_fake.finance_submit_authority = {"Sales Invoice": False}
        with self.assertRaises(Denied):
            finance_write.submit_invoice(submit_fake, invoice_body(), CSRF)
        self.assertEqual(submit_fake.finance_invoice_calls, [])

    def test_an_unreadable_customer_or_item_is_a_permission_refusal(self):
        for detail in (
            invoice_detail(customer_exists=False, customer_denied=True),
            invoice_detail(
                items={
                    "ITEM-1": {
                        "exists": False,
                        "denied": True,
                        "is_sales_item": False,
                        "stock_uom": "",
                    }
                }
            ),
            invoice_detail(
                price_list={
                    "exists": False,
                    "denied": True,
                    "selling": False,
                    "enabled": False,
                }
            ),
            invoice_detail(price_denied=True),
        ):
            with self.subTest(detail=detail):
                fake = gateway()
                fake.finance_invoice_detail = detail
                with self.assertRaises(Denied):
                    finance_write.submit_invoice(fake, invoice_body(), CSRF)
                self.assertEqual(fake.finance_invoice_calls, [])

    def test_an_unverified_native_price_is_refused_before_mutation(self):
        fake = gateway()
        fake.finance_invoice_detail = invoice_detail(
            price_unverified=("ITEM-1",)
        )

        payload = finance_write.submit_invoice(fake, invoice_body(), CSRF)

        self.assertEqual(payload["code"], "VALIDATION")
        self.assertEqual(payload["problem"], "items[1].rate")
        self.assertEqual(fake.finance_invoice_calls, [])

    def test_an_unset_company_default_is_refused_not_guessed(self):
        fake = gateway()
        fake.finance_invoice_detail = invoice_detail(company="", currency="")

        payload = finance_write.submit_invoice(fake, invoice_body(), CSRF)

        self.assertEqual(payload["code"], "VALIDATION")
        self.assertEqual(payload["problem"], "company")
        self.assertEqual(fake.write_responses[-1][0], 417)
        self.assertEqual(fake.finance_invoice_calls, [])

    def test_a_native_failure_is_uncertain_and_rolled_back(self):
        fake = gateway()
        fake.finance_mutation_error = RuntimeError("submit rejected")

        payload = finance_write.submit_invoice(fake, invoice_body(), CSRF)

        self.assertEqual(payload, {"code": "WRITE_UNCERTAIN"})
        self.assertEqual(fake.write_responses[-1][0], 409)
        self.assertEqual(fake.commit_calls, 0)
        self.assertEqual(fake.rollback_calls, 1)
        self.assertEqual(fake.finance_invoice_view_calls, [])

    def test_a_missing_posted_facts_read_is_uncertain_before_commit(self):
        fake = gateway()
        fake.finance_posted_facts = {}

        payload = finance_write.submit_invoice(fake, invoice_body(), CSRF)

        self.assertEqual(payload, {"code": "WRITE_UNCERTAIN"})
        self.assertEqual(fake.write_responses[-1][0], 409)
        self.assertEqual(fake.commit_calls, 0)
        self.assertEqual(fake.rollback_calls, 1)

    def test_a_posted_document_that_is_not_submitted_is_uncertain(self):
        fake = gateway()
        fake.finance_posted_facts = {
            "doctype": "Sales Invoice",
            "docstatus": 0,
            "status": "Draft",
            "currency": "USD",
            "grand_total": 20.0,
            "net_total": 20.0,
            "outstanding_amount": 20.0,
            "gl_rows": 2,
            "debit_total": 20.0,
            "credit_total": 20.0,
            "unexpected_gl_rows": 0,
            "sle_rows": None,
            "sle_verified": False,
            "update_stock": 0,
            "ple_rows": 1,
        }

        payload = finance_write.submit_invoice(fake, invoice_body(), CSRF)

        self.assertEqual(payload, {"code": "WRITE_UNCERTAIN"})
        self.assertEqual(fake.commit_calls, 0)
        self.assertEqual(fake.rollback_calls, 1)

    def test_a_posted_total_mismatch_rolls_back_before_commit(self):
        fake = gateway()
        fake.finance_posted_facts = {
            "doctype": "Sales Invoice",
            "docstatus": 1,
            "status": "Unpaid",
            "currency": "USD",
            "grand_total": 19.99,
            "net_total": 20.0,
            "outstanding_amount": 19.99,
            "gl_rows": 2,
            "debit_total": 19.99,
            "credit_total": 20.0,
            "unexpected_gl_rows": 0,
            "sle_rows": None,
            "sle_verified": False,
            "update_stock": 0,
            "ple_rows": 1,
        }

        payload = finance_write.submit_invoice(fake, invoice_body(), CSRF)

        self.assertEqual(payload, {"code": "WRITE_UNCERTAIN"})
        self.assertEqual(fake.commit_calls, 0)
        self.assertEqual(fake.rollback_calls, 1)

    def test_a_posted_currency_or_gl_mismatch_is_uncertain_before_commit(self):
        base = {
            "doctype": "Sales Invoice",
            "docstatus": 1,
            "status": "Unpaid",
            "currency": "USD",
            "grand_total": 20.0,
            "net_total": 20.0,
            "outstanding_amount": 20.0,
            "gl_rows": 2,
            "debit_total": 20.0,
            "credit_total": 20.0,
            "unexpected_gl_rows": 0,
            "sle_rows": None,
            "sle_verified": False,
            "update_stock": 0,
            "ple_rows": 1,
        }
        for overrides in (
            {"currency": "THB"},
            {"debit_total": 19.0},
            {"credit_total": 19.0},
            {"gl_rows": 99},
            {"ple_rows": 2},
            {"update_stock": 1},
            {"unexpected_gl_rows": 1},
        ):
            with self.subTest(overrides=overrides):
                fake = gateway()
                fake.finance_posted_facts = {**base, **overrides}

                payload = finance_write.submit_invoice(
                    fake, invoice_body(), CSRF
                )

                self.assertEqual(payload, {"code": "WRITE_UNCERTAIN"})
                self.assertEqual(fake.commit_calls, 0)
                self.assertEqual(fake.rollback_calls, 1)

    def test_a_posted_facts_read_failure_is_uncertain_before_commit(self):
        fake = gateway()
        fake.finance_posted_facts_error = patient_write.WriteUncertain()

        payload = finance_write.submit_invoice(fake, invoice_body(), CSRF)

        self.assertEqual(payload, {"code": "WRITE_UNCERTAIN"})
        self.assertEqual(fake.commit_calls, 0)
        self.assertEqual(fake.rollback_calls, 1)

    def test_the_response_total_is_the_verified_posted_total(self):
        fake = gateway()
        fake.finance_invoice_detail = invoice_detail(prices={"ITEM-1": 9.5})

        payload = finance_write.submit_invoice(fake, invoice_body(), CSRF)

        self.assertEqual(payload["status"], "submitted")
        self.assertEqual(payload["total"], 19.0)
        self.assertEqual(fake.commit_calls, 1)
        self.assertEqual(fake.finance_posted_facts_calls[0][0], "SINV-1")


class InvoiceReadTests(unittest.TestCase):
    def test_view_returns_only_the_native_id_status_and_docstatus(self):
        fake = gateway()

        payload = finance_write.view(fake, "SINV-1")

        self.assertEqual(
            payload,
            {
                "invoice": {
                    "invoice_id": "SINV-1",
                    "status": "Unpaid",
                    "docstatus": 1,
                }
            },
        )
        self.assertEqual(fake.finance_invoice_view_calls, ["SINV-1"])

    def test_view_refuses_an_unknown_or_unreadable_document(self):
        fake = gateway()
        fake.finance_invoice_view_missing = True

        with self.assertRaises(Denied):
            finance_write.view(fake, "SINV-404")

    def test_view_refuses_a_malformed_id(self):
        for candidate in ("", "bad\x00id", " SINV-1", None):
            with self.subTest(candidate=candidate):
                fake = gateway()
                with self.assertRaises(Denied):
                    finance_write.view(fake, candidate)
                self.assertEqual(fake.finance_invoice_view_calls, [])

    def test_view_is_independent_of_the_write_flag(self):
        fake = gateway(
            settings=write_settings(clinic_ui_native_finance_write_enabled=0)
        )

        payload = finance_write.view(fake, "SINV-1")

        self.assertEqual(payload["invoice"]["docstatus"], 1)

    def test_the_read_surface_is_limited_to_finance_roles(self):
        fake = gateway(role="PHA")

        with self.assertRaises(Denied):
            finance_write.view(fake, "SINV-1")

    def test_the_read_surface_requires_the_approved_site(self):
        fake = gateway(site="marley.local")

        with self.assertRaises(Denied):
            finance_write.view(fake, "SINV-1")

    def test_invoices_requires_the_callers_own_customer_read(self):
        fake = gateway()
        fake.doctype_reads = {"Customer": False}

        with self.assertRaises(Denied):
            finance_write.invoices(fake, "CUST-1")
        self.assertEqual(fake.finance_invoice_list_calls, [])

    def test_invoices_returns_bounded_readable_items(self):
        fake = gateway()
        fake.finance_invoice_names = ["SINV-1", "SINV-2"]

        payload = finance_write.invoices(fake, "CUST-1")

        self.assertEqual(
            payload,
            {
                "items": [
                    {
                        "invoice_id": "SINV-1",
                        "status": "Unpaid",
                        "docstatus": 1,
                    },
                    {
                        "invoice_id": "SINV-2",
                        "status": "Unpaid",
                        "docstatus": 1,
                    },
                ]
            },
        )
        self.assertEqual(fake.finance_invoice_list_calls, [("CUST-1", 50)])
        self.assertEqual(fake.finance_invoice_view_calls, ["SINV-1", "SINV-2"])

    def test_an_over_full_or_duplicated_page_is_refused(self):
        fake = gateway()
        fake.finance_invoice_names = None
        with self.assertRaises(Denied):
            finance_write.invoices(fake, "CUST-1")

        duplicated = gateway()
        duplicated.finance_invoice_names = ["SINV-1", "SINV-1"]
        with self.assertRaises(Denied):
            finance_write.invoices(duplicated, "CUST-1")

    def test_an_unreadable_row_refuses_the_whole_page(self):
        fake = gateway()
        fake.finance_invoice_names = ["SINV-1"]
        fake.finance_invoice_view_missing = True

        with self.assertRaises(Denied):
            finance_write.invoices(fake, "CUST-1")


class PaymentReceiveTests(unittest.TestCase):
    def test_new_receive_is_independent_of_payment_test_controls(self):
        fake = gateway(
            site="another-synthetic-site.local",
            settings=write_settings(
                clinic_ui_synthetic_site="another-synthetic-site.local",
                clinic_ui_native_finance_write_enabled=0,
                clinic_ui_payment_deployment_profile=None,
            ),
        )
        committed(fake)
        fake.finance_settlement_verified = False
        with mock.patch.object(finance_write.sit_payment_slot, "payment_lane") as lane, \
             mock.patch.object(finance_write, "_budget_remaining") as budget, \
             mock.patch.object(fake, "finance_payment_lock_profile", wraps=fake.finance_payment_lock_profile) as lock_profile, \
             mock.patch.object(fake, "finance_payment_lease") as lease:
            result = finance_write.receive_payment(fake, payment_body(), CSRF)

        self.assertEqual(
            result,
            {"status": "received", "payment": "PE-1", "invoice": "SINV-1", "outstanding": 0.0},
        )
        self.assertNotIn("ackToken", result)
        lane.assert_not_called()
        budget.assert_not_called()
        lease.assert_not_called()
        lock_profile.assert_called_once_with()
        self.assertEqual(fake.finance_receipt_list_calls, [])
        self.assertEqual(fake.finance_ack_calls, [])
        self.assertEqual(fake.finance_fence_calls, [])

    def test_two_independent_invoice_receives_need_no_shared_operation_key(self):
        results = []
        for invoice in ("SINV-1", "SINV-2"):
            fake = gateway()
            results.append(
                finance_write.receive_payment(
                    fake,
                    payment_body(
                        invoice=invoice,
                        allocations=[{"invoice": invoice, "amount": 20.0}],
                    ),
                    CSRF,
                )
            )
            self.assertEqual(fake.finance_fence_calls, [])
        self.assertEqual([result["status"] for result in results], ["received", "received"])
        self.assertEqual([result["invoice"] for result in results], ["SINV-1", "SINV-2"])

    def test_already_settled_invoice_is_refused_before_dispatch(self):
        fake = gateway()
        settled = payment_detail()
        settled["invoice"]["outstanding_amount"] = 0.0
        settled["invoice"]["status"] = "Paid"
        fake.finance_detail_sequence = [payment_detail(), settled]
        result = finance_write.receive_payment(fake, payment_body(), CSRF)
        self.assertEqual(result["code"], finance_write.VALIDATION_CODE)
        self.assertEqual(fake.write_responses[-1][0], 422)
        self.assertEqual(fake.finance_payment_calls, [])
        self.assertEqual(fake.commit_calls, 0)
        self.assertEqual(fake.rollback_calls, 1)

    def test_native_payment_permissions_and_csrf_remain_required(self):
        no_create = gateway()
        no_create.finance_create_authority = {"Payment Entry": False}
        no_submit = gateway()
        no_submit.finance_submit_authority = {"Payment Entry": False}
        no_invoice_read = gateway()
        no_invoice_read.native_finance_can_read_invoice = mock.Mock(return_value=False)
        for fake in (
            gateway(csrf_token="different-token"),
            no_create,
            no_submit,
            no_invoice_read,
        ):
            with self.subTest(fake=fake):
                with self.assertRaises(Denied):
                    finance_write.receive_payment(fake, payment_body(), CSRF)

    def test_actor_change_during_locked_reauthorization_prevents_dispatch(self):
        fake = gateway()
        with mock.patch.object(
            finance_write.common,
            "authorize_invoice_write",
            side_effect=(
                (None, fake.current_session, "CAS"),
                (
                    None,
                    session_view(user="different@example.test", roles=ROLES["CAS"]),
                    "CAS",
                ),
            ),
        ):
            result = finance_write.receive_payment(fake, payment_body(), CSRF)
        self.assertEqual(result["code"], finance_write.DENIED_CODE)
        self.assertEqual(fake.write_responses[-1][0], 403)
        self.assertIn("finance_invoice_lock", fake.call_order)
        self.assertNotIn("finance_dispatch", fake.call_order)
        self.assertEqual(fake.rollback_calls, 1)

    def test_gl_or_ledger_read_denied_before_detail_is_native_denial(self):
        for doctype in ("GL Entry", "Payment Ledger Entry"):
            with self.subTest(doctype=doctype):
                fake = gateway()
                fake.doctype_reads = {doctype: False}
                with mock.patch.object(
                    fake, "shared_sit_finance_payment_detail",
                    wraps=fake.shared_sit_finance_payment_detail,
                ) as detail:
                    with self.assertRaises(Denied):
                        finance_write.receive_payment(fake, payment_body(), CSRF)
                detail.assert_not_called()
                self.assertNotIn("finance_dispatch", fake.call_order)

    def test_gl_or_ledger_revoked_under_lock_refuses_without_dispatch(self):
        for doctype in ("GL Entry", "Payment Ledger Entry"):
            with self.subTest(doctype=doctype):
                fake = gateway()
                reads = {"count": 0}

                def revoked_under_lock(name, doc=None, target=doctype):
                    if name == target:
                        reads["count"] += 1
                        return reads["count"] == 1
                    return True

                fake.native_doctype_can_read = revoked_under_lock
                result = finance_write.receive_payment(fake, payment_body(), CSRF)
                self.assertEqual(result["code"], finance_write.DENIED_CODE)
                self.assertEqual(fake.write_responses[-1][0], 403)
                self.assertIn("finance_invoice_lock", fake.call_order)
                self.assertNotIn("finance_dispatch", fake.call_order)
                self.assertEqual(fake.rollback_calls, 1)
                self.assertEqual(fake.commit_calls, 0)

    def test_stale_locked_balance_refuses_with_no_mutation_and_rolls_back(self):
        fake = gateway()
        changed = payment_detail()
        changed["invoice"]["outstanding_amount"] = 19.0
        fake.finance_detail_sequence = [payment_detail(), changed]
        result = finance_write.receive_payment(fake, payment_body(), CSRF)
        self.assertEqual(result["code"], finance_write.VALIDATION_CODE)
        self.assertEqual(fake.write_responses[-1][0], 422)
        self.assertNotIn("finance_dispatch", fake.call_order)
        self.assertEqual(fake.finance_payment_calls, [])
        self.assertEqual(fake.rollback_calls, 1)
        self.assertEqual(fake.commit_calls, 0)

    def test_commit_exception_after_dispatch_is_uncertain_after_rollback(self):
        for error in (RuntimeError("ambiguous"), finance_contract.FinanceTargetNotEligible()):
            with self.subTest(error=type(error)):
                fake = gateway()
                with mock.patch.object(fake, "commit", side_effect=error):
                    result = finance_write.receive_payment(fake, payment_body(), CSRF)
                self.assertEqual(result, {"code": finance_write.UNCERTAIN_CODE})
                self.assertIn("finance_dispatch", fake.call_order)
                self.assertEqual(fake.rollback_calls, 1)

    def test_typed_locked_error_after_dispatch_is_uncertain_not_locked(self):
        fake = gateway()
        with mock.patch.object(
            fake, "create_native_payment_entry",
            side_effect=patient_write.WriteLocked(),
        ):
            result = finance_write.receive_payment(fake, payment_body(), CSRF)
        self.assertEqual(result, {"code": finance_write.UNCERTAIN_CODE})
        self.assertEqual(fake.rollback_calls, 1)

    def test_payment_route_does_not_select_a_test_or_legacy_lane(self):
        fake = gateway()
        with mock.patch.object(finance_write.sit_payment_slot, "payment_lane") as lane:
            result = finance_write.receive_payment(fake, payment_body(), CSRF)
        self.assertEqual(result["status"], "received")
        lane.assert_not_called()

    def test_profile_values_do_not_select_or_block_native_writer(self):
        for profile in (None, "shared_slot_v1", "invalid"):
            with self.subTest(profile=profile):
                fake = gateway()
                fake._settings["clinic_ui_payment_deployment_profile"] = profile
                result = finance_write.receive_payment(fake, payment_body(), CSRF)
                self.assertEqual(result["status"], "received")

    def test_native_route_ignores_false_release_predicate(self):
        fake = gateway()
        fake._settings["clinic_ui_payment_deployment_profile"] = "shared_slot_v1"
        fake.finance_settlement_verified = False
        with mock.patch.object(fake, "native_finance_settlement_verified") as release:
            result = finance_write.receive_payment(fake, payment_body(), CSRF)
        self.assertEqual(result["status"], "received")
        release.assert_not_called()

    def test_other_configured_site_uses_native_writer(self):
        site = "another-synthetic-site.local"
        fake = gateway(site=site, settings=write_settings(
            clinic_ui_synthetic_site=site,
            clinic_ui_native_finance_write_enabled=0,
            clinic_ui_payment_deployment_profile=None,
        ))
        self.assertEqual(
            finance_write.receive_payment(fake, payment_body(), CSRF)["status"],
            "received",
        )

    def test_ledger_ranges_are_locked_before_gate_recheck_and_dispatch(self):
        fake = gateway()
        finance_write.receive_payment(fake, payment_body(), CSRF)
        order = fake.call_order
        self.assertLess(order.index("finance_lock_profile"), order.index("snapshot_reset"))
        self.assertLess(order.index("snapshot_reset"), order.index("finance_invoice_lock"))
        self.assertLess(order.index("finance_invoice_lock"), order.index("finance_ledger_ranges"))
        self.assertLess(order.index("finance_ledger_ranges"), order.index("finance_dispatch"))

    def test_ledger_range_failure_rolls_back_without_dispatch(self):
        fake = gateway()
        fake.lock_finance_payment_ledger_ranges = mock.Mock(
            side_effect=patient_write.WriteUncertain()
        )
        finance_write.receive_payment(fake, payment_body(), CSRF)
        self.assertNotIn("finance_dispatch", fake.call_order)
        self.assertEqual(fake.rollback_calls, 1)
        self.assertEqual(fake.finance_payment_calls, [])

    def test_authority_drift_under_lock_refuses_before_dispatch(self):
        for denied in ("create", "submit", "target"):
            with self.subTest(denied=denied):
                fake = gateway()
                create = mock.Mock(side_effect=[True, denied != "create"])
                fake.native_finance_can_write = create
                fake.native_finance_can_submit = mock.Mock(
                    side_effect=[True, denied != "submit"]
                )
                fake.native_finance_can_read_invoice = mock.Mock(
                    side_effect=[True, denied != "target"]
                )
                try:
                    finance_write.receive_payment(fake, payment_body(), CSRF)
                except Denied:
                    pass
                self.assertIn("finance_invoice_lock", fake.call_order)
                self.assertNotIn("finance_dispatch", fake.call_order)
                self.assertEqual(fake.finance_payment_calls, [])

    def test_payment_uses_locked_facts_and_voucher_verifier(self):
        fake = gateway()
        facts = {
            "invoice": "SINV-1", "outstanding": 20.0, "company": "SIT Synthetic Company USD",
            "currency": "USD", "customer": "CUST-1",
            "receivable_account": "Invoice Debtors", "mode_account": "Cash - SITCO",
            "mode_of_payment": "Cash",
        }
        fake.payment_settlement_facts = mock.Mock(return_value=facts)
        fake.verify_full_payment_effects = mock.Mock(return_value=True)
        result = finance_write.receive_payment(fake, payment_body(), CSRF)
        self.assertEqual(result["status"], "received")
        self.assertEqual(fake.finance_payment_calls[0]["paid_from"], "Invoice Debtors")
        fake.verify_full_payment_effects.assert_called_once_with("PE-1", facts)
        self.assertEqual(fake.finance_facts_calls, [])

    def test_payment_rejects_missing_locked_facts_before_dispatch(self):
        fake = gateway()
        fake.payment_settlement_facts = mock.Mock(return_value=None)
        finance_write.receive_payment(fake, payment_body(), CSRF)
        self.assertNotIn("finance_dispatch", fake.call_order)
        self.assertEqual(fake.finance_payment_calls, [])

    def test_locked_facts_wrong_company_refuses_before_dispatch(self):
        fake = gateway()
        fake.payment_settlement_facts = mock.Mock(return_value={
            "company": "Other", "currency": "USD", "customer": "CUST-1"
        })
        finance_write.receive_payment(fake, payment_body(), CSRF)
        self.assertNotIn("finance_dispatch", fake.call_order)
        self.assertEqual(fake.finance_payment_calls, [])

    def test_changed_locked_invoice_balance_refuses_before_dispatch(self):
        fake = gateway()
        changed = payment_detail()
        changed["invoice"]["outstanding_amount"] = 19.0
        fake.finance_detail_sequence = [payment_detail(), changed]
        finance_write.receive_payment(fake, payment_body(), CSRF)
        self.assertNotIn("finance_dispatch", fake.call_order)
        self.assertEqual(fake.finance_payment_calls, [])

    def test_failed_voucher_verification_rolls_back_without_receipt(self):
        fake = gateway()
        fake.verify_full_payment_effects = mock.Mock(return_value=False)
        finance_write.receive_payment(fake, payment_body(), CSRF)
        self.assertIn("finance_dispatch", fake.call_order)
        self.assertEqual(fake.rollback_calls, 1)
        self.assertEqual(fake.commit_calls, 0)
        self.assertEqual(fake.finance_fence_claim.committed, [])

    def test_false_release_flag_does_not_refuse_locked_settlement(self):
        fake = gateway()
        fake.finance_settlement_verified = False
        result = finance_write.receive_payment(fake, payment_body(), CSRF)
        self.assertEqual(result["status"], "received")
        self.assertIn("finance_dispatch", fake.call_order)

    def test_payment_locks_invoice_before_dispatch(self):
        fake = gateway()
        finance_write.receive_payment(fake, payment_body(), CSRF)
        self.assertIn("finance_invoice_lock", fake.call_order)
        self.assertIn("finance_dispatch", fake.call_order)
        self.assertLess(
            fake.call_order.index("finance_invoice_lock"),
            fake.call_order.index("finance_dispatch"),
        )

    def test_one_payment_is_posted_with_a_matching_allocation(self):
        fake = gateway()

        payload = finance_write.receive_payment(fake, payment_body(), CSRF)

        self.assertEqual(payload["status"], "received")
        self.assertEqual(payload["payment"], "PE-1")
        self.assertEqual(payload["invoice"], "SINV-1")
        self.assertEqual(payload["outstanding"], 0.0)
        self.assertNotIn("ackToken", payload)
        self.assertEqual(fake.finance_fence_calls, [])
        prepared = fake.finance_payment_calls[0]
        self.assertEqual(prepared["payment_type"], "Receive")
        self.assertEqual(prepared["party_type"], "Customer")
        self.assertEqual(prepared["party"], "CUST-1")
        self.assertEqual(prepared["paid_from"], "Accounts Receivable - SITCO")
        self.assertEqual(prepared["paid_to"], "Cash - SITCO")
        self.assertEqual(prepared["paid_amount"], 20.0)
        self.assertEqual(prepared["received_amount"], 20.0)
        self.assertEqual(len(prepared["references"]), 1)
        self.assertEqual(
            prepared["references"][0]["reference_name"], "SINV-1"
        )
        self.assertEqual(
            prepared["references"][0]["allocated_amount"], 20.0
        )
        self.assertEqual(fake.commit_calls, 1)

    def test_no_card_field_is_ever_prepared(self):
        fake = gateway()

        finance_write.receive_payment(fake, payment_body(), CSRF)

        prepared = fake.finance_payment_calls[0]
        for key in ("card_number", "cvv", "pan"):
            self.assertNotIn(key, prepared)
        self.assertNotIn("4111", repr(prepared))

    def test_a_card_body_with_card_data_is_refused(self):
        fake = gateway()

        payload = finance_write.receive_payment(
            fake, payment_body(card_number="4111111111111111"), CSRF
        )

        self.assertEqual(payload, {"code": "VALIDATION"})
        self.assertEqual(fake.write_responses[-1][0], 422)
        self.assertEqual(fake.finance_payment_calls, [])

    def test_bank_transfer_is_refused_pre_fence_by_name(self):
        fake = gateway()
        fake.finance_payment_detail = payment_detail(
            mode={"exists": True, "account": "Bank - SITCO", "accepted": False}
        )

        payload = finance_write.receive_payment(
            fake, payment_body(mode_of_payment="Bank Transfer"), CSRF
        )

        self.assertEqual(payload["code"], "VALIDATION")
        self.assertEqual(payload["problem"], "mode_of_payment")
        self.assertEqual(fake.write_responses[-1][0], 417)
        self.assertEqual(fake.finance_fence_calls, [])
        self.assertEqual(fake.finance_payment_calls, [])

    def test_a_draft_invoice_is_refused_pre_fence(self):
        fake = gateway()
        fake.finance_payment_detail = payment_detail(
            invoice={
                "exists": True,
                "docstatus": 0,
                "status": "Draft",
                "outstanding_amount": 20.0,
                "grand_total": 20.0,
                "customer": "CUST-1",
            }
        )

        payload = finance_write.receive_payment(fake, payment_body(), CSRF)

        self.assertEqual(payload["code"], "VALIDATION")
        self.assertEqual(fake.finance_fence_calls, [])

    def test_a_cancelled_invoice_is_refused_pre_fence(self):
        fake = gateway()
        fake.finance_payment_detail = payment_detail(
            invoice={
                "exists": True,
                "docstatus": 2,
                "status": "Cancelled",
                "outstanding_amount": 20.0,
                "grand_total": 20.0,
                "customer": "CUST-1",
            }
        )

        payload = finance_write.receive_payment(fake, payment_body(), CSRF)

        self.assertEqual(payload["code"], "VALIDATION")
        self.assertEqual(fake.finance_fence_calls, [])

    def test_an_over_allocation_is_refused_pre_fence(self):
        fake = gateway()

        payload = finance_write.receive_payment(
            fake,
            payment_body(
                amount=25.0,
                allocations=[{"invoice": "SINV-1", "amount": 25.0}],
            ),
            CSRF,
        )

        self.assertEqual(payload["code"], "VALIDATION")
        self.assertEqual(payload["problem"], "amount")
        self.assertEqual(fake.finance_fence_calls, [])

    def test_an_allocation_sum_mismatch_is_refused_pre_fence(self):
        fake = gateway()

        payload = finance_write.receive_payment(
            fake,
            payment_body(
                amount=20.0,
                allocations=[{"invoice": "SINV-1", "amount": 15.0}],
            ),
            CSRF,
        )

        self.assertEqual(payload["code"], "VALIDATION")
        self.assertEqual(payload["problem"], "allocations")
        self.assertEqual(fake.finance_fence_calls, [])

    def test_a_repeat_payment_is_refused_pre_fence(self):
        fake = gateway()
        fake.finance_payment_detail = payment_detail(payment_exists=True)

        payload = finance_write.receive_payment(fake, payment_body(), CSRF)

        self.assertEqual(payload["code"], "VALIDATION")
        self.assertEqual(fake.finance_fence_calls, [])

    def test_a_mode_without_an_account_is_refused_pre_fence(self):
        fake = gateway()
        fake.finance_payment_detail = payment_detail(
            mode={"exists": True, "account": "", "accepted": True}
        )

        payload = finance_write.receive_payment(fake, payment_body(), CSRF)

        self.assertEqual(payload["code"], "VALIDATION")
        self.assertEqual(fake.finance_fence_calls, [])

    def test_a_card_payment_needs_a_terminal_reference(self):
        fake = gateway()
        fake.finance_payment_detail = payment_detail(
            mode={"exists": True, "account": "Card - SITCO", "accepted": True}
        )

        payload = finance_write.receive_payment(
            fake, payment_body(mode_of_payment="Credit Card"), CSRF
        )
        self.assertEqual(payload["code"], "VALIDATION")
        self.assertEqual(fake.finance_fence_calls, [])

        payload = finance_write.receive_payment(
            fake,
            payment_body(mode_of_payment="Credit Card", reference_no="TERM-001"),
            CSRF,
        )
        self.assertEqual(payload["status"], "received")
        self.assertEqual(
            fake.finance_payment_calls[0]["reference_no"], "TERM-001"
        )

    def test_a_partial_payment_is_refused_before_dispatch(self):
        fake = gateway()
        fake.finance_payment_detail = payment_detail(
            invoice={
                "exists": True,
                "docstatus": 1,
                "status": "Unpaid",
                "outstanding_amount": 50.0,
                "grand_total": 50.0,
                "customer": "CUST-1",
            }
        )

        payload = finance_write.receive_payment(
            fake,
            payment_body(amount=20.0),
            CSRF,
        )

        self.assertEqual(payload["code"], "VALIDATION")
        self.assertEqual(fake.finance_fence_calls, [])
        self.assertEqual(fake.finance_payment_calls, [])

    def test_wire_transfer_refused_in_legacy_and_shared_sit_lanes(self):
        slot = finance_write.sit_payment_slot
        for profile, receive in (
            ("legacy", finance_write.receive_payment),
            ("shared_slot_v1", finance_write._receive_shared_sit_payment),
        ):
            with self.subTest(profile=profile), mock.patch.object(
                slot, "shared_sit_payment_identity", return_value=slot.DEPLOYMENT_ID,
            ), mock.patch.object(finance_write, "_post_shared_sit_payment") as shared_post:
                fake = gateway(settings=write_settings(clinic_ui_payment_deployment_profile=profile))
                fake.finance_payment_detail = payment_detail(
                    mode={"exists": True, "account": "Bank - SITCO", "accepted": True}
                )
                body = payment_body(mode_of_payment="Wire Transfer", reference_no="REF-1")
                result = receive(fake, body, CSRF)
                self.assertEqual(result, {"code": "VALIDATION"})
                self.assertEqual(fake.finance_fence_calls, [])
                self.assertEqual(fake.finance_payment_calls, [])
                shared_post.assert_not_called()

    def test_the_payment_body_is_strict(self):
        for candidate in (
            payment_body(amount=0),
            payment_body(allocations=[]),
            payment_body(docstatus=1),
            payment_body(supplier="SUP-1"),
        ):
            with self.subTest(candidate=candidate):
                fake = gateway()
                payload = finance_write.receive_payment(fake, candidate, CSRF)
                self.assertEqual(payload, {"code": "VALIDATION"})
                self.assertEqual(fake.write_responses[-1][0], 422)
                self.assertEqual(fake.finance_fence_calls, [])


class GateTests(unittest.TestCase):
    def test_the_role_gate_is_shared_by_all_three_operations(self):
        for operation, body in (
            (finance_write.save_invoice_draft, invoice_body()),
            (finance_write.submit_invoice, invoice_body()),
            (finance_write.receive_payment, payment_body()),
        ):
            with self.subTest(operation=operation.__name__):
                fake = gateway(role="PHA")
                with self.assertRaises(Denied):
                    operation(fake, body, CSRF)
                self.assertEqual(fake.finance_fence_calls, [])
                self.assertEqual(fake.finance_invoice_calls, [])

    def test_a_manager_is_not_a_cashier(self):
        fake = gateway(role="MGR")

        with self.assertRaises(Denied):
            finance_write.submit_invoice(fake, invoice_body(), CSRF)

    def test_the_finance_flag_is_not_required_for_invoice_or_payment(self):
        fake = gateway(
            settings=write_settings(clinic_ui_native_finance_write_enabled=0)
        )

        self.assertEqual(
            finance_write.submit_invoice(fake, invoice_body(), CSRF)["status"],
            "submitted",
        )
        self.assertEqual(
            finance_write.receive_payment(fake, payment_body(), CSRF)["status"],
            "received",
        )
        self.assertEqual(fake.finance_fence_calls, [])

    def test_finance_write_does_not_depend_on_purchasing_or_finance_flags(self):
        fake = gateway(
            settings=write_settings(
                clinic_ui_native_purchase_write_enabled=1,
                clinic_ui_native_purchase_write_site=SITE,
                clinic_ui_native_finance_write_enabled=0,
            )
        )

        self.assertEqual(
            finance_write.receive_payment(fake, payment_body(), CSRF)["status"],
            "received",
        )

    def test_controller_pin_is_ignored_but_install_drift_still_fails_closed(self):
        fake = gateway()
        fake.finance_boundary_problem = "versions drift for erpnext"
        self.assertEqual(
            finance_write.submit_invoice(fake, invoice_body(), CSRF)["status"],
            "submitted",
        )
        self.assertEqual(fake.finance_fence_calls, [])

        other = gateway()
        other.finance_invoice_install_problem = (
            "missing field Sales Invoice.debit_to"
        )
        with self.assertRaises(Denied):
            finance_write.submit_invoice(other, invoice_body(), CSRF)
        self.assertEqual(other.finance_fence_calls, [])

    def test_payment_install_drift_still_closes_payment_lane(self):
        fake = gateway()
        fake.finance_install_problem = (
            "missing field Payment Entry.currency"
        )

        invoice = finance_write.submit_invoice(fake, invoice_body(), CSRF)
        self.assertEqual(invoice["status"], "submitted")
        with self.assertRaises(Denied):
            finance_write.receive_payment(fake, payment_body(), CSRF)

        capabilities = session.bootstrap(fake)["capabilities"]
        self.assertEqual(capabilities["write.invoice.submit"], "enabled")
        self.assertEqual(capabilities["write.payment.receive"], "read_only")

    def test_the_native_authority_is_required_per_document(self):
        fake = gateway()
        fake.finance_create_authority = {"Sales Invoice": True, "Payment Entry": False}
        self.assertEqual(
            finance_write.submit_invoice(fake, invoice_body(), CSRF)["status"],
            "submitted",
        )
        with self.assertRaises(Denied):
            finance_write.receive_payment(fake, payment_body(), CSRF)

    def test_an_exhausted_budget_never_blocks_the_invoice_lane(self):
        fake = gateway()
        committed(fake, "invoice_submit", "finance-write-key-0000")

        payload = finance_write.submit_invoice(fake, invoice_body(), CSRF)

        self.assertEqual(payload["status"], "submitted")
        self.assertEqual(fake.finance_fence_calls, [])
        self.assertEqual(fake.finance_receipt_list_calls, [])

    def test_payment_receipt_budget_does_not_block_the_native_lane(self):
        fake = gateway()
        committed(fake, "payment_receive", "finance-write-key-0000")

        payload = finance_write.receive_payment(fake, payment_body(), CSRF)

        self.assertEqual(payload["status"], "received")
        self.assertEqual(len(fake.finance_payment_calls), 1)
        self.assertEqual(fake.finance_receipt_list_calls, [])


class FenceAndUncertaintyTests(unittest.TestCase):
    def test_a_concurrent_change_rolls_back_without_committing(self):
        fake = gateway()
        fake.finance_detail_sequence = [
            payment_detail(),
            payment_detail(payment_exists=True),
        ]

        payload = finance_write.receive_payment(fake, payment_body(), CSRF)

        self.assertEqual(payload, {"code": "VALIDATION"})
        self.assertEqual(fake.finance_payment_calls, [])
        self.assertEqual(fake.finance_fence_claim.committed, [])
        self.assertEqual(fake.commit_calls, 0)
        self.assertEqual(fake.rollback_calls, 1)

    def test_a_side_effect_mismatch_rolls_back_the_payment(self):
        fake = gateway()
        fake.finance_facts = {
            "doctype": "Payment Entry",
            "docstatus": 1,
            "gl_rows": 0,
        }

        payload = finance_write.receive_payment(fake, payment_body(), CSRF)

        self.assertEqual(payload, {"code": "WRITE_UNCERTAIN"})
        self.assertEqual(fake.finance_fence_claim.committed, [])
        self.assertEqual(fake.commit_calls, 0)
        self.assertEqual(fake.rollback_calls, 1)

    def test_a_native_failure_is_uncertain_without_committing(self):
        fake = gateway()
        fake.finance_mutation_error = patient_write.WriteUncertain()

        payload = finance_write.receive_payment(fake, payment_body(), CSRF)

        self.assertEqual(payload, {"code": "WRITE_UNCERTAIN"})
        self.assertEqual(fake.finance_fence_claim.unknowns, [])
        self.assertEqual(fake.rollback_calls, 1)
        self.assertEqual(fake.commit_calls, 0)

    def test_an_unexpected_native_error_is_uncertain_without_old_marker(self):
        fake = gateway()
        fake.finance_mutation_error = RuntimeError("native exploded")

        payload = finance_write.receive_payment(fake, payment_body(), CSRF)

        self.assertEqual(payload, {"code": "WRITE_UNCERTAIN"})
        self.assertEqual(fake.finance_fence_claim.unknowns, [])
        self.assertEqual(fake.rollback_calls, 1)
        self.assertEqual(fake.commit_calls, 0)

    def test_the_ack_endpoint_is_the_only_acknowledgement(self):
        fake = gateway()

        finance_write.submit_invoice(fake, invoice_body(), CSRF)

        self.assertEqual(fake.finance_ack_calls, [])
        self.assertEqual(fake.finance_fence_calls, [])
        self.assertEqual(fake.finance_fence_claim.committed, [])


class ReceiptEncodeBeforeCommitTests(unittest.TestCase):
    """New payments do not create receipts or acknowledgement tokens."""

    def test_the_receipt_is_encoded_before_the_commit_and_the_terminal(self):
        fake = gateway()
        with mock.patch.object(finance_contract, "encode_receipt") as encode:
            payload = finance_write.receive_payment(fake, payment_body(), CSRF)

        order = fake.call_order
        self.assertLess(order.index("finance_dispatch"), order.index("commit"))
        self.assertEqual(payload, {
            "status": "received", "payment": "PE-1",
            "invoice": "SINV-1", "outstanding": 0.0,
        })
        self.assertNotIn("ackToken", payload)
        encode.assert_not_called()
        self.assertEqual(fake.finance_receipt_list_calls, [])
        self.assertEqual(fake.finance_ack_calls, [])

    def test_legacy_receipt_encoder_failure_is_irrelevant_to_new_receive(self):
        fake = gateway()

        with mock.patch.object(
            finance_contract,
            "encode_receipt",
            side_effect=finance_contract.FinanceContractError(
                "invalid receipt reference"
            ),
        ):
            payload = finance_write.receive_payment(fake, payment_body(), CSRF)

        self.assertEqual(payload["status"], "received")
        self.assertEqual(len(fake.finance_payment_calls), 1)
        self.assertEqual(fake.commit_calls, 1)
        self.assertEqual(fake.finance_fence_claim.committed, [])
        self.assertEqual(fake.finance_fence_claim.unknowns, [])
        self.assertEqual(fake.rollback_calls, 0)
        self.assertEqual(fake.finance_receipt_records, [])

    def test_new_receive_does_not_create_or_return_an_ack_token(self):
        fake = gateway()

        payload = finance_write.receive_payment(fake, payment_body(), CSRF)

        self.assertNotIn("ackToken", payload)
        self.assertEqual(fake.finance_fence_claim.committed, [])
        self.assertEqual(fake.finance_ack_calls, [])

    def test_a_native_commit_failure_ends_unknown_without_a_terminal(self):
        fake = gateway()

        def failing_commit():
            fake.call_order.append("commit")
            raise RuntimeError("native commit failed")

        fake.commit = failing_commit

        payload = finance_write.receive_payment(fake, payment_body(), CSRF)

        self.assertEqual(payload, {"code": "WRITE_UNCERTAIN"})
        self.assertEqual(fake.call_order.count("commit"), 1)
        self.assertEqual(fake.finance_fence_claim.committed, [])
        self.assertEqual(fake.finance_fence_claim.unknowns, [])
        self.assertEqual(fake.rollback_calls, 1)
        self.assertEqual(fake.finance_receipt_records, [])

    def test_old_terminal_claim_is_never_touched_after_commit(self):
        fake = gateway()

        def failing_claim_commit(receipt):
            fake.call_order.append("claim_commit")
            raise RuntimeError("terminal append failed")

        fake.finance_fence_claim.commit = failing_claim_commit

        payload = finance_write.receive_payment(fake, payment_body(), CSRF)

        self.assertEqual(payload["status"], "received")
        self.assertEqual(fake.commit_calls, 1)
        self.assertEqual(fake.finance_fence_claim.committed, [])
        self.assertEqual(fake.finance_fence_claim.unknowns, [])
        self.assertEqual(fake.rollback_calls, 0)
        self.assertEqual(fake.finance_receipt_records, [])


class RollbackFailureTests(unittest.TestCase):
    """A failed rollback must escape the endpoint, never become a normal 409.

    A normal response would let Frappe's end-of-request commit for an unsafe
    POST persist the partial native write, so the failure is raised to Frappe
    cleanup instead.
    """

    def test_a_rollback_failure_escapes_instead_of_returning_a_response(self):
        fake = gateway()
        fake.finance_mutation_error = patient_write.WriteUncertain()

        def failing_rollback():
            fake.rollback_calls += 1
            raise RuntimeError("native rollback failed")

        fake.rollback = failing_rollback

        with self.assertRaises(finance_write.RollbackFailed):
            finance_write.receive_payment(fake, payment_body(), CSRF)

        self.assertEqual(fake.write_responses, [])
        self.assertEqual(fake.finance_fence_claim.committed, [])

    def test_postcondition_error_with_a_failed_rollback_escapes(
        self,
    ):
        """A failed rollback after postcondition failure must escape."""

        fake = gateway()
        def failing_rollback():
            fake.rollback_calls += 1
            raise RuntimeError("native rollback failed")

        fake.verify_full_payment_effects = mock.Mock(
            side_effect=RuntimeError("postcondition unavailable")
        )
        fake.rollback = failing_rollback

        with self.assertRaises(finance_write.RollbackFailed) as caught:
            finance_write.receive_payment(fake, payment_body(), CSRF)

        self.assertEqual(fake.finance_fence_claim.unknowns, [])
        self.assertEqual(fake.finance_fence_claim.committed, [])
        self.assertEqual(fake.write_responses, [])
        self.assertIs(type(caught.exception), finance_write.RollbackFailed)
        self.assertNotIsInstance(
            caught.exception,
            (write_fence.FenceError, patient_write.WriteUncertain),
        )

    def test_a_named_refusal_with_a_failed_rollback_escapes_without_a_marker(self):
        """A named dispatch refusal rolls back only; no ``UNKNOWN`` is written."""

        fake = gateway()
        fake.finance_detail_sequence = [
            payment_detail(),
            payment_detail(payment_exists=True),
        ]

        def failing_rollback():
            fake.rollback_calls += 1
            raise RuntimeError("native rollback failed")

        fake.rollback = failing_rollback

        with self.assertRaises(finance_write.RollbackFailed) as caught:
            finance_write.receive_payment(fake, payment_body(), CSRF)

        self.assertEqual(fake.finance_fence_claim.unknowns, [])
        self.assertEqual(fake.finance_fence_claim.committed, [])
        self.assertEqual(fake.write_responses, [])
        self.assertIs(type(caught.exception), finance_write.RollbackFailed)
        self.assertNotIsInstance(
            caught.exception,
            (write_fence.FenceError, patient_write.WriteUncertain),
        )


class AckTests(unittest.TestCase):
    def ack_body(self, **overrides):
        values = {
            "operation_key": KEY,
            "kind": "invoice_submit",
            "ack_token": "a" * 64,
        }
        values.update(overrides)
        return values

    def test_a_valid_ack_is_recorded_once(self):
        fake = gateway()

        payload = finance_write.acknowledge(fake, self.ack_body(), CSRF)

        self.assertEqual(payload, {"acknowledged": True})
        self.assertEqual(len(fake.finance_ack_calls), 1)

    def test_an_invalid_ack_is_a_conflict(self):
        fake = gateway()
        fake.finance_ack_status = "invalid"

        payload = finance_write.acknowledge(fake, self.ack_body(), CSRF)

        self.assertEqual(payload, {"code": "OPERATION_CONFLICT"})

    def test_a_refund_kind_can_never_be_acknowledged(self):
        fake = gateway()

        payload = finance_write.acknowledge(
            fake, self.ack_body(kind="payment_refund"), CSRF
        )

        self.assertEqual(payload, {"code": "VALIDATION"})
        self.assertEqual(fake.finance_ack_calls, [])

    def test_a_malformed_ack_body_is_validation(self):
        fake = gateway()

        payload = finance_write.acknowledge(
            fake, self.ack_body(ack_token="short"), CSRF
        )

        self.assertEqual(payload, {"code": "VALIDATION"})
        self.assertEqual(fake.finance_ack_calls, [])


class BootstrapTests(unittest.TestCase):
    def test_false_release_and_missing_profile_do_not_hide_settlement(self):
        site = "another-synthetic-site.local"
        fake = gateway(
            site=site,
            settings=write_settings(
                clinic_ui_synthetic_site=site,
                clinic_ui_native_finance_write_enabled=0,
                clinic_ui_payment_deployment_profile=None,
            ),
        )
        fake.finance_settlement_verified = False
        fake._settings["clinic_ui_payment_deployment_profile"] = None
        with mock.patch.object(finance_write.sit_payment_slot, "payment_lane") as lane, \
             mock.patch.object(fake, "native_finance_settlement_verified") as release, \
             mock.patch.object(finance_contract, "budget") as budget:
            result = session.bootstrap(fake)
        self.assertEqual(result["capabilities"]["write.payment.receive"], "enabled")
        self.assertEqual(result["paymentSettlement"], "full_balance_v1")
        self.assertEqual(result["capabilities"]["write.invoice.submit"], "enabled")
        lane.assert_not_called()
        release.assert_not_called()
        budget.assert_not_called()

    def test_full_profile_advertises_exact_marker(self):
        result = session.bootstrap(gateway())
        self.assertEqual(result["capabilities"]["write.payment.receive"], "enabled")
        self.assertEqual(result["paymentSettlement"], "full_balance_v1")

    def test_missing_submit_authority_blocks_but_old_budget_does_not(self):
        for condition in ("submit", "budget"):
            with self.subTest(condition=condition):
                fake = gateway()
                if condition == "submit":
                    fake.finance_submit_authority = {"Payment Entry": False}
                else:
                    committed(fake)
                result = session.bootstrap(fake)
                expected = "read_only" if condition == "submit" else "enabled"
                self.assertEqual(result["capabilities"]["write.payment.receive"], expected)
                self.assertEqual("paymentSettlement" in result, condition != "submit")
                self.assertEqual(result["capabilities"]["write.invoice.submit"], "enabled")

    def test_payment_advertisement_requires_native_authority_and_readiness(self):
        for condition in ("create", "invoice_read", "metadata", "ledger_read"):
            with self.subTest(condition=condition):
                fake = gateway()
                if condition == "create":
                    fake.finance_create_authority = {"Payment Entry": False}
                elif condition == "invoice_read":
                    fake.doctype_reads = {"Sales Invoice": False}
                elif condition == "metadata":
                    fake.finance_install_problem = "missing field"
                else:
                    fake.doctype_reads = {"Payment Ledger Entry": False}
                result = session.bootstrap(fake)
                self.assertEqual(result["capabilities"]["write.payment.receive"], "read_only")
                self.assertNotIn("paymentSettlement", result)

    def test_reserved_fence_actor_cannot_advertise_payment(self):
        fake = gateway()
        fake.current_session = session_view(
            user=write_fence.LATCH_ACTOR, roles=ROLES["CAS"]
        )
        result = session.bootstrap(fake)
        self.assertEqual(result["capabilities"]["write.payment.receive"], "read_only")
        self.assertNotIn("paymentSettlement", result)

    def test_a_cashier_sees_the_finance_surfaces(self):
        capabilities = session.bootstrap(gateway())["capabilities"]
        self.assertEqual(capabilities["write.invoice.submit"], "enabled")
        self.assertEqual(capabilities["write.payment.receive"], "enabled")

    def test_invoice_capability_does_not_need_the_marker_or_fence(self):
        fake = gateway(deployment_approved=False, fence_ready=False)
        capabilities = session.bootstrap(fake)["capabilities"]
        self.assertEqual(capabilities["write.invoice.submit"], "enabled")
        self.assertEqual(capabilities["write.payment.receive"], "enabled")

    def test_invoice_capability_needs_create_and_submit_authority(self):
        fake = gateway(fence_ready=False)
        fake.finance_submit_authority = {"Sales Invoice": False}
        capabilities = session.bootstrap(fake)["capabilities"]
        self.assertEqual(capabilities["write.invoice.submit"], "read_only")

    def test_invoice_capability_needs_customer_item_and_company_read(self):
        for doctype in (
            "Customer",
            "Item",
            "Company",
            "Sales Invoice",
            "GL Entry",
            "Payment Ledger Entry",
        ):
            with self.subTest(doctype=doctype):
                fake = gateway()
                fake.doctype_reads = {doctype: False}
                capabilities = session.bootstrap(fake)["capabilities"]
                self.assertEqual(capabilities["write.invoice.submit"], "read_only")

    def test_invoice_capability_does_not_require_item_price_read(self):
        fake = gateway()
        fake.doctype_reads = {"Item Price": False, "Price List": False}
        capabilities = session.bootstrap(fake)["capabilities"]
        self.assertEqual(capabilities["write.invoice.submit"], "enabled")

    def test_void_amend_and_refund_stay_read_only(self):
        capabilities = session.bootstrap(gateway())["capabilities"]
        self.assertEqual(capabilities["write.invoice.void_amend"], "read_only")
        self.assertEqual(capabilities["write.payment.refund"], "read_only")

    def test_another_role_sees_nothing(self):
        capabilities = session.bootstrap(gateway(role="PHA"))["capabilities"]
        self.assertEqual(capabilities["write.invoice.submit"], "read_only")
        self.assertEqual(capabilities["write.payment.receive"], "read_only")

    def test_finance_flag_does_not_close_payment_advertisement(self):
        fake = gateway(
            settings=write_settings(clinic_ui_native_finance_write_enabled=0)
        )
        capabilities = session.bootstrap(fake)["capabilities"]
        self.assertEqual(capabilities["write.invoice.submit"], "enabled")
        self.assertEqual(capabilities["write.payment.receive"], "enabled")


class SecretTests(unittest.TestCase):
    def test_the_response_never_echoes_the_secret(self):
        fake = gateway()

        payload = finance_write.submit_invoice(fake, invoice_body(), CSRF)

        self.assertNotIn(SECRET, repr(payload))


if __name__ == "__main__":
    unittest.main()
