"""Offline U1 settings and pre-existing native effect guard tests."""

import hashlib
import json
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from types import FunctionType, ModuleType, SimpleNamespace
from unittest.mock import Mock, call, patch

from clinic_ui.runtime import patient_registration_safety as safety
from clinic_ui.runtime.frappe_gateway import Gateway


class RegistrationSafetyTests(unittest.TestCase):
    def setUp(self):
        self.settings = {
            "collect_registration_fee": 0, "send_registration_msg": 0, "link_customer_to_patient": 1,
        }
        self.defaults = {"pulled_from_google_contacts": "0", "sync_with_google_contacts": "0"}
        self.contact = SimpleNamespace(pulled_from_google_contacts=0, sync_with_google_contacts=0)
        self.hooks = {
            "Contact": {"after_insert": ["erpnext.telephony.doctype.call_log.call_log.link_existing_conversations"]},
            "Unrelated": {"after_insert": ["some.app.unrelated"]},
        }
        canonical = (
            '{"*":{},"Contact":{"after_insert":'
            '["erpnext.telephony.doctype.call_log.call_log.link_existing_conversations"]},'
            '"Customer":{},"Patient":{}}'
        )
        self.trusted = hashlib.sha256(canonical.encode("ascii")).hexdigest()
        self.cursor = Mock()
        self.cursor.fetchone.return_value = None
        self.cursor.rowcount = 0
        self.connection = SimpleNamespace(cursor=Mock(return_value=self.cursor))
        self.db = SimpleNamespace(
            _conn=self.connection, sql=Mock(), exists=Mock(return_value=None),
            get_single_value=Mock(side_effect=lambda dt, field, *, cache: self.settings[field]),
        )
        self.frappe = SimpleNamespace(
            conf=SimpleNamespace(db_type="mariadb"), db=self.db,
            get_meta=Mock(side_effect=lambda dt, *, cached: SimpleNamespace(
                get_field=lambda name: SimpleNamespace(fieldtype="Check", default=self.defaults.get(name))
            )),
            new_doc=Mock(return_value=self.contact),
            get_hooks=Mock(return_value=self.hooks),
        )
        self.gateway = Gateway(self.frappe)
        self.gateway.setting = Mock(side_effect=lambda key: self.trusted)

    def safe(self, mobile="0812345678"):
        from clinic_ui.runtime.patient_registration_safety import registration_settings_safe

        return registration_settings_safe(self.gateway, {"mobile": mobile})

    def test_approved_draft_uses_fresh_settings_and_bound_private_suffix_probe(self):
        self.assertIs(self.safe("0012345678"), True)
        self.assertEqual(self.db.get_single_value.call_args_list, [
            call("Healthcare Settings", field, cache=False) for field in self.settings
        ])
        self.assertEqual(self.frappe.get_meta.call_args_list, [
            call("Healthcare Settings", cached=False), call("Contact", cached=False),
        ])
        self.frappe.new_doc.assert_called_once_with("Contact")
        self.gateway.setting.assert_called_once_with("clinic_ui_patient_registration_hooks_sha256")
        self.frappe.get_hooks.assert_called_once_with("doc_events", default={})
        self.assertEqual(self.db.exists.call_args_list, [
            call(rule, {key: doctype, **flags})
            for doctype in ("Patient", "Customer", "Contact")
            for rule, key, flags in (
                ("Workflow", "document_type", {"is_active": 1}),
                ("Assignment Rule", "document_type", {"disabled": 0}),
                ("Notification", "document_type", {"enabled": 1}),
                ("Server Script", "reference_doctype", {"script_type": "DocType Event", "disabled": 0}),
            )
        ])
        self.connection.cursor.assert_called_once_with()
        self.cursor.execute.assert_called_once_with(
            "SET STATEMENT max_statement_time=1 FOR SELECT 1 FROM `tabCall Log` "
            "WHERE (`from` LIKE %s OR `to` LIKE %s) LIMIT 1",
            ("%12345678", "%12345678"),
        )
        self.cursor.fetchone.assert_called_once_with()
        self.cursor.close.assert_called_once_with()
        self.db.sql.assert_not_called()

    def test_unexpected_settings_or_missing_check_metadata_refuses_before_probe(self):
        for field, value in (
            ("collect_registration_fee", 1), ("send_registration_msg", None),
            ("link_customer_to_patient", 0), ("link_customer_to_patient", "1"),
        ):
            with self.subTest(field=field, value=value):
                self.setUp()
                self.settings[field] = value
                self.assertIs(self.safe(), False)
                self.connection.cursor.assert_not_called()
        self.setUp()
        self.frappe.get_meta.return_value = None
        self.frappe.get_meta.side_effect = None
        self.assertIs(self.safe(), False)

    def test_unapproved_hooks_settings_and_active_automation_refuse(self):
        for scope in ("*", "Patient", "Customer", "Contact"):
            with self.subTest(scope=scope):
                self.setUp()
                self.hooks.setdefault(scope, {})["on_update"] = ["unapproved.app.hook"]
                self.assertIs(self.safe(), False)
                self.connection.cursor.assert_not_called()
        self.setUp()
        self.trusted = None
        self.assertIs(self.safe(), False)
        self.setUp()
        self.db.exists.return_value = "active-rule"
        self.assertIs(self.safe(), False)
        self.connection.cursor.assert_not_called()

    def test_google_flags_refuse_metadata_or_materialized_defaults(self):
        for field in self.defaults:
            with self.subTest(field=field):
                self.setUp()
                self.defaults[field] = "1"
                self.assertIs(self.safe(), False)
                self.frappe.new_doc.assert_not_called()
            for value in (1, False, "0", None):
                with self.subTest(field=field, construction_default=value):
                    self.setUp()
                    setattr(self.contact, field, value)
                    self.assertIs(self.safe(), False)
                    self.connection.cursor.assert_not_called()

    def test_invalid_or_all_zero_mobile_never_reaches_probe(self):
        for value in ("000000000", "+0812345678", "０８１２３４５６７８", "081%345678", None):
            with self.subTest(value=value):
                self.assertIs(self.safe(value), False)
        self.connection.cursor.assert_not_called()

    def test_matching_row_or_uncertain_count_refuses(self):
        self.cursor.fetchone.return_value = (1,)
        self.cursor.rowcount = 1
        self.assertIs(self.safe(), False)
        self.cursor.close.assert_called_once_with()
        self.setUp()
        self.cursor.rowcount = -1
        self.assertIs(self.safe(), False)

    def test_timeout_fetch_and_close_failures_refuse_without_retry(self):
        for operation in ("execute", "fetchone", "close"):
            with self.subTest(operation=operation):
                self.setUp()
                getattr(self.cursor, operation).side_effect = RuntimeError("private driver data")
                self.assertIs(self.safe(), False)
                self.cursor.execute.assert_called_once()
                self.cursor.close.assert_called_once()
                self.db.sql.assert_not_called()


