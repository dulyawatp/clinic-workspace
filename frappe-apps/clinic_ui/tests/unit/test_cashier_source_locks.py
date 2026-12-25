import unittest
from dataclasses import replace
from datetime import datetime
from hashlib import sha256

from clinic_ui.runtime.cashier_source_locks import lock_visit_sources
from clinic_ui.runtime.cashier_posting_guard import PostingDenied
from clinic_ui.runtime.cashier_posting_guard import ReviewedLine, ReviewedPosting
from clinic_ui.runtime.doctor_billing_handoff_source import _revision_timestamp


class Cursor:
    def __init__(self, rows):
        self.rows = rows
        self.calls = []

    def execute(self, sql, params):
        self.calls.append((sql, params))
        if "FORCE INDEX (`parent`)" in sql:
            parent, parenttype, parentfield, limit = params
            self.result = [
                (row[0], row[4]) for row in self.rows.values()
                if row[1:4] == (parent, parenttype, parentfield)
            ][:limit]
            return
        self.row = self.rows.get(params[0])

    def fetchall(self):
        return self.result

    def fetchone(self):
        return self.row

    def close(self):
        self.closed = True


class Connection:
    def __init__(self, rows):
        self.cursor_value = Cursor(rows)

    def cursor(self):
        return self.cursor_value


