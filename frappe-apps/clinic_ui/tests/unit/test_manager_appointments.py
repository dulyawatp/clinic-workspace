import unittest
from datetime import date
from types import SimpleNamespace
from unittest.mock import Mock, patch

from clinic_ui.endpoints import manager_appointments
from clinic_ui.core import production_enrollment
from clinic_ui.core.epoch import session_epoch
from .fake_gateway import Denied, SECRET, session_view
from .test_production_read_adapter import gateway as production_gateway


class ManagerAppointmentsTests(unittest.TestCase):
    def setUp(self):
        self.gateway = Mock()
        self.gateway.deny.side_effect = PermissionError
        self.gateway.setting.return_value = "Clinic A"
        self.frappe = self.gateway.frappe
        self.frappe.utils.today.return_value = "2026-11-29"
        self.frappe.local.request.args = {}
        self.frappe.get_all.return_value = [
            {"user": "manager", "allow": "Company", "for_value": "Clinic A", "apply_to_all_doctypes": 1, "applicable_for": None}
        ]
        self.company = SimpleNamespace(name="Clinic A", is_group=0)
        self.frappe.get_doc.return_value = self.company
        self.frappe.has_permission.return_value = True
        self.frappe.db.sql.return_value = [
            {"kind": "count", "status": b"Scheduled", "count": 2},
            {"kind": "count", "status": b"scheduled", "count": 1},
            {"kind": "row", "reference": "APT-1", "date": date(2026, 11, 30),
             "status": "Scheduled", "practitioner": "DR-1"},
            {"kind": "row", "reference": "APT-2", "date": date(2026, 12, 1),
             "status": "Scheduled", "practitioner": ""},
        ]
        self.auth = patch.object(manager_appointments.production_read, "authorize_if_selected",
                                 return_value=(None, SimpleNamespace(user="manager"), "MGR"))
        self.auth.start()
        self.addCleanup(self.auth.stop)

    def report(self, **args):
        self.frappe.local.request.args = args
        return manager_appointments.report(self.gateway)

    def test_bounded_projection_and_cohort(self):
        result = self.report(period="week", anchor="2026-12-01", status="Scheduled")
        self.assertEqual((result["start"], result["end"]), ("2026-11-30", "2026-12-06"))
        self.assertEqual((result["total"], result["filtered_total"], result["limit"]), (3, 2, 25))
        self.assertEqual(result["status_counts"], [
            {"status": "Scheduled", "count": 2}, {"status": "Other", "count": 1}
        ])
        self.assertEqual(result["rows"], [{"reference": "APT-1", "date": "2026-11-30",
                                           "status": "Scheduled", "practitioner": None},
                                          {"reference": "APT-2", "date": "2026-12-01",
                                           "status": "Scheduled", "practitioner": None}])
        self.frappe.db.sql.assert_called_once()
        self.assertNotIn("scheduled", str(result))
        sql, params = self.frappe.db.sql.call_args.args
        self.assertEqual(params, (
            "Clinic A", "Clinic A", "2026-11-30", "2026-12-06",
            "Clinic A", "Clinic A", "2026-11-30", "2026-12-06", "Scheduled", 25, 0,
        ))
        count_sql, row_sql = sql.split(" UNION ALL ")
        for branch in (count_sql, row_sql):
            self.assertIn("WHERE company = %s AND BINARY company = BINARY %s "
                          "AND appointment_date BETWEEN %s AND %s", branch)
        self.assertIn("BINARY status AS status", count_sql)
        self.assertIn("GROUP BY BINARY status", count_sql)
        self.assertNotIn("BINARY status = BINARY %s", count_sql)
        self.assertIn("BINARY status = BINARY %s", row_sql)
        self.assertNotIn("page.practitioner", sql)
        self.assertNotIn("status, practitioner", sql)

    def test_empty_period(self):
        self.frappe.db.sql.return_value = []
        result = manager_appointments._project(self.gateway, "Clinic A", date(2026, 2, 1),
                                               date(2026, 2, 28), None, 0)
        self.assertEqual((result["start"], result["end"], result["total"], result["rows"]),
                         ("2026-02-01", "2026-02-28", 0, []))

    def test_short_page_is_rejected(self):
        self.frappe.db.sql.return_value.pop()
        with self.assertRaises(PermissionError):
            manager_appointments._project(self.gateway, "Clinic A", date(2026, 11, 30),
                                          date(2026, 12, 6), "Scheduled", 0)

    def test_missing_independent_served_company_fails_closed(self):
        for configured in (None, "", " Clinic A", "Clinic A ", "clinic a", "Clinic B", ["Clinic A"]):
            self.gateway.setting.return_value = configured
            with self.subTest(configured=configured), self.assertRaises(PermissionError):
                self.report(period="week", anchor="2026-11-29")
            self.frappe.db.sql.assert_not_called()

    def test_matching_independent_company_allows_projection(self):
        self.frappe.db.sql.return_value = []
        self.assertEqual(self.report(period="week", anchor="2026-11-29")["total"], 0)
        self.gateway.setting.assert_called_with("clinic_ui_manager_appointments_company")
        self.frappe.has_permission.assert_called_once_with(
            "Company", ptype="read", doc=self.company, user="manager", ignore_share_permissions=True)

    def test_purchase_invoice_scope_does_not_count_against_appointment_scope(self):
        scope = self.frappe.get_all.return_value[0]
        self.frappe.db.sql.return_value = []
        invoice = dict(scope, apply_to_all_doctypes=0, applicable_for="Purchase Invoice")
        appointment = dict(scope, apply_to_all_doctypes=0, applicable_for="Patient Appointment")
        for applicable in (appointment, scope):
            with self.subTest(applicable=applicable):
                self.frappe.get_all.return_value = [invoice, applicable]
                self.assertEqual(self.report(period="week")["total"], 0)

    def test_appointment_scope_must_be_unique_and_match_served_company(self):
        scope = self.frappe.get_all.return_value[0]
        invoice = dict(scope, apply_to_all_doctypes=0, applicable_for="Purchase Invoice")
        appointment = dict(scope, apply_to_all_doctypes=0, applicable_for="Patient Appointment")
        for rows in ([invoice], [invoice, dict(appointment, for_value="Clinic B")],
                     [appointment, appointment.copy()], [scope, appointment]):
            with self.subTest(rows=rows), self.assertRaises(PermissionError):
                self.frappe.get_all.return_value = rows
                self.report(period="week")
        self.frappe.db.sql.assert_not_called()

    def test_malformed_unrelated_scope_fails_closed(self):
        scope = self.frappe.get_all.return_value[0]
        invoice = dict(scope, apply_to_all_doctypes=0, applicable_for="Purchase Invoice")
        for invalid in (None, dict(invoice, user="other"), dict(invoice, allow="company"),
                        dict(invoice, for_value=["Clinic A"]), dict(invoice, for_value=" Clinic A"),
                        dict(invoice, applicable_for=" "), dict(invoice, applicable_for="Purchase\x00Invoice"),
                        dict(invoice, applicable_for=["Purchase Invoice"]),
                        dict(invoice, apply_to_all_doctypes=False),
                        dict(invoice, apply_to_all_doctypes=0.0)):
            with self.subTest(invalid=invalid), self.assertRaises(PermissionError):
                self.frappe.get_all.return_value = [scope, invalid]
                self.report(period="week")
        self.frappe.db.sql.assert_not_called()

    def test_global_scope_flag_requires_exact_int(self):
        scope = self.frappe.get_all.return_value[0]
        self.frappe.db.sql.return_value = []
        for flag in (True, 1.0, "1"):
            with self.subTest(flag=flag), self.assertRaises(PermissionError):
                self.frappe.get_all.return_value = [dict(scope, apply_to_all_doctypes=flag)]
                self.report(period="week")
        self.frappe.db.sql.assert_not_called()

    def test_invalid_inputs_and_company_injection_denied(self):
        for args in ({"period": "year"}, {"period": "week", "company": "Clinic B"},
                     {"period": "week", "anchor": "2026-02-30"},
                     {"period": "week", "status": "secret"},
                     {"period": "week", "offset": "-1"},
                     {"period": "week", "offset": "9007199254740992"}):
            with self.subTest(args=args), self.assertRaises(PermissionError):
                self.report(**args)

    def test_company_scope_conflicts_denied(self):
        for rows in ([], [{"user": "manager", "allow": "Company", "for_value": "Clinic B", "apply_to_all_doctypes": 0,
                           "applicable_for": "Sales Invoice"}],
                     [{"user": "manager", "allow": "Company", "for_value": "Clinic A", "apply_to_all_doctypes": 1, "applicable_for": None},
                      {"user": "manager", "allow": "Company", "for_value": "Clinic B", "apply_to_all_doctypes": 1, "applicable_for": None}]):
            self.frappe.get_all.return_value = rows
            with self.subTest(rows=rows), self.assertRaises(PermissionError):
                self.report(period="week")
        self.frappe.get_all.return_value = [{"user": "manager", "allow": "Company", "for_value": "Clinic A", "apply_to_all_doctypes": 1,
                                             "applicable_for": None}]
        self.company.is_group = 1
        with self.assertRaises(PermissionError):
            self.report(period="week")
        self.company.is_group = 0
        self.frappe.has_permission.return_value = False
        with self.assertRaises(PermissionError):
            self.report(period="week")
        self.frappe.db.sql.assert_not_called()

    def test_conflicting_permission_flags_fail_closed(self):
        self.frappe.get_all.return_value = [{
            "user": "manager", "allow": "Company", "for_value": "Clinic A", "apply_to_all_doctypes": 1,
            "applicable_for": "Sales Invoice",
        }]
        with self.assertRaises(PermissionError):
            self.report(period="week")

    def test_case_lookalike_permission_actor_is_not_direct(self):
        self.frappe.get_all.return_value[0]["user"] = "Manager"
        with self.assertRaises(PermissionError):
            self.report(period="week")
        self.frappe.db.sql.assert_not_called()


