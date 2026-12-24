from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from clinic_ui.runtime.frappe_gateway import Gateway


BUNDLE = "Serial and Batch Bundle"
ENTRY = "Serial and Batch Entry"
CASES = [
    ("Pick List", "Pick List Item", "locations"),
    ("Delivery Note", "Delivery Note Item", "items"),
]
ACTOR = "pharmacist@example.com"


@pytest.fixture
def evidence():
    def make(voucher_type, child_type, child_field):
        row = SimpleNamespace(
            doctype=child_type, name="ROW", parent="VOUCHER", parenttype=voucher_type, parentfield=child_field,
            docstatus=1, item_code="DRUG", warehouse="PHARMACY", stock_qty=2.125,
            batch_no="LOT", serial_no=None, serial_and_batch_bundle="BUNDLE",
        )
        doc = SimpleNamespace(doctype=voucher_type, name="VOUCHER", docstatus=1, company="CLINIC")
        setattr(doc, child_field, [row])
        mirrors = {
            "voucher_type": voucher_type, "voucher_no": "VOUCHER", "voucher_detail_no": "ROW",
            "type_of_transaction": "Outward", "item_code": "DRUG", "warehouse": "PHARMACY",
        }
        entry = SimpleNamespace(
            doctype=ENTRY, name="ENTRY", parent="BUNDLE", parenttype=BUNDLE, parentfield="entries",
            docstatus=1, is_cancelled=0, serial_no=None, batch_no="LOT", qty=-2.125, **mirrors,
        )
        bundle = SimpleNamespace(
            doctype=BUNDLE, name="BUNDLE", docstatus=1, company="CLINIC", has_batch_no=1, has_serial_no=0,
            is_cancelled=0, total_qty=-2.125, entries=[entry], **mirrors,
        )
        records = {
            BUNDLE: [vars(bundle)],
            "Pick List Item": [],
            "Delivery Note Item": [],
        }
        records[child_type].append(vars(row))
        denied, masked = set(), set()

        def values(doctype, filters, fields, *, as_dict, cache, order_by, limit):
            assert as_dict and not cache and limit == 2

            def matches(record):
                return all(
                    record.get(key) in value[1] if isinstance(value, list) else record.get(key) == value
                    for key, value in filters.items()
                )

            found = [record for record in records[doctype] if matches(record)]
            return [{field: record[field] for field in fields} for record in found[:limit]]

        def get_doc(doctype, name):
            assert doctype == BUNDLE and name == "BUNDLE"
            return bundle

        def meta(doctype):
            return SimpleNamespace(
                get_permlevel_access=lambda ptype, **kwargs: [0] if ptype == "read" else [],
                get_masked_fields=lambda **kwargs: [
                    SimpleNamespace(fieldname=f) for kind, f in masked if kind == doctype
                ],
                get_field=lambda field: SimpleNamespace(permlevel=0),
            )

        def can_read(doctype, *, ptype, doc, user, print_logs, **kwargs):
            assert ptype == "read" and user == ACTOR and print_logs is False
            assert doc.doctype == doctype
            if doctype in (ENTRY, child_type):
                assert kwargs.get("parent_doctype", doc.parenttype) == doc.parenttype
            return doctype not in denied

        frappe = SimpleNamespace(
            session=SimpleNamespace(user=ACTOR), db=SimpleNamespace(get_values=Mock(side_effect=values)),
            get_doc=Mock(side_effect=get_doc), get_meta=meta,
            permissions=SimpleNamespace(has_permission=Mock(side_effect=can_read)),
            DoesNotExistError=type("DoesNotExistError", (Exception,), {}),
            PermissionError=type("PermissionError", (Exception,), {}),
        )
        return SimpleNamespace(
            gateway=Gateway(frappe), doc=doc, row=row, child_type=child_type, child_field=child_field,
            bundle=bundle, entry=entry, records=records, denied=denied, masked=masked,
        )

    return make


def verify(evidence, *, batch="LOT", quantity=Decimal("2.125")):
    from clinic_ui.runtime.dispensing_bundles import verify_outward_bundle

    return verify_outward_bundle(evidence.gateway, evidence.doc, evidence.row, batch, quantity)


@pytest.mark.parametrize(("voucher_type", "child_type", "child_field"), CASES)
def test_exact_submitted_outward_bundle(evidence, voucher_type, child_type, child_field):
    witness = evidence(voucher_type, child_type, child_field)
    witness.entry.qty = -1
    witness.bundle.entries.append(SimpleNamespace(**{**vars(witness.entry), "name": "ENTRY-2", "qty": -1.125}))
    witness.records[BUNDLE].append({**vars(witness.bundle), "name": "INACTIVE", "docstatus": 2})

    assert verify(witness) is None
    assert {call.args[0] for call in witness.gateway.frappe.permissions.has_permission.call_args_list} == {
        voucher_type, child_type, BUNDLE, ENTRY,
    }