class SourceLockTests(unittest.TestCase):
    def approved_case(self, *, with_lab=True):
        appointment = {
            "company": "CO", "patient": "PAT", "practitioner": "PR",
            "docstatus": 0, "status": "Closed",
            "invoiced": 0, "paid_amount": 0, "ref_sales_invoice": None,
            "modified": datetime(2026, 1, 2),
        }
        encounter_row = {
            "appointment": "APT", "patient": "PAT", "practitioner": "PR",
            "company": "CO", "docstatus": 1, "invoiced": 0,
            "modified": datetime(2026, 1, 3),
            "creation": datetime(2026, 1, 1),
        }
        practitioner = {
            "user_id": "DOC", "status": "Active",
            "op_consulting_charge_item": "CONSULT",
            "modified": datetime(2026, 1, 4),
        }
        request = {
            "docstatus": 1, "patient": "PAT", "company": "CO",
            "source_doc": "Patient Encounter", "order_group": "ENC",
            "practitioner": "PR", "template_dt": "Lab Test Template",
            "template_dn": "TEMPLATE", "quantity": 2, "qty_invoiced": 0,
            "billing_status": "Pending", "status": "active-Request Status",
            "item_code": "LAB-ITEM", "insurance_coverage": None,
            "modified": datetime(2026, 1, 5),
        }
        template = {
            "item": "LAB-ITEM", "is_billable": 1,
            "disabled": 0,
            "modified": datetime(2026, 1, 6),
        }
        child = {
            "parent": "ENC", "parenttype": "Patient Encounter",
            "parentfield": "lab_test_prescription", "service_request": "REQ",
            "lab_test_code": "TEMPLATE", "observation_template": None,
            "invoiced": 0,
        }
        revision_rows = [
            ("Patient Appointment", "APT", _revision_timestamp(appointment["modified"])),
            ("Patient Encounter", "ENC", _revision_timestamp(encounter_row["modified"])),
            ("Healthcare Practitioner", "PR", _revision_timestamp(practitioner["modified"])),
            ("Service Request", "REQ", _revision_timestamp(request["modified"])),
            ("Lab Test Template", "TEMPLATE", _revision_timestamp(template["modified"])),
        ]
        if not with_lab:
            revision_rows = revision_rows[:3]
        revision = sha256("\0".join(
            "\0".join(part) for part in sorted(revision_rows)
        ).encode()).hexdigest()
        event_id = "reprojection-" + sha256(
            f"APT\0ENC\0{revision}".encode()
        ).hexdigest()
        consultation = type("Row", (), {
            "kind": "consultation", "source_ref": "APT", "item_ref": "CONSULT",
            "quantity": 1, "state": "unknown",
        })()
        lab = type("Row", (), {
            "kind": "lab", "source_ref": "REQ", "item_ref": "LAB-ITEM",
            "quantity": 2, "state": "snapshot",
            "billing_status_at_snapshot": "Pending",
        })()
        handoff = type("Handoff", (), {
            "appointment_number": "APT", "rows": (consultation, lab),
            "producer_user": "DOC", "source_revision": revision, "event_id": event_id,
            "source_event": "authorized_reprojection",
            "recipient_role_code": "CAS_SHARED", "recipient_user": "CO",
        })()
        encounter = "ENC"
        rows = {
            "APT": ("APT", *appointment.values()),
            "ENC": ("ENC", *encounter_row.values()),
            "REQ": ("REQ", *request.values()),
            "CHILD": ("CHILD", *child.values()),
            "PR": ("PR", *practitioner.values()),
            "TEMPLATE": ("TEMPLATE", *template.values()),
            "PAT": ("PAT", "CUST", "Active"),
        }
        evidence = ReviewedPosting(
            "APT", "CUST", "PAT", "CO", "USD", 20, "AR", "CC", "2026-01-01",
            (
                ReviewedLine("CONSULT", "Patient Appointment", "APT", 1, 10, 10, "INC", "CC"),
                ReviewedLine("LAB-ITEM", "Service Request", "REQ", 2, 5, 10, "INC", "CC"),
            ),
            type("Scope", (), {"site": "SITE", "company": "CO"})(),
            "Standard Selling",
        )
        handoff.site = "SITE"
        handoff.company = "CO"
        if not with_lab:
            handoff.rows = handoff.rows[:1]
            evidence = replace(evidence, invoice_lines=evidence.invoice_lines[:1])
            del rows["CHILD"]
        return handoff, encounter, rows, evidence

    def test_approved_reprojection_locks_sources_in_primary_key_order(self):
        handoff, encounter, rows, evidence = self.approved_case()
        connection = Connection(rows)
        lock_visit_sources(connection, handoff, evidence, encounter, {"REQ": "CHILD"})
        calls = connection.cursor_value.calls
        self.assertEqual(
            [call[0].split("FROM `tab", 1)[1].split("`", 1)[0] for call in calls],
            ["Patient Appointment", "Patient Encounter", "Service Request",
             "Lab Prescription", "Lab Prescription", "Healthcare Practitioner",
             "Lab Test Template", "Patient"],
        )
        self.assertEqual(calls[3], (
            "SELECT `name`, `service_request` FROM `tabLab Prescription` FORCE INDEX (`parent`) "
            "WHERE `parent`=%s AND `parenttype`=%s AND `parentfield`=%s "
            "LIMIT %s FOR UPDATE NOWAIT",
            ("ENC", "Patient Encounter", "lab_test_prescription", 2),
        ))
        self.assertTrue(all("FOR UPDATE NOWAIT" in sql and "FORCE INDEX (`PRIMARY`)" in sql
                            for sql, _ in calls[:3] + calls[4:]))
        self.assertTrue(connection.cursor_value.closed)

    def test_rejects_extra_child_even_without_service_request_link(self):
        handoff, encounter, rows, evidence = self.approved_case()
        rows["EXTRA"] = ("EXTRA", *rows["CHILD"][1:4], None, "TEMPLATE", None)
        connection = Connection(rows)
        with self.assertRaises(PostingDenied):
            lock_visit_sources(connection, handoff, evidence, encounter, {"REQ": "CHILD"})
        self.assertEqual(connection.cursor_value.calls[-1][1],
                         ("ENC", "Patient Encounter", "lab_test_prescription", 2))
        self.assertTrue(connection.cursor_value.closed)

    def test_rejects_missing_or_swapped_membership_before_individual_child_lock(self):
        for actual_link in (None, "OTHER"):
            with self.subTest(actual_link=actual_link):
                handoff, encounter, rows, evidence = self.approved_case()
                if actual_link is None:
                    del rows["CHILD"]
                else:
                    rows["CHILD"] = (*rows["CHILD"][:4], actual_link, *rows["CHILD"][5:])
                connection = Connection(rows)
                with self.assertRaises(PostingDenied):
                    lock_visit_sources(connection, handoff, evidence, encounter, {"REQ": "CHILD"})
                self.assertEqual(connection.cursor_value.calls[-1][1],
                                 ("ENC", "Patient Encounter", "lab_test_prescription", 2))

    def test_empty_membership_is_checked_and_accepted_when_no_children_exist(self):
        handoff, encounter, rows, evidence = self.approved_case(with_lab=False)
        connection = Connection(rows)
        lock_visit_sources(connection, handoff, evidence, encounter, {})
        self.assertEqual(connection.cursor_value.calls[2][1],
                         ("ENC", "Patient Encounter", "lab_test_prescription", 1))

    def test_rejects_child_added_to_empty_membership(self):
        handoff, encounter, rows, evidence = self.approved_case(with_lab=False)
        rows["EXTRA"] = (
            "EXTRA", "ENC", "Patient Encounter", "lab_test_prescription", "REQ", "TEMPLATE", None,
        )
        connection = Connection(rows)
        with self.assertRaises(PostingDenied):
            lock_visit_sources(connection, handoff, evidence, encounter, {})
        self.assertEqual(connection.cursor_value.calls[-1][1],
                         ("ENC", "Patient Encounter", "lab_test_prescription", 1))

    def test_rejects_revision_drift(self):
        handoff, encounter, rows, evidence = self.approved_case()
        rows["REQ"] = tuple([
            *rows["REQ"][: -1], datetime(2026, 2, 5),
        ])
        with self.assertRaises(PostingDenied):
            lock_visit_sources(Connection(rows), handoff, evidence, encounter, {"REQ": "CHILD"})

    def test_wrong_encounter_event_binding_rejects_before_any_lock(self):
        handoff, _encounter, rows, evidence = self.approved_case()
        connection = Connection(rows)
        with self.assertRaises(PostingDenied):
            lock_visit_sources(connection, handoff, evidence, "ENC-OTHER", {"REQ": "CHILD"})
        self.assertEqual(connection.cursor_value.calls, [])

    def test_forged_request_provenance_rejects_before_child_or_template_lock(self):
        handoff, encounter, rows, evidence = self.approved_case()
        request = list(rows["REQ"])
        # name, docstatus, patient, company, source_doc, ...
        request[5] = "Other Document"
        rows["REQ"] = tuple(request)
        connection = Connection(rows)
        with self.assertRaises(PostingDenied):
            lock_visit_sources(connection, handoff, evidence, encounter, {"REQ": "CHILD"})
        doctypes = [
            sql.split("FROM `tab", 1)[1].split("`", 1)[0]
            for sql, _params in connection.cursor_value.calls
        ]
        self.assertEqual(doctypes, ["Patient Appointment", "Patient Encounter", "Service Request"])
        self.assertTrue(connection.cursor_value.closed)

    def test_mismatched_template_link_rejects_before_template_lock(self):
        handoff, encounter, rows, evidence = self.approved_case()
        request = list(rows["REQ"])
        request[8] = "OTHER-TEMPLATE"
        rows["REQ"] = tuple(request)
        connection = Connection(rows)
        with self.assertRaises(PostingDenied):
            lock_visit_sources(connection, handoff, evidence, encounter, {"REQ": "CHILD"})
        doctypes = [
            sql.split("FROM `tab", 1)[1].split("`", 1)[0]
            for sql, _params in connection.cursor_value.calls
        ]
        self.assertNotIn("Lab Test Template", doctypes)

    def test_rejects_unknown_lab_snapshot_state(self):
        handoff, encounter, rows, evidence = self.approved_case()
        handoff.rows[1].state = "unknown"
        with self.assertRaises(PostingDenied):
            lock_visit_sources(Connection(rows), handoff, evidence, encounter, {"REQ": "CHILD"})

    def test_rejects_wrong_child_link(self):
        handoff, encounter, rows, evidence = self.approved_case()
        child = list(rows["CHILD"])
        child[3] = "OTHER"
        rows["CHILD"] = tuple(child)
        with self.assertRaises(PostingDenied):
            lock_visit_sources(Connection(rows), handoff, evidence, encounter, {"REQ": "CHILD"})

    def test_rejects_stale_invoiced_child_even_when_rest_is_unchanged(self):
        for value in (1, None, "0", 0.0):
            with self.subTest(value=value):
                handoff, encounter, rows, evidence = self.approved_case()
                rows["CHILD"] = (*rows["CHILD"][:-1], value)
                connection = Connection(rows)
                with self.assertRaises(PostingDenied):
                    lock_visit_sources(connection, handoff, evidence, encounter, {"REQ": "CHILD"})
                self.assertIn("`invoiced`", connection.cursor_value.calls[-1][0])
                self.assertTrue(connection.cursor_value.closed)

    def test_rejects_wrong_review_reference_type(self):
        handoff, encounter, rows, evidence = self.approved_case()
        evidence = replace(evidence, invoice_lines=(
            ReviewedLine("CONSULT", "Service Request", "APT", 1, 10, 10, "INC", "CC"),
            evidence.invoice_lines[1],
        ))
        with self.assertRaises(PostingDenied):
            lock_visit_sources(Connection(rows), handoff, evidence, encounter, {"REQ": "CHILD"})

    def test_rejects_duplicate_child_identity(self):
        handoff, encounter, rows, evidence = self.approved_case()
        lab = type("Row", (), {
            "kind": "lab", "source_ref": "REQ2", "item_ref": "LAB-ITEM",
            "quantity": 2, "state": "snapshot", "billing_status_at_snapshot": "Pending",
        })()
        handoff.rows = (*handoff.rows, lab)
        with self.assertRaises(PostingDenied):
            lock_visit_sources(Connection(rows), handoff, evidence, encounter,
                               {"REQ": "CHILD", "REQ2": "CHILD"})

    def test_rejects_disabled_template_and_closes_cursor(self):
        handoff, encounter, rows, evidence = self.approved_case()
        template = list(rows["TEMPLATE"])
        template[3] = 1
        rows["TEMPLATE"] = tuple(template)
        connection = Connection(rows)
        with self.assertRaises(PostingDenied):
            lock_visit_sources(connection, handoff, evidence, encounter, {"REQ": "CHILD"})
        self.assertTrue(connection.cursor_value.closed)

    def test_rejects_duplicate_or_mismatched_review_mapping(self):
        handoff, encounter, rows, evidence = self.approved_case()
        with self.assertRaises(PostingDenied):
            lock_visit_sources(Connection(rows), handoff, evidence, encounter,
                               {"REQ": "CHILD", "OTHER": "CHILD-2"})

    def test_rejects_native_submit_without_fallback(self):
        handoff, encounter, rows, evidence = self.approved_case()
        handoff.source_event = "native_submit"
        connection = Connection(rows)
        with self.assertRaises(PostingDenied):
            lock_visit_sources(connection, handoff, evidence, encounter, {"REQ": "CHILD"})
        self.assertEqual(connection.cursor_value.calls, [])
        self.assertFalse(getattr(connection.cursor_value, "closed", False))

    def test_rejects_missing_locked_source(self):
        handoff, encounter, _rows, evidence = self.approved_case()
        connection = Connection({})
        with self.assertRaises(PostingDenied):
            lock_visit_sources(connection, handoff, evidence, encounter, {"REQ": "CHILD"})
        self.assertTrue(connection.cursor_value.calls)

    def test_contention_propagates_without_retry(self):
        class ContendedCursor(Cursor):
            def execute(self, sql, params):
                self.calls.append((sql, params))
                raise RuntimeError("lock contention")

        connection = Connection({})
        connection.cursor_value = ContendedCursor({})
        handoff, encounter, _rows, evidence = self.approved_case()
        with self.assertRaisesRegex(RuntimeError, "lock contention"):
            lock_visit_sources(connection, handoff, evidence, encounter, {"REQ": "CHILD"})
        self.assertEqual(len(connection.cursor_value.calls), 1)
        self.assertTrue(connection.cursor_value.closed)


if __name__ == "__main__":
    unittest.main()