class ManagerSessionTests(unittest.TestCase):
    def test_workspace_epoch_and_browser_required(self):
        fake = production_gateway(clinic_ui_production_role_map={"MGR": ["Purchase User"]})
        fake.current_session = session_view(roles=("Purchase User",))
        request = fake.frappe.local.request
        request.args = {"period": "week", "anchor": "2026-11-29"}
        request.cookies = {"sid": fake.current_session.sid}
        fake.frappe.get_all = Mock(return_value=[])
        epoch = session_epoch(SECRET.encode(), fake.site, fake.current_session.sid)
        cases = [
            ({}, {"sid": fake.current_session.sid}),
            ({"X-Clinic-Workspace": "MGR", "X-Clinic-Session-Epoch": "stale"}, {"sid": fake.current_session.sid}),
            ({"X-Clinic-Workspace": "CAS", "X-Clinic-Session-Epoch": epoch}, {"sid": fake.current_session.sid}),
            ({"X-Clinic-Workspace": "MGR", "X-Clinic-Session-Epoch": epoch}, {"sid": "other"}),
            ({"X-Clinic-Workspace": "MGR", "X-Clinic-Session-Epoch": epoch, "Authorization": "token abc"}, {"sid": fake.current_session.sid}),
        ]
        with patch.object(production_enrollment, "verify_production_enrollment", return_value=True):
            for headers, cookies in cases:
                request.headers, request.cookies = headers, cookies
                with self.subTest(headers=headers, cookies=cookies), self.assertRaises(Denied):
                    manager_appointments.report(fake)
                fake.frappe.get_all.assert_not_called()
            request.headers = {"X-Clinic-Workspace": "MGR", "X-Clinic-Session-Epoch": epoch}
            request.cookies = {"sid": fake.current_session.sid}
            with self.assertRaises(Denied):
                manager_appointments.report(fake)
            fake.frappe.get_all.assert_called_once()
