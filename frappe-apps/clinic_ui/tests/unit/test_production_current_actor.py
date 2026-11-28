import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from clinic_ui.core import production_enrollment
from clinic_ui.endpoints import production_read
from .fake_gateway import Denied
from .test_production_read_adapter import gateway


class CurrentActorTests(unittest.TestCase):
    def test_current_actor_locks_user_and_raw_roles_before_selection(self):
        fake = gateway(clinic_ui_production_role_map={"REC": ["Reception"]})
        fake.frappe.db = SimpleNamespace(
            get_value=Mock(return_value={"name": fake.current_session.user, "enabled": 1, "user_type": "System User"}),
            get_values=Mock(return_value=[("Reception",)]),
        )
        with patch.object(production_enrollment, "verify_production_enrollment", return_value=True):
            result = production_read.authorize_if_selected(fake, frozenset({"REC"}), current_actor=True)
        self.assertEqual(result[2], "REC")
        for method in (fake.frappe.db.get_value, fake.frappe.db.get_values):
            self.assertEqual({key: method.call_args.kwargs[key] for key in ("cache", "for_update", "wait")},
                             {"cache": False, "for_update": True, "wait": False})

    def test_current_actor_denies_lost_privileged_and_contended_roles(self):
        fake = gateway(clinic_ui_production_role_map={"REC": ["Reception"], "DOC": ["Doctor"]})
        fake.frappe.db = SimpleNamespace(
            get_value=Mock(return_value={"name": fake.current_session.user, "enabled": 1, "user_type": "System User"}),
            get_values=Mock(),
        )
        with patch.object(production_enrollment, "verify_production_enrollment", return_value=True):
            for rows in ([], [("Reception",), ("System Manager",)], [("Reception",), ("Administrator",)],
                         [("Reception",), ("Doctor",)]):
                fake.frappe.db.get_values.return_value = rows
                with self.subTest(rows=rows), self.assertRaises(Denied):
                    production_read.authorize_if_selected(fake, frozenset({"REC"}), current_actor=True)
            fake.frappe.db.get_values.side_effect = RuntimeError("lock unavailable")
            with self.assertRaises(Denied):
                production_read.authorize_if_selected(fake, frozenset({"REC"}), current_actor=True)

    def test_current_actor_denies_disabled_or_non_system_user(self):
        fake = gateway(clinic_ui_production_role_map={"REC": ["Reception"]})
        fake.frappe.db = SimpleNamespace(get_value=Mock(), get_values=Mock(return_value=[("Reception",)]))
        with patch.object(production_enrollment, "verify_production_enrollment", return_value=True):
            for enabled, user_type in ((0, "System User"), (1, "Website User")):
                fake.frappe.db.get_value.return_value = {
                    "name": fake.current_session.user, "enabled": enabled, "user_type": user_type,
                }
                with self.subTest(enabled=enabled, user_type=user_type), self.assertRaises(Denied):
                    production_read.authorize_if_selected(fake, frozenset({"REC"}), current_actor=True)
