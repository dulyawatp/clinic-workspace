import unittest
from datetime import datetime, timezone

from clinic_ui.core import patient_registration_ack as ack
from clinic_ui.core.patient_registration_ack import (
    DuplicateAcknowledgementUnavailable,
    issue_duplicate_ack,
    validate_duplicate_ack,
)
from clinic_ui.core.patient_write import operation_digest


class PatientRegistrationAckTests(unittest.TestCase):
    def setUp(self):
        self.secret = b"s" * 32
        self.site = "clinic.example.test"
        self.actor = "reception@example.test"
        self.payload = {
            "kind": "create",
            "operation_key": "op-0123456789abcdef0123456789abcdef",
            "fields": {
                "first_name": "Jane",
                "sex": "Female",
                "mobile": "0812345678",
                "email": "jane@example.test",
            },
        }
        self.digest = operation_digest(self.secret, self.payload)
        self.candidates = [
            {"patient_id": "PAT-0002", "reason": "email"},
            {"patient_id": "PAT-0001", "reason": "mobile"},
        ]

    def test_ordinary_generation_binds_exact_context_and_candidate_set(self):
        creation = datetime(2026, 12, 4, 10, 11, 12, 123456)
        candidates = [{**candidate, "generation": creation} for candidate in self.candidates]
        context = (self.secret, self.site, self.actor, self.digest)
        token = ack.issue_generation_duplicate_ack(*context, candidates)
        self.assertRegex(token, r"^[0-9a-f]{64}$")
        reordered = list(reversed(candidates))
        self.assertEqual(token, ack.issue_generation_duplicate_ack(*context, reordered))
        self.assertTrue(ack.validate_generation_duplicate_ack(*context, reordered, token))
        for field, changed in (
            ("patient_id", "pat-0002"),
            ("generation", creation.replace(microsecond=123457)),
            ("reason", "both"),
        ):
            with self.subTest(field=field):
                stale = [{**candidates[0], field: changed}, candidates[1]]
                self.assertFalse(ack.validate_generation_duplicate_ack(*context, stale, token))
        for index, changed in ((1, self.site.upper()), (2, self.actor.upper()), (3, "0" * 64)):
            changed_context = context[:index] + (changed,) + context[index + 1:]
            self.assertFalse(ack.validate_generation_duplicate_ack(*changed_context, candidates, token))

    def test_ordinary_generation_rejects_invalid_candidates_and_legacy_token(self):
        creation = datetime(2026, 12, 4, 10, 11, 12, 123456)
        valid = {**self.candidates[0], "generation": creation}
        context = (self.secret, self.site, self.actor, self.digest)
        legacy = issue_duplicate_ack(*context, self.candidates)
        candidates = [{**candidate, "generation": creation} for candidate in self.candidates]
        self.assertFalse(ack.validate_generation_duplicate_ack(*context, candidates, legacy))
        self.assertFalse(ack.validate_generation_duplicate_ack(*context, [], legacy))
        for invalid in (
            [],
            [valid, {**valid, "reason": "both"}],
            self.candidates,
            [{**valid, "generation": creation.isoformat()}],
            [{**valid, "generation": creation.replace(tzinfo=timezone.utc)}],
            [{**valid, "patient_id": f"PAT-{index}"} for index in range(6)],
        ):
            with self.subTest(invalid=invalid):
                with self.assertRaises(DuplicateAcknowledgementUnavailable):
                    ack.issue_generation_duplicate_ack(*context, invalid)

    def test_ordinary_generation_preserves_legacy_ack_golden(self):
        self.assertEqual(
            issue_duplicate_ack(self.secret, self.site, self.actor, self.digest, self.candidates),
            "065bc3f1ec2622946deb4b33f1a0fab04da2694ac0bfbac41897806e3003c4a7",
        )

    def test_ack_is_opaque_deterministic_and_binds_candidate_set(self):
        token = issue_duplicate_ack(
            self.secret, self.site, self.actor, self.digest, self.candidates
        )
        reordered = list(reversed(self.candidates))
        self.assertEqual(
            token,
            issue_duplicate_ack(self.secret, self.site, self.actor, self.digest, reordered),
        )
        self.assertRegex(token, r"^[0-9a-f]{64}$")
        for raw in (
            "PAT-0001",
            "PAT-0002",
            self.site,
            self.actor,
            self.payload["fields"]["mobile"],
            self.payload["fields"]["email"],
            self.payload["fields"]["first_name"],
        ):
            self.assertNotIn(raw, token)
        self.assertTrue(
            validate_duplicate_ack(
                self.secret, self.site, self.actor, self.digest, self.candidates, token
            )
        )

    def test_validation_binds_exact_site_actor_payload_and_reason(self):
        token = issue_duplicate_ack(
            self.secret, self.site, self.actor, self.digest, self.candidates
        )
        changed_reason = [dict(self.candidates[0]), dict(self.candidates[1])]
        changed_reason[1]["reason"] = "both"
        changed_payload = {
            **self.payload,
            "operation_key": "op-fedcba9876543210fedcba9876543210",
        }
        changed_digest = operation_digest(self.secret, changed_payload)
        contexts = (
            ("Clinic.example.test", self.actor, self.digest, self.candidates),
            (self.site, "Reception@example.test", self.digest, self.candidates),
            (self.site, self.actor, changed_digest, self.candidates),
            (self.site, self.actor, self.digest, changed_reason),
        )
        for site, actor, digest, candidates in contexts:
            with self.subTest(site=site, actor=actor, digest=digest):
                self.assertFalse(
                    validate_duplicate_ack(
                        self.secret, site, actor, digest, candidates, token
                    )
                )

    def test_candidate_metadata_is_not_serialized_into_the_ack(self):
        token = issue_duplicate_ack(
            self.secret, self.site, self.actor, self.digest, self.candidates
        )
        with_raw_metadata = [
            {**candidate, "email": "patient@example.test", "mobile": "0812345678"}
            for candidate in self.candidates
        ]
        self.assertEqual(
            token,
            issue_duplicate_ack(
                self.secret, self.site, self.actor, self.digest, with_raw_metadata
            ),
        )
        self.assertNotIn("patient@example.test", token)
        self.assertNotIn("0812345678", token)

    def test_changed_or_empty_fresh_candidate_set_fails_closed(self):
        token = issue_duplicate_ack(
            self.secret, self.site, self.actor, self.digest, self.candidates
        )
        changed = [{"patient_id": "PAT-0003", "reason": "mobile"}]
        for fresh in (changed, [], None):
            with self.subTest(fresh=fresh):
                self.assertFalse(
                    validate_duplicate_ack(
                        self.secret, self.site, self.actor, self.digest, fresh, token
                    )
                )

    def test_refuses_duplicate_invalid_or_overflow_candidate_sets(self):
        invalid_sets = (
            [{"patient_id": "PAT-1", "reason": "mobile"}] * 2,
            [{"patient_id": "", "reason": "mobile"}],
            [{"patient_id": "PAT-1", "reason": "name"}],
            [
                {"patient_id": f"PAT-{index}", "reason": "email"}
                for index in range(6)
            ],
        )
        for candidates in invalid_sets:
            with self.subTest(candidates=candidates):
                with self.assertRaises(DuplicateAcknowledgementUnavailable):
                    issue_duplicate_ack(
                        self.secret, self.site, self.actor, self.digest, candidates
                    )

    def test_invalid_context_secret_digest_and_tampered_token_fail_safely(self):
        with self.assertRaises(DuplicateAcknowledgementUnavailable) as raised:
            issue_duplicate_ack(b"short", self.site, self.actor, self.digest, self.candidates)
        self.assertEqual(str(raised.exception), "duplicate acknowledgement unavailable")
        self.assertIsNone(raised.exception.__cause__)

        token = issue_duplicate_ack(
            self.secret, self.site, self.actor, self.digest, self.candidates
        )
        invalid_calls = (
            (b"short", self.site, self.actor, self.digest, self.candidates, token),
            (self.secret, "", self.actor, self.digest, self.candidates, token),
            (self.secret, self.site, "", self.digest, self.candidates, token),
            (self.secret, self.site, self.actor, "bad-digest", self.candidates, token),
            (self.secret, self.site, self.actor, self.digest, self.candidates, token[:-1] + "A"),
            (self.secret, self.site, self.actor, self.digest, self.candidates, token.upper()),
        )
        for args in invalid_calls:
            self.assertFalse(validate_duplicate_ack(*args))


if __name__ == "__main__":
    unittest.main()