@pytest.mark.parametrize(("target", "field", "bad"), [
    ("doc", "doctype", "Sales Invoice"),
    ("doc", "doctype", []),
    ("doc", "docstatus", 0),
    ("doc", "docstatus", True),
    ("row", "stock_qty", 4),
    ("row", "docstatus", 0),
    ("row", "parentfield", "other"),
    ("row", "batch_no", "OTHER"),
    ("row", "serial_no", "SERIAL"),
    ("bundle", "name", "bundle"),
    ("bundle", "docstatus", 0),
    ("bundle", "has_batch_no", True),
    ("bundle", "is_cancelled", 1),
    ("bundle", "has_serial_no", 1),
    ("bundle", "has_batch_no", 0),
    ("bundle", "type_of_transaction", "Inward"),
    ("bundle", "voucher_type", "Delivery Note"),
    ("bundle", "voucher_no", "OTHER"),
    ("bundle", "voucher_detail_no", "OTHER"),
    ("bundle", "item_code", "OTHER"),
    ("bundle", "warehouse", "OTHER"),
    ("bundle", "company", "OTHER"),
    ("bundle", "total_qty", -2),
    ("entry", "doctype", "Other"),
    ("entry", "docstatus", 0),
    ("entry", "is_cancelled", False),
    ("entry", "is_cancelled", 1),
    ("entry", "parent", "OTHER"),
    ("entry", "parenttype", "Other"),
    ("entry", "parentfield", "other"),
    ("entry", "serial_no", "SERIAL"),
    ("entry", "batch_no", "OTHER"),
    ("entry", "warehouse", "OTHER"),
    ("entry", "item_code", "OTHER"),
    ("entry", "voucher_type", "Delivery Note"),
    ("entry", "voucher_no", "OTHER"),
    ("entry", "voucher_detail_no", "OTHER"),
    ("entry", "type_of_transaction", "Inward"),
    ("entry", "qty", 2.125),
    ("entry", "qty", -2),
])
def test_foreign_or_ambiguous_evidence_is_rejected_without_ids(evidence, target, field, bad):
    witness = evidence(*CASES[0])
    setattr(getattr(witness, target), field, bad)
    with pytest.raises(ValueError, match="^$"):
        verify(witness)


@pytest.mark.parametrize("doctype", ["Pick List", "Pick List Item", BUNDLE, ENTRY])
def test_read_permission_is_required(evidence, doctype):
    witness = evidence(*CASES[0])
    witness.denied.add(doctype)
    with pytest.raises(ValueError, match="^$"):
        verify(witness)


@pytest.mark.parametrize(("doctype", "field"), [
    ("Pick List", "locations"), ("Pick List Item", "serial_and_batch_bundle"),
    (BUNDLE, "entries"), (BUNDLE, "voucher_detail_no"), (ENTRY, "qty"), (ENTRY, "voucher_detail_no"),
])
def test_field_visibility_is_required(evidence, doctype, field):
    witness = evidence(*CASES[0])
    witness.masked.add((doctype, field))
    with pytest.raises(ValueError, match="^$"):
        verify(witness)


@pytest.mark.parametrize("status", [0, 1])
def test_duplicate_active_bundle_is_rejected_even_if_other_bundle_is_hidden(evidence, status):
    witness = evidence(*CASES[0])
    witness.records[BUNDLE].append({**vars(witness.bundle), "name": "HIDDEN", "docstatus": status})
    with pytest.raises(ValueError, match="^$"):
        verify(witness)


@pytest.mark.parametrize("foreign_child", ["Pick List Item", "Delivery Note Item"])
def test_reject_bundle_shared_by_another_active_row(evidence, foreign_child):
    witness = evidence(*CASES[0])
    witness.records[foreign_child].append({**vars(witness.row), "name": "OTHER"})
    with pytest.raises(ValueError, match="^$"):
        verify(witness)


def test_selected_row_must_be_part_of_document(evidence):
    witness = evidence(*CASES[0])
    witness.doc.locations = []
    with pytest.raises(ValueError, match="^$"):
        verify(witness)


def test_missing_bundle_document_does_not_expose_id(evidence):
    witness = evidence(*CASES[0])
    frappe = witness.gateway.frappe
    frappe.get_doc.side_effect = frappe.DoesNotExistError("Serial and Batch Bundle BUNDLE not found")
    with pytest.raises(ValueError, match="^$"):
        verify(witness)
