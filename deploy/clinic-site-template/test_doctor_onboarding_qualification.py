import hashlib
import json
from pathlib import Path
import unittest
from unittest.mock import patch

import doctor_onboarding_qualification as qualification


def sha(data):
    return hashlib.sha256(data).hexdigest()


class QualificationTests(unittest.TestCase):
    def complete_evidence(self):
        sources = {path: path.encode() for path in qualification._REQUIRED_SOURCES}
        return {
            "source_bytes": sources,
            "inventories": {
                "effective_controllers": {
                    "new_practitioner": ["healthcare.HealthcarePractitioner"],
                    "new_schedule": ["healthcare.PractitionerSchedule"],
                    "finish": ["frappe.User", "healthcare.HealthcarePractitioner",
                               "healthcare.PractitionerSchedule"],
                },
                "metadata": {"doctypes": ["User", "Healthcare Practitioner",
                                          "Practitioner Schedule", "Healthcare Schedule Time Slot",
                                          "User Permission",
                                          "Notification Settings", "Contact"]},
                "doc_events": {
                    "*": [], "User": [], "Healthcare Practitioner": [],
                    "Practitioner Schedule": [], "Healthcare Schedule Time Slot": [],
                    "User Permission": [],
                    "Notification Settings": [], "Contact": [],
                },
                "override_extension_hooks": {
                    "override_doctype_class": {},
                    "extend_doctype_class": {},
                },
                "automations": {
                    "Server Script": [], "Notification": [], "Webhook": [], "Automation": [],
                },
                "transaction_boundaries": {"early_commit": False},
                "workflow": {"finish_to_active_user": True},
            },
        }

    def test_candidate_source_bytes_do_not_match_pins_and_cannot_qualify(self):
        result = qualification.qualify(self.complete_evidence())
        self.assertFalse(result["source_matched"])
        self.assertFalse(result["qualified"])
        self.assertIn("SOURCE_BYTES_MISMATCH", result["reason_codes"])
        self.assertIn("BEHAVIORAL_EXPECTATIONS_NOT_REVIEWED", result["reason_codes"])

    def test_public_qualifier_matches_independent_source_manifest_but_not_behavior(self):
        evidence = self.complete_evidence()
        manifest = {
            "files": {
                path: {"sha256": sha(data), "origin": "independent-test-fixture"}
                for path, data in evidence["source_bytes"].items()
            }
        }
        with patch.object(qualification, "SOURCE_MANIFEST", manifest):
            result = qualification.qualify(evidence)
        self.assertTrue(result["source_matched"])
        self.assertFalse(result["qualified"])
        self.assertIn("BEHAVIORAL_EXPECTATIONS_NOT_REVIEWED", result["reason_codes"])

    def test_public_source_match_rejects_altered_or_missing_source(self):
        evidence = self.complete_evidence()
        manifest = {
            "files": {
                path: {"sha256": sha(data), "origin": "independent-test-fixture"}
                for path, data in evidence["source_bytes"].items()
            }
        }
        with patch.object(qualification, "SOURCE_MANIFEST", manifest):
            altered = dict(evidence, source_bytes=dict(evidence["source_bytes"]))
            altered["source_bytes"][next(iter(altered["source_bytes"]))] = b"altered"
            self.assertFalse(qualification.qualify(altered)["source_matched"])
            missing = dict(evidence, source_bytes=dict(evidence["source_bytes"]))
            missing["source_bytes"].pop(next(iter(missing["source_bytes"])))
            self.assertFalse(qualification.qualify(missing)["source_matched"])

    def test_single_file_pin_manifest_cannot_shrink_required_source_set(self):
        evidence = self.complete_evidence()
        path, data = next(iter(evidence["source_bytes"].items()))
        manifest = {"files": {path: {"sha256": sha(data), "origin": "untrusted"}}}
        with patch.object(qualification, "SOURCE_MANIFEST", manifest):
            result = qualification.qualify({"source_bytes": {path: data}})
        self.assertFalse(result["source_matched"])
        self.assertIn("SOURCE_INVENTORY_MISMATCH", result["reason_codes"])

    def test_source_artifact_declares_independent_origins_and_no_behavioral_attestation(self):
        path = Path(__file__).with_name("doctor_onboarding_source_pins.json")
        manifest = json.loads(path.read_text())
        self.assertEqual(manifest["kind"], "source-only")
        self.assertEqual(set(manifest["files"]), qualification._REQUIRED_SOURCES)
        self.assertTrue(all(entry["origin"] and entry["sha256"] for entry in manifest["files"].values()))
        self.assertFalse(manifest.get("behavioral_qualification"))
        self.assertEqual(
            manifest["clinic_integration_baseline"]["commit"],
            "694a49c9e26060ca84378f077089eda6f5294a4e",
        )
        self.assertEqual(len(manifest["clinic_integration_baseline"]["files"]), 7)

    def test_matching_source_never_attests_behavior(self):
        evidence = self.complete_evidence()
        manifest = {
            "files": {
                path: {"sha256": sha(data), "origin": "independent-test-fixture"}
                for path, data in evidence["source_bytes"].items()
            }
        }
        with patch.object(qualification, "SOURCE_MANIFEST", manifest):
            result = qualification.qualify(evidence)
        self.assertTrue(result["source_matched"])
        self.assertFalse(result["qualified"])
        self.assertIn("BEHAVIORAL_EXPECTATIONS_NOT_REVIEWED", result["reason_codes"])

    def test_unexpected_callbacks_extensions_and_controllers_fail_even_if_present(self):
        mutations = (
            ("effective_controllers", lambda x: x.update(new_schedule=["other.Schedule"])),
            ("doc_events", lambda x: x["*"].append("unknown.callback")),
            ("override_extension_hooks", lambda x: x["extend_doctype_class"].update(
                {"User": ["unknown.Extension"]})),
        )
        for inventory, mutate in mutations:
            with self.subTest(inventory=inventory):
                evidence = self.complete_evidence()
                mutate(evidence["inventories"][inventory])
                manifest = {
                    "files": {
                        path: {"sha256": sha(data), "origin": "independent-test-fixture"}
                        for path, data in evidence["source_bytes"].items()
                    }
                }
                with patch.object(qualification, "SOURCE_MANIFEST", manifest):
                    result = qualification.qualify(evidence)
                self.assertFalse(result["qualified"])

    def test_incomplete_required_source_set_and_malformed_evidence_fail(self):
        evidence = self.complete_evidence()
        evidence["source_bytes"]["extra.py"] = b"unreviewed"
        result = qualification.qualify(evidence)
        self.assertIn("SOURCE_INVENTORY_MISMATCH", result["reason_codes"])
        for malformed in (None, {"source_bytes": [], "inventories": {}}):
            result = qualification.qualify(malformed)
            self.assertFalse(result["qualified"])
            self.assertIn("EVIDENCE_MALFORMED", result["reason_codes"])

    def test_child_related_doctypes_and_automation_applicability_are_exact(self):
        evidence = self.complete_evidence()
        evidence["inventories"]["metadata"]["doctypes"].append("Practitioner Schedule Slot")
        manifest = {
            "files": {
                path: {"sha256": sha(data), "origin": "independent-test-fixture"}
                for path, data in evidence["source_bytes"].items()
            }
        }
        with patch.object(qualification, "SOURCE_MANIFEST", manifest):
            result = qualification.qualify(evidence)
        self.assertFalse(result["qualified"])
        self.assertIn("BEHAVIORAL_EXPECTATIONS_NOT_REVIEWED", result["reason_codes"])

    def test_no_expectations_can_be_supplied_by_candidate_evidence(self):
        evidence = self.complete_evidence()
        evidence["expected_sha256"] = {
            path: sha(data) for path, data in evidence["source_bytes"].items()
        }
        result = qualification.qualify(evidence)
        self.assertFalse(result["qualified"])
        self.assertFalse(result["source_matched"])
        self.assertIn("EVIDENCE_MALFORMED", result["reason_codes"])


if __name__ == "__main__":
    unittest.main()
