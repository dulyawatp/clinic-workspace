import unittest

from clinic_ui.runtime.restricted_practitioner_booking import (
    BookingContractError,
    normalize_practitioner_booking,
    validate_restricted_timed_booking_candidate,
)


def supported_request(**overrides):
    request = {
        "patient": "SYNTH-PATIENT-001",
        "company": "SYNTH-CLINIC",
        "department": "SYNTH-MEDICAL-DEPARTMENT",
        "appointment_type": "SYNTH-APPOINTMENT-TYPE",
        "practitioner": "SYNTH-PRACTITIONER",
        "appointment_date": "2026-12-11",
        "slot": {
            "appointment_time": "09:30:00",
            "end_time": "09:50:00",
            "duration": 20,
            "service_unit": "SYNTH-SERVICE-UNIT",
            "appointment_based_on_check_in": 0,
            "add_video_conferencing": 0,
        },
    }
    request.update(overrides)
    return request


def supported_type_contract(**overrides):
    contract = {
        "appointment_type": "SYNTH-APPOINTMENT-TYPE",
        "allow_booking_for": "Practitioner",
        "default_duration": 20,
    }
    contract.update(overrides)
    return contract


def supported_schedule_policy(**overrides):
    policy = {
        "maximum_appointments": 0,
        "allow_overlap": 0,
        "service_unit_capacity": 0,
        "tele_conf": 0,
    }
    policy.update(overrides)
    return policy


