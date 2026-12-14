"""Offline DB-API proof for U1 registration census and protected rows."""

import re
import unittest


class CensusConnection:
    def __init__(self):
        self.tables = {
            "Patient": (("name", "note"), [("old-patient", "original")]),
            "Customer": (("name", "note"), []),
            "Contact": (("name", "note"), []),
            "Dynamic Link": (("name", "parent", "parenttype", "parentfield", "link_doctype", "link_name"), []),
            "Contact Phone": (("name", "parent", "parenttype", "parentfield", "is_primary_phone", "is_primary_mobile_no"), []),
            "Contact Email": (("name", "parent", "parenttype", "parentfield", "is_primary"), []),
            "Patient Appointment": (("name", "note"), [("HLC-APP-2026-00010", "original")]),
            "Patient Encounter": (("name",), [("HLC-ENC-2026-00003",)]),
            "Sales Invoice": (("name",), [("ACC-SINV-2026-00002",)]),
            "Purchase Receipt": (("name",), [("MAT-PRE-2026-00010",), ("MAT-PRE-2026-00011",)]),
            "GL Entry": (("name", "voucher_no", "debit"), [("gl", "ACC-SINV-2026-00002", 1)]),
            **{
                table: (("name", "note"), [])
                for table in (
                    "Address", "User", "Email Queue", "Communication", "SMS Log",
                    "Call Log", "Lead", "Payment Entry", "Stock Ledger Entry",
                )
            },
        }
        self.fail_table = None
        self.opened = self.closed = 0
        self.queried = []

    def cursor(self):
        self.opened += 1
        return CensusCursor(self)

    def rows(self, table):
        return self.tables[table][1]


class CensusCursor:
    def __init__(self, connection):
        self.connection = connection

    def execute(self, statement):
        match = re.fullmatch(
            r"SET STATEMENT max_statement_time=1 FOR SELECT \* FROM `tab([A-Za-z ]+)` "
            r"FORCE INDEX \(PRIMARY\) ORDER BY `name` LIMIT 257",
            statement,
        )
        if match is None:
            raise AssertionError("Unbounded or non-census query")
        table = match[1]
        self.connection.queried.append(table)
        if table == self.connection.fail_table:
            raise RuntimeError("private driver data")
        columns, rows = self.connection.tables[table]
        self.description = tuple((column, None, None, None, None, None, None) for column in columns)
        self.result = tuple(sorted(rows)[:257])
        self.rowcount = len(self.result)

    def fetchall(self):
        return self.result

    def close(self):
        self.connection.closed += 1


class RegistrationWitnessTests(unittest.TestCase):
    def setUp(self):
        self.connection = CensusConnection()

    def capture(self):
        from clinic_ui.runtime.patient_registration_witness import capture_registration_witness

        return capture_registration_witness(self.connection)

    def verify(self, before, *, email_present=True, patient_id="new-patient"):
        from clinic_ui.runtime.patient_registration_witness import matches_registration_witness

        return matches_registration_witness(self.connection, before, patient_id, email_present=email_present)

    def insert_expected_effects(self, *, email_present=True):
        self.connection.rows("Patient").append(("new-patient", "new"))
        self.connection.rows("Customer").append(("new-customer", "new"))
        self.connection.rows("Contact").append(("new-contact", "new"))
        self.connection.rows("Dynamic Link").extend((
            ("link-patient", "new-contact", "Contact", "links", "Patient", "new-patient"),
            ("link-customer", "new-contact", "Contact", "links", "Customer", "new-customer"),
        ))
        self.connection.rows("Contact Phone").append(("phone", "new-contact", "Contact", "phone_nos", 0, 1))
        if email_present:
            self.connection.rows("Contact Email").append(("email", "new-contact", "Contact", "email_ids", 1))

    def test_exact_delta_with_and_without_email(self):
        for email_present in (True, False):
            with self.subTest(email_present=email_present):
                self.setUp()
                before = self.capture()
                self.assertIsNotNone(before)
                self.assertCountEqual(self.connection.queried, self.connection.tables.keys())
                self.insert_expected_effects(email_present=email_present)
                self.assertIs(self.verify(before, email_present=email_present), True)
                self.assertIs(self.verify(before, email_present=not email_present), False)
                self.assertIs(self.verify(before, email_present=email_present, patient_id="old-patient"), False)
                self.assertEqual(self.connection.opened, self.connection.closed)

    def test_unlinked_extra_refuses_even_with_expected_links(self):
        before = self.capture()
        self.insert_expected_effects()
        self.connection.rows("Contact").append(("unlinked-extra", "new"))
        self.assertIs(self.verify(before), False)

    def test_same_count_mutation_refuses_even_with_exact_insert_delta(self):
        for table, replacement in (
            ("Patient", ("old-patient", "modified")),
            ("Patient Appointment", ("HLC-APP-2026-00010", "modified")),
            ("GL Entry", ("gl", "ACC-SINV-2026-00002", 2)),
        ):
            with self.subTest(table=table):
                self.setUp()
                before = self.capture()
                self.insert_expected_effects()
                self.connection.rows(table)[0] = replacement
                self.assertIs(self.verify(before), False)

    def test_preexisting_row_deletion_refuses(self):
        before = self.capture()
        self.insert_expected_effects()
        self.connection.rows("Patient").pop(0)
        self.assertIs(self.verify(before), False)

    def test_wrong_child_parent_or_extra_protected_row_refuses(self):
        for table, row in (
            ("Contact Phone", ("phone", "other-contact", "Contact", "phone_nos", 0, 1)),
            ("Dynamic Link", ("link-patient", "new-contact", "Address", "links", "Patient", "new-patient")),
            ("Contact Email", ("email", "new-contact", "Contact", "email_ids", 0)),
        ):
            with self.subTest(table=table):
                self.setUp()
                before = self.capture()
                self.insert_expected_effects()
                self.connection.rows(table)[0] = row
                self.assertIs(self.verify(before), False)
        self.setUp()
        before = self.capture()
        self.insert_expected_effects()
        self.connection.rows("Call Log").append(("new-log", "forbidden"))
        self.assertIs(self.verify(before), False)

    def test_missing_witness_overflow_or_unreadable_row_refuses_capture(self):
        for table in ("Patient Encounter", "Purchase Receipt", "GL Entry"):
            with self.subTest(table=table):
                self.setUp()
                self.connection.rows(table).pop()
                self.assertIsNone(self.capture())
        self.setUp()
        self.connection.rows("Address").extend((f"address-{i}", "") for i in range(257))
        self.assertIsNone(self.capture())
        self.setUp()
        self.connection.rows("Address").append(("unknown", object()))
        self.assertIsNone(self.capture())

    def test_foreign_connection_and_driver_error_fail_closed(self):
        before = self.capture()
        self.insert_expected_effects()
        self.connection.fail_table = "Contact Phone"
        self.assertIs(self.verify(before), False)
        self.assertEqual(self.connection.opened, self.connection.closed)
        self.setUp()
        self.insert_expected_effects()
        self.assertIs(self.verify(before), False)
        self.assertEqual(self.connection.opened, 0)
