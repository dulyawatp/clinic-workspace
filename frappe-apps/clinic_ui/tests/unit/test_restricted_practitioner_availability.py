import unittest
from datetime import datetime
from unittest.mock import patch

from clinic_ui.runtime import restricted_practitioner_availability as availability
from clinic_ui.runtime.restricted_practitioner_booking import BookingContractError


def slot_row(**overrides):
    row = {
        "from_time": "09:30:00",
        "to_time": "09:50:00",
        "duration": 20,
        "maximum_appointments": 0,
    }
    row.update(overrides)
    return row


def group(**overrides):
    data = {
        "slot_name": "PRACTITIONER-SCHEDULE-A",
        "service_unit": "UNIT-A",
        "avail_slot": [slot_row()],
        "appointments": [],
        "allow_overlap": 0,
        "service_unit_capacity": 0,
        "tele_conf": 0,
    }
    data.update(overrides)
    return data


def request(**overrides):
    data = {
        "patient": "PAT-SYNTH-1",
        "company": "COMPANY-A",
        "department": "DEPT-A",
        "appointment_type": "TYPE-PRACTITIONER",
        "practitioner": "PRACTITIONER-A",
        "appointment_date": "2026-12-11",
        "slot": {
            "appointment_time": "09:30:00",
            "end_time": "09:50:00",
            "duration": 20,
            "service_unit": "UNIT-A",
            "appointment_based_on_check_in": 0,
            "add_video_conferencing": 0,
        },
    }
    data.update(overrides)
    return data


class FakeGateway:
    def __init__(self, *, denied=()):
        self.denied = set(denied)
        self.calls = []
        self.frappe = type(
            "FakeFrappe",
            (),
            {
                "session": type("Session", (), {"user": "reception@example.test"})(),
                "local": type("Local", (), {"site": "clinic-synth.test"})(),
                "conf": {},
                "utils": type(
                    "Utils",
                    (),
                    {
                        "now_datetime": staticmethod(
                            lambda: datetime(2026, 12, 10, 8, 0)
                        )
                    },
                )(),
            },
        )()
        self.docs = {
            ("Patient", "PAT-SYNTH-1"): type(
                "Patient",
                (),
                {"name": "PAT-SYNTH-1", "status": "Active"},
            )(),
            ("Healthcare Practitioner", "PRACTITIONER-A"): type(
                "Practitioner",
                (),
                {"name": "PRACTITIONER-A", "department": "DEPT-A"},
            )(),
            ("Healthcare Service Unit", "UNIT-A"): type(
                "ServiceUnit",
                (),
                {
                    "name": "UNIT-A",
                    "company": "COMPANY-A",
                    "allow_appointments": 1,
                },
            )(),
        }
        self.frappe.get_doc = self.get_doc
        self.frappe.get_list = self.get_list
        self.patient_appointments = []
        self.appointment_default_duration = 20

    def native_doctype_can_read(self, doctype, doc):
        self.calls.append(("read", doctype, doc))
        return (doctype, doc) not in self.denied

    def native_appointment_type_contract(self, appointment_type):
        self.calls.append(("appointment_type", appointment_type))
        if ("Appointment Type", appointment_type) in self.denied:
            return None
        return {
            "appointment_type": appointment_type,
            "allow_booking_for": "Practitioner",
            "default_duration": self.appointment_default_duration,
        }

    def site_today(self):
        return "2026-12-10"

    def get_doc(self, doctype, name):
        self.calls.append(("get_doc", doctype, name))
        return self.docs.get((doctype, name))

    def get_list(self, doctype, **kwargs):
        self.calls.append(("get_list", doctype, kwargs))
        return self.patient_appointments


