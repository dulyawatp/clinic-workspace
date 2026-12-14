import sys
import unittest
from datetime import datetime
from types import ModuleType, SimpleNamespace
from unittest.mock import patch

from clinic_ui.runtime import patient_duplicate_review as duplicate_review
from clinic_ui.runtime.patient_duplicate_review import (
    DuplicateReviewUnavailable,
    review_native_contacts,
)


class Query:
    def __init__(self, criteria):
        self.criteria = criteria
        self.where_calls = []

    def walk(self):
        if isinstance(self.criteria, Exception):
            raise self.criteria
        values = tuple(value for _field, _op, value in self.criteria)
        if self.where_calls:
            values += (self.where_calls[-1][3],)
        return "SELECT safe", values

    def where(self, expression):
        self.where_calls.append(expression)
        return self


class OwnerCast:
    def __init__(self, column, cast_type):
        self.column = column
        self.cast_type = cast_type

    def __eq__(self, value):
        return ("binary-equals", self.column, self.cast_type, value)


class Cursor:
    def __init__(self, rows=()):
        self.rows = rows
        self.executed = []
        self.closed = False

    def execute(self, sql, values):
        self.executed.append((sql, values))

    def fetchall(self):
        return self.rows

    def close(self):
        self.closed = True


class Meta:
    def get_field(self, field):
        return SimpleNamespace(fieldname=field, permlevel=getattr(self, "levels", {}).get(field, 0))

    def get_permlevel_access(self, ptype, user):
        return [0]

    def get_masked_fields(self):
        return []


