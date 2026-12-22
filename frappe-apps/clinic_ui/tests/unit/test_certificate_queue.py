import re
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from types import ModuleType, SimpleNamespace
from unittest.mock import Mock, patch

from clinic_ui.core.certificate_binding import signed_filename
from clinic_ui.runtime import certificate_queue, certificate_recipients
from clinic_ui.runtime.certificate_access import UnverifiedAccess


class Doc(dict):
    def get_content(self, *, encodings):
        assert encodings == ()
        self["_reads"].append(self["name"])
        return self["_pdf"]

    is_remote_file = False

    def validate_file_path(self):
        self["_validators"].append((self["name"], "path"))

    def validate_file_url(self):
        self["_validators"].append((self["name"], "url"))

    def get_full_path(self):
        self["_reads"].append(self["name"])
        self["_path"].write_bytes(self["_pdf"])
        return self["_path"]


class CertificateQueueTests(unittest.TestCase):
    actor = "cashier@example.test"
    owner = "doctor@example.test"
    other = "other@example.test"
    company = "Clinic"
    site = "test.clinic"
    pdf = b"%PDF-1.4\nbinary \xff\x00\n%%EOF"
    key = {"active": "key1", "keys": {"key1": "cd" * 32}}
    certificate = "a" * 32

    def setUp(self):
        self.files = {}
        self.shares = {}
        self.meta_batches = []
        self.meta_filters = []
        self.pdf_reads = []
        self.validators = []
        self.directory = Path(self.enterContext(TemporaryDirectory()))
        self.share_batches = []
        self.denied_reads = set()
        self.gateway = Mock(site=self.site)
        self.gateway.setting.return_value = self.key
        self.gateway._fields_readable.return_value = True
        f = ModuleType("frappe")
        f.session = SimpleNamespace(user=self.actor)
        f.share = SimpleNamespace(get_shared=self.get_shared, get_users=self.get_users,
                                  get_share_name=self.get_share_name)
        f.DoesNotExistError = KeyError
        f.PermissionError = PermissionError
        f.get_meta = self.get_meta
        f.get_list = self.get_list
        f.get_doc = self.get_doc
        f.has_permission = self.has_permission
        f.db = SimpleNamespace(count=self.count_url)
        self.gateway.frappe = f
        self.enterContext(patch.dict(sys.modules, {"frappe": f}))
        self.enterContext(patch.object(certificate_recipients, "authorize_reprint_actor",
                                       self.authorize, create=True))

    def authorize(self, gateway, actor):
        if gateway is not self.gateway or actor != self.actor or actor != gateway.frappe.session.user:
            raise UnverifiedAccess
        return self.company

    def add_file(self, index, *, certificate=None, date="2026-12-23 14:05:00.100000", share=True):
        file_id = f"{index:032x}"
        certificate = certificate or f"{1000 + index:032x}"
        filename = signed_filename(self.key, site=self.site, company=self.company, owner=self.owner,
                                   note=certificate, file_id=file_id, pdf=self.pdf)
        self.files[file_id] = Doc(doctype="File", name=file_id, owner=self.owner, creation=date,
                                  is_private=1, is_folder=0, attached_to_doctype="Clinical Note",
                                  attached_to_name=certificate, attached_to_field=None, file_name=filename,
                                  file_url=f"/private/files/{filename}", file_size=len(self.pdf),
                                  _pdf=self.pdf, _reads=self.pdf_reads, _path=self.directory / file_id,
                                  _validators=self.validators)
        self.shares[file_id] = [self.grant(file_id)] if share else []
        return self.files[file_id]

    def grant(self, file_id, **drift):
        return dict({"name": f"grant-{file_id}", "share_doctype": "File", "share_name": file_id,
                     "user": self.actor, "everyone": 0, "read": 1, "write": 0, "submit": 0,
                     "share": 0, "notify_by_email": 1, "approve": 0}, **drift)

    def get_meta(self, doctype):
        self.assertIn(doctype, ("File", "DocShare"))
        return SimpleNamespace(fields=[
            SimpleNamespace(fieldname=field, fieldtype="Check")
            for field in ("read", "write", "submit", "share", "everyone", "notify_by_email", "approve")
        ])

    def get_list(self, doctype, *, fields, filters, order_by, limit_start, limit_page_length):
        self.assertEqual((doctype, order_by), ("File", "creation desc, name desc"))
        self.assertGreater(limit_page_length, 0)
        self.assertLessEqual(limit_page_length, 100)
        self.meta_batches.append(limit_start)
        self.meta_filters.append(filters)

        def matches(doc):
            for field, op, value in filters:
                if op == "=" and doc[field] != value:
                    return False
                if op == "like" and not re.fullmatch(re.escape(value).replace("%", ".*"), doc[field], re.I):
                    return False
                if op == ">=" and doc[field] < value:
                    return False
                if op == "<" and doc[field] >= value:
                    return False
                if op == "in" and doc[field] not in value:
                    return False
                if op == "not in" and doc[field] in value:
                    return False
            return True

        docs = sorted((doc for doc in self.files.values() if matches(doc)),
                      key=lambda doc: (doc["creation"], doc["name"]), reverse=True)
        return [{field: doc[field] for field in fields} for doc in docs[limit_start:limit_start + limit_page_length]]

    def get_doc(self, doctype, file_id):
        self.assertEqual(doctype, "File")
        return self.files[file_id]

    def has_permission(self, doctype, *, ptype, doc, user):
        self.assertEqual((doctype, ptype, user), ("File", "read", self.actor))
        return doc["name"] not in self.denied_reads

    def get_shared(self, doctype, *, user, rights, filters, limit):
        self.assertEqual((doctype, user, rights), ("File", self.actor, ["read"]))
        self.assertIn(["user", "=", self.actor], filters)
        self.assertIn(["everyone", "=", 0], filters)
        names, = [value for field, op, value in filters if (field, op) == ("share_name", "in")]
        self.assertLessEqual(len(names), 100)
        self.share_batches.append(names)
        return [name for name in reversed(names) for row in self.shares[name]
                if row["read"] and row["user"] == user and not row["everyone"]][:limit]

    def get_users(self, doctype, file_id):
        self.assertEqual(doctype, "File")
        return self.shares[file_id]

    def get_share_name(self, doctype, file_id, actor, everyone):
        self.assertEqual((doctype, actor), ("File", self.actor))
        return next((row["name"] for row in self.shares[file_id]
                     if (row["everyone"] if everyone else row["user"] == actor)), None)

    def count_url(self, doctype, filters):
        self.assertEqual(doctype, "File")
        self.assertEqual(set(filters), {"file_url"})
        return sum(doc["file_url"] == filters["file_url"] for doc in self.files.values())

    def call(self, operation, *args, actor=None):
        return getattr(certificate_queue, operation)(self.gateway, actor or self.actor, *args)

    def test_queue_and_open_return_only_opaque_ref_timestamp_or_verified_bytes(self):
        doc = self.add_file(1, certificate=self.certificate)
        self.assertEqual(self.call("list_queue", 1, "", ""), {
            "page": 1, "items": [{"certificate": self.certificate, "releasedAt": "2026-12-23 14:05:00"}],
            "hasNext": False,
        })
        self.assertEqual(self.call("open_pdf", self.certificate), (doc["name"], self.pdf))
        self.assertEqual(self.validators, [(doc["name"], "path"), (doc["name"], "url")] * 2)

    def test_bounded_batches_do_not_truncate_sparse_search_or_paginate_before_filter(self):
        for index in range(1, 133):
            cert = "b" + f"{index:031x}" if index <= 22 else "c" + f"{index:031x}"
            self.add_file(index, certificate=cert, share=index <= 22)
        page = self.call("list_queue", 1, "", "")
        self.assertEqual(len(page["items"]), 20)
        self.assertTrue(page["hasNext"])
        self.assertGreater(len(self.meta_batches), 1)
        self.assertEqual([row["certificate"] for row in page["items"]],
                         ["b" + f"{index:031x}" for index in range(22, 2, -1)])
        tail = self.call("list_queue", 2, "B", "2026-12-23")
        self.assertEqual([row["certificate"] for row in tail["items"]], ["b" + f"{i:031x}" for i in (2, 1)])
        self.assertFalse(tail["hasNext"])
        self.assertEqual(self.call("list_queue", 1, "b", "2026-12-22")["items"], [])

    def test_first_page_reads_only_displayed_and_lookahead_pdfs_in_native_date_range(self):
        for index in range(1, 81):
            self.add_file(index, date="2026-12-23 23:59:59.999999")
        self.add_file(81, date="2026-12-24 00:00:00")
        self.add_file(82, date="2026-12-22 23:59:59.999999")
        self.add_file(83, date="2026-12-23 00:00:00")
        page = self.call("list_queue", 1, "", "2026-12-23")
        self.assertEqual(page["items"], [
            {"certificate": f"{1000 + index:032x}", "releasedAt": "2026-12-23 23:59:59"}
            for index in range(80, 60, -1)
        ])
        self.assertTrue(page["hasNext"])
        self.assertEqual(self.pdf_reads, [f"{index:032x}" for index in range(80, 59, -1)])
        self.assertEqual(self.meta_batches, [0, 0])
        self.assertIn(["creation", ">=", "2026-12-23 00:00:00"], self.meta_filters[0])
        self.assertIn(["creation", "<", "2026-12-24 00:00:00"], self.meta_filters[0])
        self.assertIn(["attached_to_name", "in", [row["certificate"] for row in page["items"]]],
                      self.meta_filters[1])

    def test_accepts_last_representable_calendar_day(self):
        self.add_file(1, certificate=self.certificate, date="9999-12-31 23:59:59.999999")
        page = self.call("list_queue", 1, "", "9999-12-31")
        self.assertEqual(page["items"], [{"certificate": self.certificate, "releasedAt": "9999-12-31 23:59:59"}])

    def test_direct_exact_share_and_no_everyone_required(self):
        doc = self.add_file(1, certificate=self.certificate)
        file_id = doc["name"]
        for rows in ([self.grant(file_id, user=self.other)],
                     [self.grant(file_id, share=1)],
                     [self.grant(file_id, approve=1)],
                     [self.grant(file_id), self.grant(file_id, user=None, everyone=1)]):
            with self.subTest(rows=rows):
                self.shares[file_id] = rows
                self.assertEqual(self.call("list_queue", 1, "", "")["items"], [])
                with self.assertRaises(UnverifiedAccess):
                    self.call("open_pdf", self.certificate)

    def test_both_routes_reject_tamper_bad_url_or_native_denial(self):
        doc = self.add_file(1, certificate=self.certificate)
        for changes in ({"_pdf": self.pdf[:-1] + b"?"}, {"owner": "stranger@example.test"},
                        {"file_url": "/private/files/other.pdf"}, {"attached_to_field": "other"},
                        {"is_private": 0}):
            with self.subTest(changes=changes):
                self.files[doc["name"]] = Doc(doc, **changes)
                self.assertEqual(self.call("list_queue", 1, "", "")["items"], [])
                with self.assertRaises(UnverifiedAccess):
                    self.call("open_pdf", self.certificate)
        self.files[doc["name"]] = doc
        self.denied_reads.add(doc["name"])
        with self.assertRaises(UnverifiedAccess):
            self.call("open_pdf", self.certificate)
        self.gateway._fields_readable.return_value = False
        with self.assertRaises(UnverifiedAccess):
            self.call("list_queue", 1, "", "")

    def test_duplicate_url_and_ambiguous_verified_refs_never_open(self):
        one = self.add_file(1, certificate=self.certificate)
        alias = self.add_file(2, certificate=self.certificate, date="2026-12-22 14:05:00")
        with self.assertRaises(UnverifiedAccess):
            self.call("open_pdf", self.certificate)
        self.pdf_reads.clear()
        with self.assertRaises(UnverifiedAccess):
            self.call("list_queue", 1, "a", "2026-12-23")
        self.assertEqual(self.pdf_reads, [one["name"], alias["name"]])
        self.assertIn(["attached_to_name", "in", [self.certificate]], self.meta_filters[-1])
        alias["file_url"] = one["file_url"]
        self.assertEqual(self.call("list_queue", 1, "", "")["items"], [])
        with self.assertRaises(UnverifiedAccess):
            self.call("open_pdf", self.certificate)

    def test_invalid_query_date_page_and_actor_fail_closed(self):
        for args in ((False, "", ""), (0, "", ""), (1, "%a", ""), (1, "", "2026-02-30"),
                     (1, "", "20260203")):
            with self.subTest(args=args), self.assertRaises(UnverifiedAccess):
                self.call("list_queue", *args)
        with self.assertRaises(UnverifiedAccess) as error:
            self.call("open_pdf", self.certificate, actor=self.other)
        self.assertNotIn(self.certificate, str(error.exception))
        self.assertNotIn(self.other, str(error.exception))

    def assert_queue_error(self, name, operation, *args):
        with self.assertRaises(Exception) as caught:
            self.call(operation, *args)
        self.assertEqual(type(caught.exception).__name__, name)

    def test_sparse_and_deep_pages_exhaust_native_candidate_budget_without_partial_output(self):
        for index in range(1, 65):
            self.add_file(index, share=False)
        with patch.object(certificate_queue, "_MAX_CANDIDATES", 55, create=True):
            self.assert_queue_error("QueueSearchTooBroad", "list_queue", 1, "", "")
            self.assertEqual(self.pdf_reads, [])
            for index, name in enumerate(self.files, 1):
                self.shares[name] = [self.grant(name)]
            self.assert_queue_error("QueueSearchTooBroad", "list_queue", 4, "", "")
            self.assertLessEqual(len(self.pdf_reads), 55)

    def test_cross_date_probe_shares_candidate_and_byte_budgets(self):
        one = self.add_file(1, certificate=self.certificate)
        self.add_file(2, certificate=self.certificate, date="2026-12-22 14:05:00")
        with patch.object(certificate_queue, "_MAX_CANDIDATES", 1, create=True):
            self.assert_queue_error("QueueSearchTooBroad", "list_queue", 1, "", "2026-12-23")
            self.assertEqual(self.pdf_reads, [one["name"]])
        with patch.object(certificate_queue, "_MAX_PDF_BYTES", len(self.pdf), create=True):
            self.assert_queue_error("QueueSearchTooBroad", "list_queue", 1, "", "2026-12-23")

    def test_open_pdf_rejects_size_drift_and_exhaustion_before_content_read(self):
        doc = self.add_file(1, certificate=self.certificate)
        with patch.object(certificate_queue, "_MAX_PDF_BYTES", len(self.pdf) - 1, create=True):
            self.assert_queue_error("QueueSearchTooBroad", "open_pdf", self.certificate)
        doc["_pdf"] = self.pdf * 30
        with patch.object(Doc, "get_content", side_effect=AssertionError("unbounded content read")) as read:
            self.assert_queue_error("UnverifiedAccess", "open_pdf", self.certificate)
            read.assert_not_called()

    def test_invalid_signing_configuration_is_unavailable_not_empty_or_forbidden(self):
        self.add_file(1, certificate=self.certificate)
        for config in (None, {}, {"keys": self.key["keys"]},
                       {"active": "lost", "keys": self.key["keys"]},
                       {"active": "key1", "keys": {**self.key["keys"], "retained": "bad"}}):
            self.gateway.setting.return_value = config
            self.assert_queue_error("QueueUnavailable", "list_queue", 1, "", "")
            self.assert_queue_error("QueueUnavailable", "open_pdf", self.certificate)
        self.assertEqual(self.meta_batches, [])

    def test_retained_historical_key_opens_and_removal_yields_no_partial_queue(self):
        old = self.add_file(1, certificate=self.certificate)
        self.key = {"active": "current", "keys": {**self.key["keys"], "current": "ab" * 32}}
        current = self.add_file(2)
        self.gateway.setting.return_value = self.key
        self.assertEqual(self.call("open_pdf", self.certificate), (old["name"], self.pdf))
        self.assertEqual([row["certificate"] for row in self.call("list_queue", 1, "", "")["items"]],
                         [current["attached_to_name"], self.certificate])
        self.gateway.setting.return_value = {"active": "current", "keys": {"current": "ab" * 32}}
        self.assert_queue_error("QueueUnavailable", "list_queue", 1, "", "")
        self.assert_queue_error("QueueUnavailable", "open_pdf", self.certificate)
        self.assertEqual(self.call("open_pdf", current["attached_to_name"]), (current["name"], self.pdf))
        with self.assertRaises(Exception) as caught:
            self.call("open_pdf", self.certificate)
        self.assertNotIn("key1", str(caught.exception))

    def test_cross_date_ambiguity_probe_reports_removed_key_but_not_malformed_filename(self):
        old = self.add_file(1, certificate=self.certificate, date="2026-12-22 15:00:00")
        self.key = {"active": "current", "keys": {"current": "ab" * 32}}
        current = self.add_file(2, certificate=self.certificate)
        self.gateway.setting.return_value = self.key
        self.assert_queue_error("QueueUnavailable", "list_queue", 1, "", "2026-12-23")
        old["file_name"] = old["file_name"].replace(old["name"], "b" * 32)
        old["file_url"] = "/private/files/" + old["file_name"]
        self.assertEqual(self.call("list_queue", 1, "", "2026-12-23")["items"], [
            {"certificate": self.certificate, "releasedAt": "2026-12-23 14:05:00"},
        ])
        self.assertEqual(self.call("open_pdf", self.certificate), (current["name"], self.pdf))