class OrdinaryEffectProfileTests(unittest.TestCase):
    def setUp(self):
        self.profile()

    def profile(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.modules = {}
        self.frappe = self.module("frappe", "frappe/frappe/__init__.py", "")
        normalizer = self.module(
            "erpnext.crm.doctype.utils", "erpnext/erpnext/crm/doctype/utils.py",
            "def strip_number(number):\n    return number\n",
        )
        self.normalizer = normalizer
        call_log = self.module(
            "erpnext.telephony.doctype.call_log.call_log",
            "erpnext/erpnext/telephony/doctype/call_log/call_log.py",
            "def link_existing_conversations(doc, state=None):\n    return strip_number(doc)\n",
            strip_number=normalizer.strip_number,
        )
        self.call_log = call_log
        document = self.module(
            "frappe.model.document", "frappe/frappe/model/document.py",
            "class Document:\n"
            "    def validate(self):\n"
            "        def marker():\n"
            "            return 'reviewed'\n"
            "        return marker()\n"
            "    @property\n"
            "    def meta(self):\n"
            "        return None\n"
            "    @staticmethod\n"
            "    def option():\n"
            "        return True\n",
        )
        other = self.module(
            "frappe.other", "frappe/frappe/other.py", "def notify(doc, event): pass\n",
        )
        self.controllers = {}
        controller_manifest = {}
        for doctype in ("Patient", "Customer", "Contact"):
            name = doctype.lower()
            controller = self.module(
                f"fakeapp.{name}", f"fakeapp/fakeapp/{name}.py",
                f"class {doctype}(Document): pass\n", Document=document.Document,
            )
            self.controllers[doctype] = getattr(controller, doctype)
            controller_manifest[doctype] = [
                [controller.__name__, doctype, f"fakeapp/fakeapp/{name}.py", self.sha(controller)],
                ["frappe.model.document", "Document", "frappe/frappe/model/document.py", self.sha(document)],
            ]
        hooks = {
            "*": {"on_update": ["frappe.other.notify"]},
            "Patient": {}, "Customer": {},
            "Contact": {"after_insert": ["frappe.other.notify", f"{call_log.__name__}.link_existing_conversations"]},
        }
        manifest = {
            "hooks": hooks,
            "hook_sources": {
                "frappe.other.notify": {"path": "frappe/frappe/other.py", "sha256": self.sha(other)},
                f"{call_log.__name__}.link_existing_conversations": {
                    "path": "erpnext/erpnext/telephony/doctype/call_log/call_log.py",
                    "sha256": self.sha(call_log),
                },
            },
            "controllers": controller_manifest,
            "strip_number": self.sha(normalizer),
        }
        self.enterContext(patch.multiple(
            safety, _ORDINARY_HOOKS_SHA256=self.digest(hooks),
            _ORDINARY_EFFECT_PROFILE_SHA256=self.digest(manifest), create=True,
        ))
        self.enterContext(patch.dict(sys.modules, self.modules))
        document.get_controller = Mock(side_effect=self.controllers.__getitem__)
        self.frappe.get_doc_hooks = Mock(return_value=hooks)
        self.frappe.get_attr = Mock(side_effect=self.resolve_attr)
        self.frappe.conf = SimpleNamespace(db_type="mariadb")
        self.frappe.flags = {}
        self.settings = {
            "collect_registration_fee": 0, "send_registration_msg": 0,
            "link_customer_to_patient": 1, "send_appointment_confirmation": 0,
            "send_appointment_reminder": 0, "enable_free_follow_ups": 0,
            "apply_free_follow_ups_on_encounters": 0,
        }
        self.defaults = {"pulled_from_google_contacts": "0", "sync_with_google_contacts": 0}
        self.frappe.get_meta = Mock(side_effect=lambda dt, *, cached: SimpleNamespace(
            get_field=lambda name: SimpleNamespace(fieldtype="Check", default=self.defaults.get(name))
        ))
        self.frappe.db = SimpleNamespace(
            get_single_value=Mock(side_effect=lambda dt, field, *, cache: self.settings[field]),
            exists=Mock(return_value=None), sql=Mock(),
            _conn=SimpleNamespace(cursor=Mock()),
        )
        self.gateway = SimpleNamespace(
            frappe=self.frappe, setting=Mock(),
            native_registration_contact_defaults_safe=Mock(return_value=True),
        )
        self.document = document

    def module(self, name, relative, source, **bindings):
        path = self.root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(source, encoding="ascii")
        module = ModuleType(name)
        module.__file__ = str(path)
        vars(module).update(bindings)
        exec(compile(source, str(path), "exec"), vars(module))
        self.modules[name] = module
        return module

    @staticmethod
    def sha(module):
        return hashlib.sha256(Path(module.__file__).read_bytes()).hexdigest()

    @staticmethod
    def digest(value):
        content = json.dumps(value, sort_keys=True, separators=(",", ":")).encode("ascii")
        return hashlib.sha256(content).hexdigest()

    def resolve_attr(self, path):
        module, name = path.rsplit(".", 1)
        return getattr(self.modules[module], name)

    def safe(self, mobile="0812345678"):
        return safety.ordinary_registration_settings_safe(self.gateway, {"mobile": mobile})

    def test_ordinary_effect_profile_exact_manifest_no_suffix_probe_or_u1_pin(self):
        self.assertIs(self.safe(), True)
        self.frappe.db._conn.cursor.assert_not_called()
        self.frappe.db.sql.assert_not_called()
        self.gateway.setting.assert_not_called()
        self.gateway.native_registration_contact_defaults_safe.assert_called_once_with()
        self.assertEqual(self.document.get_controller.call_args_list, [
            call("Patient"), call("Customer"), call("Contact"),
        ])

    def test_ordinary_effect_profile_accepts_exact_manifest_without_recompiling(self):
        with patch.object(safety, "compile", side_effect=AssertionError("runtime recompilation"), create=True):
            self.assertIs(self.safe(), True)

    def test_ordinary_effect_profile_graph_order_drift_refuses_before_resolution(self):
        self.frappe.get_doc_hooks.return_value["Contact"]["after_insert"].reverse()
        self.assertIs(self.safe(), False)
        self.frappe.get_attr.assert_not_called()
        self.document.get_controller.assert_not_called()

    def test_ordinary_effect_profile_resolved_hook_and_source_drift_refuse(self):
        path = "frappe.other.notify"
        real = self.resolve_attr(path)
        impostor = FunctionType(real.__code__, real.__globals__)
        self.frappe.get_attr.side_effect = lambda key: impostor if key == path else self.resolve_attr(key)
        self.assertIs(self.safe(), False)
        self.frappe.get_attr.side_effect = self.resolve_attr
        Path(self.modules["frappe.other"].__file__).write_text("# changed\n", encoding="ascii")
        self.assertIs(self.safe(), False)

    def test_ordinary_effect_profile_controller_mro_or_path_drift_refuse(self):
        patient = self.controllers["Patient"]
        self.controllers["Patient"] = self.controllers["Contact"]
        self.assertIs(self.safe(), False)
        self.controllers["Patient"] = patient
        source = Path(self.modules["fakeapp.patient"].__file__)
        relocated = source.with_name("other.py")
        relocated.write_bytes(source.read_bytes())
        self.modules["fakeapp.patient"].__file__ = str(relocated)
        self.assertIs(self.safe(), False)

    def test_ordinary_effect_profile_actual_call_log_normalizer_identity_and_hash(self):
        real = self.normalizer.strip_number
        self.call_log.strip_number = FunctionType(real.__code__, real.__globals__)
        self.assertIs(self.safe(), False)
        self.call_log.strip_number = real
        Path(self.normalizer.__file__).write_text("# changed\n", encoding="ascii")
        self.assertIs(self.safe(), False)

    def test_ordinary_effect_profile_refuses_settings_runtime_or_scoped_rule_drift(self):
        for field in tuple(self.settings):
            with self.subTest(field=field):
                value = self.settings[field]
                self.settings[field] = str(value)
                self.assertIs(self.safe(), False)
                self.settings[field] = value
        for flag in ("in_test", "in_install"):
            with self.subTest(flag=flag):
                self.frappe.flags[flag] = True
                self.assertIs(self.safe(), False)
                del self.frappe.flags[flag]
        self.frappe.conf.db_type = "postgres"
        self.assertIs(self.safe(), False)
        self.frappe.conf.db_type = "mariadb"
        self.defaults["sync_with_google_contacts"] = "1"
        self.assertIs(self.safe(), False)
        self.defaults["sync_with_google_contacts"] = 0
        self.frappe.db.exists.side_effect = lambda rule, conditions: (
            "active-rule" if rule == "Notification" and conditions["document_type"] == "Contact" else None
        )
        self.assertIs(self.safe(), False)
        self.frappe.db.exists.side_effect = None
        self.assertIs(self.safe("081%345678"), False)
        self.frappe.db._conn.cursor.assert_not_called()
