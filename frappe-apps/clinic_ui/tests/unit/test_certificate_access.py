import sys
import unittest
from types import ModuleType, SimpleNamespace
from unittest.mock import Mock, patch

from clinic_ui.core.certificate_format import render_format
from clinic_ui.runtime import certificate_formats
from clinic_ui.runtime.frappe_gateway import Gateway

from . import test_certificate_formats as format_tests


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


class PublicationDoc:
    def __init__(self, row):
        self.row = row

    def get(self, field, *, default=None):
        return self.row.get(field, default)

    def as_dict(self):
        return {**self.row, "disabled": int(bool(self.row["disabled"])),
                "custom_format": int(bool(self.row["custom_format"])), "css": self.row.get("css")}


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
        self.field_defs = {
            "User": {
                **{field: self.field(field) for field in ("enabled", "user_type", "follow_shared_documents")},
                "roles": self.field("roles", "Table", "Has Role", level=1, hidden=1),
            },
            "Has Role": {"role": self.field("role", "Link", "Role")},
            "User Group": {"user_group_members": self.field(
                "user_group_members", "Table MultiSelect", "User Group Member",
            )},
            "User Group Member": {"user": self.field("user", "Link", "User")},
            "Print Format": {field: self.field(field) for field in certificate_formats._FIELDS},
            "Clinical Note Type": {"clinical_note_type": self.field("clinical_note_type")},
        }
        self.masked = set()
        self.levels = {
            ("User", "read"): {0, 1},
        }
        self.denied = set()
        self.f = SimpleNamespace(
            session=SimpleNamespace(user="admin@example.test"),
            local=SimpleNamespace(),
            PermissionError=NativeDenied, ValidationError=NativeValidation,
            DoesNotExistError=NativeMissing, DuplicateEntryError=NativeDuplicate,
            get_doc=self.get_doc, get_cached_value=lambda *_: self.cached_follow,
            get_meta=self.get_meta,
            has_permission=lambda doctype, *, ptype, user, **kwargs: ptype not in (
                self.f.local.role_permissions.setdefault(
                    (doctype, user, False), {right for kind, right in self.denied if kind == doctype},
                ) if self.use_permission_cache else {right for kind, right in self.denied if kind == doctype}
            ),
        )
        self.use_permission_cache = False
        self.cached_masks = format_tests.permission_cache(self.f)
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
        for method in ("_clinical_master_permission", "_clinical_master_fields", "_staff_fields_authorized",
                       "_fields_readable"):
            getattr(self.gateway, method).side_effect = getattr(Gateway, method).__get__(self.gateway)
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

    def field(self, name, fieldtype="Data", options=None, *, level=0, hidden=0):
        return SimpleNamespace(fieldname=name, fieldtype=fieldtype, options=options,
                               permlevel=level, hidden=hidden)

    def get_meta(self, doctype, *, cached=True):
        fields = self.field_defs.get(doctype, {})
        def masked_fields(**_):
            masks = [field for name, field in fields.items() if (doctype, name) in self.masked]
            if self.use_permission_cache:
                return self.cached_masks.setdefault(f"masked_fields::{doctype}::::{self.f.session.user}", masks)
            return masks

        return SimpleNamespace(
            has_field=fields.__contains__, get_field=fields.get,
            get_masked_fields=masked_fields,
            get_permitted_fieldnames=lambda *, permission_type, **_: [
                name for name, field in fields.items()
                if field.fieldtype not in ("Table", "Table MultiSelect")
                and field.permlevel in self.levels.get((doctype, permission_type), {0})
            ],
            get_permlevel_access=lambda permission, **_: self.levels.get((doctype, permission), {0}),
            autoname="Prompt", fields=self.share_fields if doctype == "DocShare" else list(fields.values()),
            istable=int(doctype in ("Has Role", "User Group Member")),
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

    def layout(self, title="Visit", **changes):
        row = format_tests.layout_row(title, **changes)
        name = row["name"]
        self.docs["Print Format", name] = PublicationDoc(row)
        return name

    def layout_share(self, name, modified=str(format_tests.LAYOUT_REVISION), **changes):
        return self.endpoint.share_format(
            self.gateway,
            {"doctor": self.doctor, "format": name, "kind": "layout",
             "modified": modified, **changes},
            "csrf",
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

    def test_masked_user_scalar_parent_table_or_role_fields_block_share(self):
        for field in (("User", "enabled"), ("User", "roles"), ("Has Role", "role")):
            with self.subTest(field=field):
                self.masked = {field}
                with self.assertRaises(NativeDenied):
                    self.share()
        self.assertEqual(self.shares, {})

    def test_user_roles_table_requires_read_permlevel(self):
        self.levels["User", "read"] = {0}
        with self.assertRaises(NativeDenied):
            self.share()
        self.assertEqual(self.shares, {})

    def test_missing_or_mislinked_table_never_mutates(self):
        for doctype, name, write in (
            ("User", "roles", self.share), ("User Group", "user_group_members", self.group),
        ):
            fields = self.field_defs[doctype]
            original = fields[name]
            for replacement in (None, self.field(name, original.fieldtype, "Wrong Child"),
                                self.field(name, "Link", original.options)):
                with self.subTest(doctype=doctype, replacement=replacement):
                    if replacement is None:
                        fields.pop(name)
                    else:
                        fields[name] = replacement
                    with self.assertRaises(NativeDenied):
                        write()
            fields[name] = original
        self.assertEqual(self.shares, {})
        self.assertEqual(self.group_writes, [])

    def test_group_requires_parent_and_child_create_authority(self):
        for doctype in ("User Group", "User Group Member"):
            with self.subTest(doctype=doctype):
                self.denied = {(doctype, "create")}
                with self.assertRaises(NativeDenied):
                    self.group()
        self.assertEqual(self.group_writes, [])

    def test_group_requires_unmasked_table_and_member_link(self):
        for doctype, field in (("User Group", "user_group_members"), ("User Group Member", "user")):
            with self.subTest(doctype=doctype):
                self.masked = {(doctype, field)}
                with self.assertRaises(NativeDenied):
                    self.group()
        self.assertEqual(self.group_writes, [])

    def test_mislinked_child_fields_never_mutate(self):
        self.field_defs["Has Role"]["role"].options = "User"
        with self.assertRaises(NativeDenied):
            self.share()
        self.field_defs["Has Role"]["role"].options = "Role"
        self.field_defs["User Group Member"]["user"].options = "Role"
        with self.assertRaises(NativeDenied):
            self.group()
        self.assertEqual(self.shares, {})
        self.assertEqual(self.group_writes, [])

    def test_group_higher_level_table_needs_write_permlevel_on_insert(self):
        self.field_defs["User Group"]["user_group_members"].permlevel = 1
        self.levels["User Group", "read"] = {0, 1}
        self.levels["User Group", "create"] = {0, 1}
        with self.assertRaises(NativeDenied):
            self.group()
        self.assertEqual(self.group_writes, [])
        self.levels["User Group", "write"] = {0, 1}
        self.assertEqual(self.group(), {"group": "Clinic Cashier", "members": sorted(self.members)})

    def test_clients_cannot_override_fixed_native_records(self):
        self.assertEqual(self.share(doctype="File"), (422, {"code": "VALIDATION"}))
        self.assertEqual(self.group(group="Other"), (422, {"code": "VALIDATION"}))
        self.assertEqual(self.shares, {})
        self.assertEqual(self.group_writes, [])

    def test_layout_share_creates_only_exact_readonly_shares_for_publication_and_note_type(self):
        name = self.layout("Vis\u200dit")
        modified = str(format_tests.LAYOUT_REVISION)
        expected = {"doctor": self.doctor, "format": name, "shared": True}
        self.assertEqual(self.layout_share(name, modified), expected)
        self.assertEqual(
            set(self.shares), {("Print Format", name), ("Clinical Note Type", "Medical Certificate")},
        )
        for (doctype, docname), rows in self.shares.items():
            self.assertEqual(len(rows), 1)
            self.assertEqual(
                {key: rows[0].get(key) for key in (
                    "share_doctype", "share_name", "user", "read", "write", "submit",
                    "share", "everyone",
                )},
                {
                    "share_doctype": doctype, "share_name": docname,
                    "user": self.doctor, "read": 1, "write": 0, "submit": 0, "share": 0,
                    "everyone": 0,
                },
            )
        self.assertEqual(len(self.share_writes), 2)
        self.assertEqual(self.layout_share(name, modified), expected)
        self.assertEqual(len(self.share_writes), 2)
        self.auth.assert_called_with(self.gateway, "csrf", write=True, clinical_note_type_admin=True)
        self.assertNotIn(("Print Format", self.format), self.shares)

    def test_layout_share_reshares_only_revoked_target_and_verifies_both(self):
        name = self.layout()
        modified = str(format_tests.LAYOUT_REVISION)
        self.assertEqual(self.layout_share(name, modified)["shared"], True)
        target = ("Print Format", name)
        revoked = self.shares[target].pop()
        self.share_writes[:] = [write for write in self.share_writes if write[1] is not revoked]
        self.assertEqual(self.layout_share(name, modified)["shared"], True)
        self.assertEqual(len(self.shares[target]), 1)
        self.assertEqual(len(self.shares[("Clinical Note Type", "Medical Certificate")]), 1)

    def test_layout_share_requires_exact_enabled_canonical_revision(self):
        for changes in (
            {"modified": "2026-12-27 12:00:01.000000"},
            {"disabled": 1},
            {"disabled": 2},
            {"custom_format": 2},
            {"draft_data": '{"format_data":"draft"}'},
            {"format_data": '{"sections":[]}'},
            {"html": format_tests.INERT_HTML},
        ):
            with self.subTest(changes=changes):
                name = self.layout(**changes)
                self.assertEqual(
                    self.layout_share(name),
                    (409, {"code": "OPERATION_CONFLICT"}),
                )
                self.assertEqual(self.shares, {})
                self.assertEqual(self.share_writes, [])
        name = self.layout()
        del self.docs["Print Format", name].row["css"]
        self.assertEqual(self.layout_share(name), (409, {"code": "OPERATION_CONFLICT"}))
        self.assertEqual(self.shares, {})

    def test_layout_share_never_accepts_legacy_or_editable_source_names(self):
        source = Doc(
            doctype="Print Format", name="Clinic Layout - Visit",
            **certificate_formats._NATIVE, modified="2026-12-27 12:00:00.000000",
        )
        source["format_data"] = '{"header":{"columns":[]},"footer":{"columns":[]},"sections":[]}'
        self.docs["Print Format", "Clinic Layout - Visit"] = source
        for name in (self.format, "Clinic Layout - Visit"):
            with self.subTest(name=name):
                self.assertEqual(
                    self.layout_share(name),
                    (422, {"code": "VALIDATION"}),
                )
                self.assertEqual(self.shares, {})
        # Missing documents are conflicts, not lookups returning source data.
        self.assertEqual(
            self.layout_share("Clinic MC Layout - Missing"),
            (409, {"code": "OPERATION_CONFLICT"}),
        )
        self.assertEqual(self.shares, {})

    def test_layout_share_refreshes_cached_native_permissions_without_role_change(self):
        self.use_permission_cache = True
        name = self.layout()
        expected = {"doctor": self.doctor, "format": name, "shared": True}
        self.assertEqual(self.layout_share(name), expected)
        self.share_writes.clear()
        for restriction, item in (
            (self.denied, ("Print Format", "read")),
            (self.denied, ("Clinical Note Type", "share")),
            (self.masked, ("Print Format", "html")),
        ):
            with self.subTest(revoked=item):
                restriction.add(item)
                with self.assertRaises(NativeDenied):
                    self.layout_share(name)
                self.assertEqual(self.share_writes, [])
                restriction.remove(item)
                self.assertEqual(self.layout_share(name), expected)

    def test_layout_share_requires_native_share_and_read_permissions(self):
        name = self.layout()
        for denied in (
            {("Print Format", "share")},
            {("Clinical Note Type", "share")},
            {("Print Format", "read")},
        ):
            with self.subTest(denied=denied):
                self.denied = set(denied)
                with self.assertRaises(NativeDenied):
                    self.layout_share(name)
                self.assertEqual(self.shares, {})
        self.denied = set()
        self.masked.add(("Print Format", "html"))
        with self.assertRaises(NativeDenied):
            self.layout_share(name)
        self.assertEqual(self.shares, {})

    def test_layout_share_requires_physician_role_and_validates_body_before_lookup(self):
        name = self.layout()
        self.docs["User", self.doctor].roles[0]["role"] = "Other Physician"
        self.assertEqual(self.layout_share(name), (422, {"code": "VALIDATION"}))
        self.assertEqual(self.shares, {})
        self.docs["User", self.doctor].roles[0]["role"] = "Physician"
        invalid = [
            {"doctor": self.doctor, "format": name, "kind": "layout"},
            {"doctor": self.doctor, "format": name, "kind": "other",
             "modified": "2026-12-27 12:00:00.000000"},
            {"doctor": self.doctor, "format": name, "kind": "layout",
             "modified": "2026-12-27 12:00:00.000000", "config": self.config},
            {"doctor": self.doctor, "format": name, "kind": "layout", "modified": "bad\n"},
            {"doctor": self.doctor, "format": name, "kind": "layout", "modified": "x" * 81},
            {"doctor": "", "format": name, "kind": "layout",
             "modified": "2026-12-27 12:00:00.000000"},
            {"doctor": self.doctor, "format": None, "kind": "layout",
             "modified": "2026-12-27 12:00:00.000000"},
            {"doctor": self.doctor, "format": name, "kind": "layout",
             "modified": "2026-12-27 12:00:00.000000", "extra": 1},
        ]
        for payload in invalid:
            with self.subTest(payload=payload):
                self.assertEqual(
                    self.endpoint.share_format(self.gateway, payload, "csrf"),
                    (422, {"code": "VALIDATION"}),
                )
        self.assertEqual(self.shares, {})
