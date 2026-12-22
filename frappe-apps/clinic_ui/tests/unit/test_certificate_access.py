import sys
import unittest
from types import ModuleType, SimpleNamespace
from unittest.mock import Mock, patch

from clinic_ui.core.certificate_format import render_format
from clinic_ui.runtime import certificate_formats


class NativeDenied(Exception):
    pass


class NativeMissing(Exception):
    pass


class NativeValidation(Exception):
    pass


class NativeDuplicate(Exception):
    pass


class Doc(dict):
    __getattr__ = dict.__getitem__

    def as_dict(self):
        return dict(self)


class CertificateAccessTests(unittest.TestCase):
    config = {
        "title": "Visit", "language": "en", "kind": "visit", "clinicName": "Clinic",
        "heading": "Medical Certificate", "statement": "Patient attended the clinic.",
    }
    format = "Clinic MC - Visit"
    doctor = "physician@example.test"
    members = ["cashier-b@example.test", "cashier-a@example.test"]
    targets = [("Print Format", format), ("Clinical Note Type", "Medical Certificate")]

    def setUp(self):
        from clinic_ui.endpoints import certificate_access

        self.endpoint = certificate_access
        self.docs = {
            self.targets[0]: Doc(doctype="Print Format", name=self.format,
                                 **certificate_formats._NATIVE, html=render_format(self.config)),
            self.targets[1]: Doc(doctype="Clinical Note Type", name="Medical Certificate",
                                 clinical_note_type="Medical Certificate"),
        }
        self.shares = {}
        self.share_writes = []
        self.group_writes = []
        self.cached_follow = 0
        self.share_fields = []
        self.f = SimpleNamespace(
            session=SimpleNamespace(user="admin@example.test"),
            PermissionError=NativeDenied, ValidationError=NativeValidation,
            DoesNotExistError=NativeMissing, DuplicateEntryError=NativeDuplicate,
            get_doc=self.get_doc, get_cached_value=lambda *_: self.cached_follow,
            get_meta=lambda doctype: SimpleNamespace(
                get_masked_fields=lambda: [], autoname="Prompt",
                fields=self.share_fields if doctype == "DocShare" else [],
            ),
        )
        self.native_share = ModuleType("frappe.share")
        self.native_share.get_users = self.get_users
        self.native_share.get_share_name = self.get_share_name
        self.native_share.add_docshare = self.add_docshare
        frappe_package = ModuleType("frappe")
        frappe_package.__path__ = []
        modules = patch.dict(sys.modules, {"frappe": frappe_package, "frappe.share": self.native_share})
        modules.start()
        self.addCleanup(modules.stop)
        self.gateway = Mock(frappe=self.f)
        self.gateway.setting.return_value = {"DOC": ["Physician"], "CAS": ["Clinic Cashier"]}
        self.gateway.deny.side_effect = NativeDenied
        self.gateway.respond_write.side_effect = lambda status, payload: (status, payload)
        self.gateway.rollback.side_effect = self.rollback
        for user, role in [(self.doctor, "Physician"), *((m, "Clinic Cashier") for m in self.members)]:
            self.docs["User", user] = Doc(doctype="User", name=user, enabled=1, user_type="System User",
                                         roles=[Doc(doctype="Has Role", parent=user, parenttype="User",
                                                    parentfield="roles", role=role)],
                                         follow_shared_documents=0)
        self.auth = self.start_patch("clinic_ui.endpoints.certificate_access._authorize")
        self.company = self.start_patch("clinic_ui.runtime.staff_access.single_company", return_value="Clinic")
        self.evidence = self.start_patch(
            "clinic_ui.runtime.certificate_access._recipient_evidence",
            side_effect=lambda _, user, company: {
                "authorized": True, "user": user, "role_code": "CAS", "company": company,
                "site": self.gateway.site,
            },
        )

    def start_patch(self, target, **kwargs):
        patcher = patch(target, **kwargs)
        self.addCleanup(patcher.stop)
        return patcher.start()

    def get_doc(self, doctype, name=None):
        if isinstance(doctype, dict):
            doc = Doc(doctype)
            doc.check_permission = Mock()
            doc.insert = lambda: self.insert_group(doc)
            return doc
        try:
            return self.docs[doctype, name]
        except KeyError:
            raise NativeMissing from None

    def get_users(self, doctype, name):
        return self.shares.get((doctype, name), [])

    def get_share_name(self, doctype, name, user, everyone):
        return next((row.name for row in self.get_users(doctype, name)
                     if (row.everyone == 1 if everyone else row.user == user)), None)

    def add_docshare(self, doctype, name, *, user, read, write, submit, share, everyone, notify):
        self.assertEqual((read, write, submit, share, everyone, notify), (1, 0, 0, 0, 0, 0))
        self.assertEqual(user, self.doctor)
        key = (doctype, name)
        row = Doc(doctype="DocShare", name=f"share-{len(self.share_writes)}",
                  share_doctype=doctype, share_name=name, user=user,
                  read=read, write=write, submit=submit, share=share, everyone=everyone)
        self.shares.setdefault(key, []).append(row)
        self.share_writes.append((key, row))
        return row

    def insert_group(self, doc):
        self.assertEqual((doc.doctype, doc.name), ("User Group", "Clinic Cashier"))
        doc["user_group_members"] = [
            Doc(doctype="User Group Member", parent=doc.name, parenttype=doc.doctype,
                parentfield="user_group_members", user=row["user"])
            for row in doc.user_group_members
        ]
        self.docs[doc.doctype, doc.name] = doc
        self.group_writes.append(doc)

    def rollback(self):
        for key, row in self.share_writes:
            self.shares[key].remove(row)
        self.share_writes.clear()
        for doc in self.group_writes:
            self.docs.pop((doc.doctype, doc.name), None)
        self.group_writes.clear()

    def share(self, **changes):
        return self.endpoint.share_format(
            self.gateway, {"doctor": self.doctor, "format": self.format,
                           "config": self.config, **changes}, "csrf",
        )

    def group(self, **changes):
        return self.endpoint.create_cashier_group(self.gateway, {"members": self.members, **changes}, "csrf")

    def test_share_missing_rows_then_noop(self):
        self.assertFalse(hasattr(sys.modules["frappe"], "share"))
        self.assertFalse(hasattr(self.f, "share"))
        existing = self.add_docshare(*self.targets[0], user=self.doctor, read=1, write=0,
                                     submit=0, share=0, everyone=0, notify=0)
        self.share_writes.clear()
        expected = {"doctor": self.doctor, "format": self.format, "shared": True}
        self.assertEqual(self.share(), expected)
        self.assertEqual(self.share(), expected)
        self.assertEqual(self.shares[self.targets[0]], [existing])
        self.assertEqual([key for key, _ in self.share_writes], [self.targets[1]])
        self.auth.assert_called_with(self.gateway, "csrf", write=True, clinical_note_type_admin=True)

    def test_stale_configuration_conflicts_without_share(self):
        self.assertEqual(self.share(config={**self.config, "heading": "New heading"}),
                         (409, {"code": "OPERATION_CONFLICT"}))
        self.assertEqual(self.shares, {})

    def test_sharing_rejects_everyone_duplicates_and_stronger_grants(self):
        target = self.targets[1]
        row = Doc(name="existing", user=self.doctor, share_doctype=target[0], share_name=target[1],
                  read=1, write=0, submit=0, share=0, everyone=0)
        for rows in ([Doc(row, everyone=1, user=None)], [row, Doc(row, name="duplicate")],
                     [Doc(row, write=1)]):
            with self.subTest(rows=rows):
                self.shares[target] = rows
                self.assertEqual(self.share(), (409, {"code": "OPERATION_CONFLICT"}))
                self.assertEqual(self.shares, {target: rows})

    def test_cached_follow_preference_prevents_dispatch(self):
        self.cached_follow = 1
        self.assertEqual(self.share(), (422, {"code": "VALIDATION"}))
        self.assertEqual(self.shares, {})

    def test_custom_share_right_is_not_read_only(self):
        self.share_fields.append(SimpleNamespace(fieldtype="Check", fieldname="approve"))
        target = self.targets[1]
        self.shares[target] = [
            Doc(name="existing", user=self.doctor, share_doctype=target[0], share_name=target[1],
                read=1, write=0, submit=0, share=0, everyone=0, approve=1),
        ]
        self.assertEqual(self.share(), (409, {"code": "OPERATION_CONFLICT"}))
        self.assertEqual(self.share_writes, [])

    def test_unverifiable_second_share_rolls_back_both(self):
        native = self.native_share.add_docshare

        def add(*args, **kwargs):
            row = native(*args, **kwargs)
            return Doc(row, name="wrong") if args == self.targets[1] else row

        self.native_share.add_docshare = add
        self.assertEqual(self.share(), (503, {"code": "UNAVAILABLE"}))
        self.assertEqual(self.shares, {key: [] for key in self.targets})

    def test_native_share_denial_is_not_converted_to_conflict(self):
        def permission(doctype, permission, doc=None):
            if doctype == "Clinical Note Type" and permission == "share":
                raise NativeDenied

        self.gateway._clinical_master_permission.side_effect = permission
        with self.assertRaises(NativeDenied):
            self.share()
        self.assertEqual(self.shares, {})

    def test_non_physician_direct_role_does_not_share(self):
        self.docs["User", self.doctor].roles[0]["role"] = "Other Physician"
        self.assertEqual(self.share(), (422, {"code": "VALIDATION"}))
        self.assertEqual(self.shares, {})

    def test_nonclinical_identities_never_dispatch_user_lookup(self):
        self.f.get_doc = Mock(wraps=self.f.get_doc)
        for user in ("Administrator", "gUeSt"):
            with self.subTest(user=user):
                self.assertEqual(self.share(doctor=user), (422, {"code": "VALIDATION"}))
                self.assertEqual(self.group(members=[user]), (422, {"code": "VALIDATION"}))
        self.f.get_doc.assert_not_called()

    def test_group_sorted_creation_then_exact_roster_noop(self):
        expected = {"group": "Clinic Cashier", "members": sorted(self.members)}
        self.assertEqual(self.group(), expected)
        self.assertEqual(self.group(members=sorted(self.members)), expected)
        self.assertEqual(len(self.group_writes), 1)
        self.assertEqual([row.user for row in self.group_writes[0].user_group_members],
                         sorted(self.members))
        self.auth.assert_called_with(self.gateway, "csrf", write=True, clinical_note_type_admin=True)

    def test_existing_group_never_changed(self):
        self.assertEqual(self.group()["group"], "Clinic Cashier")
        doc = self.docs["User Group", "Clinic Cashier"]
        self.group_writes.clear()  # Previously committed roster.
        self.assertEqual(self.group(members=self.members[:1]), (409, {"code": "OPERATION_CONFLICT"}))
        self.assertIs(self.docs["User Group", "Clinic Cashier"], doc)
        self.assertEqual([row.user for row in doc.user_group_members], sorted(self.members))

    def test_missing_company_is_unavailable(self):
        self.company.return_value = None
        self.assertEqual(self.share(), (503, {"code": "UNAVAILABLE"}))
        self.assertEqual(self.group(), (503, {"code": "UNAVAILABLE"}))
        self.assertEqual(self.shares, {})
        self.assertEqual(self.group_writes, [])

    def test_group_requires_evidence_and_distinct_members(self):
        self.assertEqual(self.group(members=[self.members[0]] * 2), (422, {"code": "VALIDATION"}))
        self.evidence.side_effect = lambda *_: None
        self.assertEqual(self.group(), (422, {"code": "VALIDATION"}))
        self.assertEqual(self.group_writes, [])

    def test_malformed_group_readback_rolls_back_insert(self):
        native = self.f.get_doc

        def get_doc(doctype, name=None):
            doc = native(doctype, name)
            if doctype == "User Group":
                return Doc(doc, user_group_members=doc.user_group_members[:1])
            return doc

        self.f.get_doc = get_doc
        self.assertEqual(self.group(), (503, {"code": "UNAVAILABLE"}))
        self.assertNotIn(("User Group", "Clinic Cashier"), self.docs)

    def test_missing_exact_medical_certificate_type_is_invalid(self):
        self.docs[self.targets[1]]["clinical_note_type"] = "Other"
        self.assertEqual(self.share(), (422, {"code": "VALIDATION"}))
        self.assertEqual(self.shares, {})

    def test_masked_user_or_role_fields_block_share(self):
        self.gateway._staff_fields_authorized.return_value = False
        with self.assertRaises(NativeDenied):
            self.share()
        self.assertEqual(self.shares, {})

    def test_clients_cannot_override_fixed_native_records(self):
        self.assertEqual(self.share(doctype="File"), (422, {"code": "VALIDATION"}))
        self.assertEqual(self.group(group="Other"), (422, {"code": "VALIDATION"}))
        self.assertEqual(self.shares, {})
        self.assertEqual(self.group_writes, [])