class RestrictedPractitionerAvailabilityTests(unittest.TestCase):
    def resolve(self, request_body, groups, gateway=None, expected_actor="reception@example.test"):
        gateway = gateway or FakeGateway()
        with patch.object(
            availability.production_site, "enrolled", return_value=True
        ), patch.object(
            availability, "_native_availability", return_value={"slot_details": groups}
        ) as read:
            result = availability.resolve_practitioner_booking_slot(
                gateway,
                request_body,
                expected_actor=expected_actor,
                expected_site="clinic-synth.test",
            )
        return result, gateway, read

    def resolve_restricted(self, request_body, groups, gateway=None):
        gateway = gateway or FakeGateway()
        with patch.object(
            availability.production_site, "enrolled", return_value=True
        ), patch.object(
            availability, "_native_availability", return_value={"slot_details": groups}
        ):
            result = availability.resolve_restricted_timed_practitioner_booking_candidate(
                gateway,
                request_body,
                expected_actor="reception@example.test",
                expected_site="clinic-synth.test",
            )
        return result, gateway

    def test_resolves_only_the_unique_current_bookable_scoped_slot(self):
        result, gateway, read = self.resolve(request(), [group()])

        self.assertEqual(
            result,
            {
                "patient": "PAT-SYNTH-1",
                "company": "COMPANY-A",
                "department": "DEPT-A",
                "appointment_type": "TYPE-PRACTITIONER",
                "practitioner": "PRACTITIONER-A",
                "appointment_date": "2026-12-11",
                "appointment_for": "Practitioner",
                "appointment_time": "09:30:00",
                "duration": 20,
                "service_unit": "UNIT-A",
                "appointment_based_on_check_in": 0,
                "add_video_conferencing": 0,
            },
        )
        self.assertEqual(read.call_args.args[0:2], ("2026-12-11", "PRACTITIONER-A"))
        self.assertEqual(read.call_args.args[2]["appointment_for"], "Practitioner")
        self.assertTrue(all("appointments" not in key for key in result))
        self.assertIn(("read", "Patient", "PAT-SYNTH-1"), gateway.calls)
        self.assertIn(("read", "Healthcare Practitioner", "PRACTITIONER-A"), gateway.calls)
        patient_query = gateway.calls[-1][2]
        self.assertEqual(patient_query["filters"]["appointment_date"], "2026-12-11")
        self.assertEqual(patient_query["limit_page_length"], 500)
        self.assertEqual(
            patient_query["filters"]["status"],
            ["not in", ["Closed", "Cancelled"]],
        )
        self.assertEqual(patient_query["filters"]["patient"], "PAT-SYNTH-1")
        self.assertNotIn("ignore_permissions", patient_query)

    def test_restricted_timed_insert_candidate_accepts_supported_native_mode(self):
        result, _gateway = self.resolve_restricted(request(), [group()])
        self.assertEqual(result["duration"], 20)
        self.assertEqual(result["appointment_based_on_check_in"], 0)
        self.assertEqual(result["add_video_conferencing"], 0)

    def test_generated_practitioner_availability_slot_has_timed_mode_without_max_field(self):
        generated = group(
            slot_name="Practitioner Availability",
            avail_slot=[{"from_time": "09:30:00", "to_time": "09:50:00"}],
        )
        result, _gateway = self.resolve_restricted(request(), [generated])
        self.assertEqual(result["duration"], 20)

    def test_rejects_a_stale_slot_no_longer_returned_by_availability(self):
        with self.assertRaises(BookingContractError):
            self.resolve(request(), [group(avail_slot=[])])

    def test_rejects_a_slot_blocked_by_current_appointment_overlap(self):
        with self.assertRaises(BookingContractError):
            self.resolve(
                request(),
                [group(appointments=[{
                    "appointment_time": "09:35:00",
                    "duration": 20,
                    "appointment_date": "2026-12-11",
                    "status": "Scheduled",
                }])],
            )

    def test_rejects_ambiguous_duplicate_matches(self):
        with self.assertRaises(BookingContractError):
            self.resolve(request(), [group(), group()])

    def test_rejects_service_unit_from_another_company(self):
        gateway = FakeGateway()
        gateway.docs[("Healthcare Service Unit", "UNIT-A")].company = "COMPANY-B"
        with self.assertRaises(BookingContractError):
            self.resolve(request(), [group()], gateway)

    def test_actor_mismatch_is_rejected_before_availability_query(self):
        gateway = FakeGateway()
        with patch.object(
            availability.production_site, "enrolled", return_value=True
        ), patch.object(availability, "_native_availability") as read:
            with self.assertRaises(BookingContractError):
                availability.resolve_practitioner_booking_slot(
                    gateway,
                    request(),
                    expected_actor="other@example.test",
                    expected_site="clinic-synth.test",
                )
        read.assert_not_called()
        self.assertEqual(gateway.calls, [])

    def test_native_patient_read_denial_is_rejected_before_availability_query(self):
        gateway = FakeGateway(denied={("Patient", "PAT-SYNTH-1")})
        with patch.object(
            availability.production_site, "enrolled", return_value=True
        ), patch.object(availability, "_native_availability") as read:
            with self.assertRaises(BookingContractError):
                availability.resolve_practitioner_booking_slot(
                    gateway,
                    request(),
                    expected_actor="reception@example.test",
                    expected_site="clinic-synth.test",
                )
        read.assert_not_called()

    def test_native_practitioner_read_denial_is_rejected_before_query(self):
        gateway = FakeGateway(denied={
            ("Healthcare Practitioner", "PRACTITIONER-A")
        })
        with patch.object(
            availability.production_site, "enrolled", return_value=True
        ), patch.object(availability, "_native_availability") as read:
            with self.assertRaises(BookingContractError):
                availability.resolve_practitioner_booking_slot(
                    gateway,
                    request(),
                    expected_actor="reception@example.test",
                    expected_site="clinic-synth.test",
                )
        read.assert_not_called()

    def test_native_appointment_read_denial_is_rejected_before_query(self):
        gateway = FakeGateway(denied={("Patient Appointment", None)})
        with patch.object(
            availability.production_site, "enrolled", return_value=True
        ), patch.object(availability, "_native_availability") as read:
            with self.assertRaises(BookingContractError):
                availability.resolve_practitioner_booking_slot(
                    gateway,
                    request(),
                    expected_actor="reception@example.test",
                    expected_site="clinic-synth.test",
                )
        read.assert_not_called()

    def test_detects_actor_change_during_native_query(self):
        gateway = FakeGateway()

        def change_actor(*_args):
            gateway.frappe.session.user = "changed@example.test"
            return {"slot_details": [group()]}

        with patch.object(
            availability.production_site, "enrolled", return_value=True
        ), patch.object(
            availability, "_native_availability", side_effect=change_actor
        ):
            with self.assertRaises(BookingContractError):
                availability.resolve_practitioner_booking_slot(
                    gateway,
                    request(),
                    expected_actor="reception@example.test",
                    expected_site="clinic-synth.test",
                )

    def test_rejects_wrong_practitioner_department_and_service_unit_flags(self):
        wrong_department = request()
        wrong_department["department"] = "DEPT-B"
        with self.assertRaises(BookingContractError):
            self.resolve(wrong_department, [group()])

        disabled_unit = FakeGateway()
        disabled_unit.docs[("Healthcare Service Unit", "UNIT-A")].allow_appointments = 0
        with self.assertRaises(BookingContractError):
            self.resolve(request(), [group()], disabled_unit)

    def test_rejects_past_and_ambiguous_or_malformed_availability(self):
        past_request = request(appointment_date="2026-12-10")
        past_request["slot"]["appointment_time"] = "07:30:00"
        past_request["slot"]["end_time"] = "07:50:00"
        with self.assertRaises(BookingContractError):
            self.resolve(past_request, [group(avail_slot=[slot_row(
                from_time="07:30:00", to_time="07:50:00"
            )])])

        with self.assertRaises(BookingContractError):
            self.resolve(request(), [group(avail_slot=[slot_row(), slot_row()])])

        with self.assertRaises(BookingContractError):
            self.resolve(request(), [{"service_unit": "UNIT-A"}])

    def test_other_practitioner_unit_occupancy_blocks_candidate(self):
        native_row = {
            "name": "OTHER-APPOINTMENT",
            "patient": "OTHER-PATIENT",
            "practitioner": "OTHER-PRACTITIONER",
            "company": "COMPANY-B",
            "appointment_date": "2026-12-11",
            "appointment_time": "09:35:00",
            "duration": 20,
            "status": "Scheduled",
        }
        with self.assertRaises(BookingContractError):
            self.resolve(request(), [group(appointments=[native_row])])

    def test_other_appointment_rows_are_never_returned(self):
        native_row = {
            "name": "OTHER-APPOINTMENT",
            "patient": "OTHER-PATIENT",
            "practitioner": "OTHER-PRACTITIONER",
            "company": "COMPANY-B",
            "appointment_date": "2026-12-11",
            "appointment_time": "12:00:00",
            "duration": 20,
            "status": "Scheduled",
        }
        result, _, _ = self.resolve(request(), [group(appointments=[native_row])])
        self.assertNotIn("appointments", result)
        self.assertNotIn("patient_name", result)
        self.assertNotIn("OTHER-PATIENT", repr(result))

    def test_patient_conflict_hidden_from_practitioner_schedule_rejects_slot(self):
        gateway = FakeGateway()
        gateway.patient_appointments = [{
            "name": "PATIENT-OTHER-UNIT",
            "appointment_time": "09:35:00",
            "duration": 20,
            "status": "Scheduled",
        }]
        with patch.object(
            availability.production_site, "enrolled", return_value=True
        ), patch.object(
            availability, "_native_availability", return_value={"slot_details": [group()]}
        ):
            with self.assertRaises(BookingContractError):
                availability.resolve_practitioner_booking_slot(
                    gateway,
                    request(),
                    expected_actor="reception@example.test",
                    expected_site="clinic-synth.test",
                )
        self.assertEqual(gateway.calls[-1][0:2], ("get_list", "Patient Appointment"))

    def test_native_time_and_date_values_are_normalized_when_matching(self):
        from datetime import date, time

        result, _, _ = self.resolve(
            request(),
            [group(avail_slot=[slot_row(
                from_time=time(9, 30), to_time=time(9, 50)
            )], appointments=[{
                "appointment_time": time(8, 0),
                "appointment_date": date(2026, 12, 11),
                "duration": 20,
            }])],
        )
        self.assertEqual(result["appointment_time"], "09:30:00")

    def test_source_shaped_unit_wide_rows_use_same_date_selection(self):
        from datetime import date

        # get_available_slots removes its practitioner filter for a
        # non-overlap service unit and queries appointments by exact date.
        # The response includes the selected date and the ordinary rows can
        # belong to another practitioner in that unit.
        fixture = group(
            slot_name="PRACTITIONER-SCHEDULE-A",
            appointments=[{
                "name": "SYNTH-UNIT-APPT-1",
                "appointment_time": "08:30:00",
                "duration": 20,
                "status": "Scheduled",
                "appointment_date": date(2026, 12, 11),
            }],
            allow_overlap=0,
        )
        result, _, _ = self.resolve(request(), [fixture])
        self.assertEqual(result["service_unit"], "UNIT-A")

    def test_source_shaped_overlap_capacity_keeps_slot_open_below_capacity(self):
        fixture = group(
            slot_name="PRACTITIONER-SCHEDULE-A",
            allow_overlap=1,
            service_unit_capacity=2,
            appointments=[{
                "name": "SYNTH-APPT-1",
                "appointment_time": "09:35:00",
                "duration": 20,
                "status": "Scheduled",
                "appointment_date": "2026-12-11",
            }],
        )
        result, _, _ = self.resolve(request(), [fixture])
        self.assertEqual(result["service_unit"], "UNIT-A")

    def test_maximum_appointment_slot_counts_same_date_rows(self):
        request_body = request()
        request_body["slot"]["appointment_based_on_check_in"] = 1
        request_body["slot"]["duration"] = 20
        fixture = group(
            avail_slot=[slot_row(maximum_appointments=2, duration=20)],
            appointments=[{
                "name": "SYNTH-APPT-1",
                "appointment_time": "08:00:00",
                "duration": 20,
                "status": "Scheduled",
                "appointment_date": "2026-12-11",
            }],
        )
        result, _, _ = self.resolve(request_body, [fixture])
        self.assertEqual(result["appointment_based_on_check_in"], 1)

    def test_patient_list_limit_is_fail_closed_at_the_limit(self):
        gateway = FakeGateway()
        gateway.patient_appointments = [{}] * 500
        with patch.object(
            availability.production_site, "enrolled", return_value=True
        ), patch.object(
            availability, "_native_availability", return_value={"slot_details": [group()]}
        ):
            with self.assertRaises(BookingContractError):
                availability.resolve_practitioner_booking_slot(
                    gateway,
                    request(),
                    expected_actor="reception@example.test",
                    expected_site="clinic-synth.test",
                )

    def test_patient_list_at_499_is_checked_with_scoped_query(self):
        gateway = FakeGateway()
        gateway.patient_appointments = [
            {
                "name": f"SYNTH-APPT-{index}",
                "appointment_time": "12:00:00",
                "duration": 20,
                "status": "Scheduled",
            }
            for index in range(499)
        ]
        result, _, _ = self.resolve(request(), [group()], gateway)
        self.assertEqual(result["appointment_time"], "09:30:00")
        self.assertEqual(gateway.calls[-1][2]["limit_page_length"], 500)

    def test_patient_read_denial_and_actor_mismatch_never_call_scoped_list(self):
        for gateway, actor in (
            (FakeGateway(denied={("Patient Appointment", None)}), "reception@example.test"),
            (FakeGateway(), "different@example.test"),
        ):
            with self.subTest(actor=actor), patch.object(
                availability.production_site, "enrolled", return_value=True
            ), patch.object(availability, "_native_availability") as read:
                with self.assertRaises(BookingContractError):
                    availability.resolve_practitioner_booking_slot(
                        gateway,
                        request(),
                        expected_actor=actor,
                        expected_site="clinic-synth.test",
                    )
            read.assert_not_called()
            self.assertFalse(any(call[0] == "get_list" for call in gateway.calls))

    def test_general_preflight_preserves_modes_but_insert_slice_rejects_them(self):
        modes = []

        checkin_request = request()
        checkin_request["slot"]["appointment_based_on_check_in"] = 1
        modes.append((checkin_request, [group(avail_slot=[slot_row(
            maximum_appointments=1, duration=20
        )])]))

        overlap_group = group(allow_overlap=1, service_unit_capacity=2)
        modes.append((request(), [overlap_group]))

        video_request = request()
        video_request["slot"]["add_video_conferencing"] = 1
        modes.append((video_request, [group(tele_conf=1)]))

        for candidate_request, groups in modes:
            with self.subTest(slot=candidate_request["slot"]):
                preflight, _gateway, _read = self.resolve(candidate_request, groups)
                self.assertEqual(preflight["practitioner"], "PRACTITIONER-A")
                with self.assertRaises(BookingContractError):
                    self.resolve_restricted(candidate_request, groups)

    def test_missing_schedule_mode_evidence_is_preflight_only(self):
        incomplete = group()
        incomplete.pop("service_unit_capacity")
        incomplete["avail_slot"][0].pop("maximum_appointments")
        preflight, _, _ = self.resolve(request(), [incomplete])
        self.assertEqual(preflight["duration"], 20)
        with self.assertRaises(BookingContractError):
            self.resolve_restricted(request(), [incomplete])

    def test_insert_candidate_requires_appointment_type_default_duration(self):
        gateway = FakeGateway()
        gateway.appointment_default_duration = 30
        with self.assertRaises(BookingContractError):
            self.resolve_restricted(request(), [group()], gateway)

    def test_patient_conflict_error_does_not_disclose_record_or_patient(self):
        gateway = FakeGateway()
        gateway.patient_appointments = [{
            "name": "PRIVATE-APPOINTMENT-NAME",
            "appointment_time": "09:35:00",
            "duration": 20,
            "status": "Scheduled",
        }]
        with self.assertRaises(BookingContractError) as raised:
            self.resolve(request(), [group()], gateway)
        self.assertNotIn("PRIVATE-APPOINTMENT-NAME", str(raised.exception))
        self.assertNotIn("PAT-SYNTH-1", str(raised.exception))

    def test_conflicting_or_missing_date_on_ordinary_appointment_fails_closed(self):
        for date_value in (
            "2026-12-12",
            "not-a-date",
            datetime(2026, 12, 11, 0, 0),
            None,
        ):
            with self.subTest(appointment_date=date_value), self.assertRaises(
                BookingContractError
            ):
                self.resolve(
                    request(),
                    [group(appointments=[{
                        "name": "SYNTH-APPT",
                        "appointment_time": "12:00:00",
                        "duration": 20,
                        "status": "Scheduled",
                        **(
                            {"appointment_date": date_value}
                            if date_value is not None
                            else {}
                        ),
                    }])],
                )

    def test_unavailability_start_date_may_precede_selected_date(self):
        # The native helper aliases start_date to appointment_date while its
        # query guarantees start_date <= requested date <= end_date. end_date
        # is not included in the returned row.
        fixture = group(appointments=[{
            "name": "SYNTH-UNAVAILABLE",
            "appointment_time": "07:00:00",
            "duration": 20,
            "type": "Unavailable",
            "appointment_date": "2026-12-01",
        }])
        result, _, _ = self.resolve(request(), [fixture])
        self.assertEqual(result["appointment_time"], "09:30:00")

    def test_unavailability_date_after_requested_date_fails_closed(self):
        fixture = group(appointments=[{
            "name": "SYNTH-UNAVAILABLE",
            "appointment_time": "12:00:00",
            "duration": 20,
            "type": "Unavailable",
            "appointment_date": "2026-12-12",
        }])
        with self.assertRaises(BookingContractError):
            self.resolve(request(), [fixture])


if __name__ == "__main__":
    unittest.main()
