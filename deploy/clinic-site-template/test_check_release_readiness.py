import copy
import hashlib
import json
import os
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import check_release_readiness as release


INPUT = {
    "site": "clinic.example",
    "company": "Clinic Ltd",
    "service_unit": "Main",
    "owner": "owner@example.test",
}

OBSERVATIONS = {
    "site": "clinic.example",
    "company": {"exists": True},
    "service_unit": {"exists": True, "company": "Clinic Ltd", "is_group": False,
                     "allow_appointments": True},
    "role_map": {"DOC": ["Physician"]},
    "native_role": {"exists": True, "count": 1, "disabled": False,
                    "desk_access": True, "is_custom": False, "name": "Physician"},
    "owner": {
        "exists": True, "enabled": True, "user_type": "System User",
        "roles": ["System Manager", "Healthcare Administrator",
                  "Clinic Owner Practitioner Editor"],
        "role_profile_name": None, "role_profiles": [],
        "permissions": {
            ("Healthcare Practitioner", "read"): True,
            ("Healthcare Practitioner", "write"): True,
            ("Healthcare Practitioner", "create"): True,
            ("Practitioner Schedule", "read"): True,
            ("Practitioner Schedule", "create"): True,
            ("Healthcare Service Unit", "read"): True,
            ("Practitioner Availability", "read"): True,
            ("User Permission", "read"): True,
            ("User Permission", "create"): True,
        },
    },
    "installed_apps": ["frappe", "erpnext", "healthcare", "clinic_ui", "clinic_photos"],
    "app_versions": {"frappe": "16.54.0", "erpnext": "16.52.1",
                     "healthcare": "16.6.1", "clinic_ui": "0.0.1",
                     "clinic_photos": "0.0.1"},
    "required_fields": True,
    "desired_settings": {},
    "invitation_enabled": False,
    "staff_create_authorized": True,
    "profile_fields_writable_as_owner": True,
    "hours_fields_writable_as_owner": True,
    "hook_qualification": False,
    "finish_hooks_reviewed_site": None,
}

CONFIG_BASE = {
    "database_name": "preserved",
    "unrelated": {"keep": [1, 2]},
    "clinic_ui_owner_doctor_profile_enabled": False,
    "clinic_ui_owner_doctor_profile_site": "old-profile-site",
    "clinic_ui_owner_doctor_hours_enabled": False,
    "clinic_ui_owner_doctor_hours_company": "old-company",
    "clinic_ui_owner_doctor_finish_enabled": False,
    "clinic_ui_owner_doctor_finish_site": "old-finish-site",
    "clinic_ui_owner_doctor_finish_company": "old-company",
    "clinic_ui_owner_doctor_finish_role": "Old Doctor",
    "clinic_ui_owner_doctor_finish_hooks_reviewed_site": "old-proof-site",
    "clinic_ui_owner_doctor_invitation_enabled": True,
}


def pairsafe_input(site, company, service_unit, owner):
    return {"site": site, "company": company, "service_unit": service_unit, "owner": owner}


