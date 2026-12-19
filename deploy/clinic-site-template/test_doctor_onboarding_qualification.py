import hashlib
import json
from pathlib import Path
import unittest
from unittest.mock import patch

import doctor_onboarding_qualification as qualification


def sha(data):
    return hashlib.sha256(data).hexdigest()


def source_manifest(sources):
    return {
        "kind": "source-only",
        "files": {
            path: {"sha256": sha(data), "origin": "independent-test-fixture"}
            for path, data in sources.items()
        },
    }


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
        evidence = {"source_bytes": self.complete_evidence()["source_bytes"]}
        with patch.object(qualification, "SOURCE_MANIFEST", source_manifest(evidence["source_bytes"])):
            result = qualification.qualify(evidence)
        self.assertTrue(result["source_matched"])
        self.assertEqual(result["status"], "source_matched")
        self.assertFalse(result["qualified"])
        self.assertIn("BEHAVIORAL_EXPECTATIONS_NOT_REVIEWED", result["reason_codes"])

    def test_public_source_match_rejects_altered_or_missing_source(self):
        evidence = self.complete_evidence()
        manifest = source_manifest(evidence["source_bytes"])
        with patch.object(qualification, "SOURCE_MANIFEST", manifest):
            altered = dict(evidence, source_bytes=dict(evidence["source_bytes"]))
            altered["source_bytes"][next(iter(altered["source_bytes"]))] = b"altered"
            self.assertFalse(qualification.qualify(altered)["source_matched"])
            missing = dict(evidence, source_bytes=dict(evidence["source_bytes"]))
            missing["source_bytes"].pop(next(iter(missing["source_bytes"])))
            self.assertFalse(qualification.qualify(missing)["source_matched"])

    def test_reference_pin_inventory_must_have_exact_approved_sources(self):
        evidence = self.complete_evidence()
        manifest = source_manifest(evidence["source_bytes"])
        pins = manifest["files"]
        inventories = (
            ("missing", None),
            ("empty", {}),
            ("partial", dict(list(pins.items())[1:])),
            ("extra", {**pins, "extra.py": next(iter(pins.values()))}),
            ("non-mapping", []),
        )
        for label, files in inventories:
            with self.subTest(label=label):
                with patch.object(qualification, "SOURCE_MANIFEST", dict(manifest, files=files)):
                    result = qualification.qualify(evidence)
                self.assertFalse(result["source_matched"])
                self.assertFalse(result["qualified"])
                self.assertEqual(result["status"], "not_ready")
                self.assertIn("SOURCE_INVENTORY_MISMATCH", result["reason_codes"])

    def test_reference_manifest_kind_must_be_source_only(self):
        evidence = self.complete_evidence()
        manifest = source_manifest(evidence["source_bytes"])
        manifests = (
            ("missing", None),
            ("non-mapping", []),
            ("missing-kind", {"files": manifest["files"]}),
            ("wrong-kind", dict(manifest, kind="behavioral")),
            ("non-string-kind", dict(manifest, kind=[])),
        )
        for label, invalid in manifests:
            with self.subTest(label=label):
                with patch.object(qualification, "SOURCE_MANIFEST", invalid):
                    result = qualification.qualify(evidence)
                self.assertFalse(result["source_matched"])
                self.assertEqual(result["status"], "not_ready")
                self.assertIn("SOURCE_PIN_MANIFEST_UNAVAILABLE", result["reason_codes"])

    def test_malformed_reference_pin_entries_do_not_match(self):
        evidence = self.complete_evidence()
        manifest = source_manifest(evidence["source_bytes"])
        pins = manifest["files"]
        path, pin = next(iter(pins.items()))
        for invalid in ([], {"sha256": pin["sha256"]}, dict(pin, origin=""),
                        dict(pin, sha256=None), dict(pin, sha256="g" * 64),
                        dict(pin, sha256=pin["sha256"] + "\n")):
            with self.subTest(pin=invalid):
                files = dict(pins)
                files[path] = invalid
                with patch.object(qualification, "SOURCE_MANIFEST", dict(manifest, files=files)):
                    result = qualification.qualify(evidence)
                self.assertFalse(result["source_matched"])
                self.assertIn("SOURCE_BYTES_MISMATCH", result["reason_codes"])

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
        manifest = source_manifest(evidence["source_bytes"])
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
                manifest = source_manifest(evidence["source_bytes"])
                with patch.object(qualification, "SOURCE_MANIFEST", manifest):
                    result = qualification.qualify(evidence)
                self.assertFalse(result["qualified"])

    def test_incomplete_required_source_set_and_malformed_evidence_fail(self):
        evidence = self.complete_evidence()
        sources = evidence["source_bytes"]
        with patch.object(qualification, "SOURCE_MANIFEST", source_manifest(sources)):
            for invalid in ({}, {**sources, "extra.py": b"unreviewed"}):
                result = qualification.qualify({"source_bytes": invalid})
                self.assertFalse(result["source_matched"])
                self.assertIn("SOURCE_INVENTORY_MISMATCH", result["reason_codes"])
            for malformed in (None, {"source_bytes": [], "inventories": {}}):
                result = qualification.qualify(malformed)
                self.assertFalse(result["source_matched"])
                self.assertFalse(result["qualified"])
                self.assertIn("EVIDENCE_MALFORMED", result["reason_codes"])
            sources_without_raw_bytes = {path: sha(data) for path, data in sources.items()}
            result = qualification.qualify({"source_bytes": sources_without_raw_bytes})
            self.assertFalse(result["source_matched"])
            self.assertIn("SOURCE_BYTES_MISMATCH", result["reason_codes"])

    def test_child_related_doctypes_and_automation_applicability_are_exact(self):
        evidence = self.complete_evidence()
        evidence["inventories"]["metadata"]["doctypes"].append("Practitioner Schedule Slot")
        manifest = source_manifest(evidence["source_bytes"])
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
