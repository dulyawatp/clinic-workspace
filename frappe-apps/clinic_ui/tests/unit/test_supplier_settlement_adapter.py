from unittest.mock import Mock, call

import pytest

from clinic_ui.runtime.frappe_gateway import Gateway


def test_invoice_submission_uses_existing_draft_only():
    doc = Mock()
    Gateway(Mock()).submit_supplier_invoice(doc)
    assert doc.method_calls == [call.submit()]


def test_supplier_payment_uses_one_native_transaction():
    frappe, doc = Mock(), Mock()
    Gateway(frappe).post_supplier_payment(doc)
    assert doc.method_calls == [call.insert(), call.submit()]
    frappe.db.commit.assert_not_called()


@pytest.mark.parametrize("failure", ["insert", "submit"])
def test_supplier_payment_failure_propagates_for_request_rollback(failure):
    frappe, doc = Mock(), Mock()
    getattr(doc, failure).side_effect = ValueError("native rejection")
    with pytest.raises(ValueError, match="native rejection"):
        Gateway(frappe).post_supplier_payment(doc)
    assert doc.method_calls == ([call.insert()] if failure == "insert" else [call.insert(), call.submit()])
    frappe.db.commit.assert_not_called()