class NativeReviewTests(unittest.TestCase):
    def setUp(self):
        self.cursor = Cursor()
        self.queries = []
        self.query_objects = []
        self.rows_by_field = {}
        self.permission_calls = []
        self.share_calls = []
        self.shares = []
        self.actor = "reception@example.test"
        self.frappe = SimpleNamespace(
            session=SimpleNamespace(user=self.actor),
            get_meta=lambda doctype: Meta(),
            permissions=SimpleNamespace(
                get_role_permissions=lambda meta, user, is_owner: {
                "read": True, "create": True,
                },
                get_user_permissions=lambda user: {},
                get_allowed_docs_for_doctype=lambda rules, doctype: [],
            ),
            get_hooks=lambda hook, default=None: {},
            db=SimpleNamespace(
                db_type="mariadb",
                exists=lambda *args: False,
                get_value=lambda *args, **kwargs: "0812345678",
                _conn=SimpleNamespace(cursor=lambda: self.cursor),
            ),
            conf=SimpleNamespace(db_type="mariadb"),
            share=SimpleNamespace(get_shared=self.get_shared),
            qb=SimpleNamespace(DocType=lambda doctype: SimpleNamespace(owner=f"{doctype}.owner")),
            has_permission=self.has_permission,
            get_list=self.get_list,
        )

    def has_permission(self, doctype, ptype, user, doc=None):
        self.permission_calls.append((doctype, ptype, user, doc))
        return True

    def get_list(self, doctype, *, filters, fields, limit, run, ignore_permissions=False, order_by=None):
        self.queries.append((doctype, filters, fields, limit, run, ignore_permissions, order_by))
        field = next(iter(filters))
        self.cursor.rows = self.rows_by_field.get(field, ())
        query = Query(((field, *filters[field]),))
        self.query_objects.append(query)
        return query

    def get_shared(self, doctype, user=None, rights=None, *, filters=None, limit=None):
        self.share_calls.append((doctype, user, rights, filters, limit))
        return self.shares

    def owner_cast_api(self):
        frappe_module = ModuleType("frappe")
        frappe_module.__path__ = []
        query_builder = ModuleType("frappe.query_builder")
        query_builder.__path__ = []
        functions = ModuleType("frappe.query_builder.functions")
        functions.Cast_ = OwnerCast
        return {
            "frappe": frappe_module,
            "frappe.query_builder": query_builder,
            "frappe.query_builder.functions": functions,
        }

    def review_owner_only(self, fields=None):
        self.set_owner_roles()
        modules = self.owner_cast_api()
        with patch.dict(sys.modules, modules):
            return review_native_contacts(
                self.frappe, fields or {"mobile": "0812345678"}, owner_only=True
            )

    def set_owner_roles(self):
        self.frappe.permissions.get_role_permissions = lambda meta, user, is_owner: {
            "read": 1,
            "create": 1,
            "select": 0,
            "has_if_owner_enabled": True,
            "if_owner": {"read": 0, "select": 0},
        }

    def rows(self, field, names):
        raw = "0812345678" if field == "mobile" else "person@example.test"
        return tuple((name, "Jane Doe", raw) for name in names)

    def test_ordinary_generation_scan_refuses_replacement_or_invalid_exact_read(self):
        creation = datetime(2026, 12, 4, 10, 11, 12, 123456)
        name = "PAT-1"
        self.rows_by_field["mobile"] = (self.rows("mobile", [name])[0] + (creation,),)
        fields = {"mobile": "0812345678"}

        def exact_lookup(doctype, filters, fieldname, *, as_dict, cache, order_by):
            self.assertEqual((doctype, filters, fieldname), ("Patient", {"name": name}, ["name", "creation"]))
            self.assertEqual((as_dict, cache, order_by), (True, False, None))
            self.assertEqual(self.permission_calls[-1], ("Patient", "read", self.actor, name))
            return exact

        self.frappe.db.get_value = exact_lookup
        exact = {"name": name, "creation": creation}
        matches = duplicate_review.review_native_contacts_with_generation(self.frappe, fields)
        self.assertEqual(matches, ({
            "patient_id": name, "patient_name": "J••• D•••",
            "contact": "••••5678", "reason": "mobile", "generation": creation,
        },))
        self.assertEqual(self.queries[0][2:5], (["name", "patient_name", "mobile", "creation"], 6, False))
        self.assertTrue(self.cursor.executed[0][0].startswith("SET STATEMENT max_statement_time=1 FOR "))
        for exact in (
            None,
            {"name": "pat-1", "creation": creation},
            {"name": name, "creation": creation.replace(microsecond=123457)},
            {"name": name, "creation": creation.isoformat()},
        ):
            with self.subTest(exact=exact), self.assertRaises(DuplicateReviewUnavailable):
                duplicate_review.review_native_contacts_with_generation(self.frappe, fields)

    def test_ordinary_generation_scan_refuses_two_arm_generation_disagreement(self):
        creation = datetime(2026, 12, 4, 10, 11, 12, 123456)
        replaced = creation.replace(microsecond=123457)
        fields = {"mobile": "0812345678", "email": "person@example.test"}
        for field, generation in zip(fields, (creation, replaced)):
            self.rows_by_field[field] = (self.rows(field, ["PAT-1"])[0] + (generation,),)
        exact_generations = iter((creation, replaced))
        self.frappe.db.get_value = lambda *args, **kwargs: {
            "name": "PAT-1", "creation": next(exact_generations),
        }
        with self.assertRaises(DuplicateReviewUnavailable):
            duplicate_review.review_native_contacts_with_generation(self.frappe, fields)

    def test_validates_session_and_read_policy_before_query(self):
        self.frappe.session.user = "Guest"
        with self.assertRaises(DuplicateReviewUnavailable):
            review_native_contacts(self.frappe, {"mobile": "0812345678", "email": ""})
        self.assertEqual(self.queries, [])

    def test_owner_only_binds_binary_owner_predicate_before_walk_and_limit(self):
        self.rows_by_field["mobile"] = (("PAT-1", "Jane Doe", "0812345678"),)
        result = self.review_owner_only()
        self.assertEqual(result[0]["patient_id"], "PAT-1")
        self.assertEqual(
            self.query_objects[0].where_calls,
            [("binary-equals", "Patient.owner", "BINARY", self.actor)],
        )
        self.assertEqual(self.cursor.executed[0][1][-1], self.actor)
        self.assertEqual(self.queries[0][3:], (6, False, False, "mobile asc"))
        self.assertEqual(self.share_calls, [("Patient", self.actor, ["read"], None, 1)])
        self.assertIn("max_statement_time=1", self.cursor.executed[0][0])
        self.assertNotIn("0812345678", self.cursor.executed[0][0])
        self.assertIn(("Patient", "read", self.actor, "PAT-1"), self.permission_calls)

    def test_owner_only_does_not_infer_scope_from_no_document_read(self):
        result = self.review_owner_only()
        self.assertEqual(result, ())
        self.assertFalse(any(call[1] == "read" and call[3] is None
                             for call in self.permission_calls))
        self.assertTrue(any(call[1] == "create" and call[3] is None
                            for call in self.permission_calls))

    def test_owner_only_rejects_wrong_owner_role_shapes_before_query(self):
        invalid_roles = (
            {"read": 0, "create": 1, "select": 0,
             "has_if_owner_enabled": True, "if_owner": {"read": 0, "select": 0}},
            {"read": 1, "create": 1, "select": 0,
             "has_if_owner_enabled": False, "if_owner": {"read": 0, "select": 0}},
            {"read": 1, "create": 1, "select": 0,
             "has_if_owner_enabled": True, "if_owner": {"read": 1, "select": 0}},
            {"read": 1, "create": 1, "select": 1,
             "has_if_owner_enabled": True, "if_owner": {"read": 0, "select": 0}},
            {"read": 1, "create": 1, "select": 0,
             "has_if_owner_enabled": True, "if_owner": {"read": 0, "select": 1}},
        )
        for roles in invalid_roles:
            with self.subTest(roles=roles):
                self.frappe.permissions.get_role_permissions = (
                    lambda meta, user, is_owner, roles=roles: roles
                )
                with patch.dict(sys.modules, self.owner_cast_api()):
                    with self.assertRaises(DuplicateReviewUnavailable):
                        review_native_contacts(
                            self.frappe, {"mobile": "0812345678"}, owner_only=True
                        )
                self.assertEqual(self.queries, [])

    def test_owner_only_accepts_native_no_owner_select_entry(self):
        self.frappe.permissions.get_role_permissions = lambda meta, user, is_owner: {
            "read": 1,
            "create": 1,
            "select": 0,
            "has_if_owner_enabled": True,
            "if_owner": {"read": 0},
        }
        modules = self.owner_cast_api()
        with patch.dict(sys.modules, modules):
            result = review_native_contacts(
                self.frappe, {"mobile": "0812345678"}, owner_only=True
            )
        self.assertEqual(result, ())
        self.assertEqual(self.queries[0][3:], (6, False, False, "mobile asc"))

    def test_owner_only_rejects_malformed_user_permission_response(self):
        self.set_owner_roles()
        for response in (None, [], (), True, "not-a-mapping"):
            with self.subTest(response=response):
                self.frappe.permissions.get_user_permissions = lambda _user, response=response: response
                with patch.dict(sys.modules, self.owner_cast_api()):
                    with self.assertRaises(DuplicateReviewUnavailable):
                        review_native_contacts(
                            self.frappe, {"mobile": "0812345678"}, owner_only=True
                        )
                self.assertEqual(self.queries, [])

    def test_owner_only_rejects_any_user_permission_before_query(self):
        self.set_owner_roles()
        self.frappe.permissions.get_user_permissions = lambda _user: {
            "Territory": [{"doc": "restricted"}]
        }
        with patch.dict(sys.modules, self.owner_cast_api()):
            with self.assertRaises(DuplicateReviewUnavailable):
                review_native_contacts(
                    self.frappe, {"mobile": "0812345678"}, owner_only=True
                )
        self.assertEqual(self.queries, [])

    def test_owner_only_rejects_patient_read_shares_including_everyone(self):
        self.set_owner_roles()
        for share in ({"user": self.actor}, {"user": "everyone"}):
            with self.subTest(share=share):
                self.shares = [share]
                with patch.dict(sys.modules, self.owner_cast_api()):
                    with self.assertRaises(DuplicateReviewUnavailable):
                        review_native_contacts(
                            self.frappe, {"mobile": "0812345678"}, owner_only=True
                        )
                self.assertEqual(self.queries, [])

    def test_owner_only_rejects_create_denial_and_row_read_drift(self):
        self.set_owner_roles()
        self.frappe.has_permission = lambda doctype, ptype, user, doc=None: False
        with patch.dict(sys.modules, self.owner_cast_api()):
            with self.assertRaises(DuplicateReviewUnavailable):
                review_native_contacts(
                    self.frappe, {"mobile": "0812345678"}, owner_only=True
                )
        self.assertEqual(self.queries, [])

        self.rows_by_field["mobile"] = (("PAT-1", "Jane Doe", "0812345678"),)
        self.frappe.has_permission = lambda doctype, ptype, user, doc=None: doc is None
        with patch.dict(sys.modules, self.owner_cast_api()):
            with self.assertRaises(DuplicateReviewUnavailable):
                review_native_contacts(
                    self.frappe, {"mobile": "0812345678"}, owner_only=True
                )
        self.assertEqual(self.cursor.executed[-1][1][-1], self.actor)

    def test_owner_only_rejects_noncanonical_actor_before_query(self):
        self.frappe.session.user = "Reception@Example.test"
        with patch.dict(sys.modules, self.owner_cast_api()):
            with self.assertRaises(DuplicateReviewUnavailable):
                review_native_contacts(
                    self.frappe, {"mobile": "0812345678"}, owner_only=True
                )
        self.assertEqual(self.queries, [])

    def test_default_scope_remains_unmodified_and_fails_closed_for_owner_shape(self):
        self.frappe.permissions.get_role_permissions = lambda meta, user, is_owner: {
            "read": 1,
            "create": 1,
            "select": 0,
            "has_if_owner_enabled": True,
            "if_owner": {"read": 0, "select": 0},
        }
        with self.assertRaises(DuplicateReviewUnavailable):
            review_native_contacts(self.frappe, {"mobile": "0812345678"})
        self.assertEqual(self.queries, [])

    def test_rejects_permission_hooks_before_query(self):
        self.frappe.get_hooks = lambda hook, default=None: {"Patient": ["custom"]}
        with self.assertRaises(DuplicateReviewUnavailable):
            review_native_contacts(self.frappe, {"mobile": "0812345678"})
        self.assertEqual(self.queries, [])

    def test_native_read_without_create_never_queries_contacts(self):
        self.frappe.has_permission = lambda _doctype, ptype, user: ptype == "read"
        with self.assertRaises(DuplicateReviewUnavailable):
            review_native_contacts(self.frappe, {"mobile": "0812345678"})
        self.assertEqual(self.queries, [])
        self.assertEqual(self.cursor.executed, [])

    def test_patient_self_user_permission_never_reaches_unrestricted_profile_query(self):
        records = [{"doc": "SYNTHETIC-PATIENT", "applicable_for": "Patient"}]
        self.frappe.permissions.get_user_permissions = lambda _user: {"Patient": records}
        self.frappe.permissions.get_allowed_docs_for_doctype = (
            lambda rules, doctype: [rule["doc"] for rule in rules if rule["applicable_for"] == doctype]
        )
        with self.assertRaises(DuplicateReviewUnavailable):
            review_native_contacts(self.frappe, {"mobile": "0812345678"})
        self.assertEqual(self.queries, [])
        self.assertEqual(self.cursor.executed, [])
    def test_queries_mobile_and_email_as_independent_bounded_arms(self):
        review_native_contacts(
            self.frappe, {"mobile": "0812345678", "email": "patient@example.test"}
        )
        self.assertEqual(len(self.queries), 2)
        self.assertEqual(
            {tuple(query[2]) for query in self.queries},
            {("name", "patient_name", "mobile"), ("name", "patient_name", "email")},
        )
        self.assertTrue(all(query[0] == "Patient" and query[3:6] == (6, False, False)
                            for query in self.queries))
        sql, _values = self.cursor.executed[0]
        self.assertIn("max_statement_time=1", sql)
        self.assertNotIn("patient@example.test", sql)
        self.assertEqual(
            _values,
            (("0812345678", "081-234-5678", "081 234 5678", "(081) 234-5678"),),
        )

    def test_orders_each_arm_by_its_lookup_field_to_avoid_default_index_scan(self):
        review_native_contacts(
            self.frappe, {"mobile": "0812345678", "email": "patient@example.test"}
        )
        self.assertEqual(
            [query[6] for query in self.queries],
            ["mobile asc", "email asc"],
        )

    def test_blank_email_never_queries_email_arm(self):
        original_get_field = Meta.get_field

        def get_field(meta, field):
            if field == "email":
                raise AssertionError("blank email arm must not inspect email metadata")
            return original_get_field(meta, field)

        Meta.get_field = get_field
        self.addCleanup(setattr, Meta, "get_field", original_get_field)
        review_native_contacts(self.frappe, {"mobile": "0812345678", "email": " \t"})
        self.assertEqual(len(self.queries), 1)
        self.assertNotIn("email", self.queries[0][1])

    def test_non_mariadb_fails_closed(self):
        self.frappe.conf.db_type = "postgres"
        with self.assertRaises(DuplicateReviewUnavailable):
            review_native_contacts(self.frappe, {"mobile": "0812345678"})
        self.assertEqual(self.queries, [])

    def test_returns_masked_candidates_without_raw_contacts(self):
        self.rows_by_field["mobile"] = (("PAT-1", "Jane Doe", "0812345678"),)
        result = review_native_contacts(self.frappe, {"mobile": "0812345678"})
        self.assertEqual(result[0]["patient_id"], "PAT-1")
        self.assertEqual(result[0]["reason"], "mobile")
        self.assertNotIn("0812345678", repr(result))
        self.assertNotIn("Jane Doe", repr(result))

    def test_rejects_row_when_exact_native_read_check_fails(self):
        self.rows_by_field["mobile"] = (("PAT-1", "Jane Doe", "0812345678"),)
        self.frappe.has_permission = lambda doctype, ptype, user, doc=None: doc is None
        with self.assertRaises(DuplicateReviewUnavailable):
            review_native_contacts(self.frappe, {"mobile": "0812345678"})

    def test_uses_native_meta_permlevel_and_mask_apis_before_query(self):
        meta = Meta()
        meta.get_permlevel_access = lambda ptype, user: []
        meta.get_masked_fields = lambda: []
        self.frappe.get_meta = lambda doctype: meta
        with self.assertRaises(DuplicateReviewUnavailable):
            review_native_contacts(self.frappe, {"mobile": "0812345678"})
        self.assertEqual(self.queries, [])

    def test_rejects_masked_projection_before_query(self):
        meta = Meta()
        meta.get_masked_fields = lambda: [SimpleNamespace(fieldname="patient_name")]
        self.frappe.get_meta = lambda doctype: meta
        with self.assertRaises(DuplicateReviewUnavailable):
            review_native_contacts(self.frappe, {"mobile": "0812345678"})
        self.assertEqual(self.queries, [])

    def test_rejects_unreadable_mobile_permlevel_before_query(self):
        meta = Meta()
        meta.levels = {"mobile": 1}
        meta.get_permlevel_access = lambda ptype, user: [0]
        self.frappe.get_meta = lambda doctype: meta
        with self.assertRaises(DuplicateReviewUnavailable):
            review_native_contacts(self.frappe, {"mobile": "0812345678"})
        self.assertEqual(self.queries, [])

    def test_checks_row_permission_with_exact_actor_and_docname(self):
        self.rows_by_field["mobile"] = (("PAT-1", "Jane Doe", "0812345678"),)
        result = review_native_contacts(self.frappe, {"mobile": "0812345678"})
        self.assertEqual(result[0]["patient_id"], "PAT-1")
        self.assertIn(("Patient", "read", self.actor, "PAT-1"), self.permission_calls)

    def test_merges_both_arms_with_both_reason_and_mobile_evidence(self):
        self.rows_by_field.update(
            mobile=self.rows("mobile", ["PAT-1"]),
            email=self.rows("email", ["PAT-1"]),
        )
        result = review_native_contacts(
            self.frappe, {"mobile": "0812345678", "email": "person@example.test"}
        )
        self.assertEqual(len(result), 1)
        self.assertEqual(result[0]["reason"], "both")
        self.assertEqual(result[0]["contact"], "••••5678")

    def test_rejects_sixth_candidate_in_one_arm(self):
        self.rows_by_field["mobile"] = self.rows("mobile", [f"PAT-{i}" for i in range(6)])
        with self.assertRaises(DuplicateReviewUnavailable):
            review_native_contacts(self.frappe, {"mobile": "0812345678"})

    def test_rejects_malformed_native_docname(self):
        self.rows_by_field["mobile"] = ((" PAT-1 ", "Jane Doe", "0812345678"),)
        with self.assertRaises(DuplicateReviewUnavailable):
            review_native_contacts(self.frappe, {"mobile": "0812345678"})

    def test_rejects_malformed_query_row_shape(self):
        self.rows_by_field["mobile"] = (("PAT-1", "Jane Doe"),)
        with self.assertRaises(DuplicateReviewUnavailable):
            review_native_contacts(self.frappe, {"mobile": "0812345678"})

    def test_rejects_union_overflow_across_arms(self):
        self.rows_by_field.update(
            mobile=self.rows("mobile", [f"M-{i}" for i in range(3)]),
            email=self.rows("email", [f"E-{i}" for i in range(3)]),
        )
        with self.assertRaises(DuplicateReviewUnavailable):
            review_native_contacts(
                self.frappe, {"mobile": "0812345678", "email": "person@example.test"}
            )

    def test_cursor_failure_is_sanitized_and_cursor_closed(self):
        secret = "sensitive@example.test"
        self.cursor.execute = lambda *args: (_ for _ in ()).throw(RuntimeError(secret))
        with self.assertRaises(DuplicateReviewUnavailable) as raised:
            review_native_contacts(self.frappe, {"mobile": "0812345678", "email": secret})
        self.assertNotIn(secret, str(raised.exception))
        self.assertIsNone(raised.exception.__cause__)
        self.assertTrue(self.cursor.closed)

    def test_compile_failure_is_sanitized_without_query_execution(self):
        secret = "sensitive@example.test"
        self.frappe.get_list = lambda *args, **kwargs: Query(RuntimeError(secret))
        with self.assertRaises(DuplicateReviewUnavailable) as raised:
            review_native_contacts(self.frappe, {"mobile": "0812345678", "email": secret})
        self.assertNotIn(secret, str(raised.exception))
        self.assertEqual(self.cursor.executed, [])

    def test_discards_email_collation_false_positive_after_query(self):
        self.rows_by_field["email"] = (("PAT-1", "Jane Doe", "josé@example.test"),)
        result = review_native_contacts(
            self.frappe, {"mobile": "0812345678", "email": "jose@example.test"}
        )
        self.assertEqual(result, ())


if __name__ == "__main__":
    unittest.main()