class RestrictedPractitionerBookingContractTests(unittest.TestCase):
    def test_supported_practitioner_booking_request_is_normalized(self):
        self.assertEqual(
            normalize_practitioner_booking(
                supported_request(), authoritative_slot=supported_request()["slot"]
            ),
            {
                "patient": "SYNTH-PATIENT-001",
                "company": "SYNTH-CLINIC",
                "department": "SYNTH-MEDICAL-DEPARTMENT",
                "appointment_type": "SYNTH-APPOINTMENT-TYPE",
                "practitioner": "SYNTH-PRACTITIONER",
                "appointment_date": "2026-12-11",
                "appointment_time": "09:30:00",
                "appointment_for": "Practitioner",
                "duration": 20,
                "service_unit": "SYNTH-SERVICE-UNIT",
                "appointment_based_on_check_in": 0,
                "add_video_conferencing": 0,
            },
        )

    def test_rejects_unreviewed_fields_including_sensitive_overrides(self):
        for field, value in (
            ("status", "Checked"),
            ("invoiced", 1),
            ("patient_name", "Changed identity"),
            ("owner", "administrator@example.test"),
            ("notes", "unreviewed side effect"),
            ("appointment_for", "Department"),
        ):
            with self.subTest(field=field), self.assertRaises(BookingContractError):
                normalize_practitioner_booking(
                    supported_request(**{field: value}),
                    authoritative_slot=supported_request()["slot"],
                )

    def test_rejects_missing_or_malformed_booking_fields(self):
        for field, value in (
            ("patient", None),
            ("practitioner", ""),
            ("appointment_date", "yesterday"),
            ("slot.appointment_time", "25:99:00"),
            ("slot.duration", True),
            ("slot.appointment_based_on_check_in", 2),
        ):
            request = supported_request()
            if value is None:
                request.pop(field)
            elif "." in field:
                parent, child = field.split(".")
                request[parent][child] = value
            else:
                request[field] = value
            with self.subTest(field=field), self.assertRaises(BookingContractError):
                normalize_practitioner_booking(
                    request, authoritative_slot=supported_request()["slot"]
                )

    def test_explicit_invalid_duration_is_not_treated_as_omitted(self):
        for duration in (False, 0, "", None):
            with self.subTest(duration=duration), self.assertRaises(BookingContractError):
                normalize_practitioner_booking(
                    supported_request(duration=duration),
                    authoritative_slot=supported_request()["slot"],
                )

    def test_explicit_duration_must_equal_authoritative_slot_duration(self):
        authoritative = supported_request()["slot"]
        request = supported_request(duration=30)
        with self.assertRaises(BookingContractError):
            normalize_practitioner_booking(request, authoritative_slot=authoritative)

    def test_explicit_duration_equal_to_authoritative_slot_is_accepted(self):
        authoritative = supported_request()["slot"]
        request = supported_request(duration=20)
        self.assertEqual(
            normalize_practitioner_booking(
                request, authoritative_slot=authoritative
            )["duration"],
            20,
        )

    def test_client_slot_must_match_separate_authoritative_slot(self):
        request = supported_request()
        authoritative = supported_request()["slot"].copy()
        authoritative["appointment_time"] = "10:00:00"
        with self.assertRaises(BookingContractError):
            normalize_practitioner_booking(request, authoritative_slot=authoritative)

    def test_video_enabled_request_is_rejected_even_when_slot_matches(self):
        request = supported_request()
        request["slot"]["add_video_conferencing"] = 1
        with self.assertRaises(BookingContractError):
            validate_restricted_timed_booking_candidate(
                request,
                authoritative_slot=request["slot"].copy(),
                appointment_type_contract=supported_type_contract(),
                schedule_policy=supported_schedule_policy(tele_conf=1),
            )

    def test_missing_authoritative_slot_is_rejected(self):
        with self.assertRaises(BookingContractError):
            normalize_practitioner_booking(supported_request())

    def test_supported_timed_nonoverlap_candidate_requires_matching_default_duration(self):
        result = validate_restricted_timed_booking_candidate(
            supported_request(),
            authoritative_slot=supported_request()["slot"],
            appointment_type_contract=supported_type_contract(),
            schedule_policy=supported_schedule_policy(),
        )
        self.assertEqual(result["duration"], 20)

    def test_rejects_slot_duration_different_from_appointment_type_default(self):
        with self.assertRaises(BookingContractError):
            validate_restricted_timed_booking_candidate(
                supported_request(),
                authoritative_slot=supported_request()["slot"],
                appointment_type_contract=supported_type_contract(default_duration=30),
                schedule_policy=supported_schedule_policy(),
            )

    def test_rejects_slot_span_not_coherent_with_slot_duration(self):
        slot = supported_request()["slot"].copy()
        slot["duration"] = 30
        request = supported_request(slot=slot)
        with self.assertRaises(BookingContractError):
            validate_restricted_timed_booking_candidate(
                request,
                authoritative_slot=slot,
                appointment_type_contract=supported_type_contract(default_duration=30),
                schedule_policy=supported_schedule_policy(),
            )

    def test_rejects_checkin_based_and_overlap_capacity_modes_for_insert(self):
        checkin_slot = supported_request()["slot"].copy()
        checkin_slot["appointment_based_on_check_in"] = 1
        with self.assertRaises(BookingContractError):
            validate_restricted_timed_booking_candidate(
                supported_request(slot=checkin_slot),
                authoritative_slot=checkin_slot,
                appointment_type_contract=supported_type_contract(),
                schedule_policy=supported_schedule_policy(maximum_appointments=1),
            )
        with self.assertRaises(BookingContractError):
            validate_restricted_timed_booking_candidate(
                supported_request(),
                authoritative_slot=supported_request()["slot"],
                appointment_type_contract=supported_type_contract(),
                schedule_policy=supported_schedule_policy(
                    allow_overlap=1, service_unit_capacity=2
                ),
            )

    def test_rejects_non_practitioner_appointment_type_for_insert(self):
        with self.assertRaises(BookingContractError):
            validate_restricted_timed_booking_candidate(
                supported_request(),
                authoritative_slot=supported_request()["slot"],
                appointment_type_contract=supported_type_contract(
                    allow_booking_for="Department"
                ),
                schedule_policy=supported_schedule_policy(),
            )


if __name__ == "__main__":
    unittest.main()