class ReleaseReadinessTests(unittest.TestCase):
    def observation(self, **changes):
        result = copy.deepcopy(OBSERVATIONS)
        result.update(changes)
        result["owner"] = copy.deepcopy(OBSERVATIONS["owner"])
        result["desired_settings"] = {}
        return result

    def artifact_observations(self, current):
        result = self.observation()
        result["desired_settings"] = {
            key: current.get(key) for key in release.desired_config(INPUT)["settings"]
        }
        result["invitation_enabled"] = current.get(
            "clinic_ui_owner_doctor_invitation_enabled"
        ) is True
        result["finish_hooks_reviewed_site"] = current.get(
            "clinic_ui_owner_doctor_finish_hooks_reviewed_site"
        )
        return result

    class VerifiedReceipt:
        def __init__(self, site, profile, source_sha256, context_sha256):
            self.site = site
            self.profile = profile
            self.source_config_sha256 = source_sha256
            self.proof_context_sha256 = context_sha256
            self.behavior_digest = "a" * 64

    class TrustedVerifier:
        def __init__(self):
            self.calls = 0

        def verify_behavioral_release(self, *, inputs, profile, source_config_sha256,
                                      proof_context_sha256, observations):
            self.calls += 1
            return ReleaseReadinessTests.VerifiedReceipt(
                inputs["site"], profile, source_config_sha256,
                proof_context_sha256,
            )

    def prepare_artifact(self, source, output_dir, current, verifier, *,
                         expected_sha256=None, observations=None):
        source_bytes = source.read_bytes()
        return release.prepare_config_artifact(
            source_path=source,
            output_dir=output_dir,
            inputs=INPUT,
            actual_site=INPUT["site"],
            observations=observations or self.artifact_observations(current),
            trusted_verifier=verifier,
            expected_source_sha256=(
                expected_sha256 or hashlib.sha256(source_bytes).hexdigest()
            ),
        )

    def artifact_paths(self, directory):
        site_dir = Path(directory) / "site"
        site_dir.mkdir()
        output = Path(directory) / "artifacts"
        output.mkdir()
        return site_dir / "site_config.json", output

    def test_input_requires_exact_keys_and_safe_site_identifier(self):
        for value in (
            {**INPUT, "password": "SECRET_SENTINEL"},
            {key: value for key, value in INPUT.items() if key != "owner"},
            {**INPUT, "site": "../clinic"},
            {**INPUT, "site": "other.example"},
        ):
            with self.subTest(value=value):
                with self.assertRaises(ValueError) as error:
                    release.validate_inputs(value, "clinic.example")
                self.assertNotIn("SECRET_SENTINEL", str(error.exception))

    def test_site_company_and_unit_are_resolved_from_each_private_input_without_fallback(self):
        pairs = (
            ({"site": "north.example", "company": "North Clinic",
              "service_unit": "North Room", "owner": "north-owner@example.test"},
             {"site": "north.example", "company": {"exists": True},
              "service_unit": {"exists": True, "company": "North Clinic",
                               "is_group": False, "allow_appointments": True}}),
            ({"site": "south.example", "company": "South Clinic",
              "service_unit": "South Unit", "owner": "south-owner@example.test"},
             {"site": "south.example", "company": {"exists": True},
              "service_unit": {"exists": True, "company": "South Clinic",
                               "is_group": False, "allow_appointments": True}}),
        )
        for inputs, resolved in pairs:
            with self.subTest(site=inputs["site"]):
                inputs = release.validate_inputs(inputs, inputs["site"])
                observations = self.observation(**resolved)
                result = release._evaluate(inputs, observations)
                desired = release.desired_config(inputs)["settings"]
                self.assertEqual(desired["clinic_ui_owner_doctor_finish_site"], inputs["site"])
                self.assertEqual(desired["clinic_ui_owner_doctor_finish_company"], inputs["company"])
                self.assertTrue(result["checks"]["service_unit"])
                self.assertEqual(desired["clinic_ui_owner_doctor_finish_role"], "Physician")
                self.assertNotIn("18093", repr(result))
        inputs = pairs[1][0]
        with self.assertRaisesRegex(ValueError, "does not match"):
            release.validate_inputs(inputs, "north.example")

    def test_company_and_service_unit_must_match_and_be_usable(self):
        for field, value in (
            ("company", {"exists": False}),
            ("service_unit", {"exists": False, "company": None,
                              "is_group": False, "allow_appointments": True}),
            ("service_unit", {"exists": True, "company": "Other",
                              "is_group": False, "allow_appointments": True}),
            ("service_unit", {"exists": True, "company": "Clinic Ltd",
                              "is_group": True, "allow_appointments": True}),
            ("service_unit", {"exists": True, "company": "Clinic Ltd",
                              "is_group": False, "allow_appointments": False}),
        ):
            with self.subTest(field=field, value=value):
                observations = self.observation(**{field: value})
                result = release._evaluate(INPUT, observations)
                self.assertEqual(result["status"], "NOT_READY")
                self.assertTrue(result["reasons"])

    def test_owner_permission_must_be_visible_and_present(self):
        for case, mutate in (
            ("absent", lambda permissions: permissions.pop(
                ("Practitioner Schedule", "create"))),
            ("denied", lambda permissions: permissions.__setitem__(
                ("User Permission", "create"), False)),
        ):
            with self.subTest(case=case):
                observations = self.observation()
                mutate(observations["owner"]["permissions"])
                result = release._evaluate(INPUT, observations)
                self.assertEqual(result["status"], "NOT_READY")
                self.assertTrue(any("owner" in reason.lower()
                                    for reason in result["reasons"]))

    def test_exact_install_and_field_prerequisites_are_independent_checks(self):
        for key, value in (
            ("installed_apps", ["frappe", "erpnext", "healthcare"]),
            ("app_versions", {**OBSERVATIONS["app_versions"], "frappe": "wrong"}),
            ("required_fields", False),
        ):
            with self.subTest(key=key):
                result = release._evaluate(INPUT, self.observation(**{key: value}))
                self.assertFalse(result["checks"]["installed_apps"]
                                 if key in ("installed_apps", "app_versions")
                                 else result["checks"]["required_fields"])
                self.assertEqual(result["status"], "NOT_READY")

    def test_native_owner_capabilities_and_role_metadata_are_exact(self):
        observations = self.observation()
        observations["native_role"]["is_custom"] = True
        result = release._evaluate(INPUT, observations)
        self.assertFalse(result["checks"]["native_role"])
        self.assertEqual(result["status"], "NOT_READY")

    def test_role_mapping_is_unique_doc_only_physician(self):
        for role_map in (
            {"DOC": ["Physician", "Other"]},
            {"DOC": ["Physician"], "REC": ["Physician"]},
            {"DOC": ["System Manager"]},
            {"DOC": ["Desk User"]},
        ):
            with self.subTest(role_map=role_map):
                result = release._evaluate(
                    INPUT, self.observation(role_map=role_map))
                self.assertEqual(result["status"], "NOT_READY")
                self.assertIn("DOC", repr(result["reasons"]))

    def test_doc_role_profile_is_site_independent(self):
        north = release.desired_config(pairsafe_input("north.example", "N", "N unit", "n-owner"))
        south = release.desired_config(pairsafe_input("south.example", "S", "S unit", "s-owner"))
        self.assertEqual(north["settings"]["clinic_ui_owner_doctor_finish_role"],
                         south["settings"]["clinic_ui_owner_doctor_finish_role"])
        self.assertEqual(north["settings"]["clinic_ui_owner_doctor_finish_role"], "Physician")
        self.assertNotEqual(north["settings"]["clinic_ui_owner_doctor_finish_site"],
                            south["settings"]["clinic_ui_owner_doctor_finish_site"])

    def test_plan_is_idempotent_and_does_not_enable_invitation(self):
        desired = release.desired_config(INPUT)
        self.assertEqual(desired, release.desired_config(INPUT))
        self.assertEqual(desired["settings"], {
            "clinic_ui_owner_doctor_profile_enabled": True,
            "clinic_ui_owner_doctor_profile_site": INPUT["site"],
            "clinic_ui_owner_doctor_hours_enabled": True,
            "clinic_ui_owner_doctor_hours_company": INPUT["company"],
            "clinic_ui_owner_doctor_finish_enabled": True,
            "clinic_ui_owner_doctor_finish_site": INPUT["site"],
            "clinic_ui_owner_doctor_finish_company": INPUT["company"],
            "clinic_ui_owner_doctor_finish_role": "Physician",
            "clinic_ui_owner_doctor_invitation_enabled": False,
        })
        self.assertNotIn("service_unit", desired)
        self.assertFalse(desired["invitation_enabled"])
        observations = self.observation()
        observations["desired_settings"] = desired["settings"]
        result = release._evaluate(INPUT, observations)
        self.assertEqual(result["config_change_set"], {
            "settings": {}, "qualification_prerequisite": None,
            "invitation_enabled": False,
        })
        self.assertEqual(result["status"], "NOT_READY")

    def test_matching_settings_and_owner_marker_do_not_prove_hooks(self):
        observations = self.observation(hook_qualification=False)
        observations["desired_settings"] = release.desired_config(INPUT)["settings"]
        observations["owner_assignment_marker"] = True
        observations["finish_hooks_reviewed_site"] = INPUT["site"]
        result = release._evaluate(INPUT, observations)
        self.assertEqual(result["status"], "NOT_READY")
        self.assertTrue(any("hook qualification" in reason.lower()
                            for reason in result["reasons"]))
        self.assertIsNone(result["qualification_prerequisite"]["derived_site"])
        self.assertNotIn("SECRET_SENTINEL", repr(result))

    def test_finish_only_config_reports_missing_profile_and_hours_even_if_hook_is_qualified(self):
        observations = self.observation(hook_qualification=True)
        finish_only = {
            "clinic_ui_owner_doctor_finish_enabled": True,
            "clinic_ui_owner_doctor_finish_site": INPUT["site"],
            "clinic_ui_owner_doctor_finish_company": INPUT["company"],
            "clinic_ui_owner_doctor_finish_role": "Physician",
        }
        observations["desired_settings"] = finish_only
        observations["finish_hooks_reviewed_site"] = INPUT["site"]
        result = release._evaluate(INPUT, observations)
        self.assertEqual(result["status"], "NOT_READY")
        self.assertIn("clinic_ui_owner_doctor_profile_enabled",
                      result["config_change_set"]["settings"])
        self.assertIn("clinic_ui_owner_doctor_hours_enabled",
                      result["config_change_set"]["settings"])
        self.assertTrue(any("profile" in reason.lower() for reason in result["reasons"]))
        self.assertTrue(any("hours" in reason.lower() for reason in result["reasons"]))
        self.assertEqual(result["qualification_prerequisite"]["derived_site"], INPUT["site"])

    def test_qualified_proof_derives_reviewed_site_separately_without_minting_it(self):
        observations = self.observation(hook_qualification=True)
        observations["desired_settings"] = release.desired_config(INPUT)["settings"]
        result = release._evaluate(INPUT, observations)
        self.assertEqual(result["status"], "NOT_READY")
        self.assertEqual(result["qualification_prerequisite"], {
            "setting": "clinic_ui_owner_doctor_finish_hooks_reviewed_site",
            "derived_site": INPUT["site"],
            "status": "qualified_requires_configuration",
            "config_change": {"desired": INPUT["site"]},
        })
        self.assertNotIn("clinic_ui_owner_doctor_finish_hooks_reviewed_site",
                         result["config_change_set"]["settings"])
        self.assertEqual(result["config_change_set"]["qualification_prerequisite"],
                         {"desired": INPUT["site"]})

    def test_unqualified_reviewed_site_is_not_derived_and_invitation_actual_state_is_checked(self):
        observations = self.observation(invitation_enabled=True)
        observations["desired_settings"] = release.desired_config(INPUT)["settings"]
        observations["desired_settings"]["clinic_ui_owner_doctor_invitation_enabled"] = True
        result = release._evaluate(INPUT, observations)
        self.assertFalse(result["checks"]["invitation_disabled"])
        self.assertEqual(result["invitation_state"], "enabled")
        self.assertEqual(
            result["config_change_set"]["settings"]["clinic_ui_owner_doctor_invitation_enabled"]
            ["desired"], False,
        )
        self.assertIsNone(result["qualification_prerequisite"]["derived_site"])

    def test_absent_invitation_flag_is_observed_disabled_but_planned_explicitly_off(self):
        observations = self.observation()
        observations["desired_settings"] = release.desired_config(INPUT)["settings"]
        observations["desired_settings"].pop(
            "clinic_ui_owner_doctor_invitation_enabled")
        result = release._evaluate(INPUT, observations)
        self.assertTrue(result["checks"]["invitation_disabled"])
        self.assertEqual(result["invitation_state"], "disabled")
        self.assertEqual(
            result["config_change_set"]["settings"][
                "clinic_ui_owner_doctor_invitation_enabled"]["desired"],
            False,
        )

    def test_staff_create_and_owner_field_authority_are_separate_prerequisites(self):
        for key in ("staff_create_authorized", "profile_fields_writable_as_owner",
                    "hours_fields_writable_as_owner"):
            with self.subTest(key=key):
                observations = self.observation(**{key: False})
                observations["desired_settings"] = release.desired_config(INPUT)["settings"]
                result = release._evaluate(INPUT, observations)
                self.assertFalse(result["checks"][key])
                self.assertEqual(result["status"], "NOT_READY")

    def test_report_contains_derived_changes_not_secrets(self):
        result = release._evaluate(INPUT, self.observation())
        self.assertIn("config_change_set", result)
        self.assertFalse(result["config_change_set"]["invitation_enabled"])
        self.assertNotIn(INPUT["owner"], repr(result))

    def test_cli_has_no_apply_or_observation_override(self):
        result = subprocess.run(
            [sys.executable, "-B", str(release.Path(__file__).with_name(
                "check_release_readiness.py")), "--help"],
            capture_output=True, text=True, check=False,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn("--apply", result.stdout)
        self.assertNotIn("--hook-qualification", result.stdout)
        self.assertNotIn("--proof", result.stdout)
        self.assertNotIn("--qualified", result.stdout)
        self.assertIn("--prepare-config-artifact-dir", result.stdout)

    def test_missing_proof_is_a_zero_write_blocker(self):
        with tempfile.TemporaryDirectory() as directory:
            source, output = self.artifact_paths(directory)
            source.write_text(json.dumps(CONFIG_BASE))
            before = source.read_bytes()
            result = self.prepare_artifact(source, output, CONFIG_BASE, None)
            self.assertEqual(result["status"], "BLOCKED")
            self.assertIn("TRUSTED_BEHAVIORAL_PROOF_UNAVAILABLE", result["blockers"])
            self.assertFalse(result["artifact_created"])
            self.assertEqual(list(output.iterdir()), [])
            self.assertEqual(source.read_bytes(), before)

    def test_boolean_or_unbound_verifier_receipt_is_rejected(self):
        class BooleanVerifier:
            def verify_behavioral_release(self, **_):
                return True

        class SourcePinOnlyVerifier:
            def verify_behavioral_release(self, **_):
                return {"qualified": True, "source_matched": True}

        with tempfile.TemporaryDirectory() as directory:
            source, output = self.artifact_paths(directory)
            source.write_text(json.dumps(CONFIG_BASE))
            for verifier in (BooleanVerifier(), SourcePinOnlyVerifier()):
                with self.subTest(verifier=type(verifier).__name__):
                    result = self.prepare_artifact(source, output, CONFIG_BASE, verifier)
                    self.assertEqual(result["status"], "BLOCKED")
                    self.assertIn("TRUSTED_BEHAVIORAL_PROOF_INVALID", result["blockers"])
                    self.assertFalse(result["artifact_created"])
                    self.assertEqual(list(output.iterdir()), [])

    def test_receipt_must_bind_exact_site_profile_and_source_digest(self):
        class UnboundVerifier:
            def verify_behavioral_release(self, *, inputs, profile,
                                          source_config_sha256,
                                          proof_context_sha256, observations):
                return ReleaseReadinessTests.VerifiedReceipt(
                    "other.example", profile, source_config_sha256,
                    proof_context_sha256)

        with tempfile.TemporaryDirectory() as directory:
            source, output = self.artifact_paths(directory)
            source.write_text(json.dumps(CONFIG_BASE))
            result = self.prepare_artifact(source, output, CONFIG_BASE, UnboundVerifier())
            self.assertEqual(result["status"], "BLOCKED")
            self.assertIn("TRUSTED_BEHAVIORAL_PROOF_INVALID", result["blockers"])
            self.assertEqual(list(output.iterdir()), [])

    def test_safety_blocker_prevents_verifier_call_and_artifact(self):
        verifier = self.TrustedVerifier()
        with tempfile.TemporaryDirectory() as directory:
            source, output = self.artifact_paths(directory)
            source.write_text(json.dumps(CONFIG_BASE))
            observations = self.artifact_observations(CONFIG_BASE)
            observations["owner"]["permissions"].pop(
                ("Practitioner Schedule", "create"))
            result = self.prepare_artifact(
                source, output, CONFIG_BASE, verifier, observations=observations)
            self.assertEqual(result["status"], "BLOCKED")
            self.assertIn("owner_permissions", result["blockers"])
            self.assertEqual(verifier.calls, 0)
            self.assertEqual(list(output.iterdir()), [])

    def test_trusted_proof_prepares_exact_preserving_planned_artifact(self):
        verifier = self.TrustedVerifier()
        with tempfile.TemporaryDirectory() as directory:
            source, output = self.artifact_paths(directory)
            source.write_text(json.dumps(CONFIG_BASE))
            source.chmod(0o640)
            before = source.read_bytes()
            result = self.prepare_artifact(source, output, CONFIG_BASE, verifier)
            self.assertEqual(result["status"], "PLANNED")
            self.assertTrue(result["artifact_created"])
            self.assertFalse(result["applied"])
            artifact = Path(result["artifact_path"])
            rendered = json.loads(artifact.read_text())
            for key, value in release.desired_config(INPUT)["settings"].items():
                self.assertEqual(rendered[key], value)
            self.assertEqual(
                rendered["clinic_ui_owner_doctor_finish_hooks_reviewed_site"],
                INPUT["site"],
            )
            self.assertEqual(rendered["database_name"], CONFIG_BASE["database_name"])
            self.assertEqual(rendered["unrelated"], CONFIG_BASE["unrelated"])
            self.assertNotIn("owner", rendered)
            self.assertNotIn("service_unit", rendered)
            self.assertEqual(stat.S_IMODE(artifact.stat().st_mode), 0o640)
            self.assertEqual(source.read_bytes(), before)
            self.assertNotIn(INPUT["owner"], repr(result))
            self.assertNotIn(INPUT["service_unit"], repr(result))

    def test_numeric_flags_are_replaced_with_json_booleans(self):
        verifier = self.TrustedVerifier()
        enabled_key = "clinic_ui_owner_doctor_profile_enabled"
        disabled_key = "clinic_ui_owner_doctor_invitation_enabled"
        current = {**CONFIG_BASE, enabled_key: 1, disabled_key: 0}
        with tempfile.TemporaryDirectory() as directory:
            source, output = self.artifact_paths(directory)
            source.write_text(json.dumps(current))
            result = self.prepare_artifact(source, output, current, verifier)
            self.assertEqual(result["status"], "PLANNED")
            artifact = json.loads(Path(result["artifact_path"]).read_text())
            self.assertIs(artifact[enabled_key], True)
            self.assertIs(artifact[disabled_key], False)
            self.assertIn(enabled_key, result["change_keys"])
            self.assertIn(disabled_key, result["change_keys"])

    def test_numeric_boolean_snapshot_mismatch_blocks_before_proof(self):
        cases = (
            ("clinic_ui_owner_doctor_profile_enabled", 1, True),
            ("clinic_ui_owner_doctor_invitation_enabled", False, 0),
        )
        for key, file_value, runtime_value in cases:
            with self.subTest(key=key), tempfile.TemporaryDirectory() as directory:
                verifier = self.TrustedVerifier()
                current = {**CONFIG_BASE, key: file_value}
                observations = self.artifact_observations(current)
                observations["desired_settings"][key] = runtime_value
                source, output = self.artifact_paths(directory)
                source.write_text(json.dumps(current))
                result = self.prepare_artifact(
                    source, output, current, verifier, observations=observations)
                self.assertEqual(result["status"], "BLOCKED")
                self.assertEqual(result["blockers"], ["RUNTIME_CONFIG_SNAPSHOT_STALE"])
                self.assertEqual(verifier.calls, 0)
                self.assertEqual(list(output.iterdir()), [])

    def test_reviewed_site_snapshot_mismatch_blocks_before_proof(self):
        marker_key = "clinic_ui_owner_doctor_finish_hooks_reviewed_site"
        verifier = self.TrustedVerifier()
        observations = self.artifact_observations(CONFIG_BASE)
        observations["finish_hooks_reviewed_site"] = INPUT["site"]
        with tempfile.TemporaryDirectory() as directory:
            source, output = self.artifact_paths(directory)
            source.write_text(json.dumps(CONFIG_BASE))
            result = self.prepare_artifact(
                source, output, CONFIG_BASE, verifier, observations=observations)
            self.assertEqual(result["status"], "BLOCKED")
            self.assertEqual(result["blockers"], ["RUNTIME_CONFIG_SNAPSHOT_STALE"])
            self.assertEqual(verifier.calls, 0)
            self.assertEqual(list(output.iterdir()), [])
            self.assertEqual(json.loads(source.read_text())[marker_key], "old-proof-site")

    def test_effective_inherited_settings_are_not_redundantly_written(self):
        verifier = self.TrustedVerifier()
        current = copy.deepcopy(CONFIG_BASE)
        current.pop("clinic_ui_owner_doctor_profile_enabled")
        current.pop("clinic_ui_owner_doctor_profile_site")
        marker_key = "clinic_ui_owner_doctor_finish_hooks_reviewed_site"
        current.pop(marker_key)
        observations = self.artifact_observations(current)
        observations["desired_settings"]["clinic_ui_owner_doctor_profile_enabled"] = True
        observations["desired_settings"]["clinic_ui_owner_doctor_profile_site"] = INPUT["site"]
        observations["finish_hooks_reviewed_site"] = INPUT["site"]
        with tempfile.TemporaryDirectory() as directory:
            source, output = self.artifact_paths(directory)
            source.write_text(json.dumps(current))
            result = self.prepare_artifact(
                source, output, current, verifier, observations=observations)
            self.assertEqual(result["status"], "PLANNED")
            artifact = json.loads(Path(result["artifact_path"]).read_text())
            self.assertNotIn("clinic_ui_owner_doctor_profile_enabled", artifact)
            self.assertNotIn("clinic_ui_owner_doctor_profile_site", artifact)
            self.assertNotIn(marker_key, artifact)
            self.assertNotIn(marker_key, result["change_keys"])
            self.assertEqual(artifact["clinic_ui_owner_doctor_hours_enabled"], True)

    def test_repeat_is_idempotent_and_stale_source_refuses_before_verification(self):
        verifier = self.TrustedVerifier()
        with tempfile.TemporaryDirectory() as directory:
            source, output = self.artifact_paths(directory)
            source.write_text(json.dumps(CONFIG_BASE))
            first = self.prepare_artifact(source, output, CONFIG_BASE, verifier)
            artifact = Path(first["artifact_path"])
            before = artifact.read_bytes()
            mtime = artifact.stat().st_mtime_ns
            second = self.prepare_artifact(source, output, CONFIG_BASE, verifier)
            self.assertEqual(second["status"], "PLANNED")
            self.assertFalse(second["artifact_created"])
            self.assertEqual(artifact.read_bytes(), before)
            self.assertEqual(artifact.stat().st_mtime_ns, mtime)
            calls = verifier.calls
            stale = self.prepare_artifact(
                source, output, CONFIG_BASE, verifier, expected_sha256="0" * 64)
            self.assertEqual(stale["status"], "BLOCKED")
            self.assertIn("STALE_SOURCE_CONFIG", stale["blockers"])
            self.assertEqual(verifier.calls, calls)

    def test_source_change_during_prepare_aborts_before_artifact_publish(self):
        verifier = self.TrustedVerifier()
        with tempfile.TemporaryDirectory() as directory:
            source, output = self.artifact_paths(directory)
            source.write_text(json.dumps(CONFIG_BASE))
            original_read = release._read_regular_file
            source_reads = 0

            def changed_on_recheck(path):
                nonlocal source_reads
                data = original_read(path)
                if Path(path).resolve() == source.resolve():
                    source_reads += 1
                    if source_reads == 2:
                        return b'{"changed":true}', data[1]
                return data

            with patch.object(release, "_read_regular_file", side_effect=changed_on_recheck):
                result = self.prepare_artifact(source, output, CONFIG_BASE, verifier)
            self.assertEqual(result["status"], "BLOCKED")
            self.assertIn("STALE_SOURCE_CONFIG", result["blockers"])
            self.assertEqual(list(output.iterdir()), [])

    def test_concurrent_identical_artifact_publication_is_idempotent(self):
        verifier = self.TrustedVerifier()
        with tempfile.TemporaryDirectory() as directory:
            source, output = self.artifact_paths(directory)
            source.write_text(json.dumps(CONFIG_BASE))
            real_link = os.link

            def publish_then_report_exists(src, dst):
                real_link(src, dst)
                raise FileExistsError

            with patch.object(release.os, "link", side_effect=publish_then_report_exists):
                result = self.prepare_artifact(source, output, CONFIG_BASE, verifier)
            self.assertEqual(result["status"], "PLANNED")
            self.assertFalse(result["artifact_created"])
            self.assertEqual(len(list(output.iterdir())), 1)
            self.assertFalse(any(path.suffix == ".tmp" for path in output.iterdir()))

    def test_publish_failure_rolls_back_temp_artifact_and_preserves_source(self):
        verifier = self.TrustedVerifier()
        with tempfile.TemporaryDirectory() as directory:
            source, output = self.artifact_paths(directory)
            source.write_text(json.dumps(CONFIG_BASE))
            before = source.read_bytes()
            with patch.object(release.os, "link", side_effect=OSError("injected")):
                result = self.prepare_artifact(source, output, CONFIG_BASE, verifier)
            self.assertEqual(result["status"], "BLOCKED")
            self.assertIn("ARTIFACT_PUBLISH_FAILED", result["blockers"])
            self.assertEqual(source.read_bytes(), before)
            self.assertEqual(list(output.iterdir()), [])


if __name__ == "__main__":
    unittest.main()
