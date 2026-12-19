import re
import unittest
from unittest.mock import Mock

from clinic_ui.runtime import cashier_posting_guard as guard
from tests.unit import test_cashier_issue_admission as fixture
from tests.unit.test_cashier_posting_guard import row


class SavepointCursor:
    def __init__(self):
        self.markers = set()
        self.commands = []
        self.closed = False
        self.fail_arm = False
        self.close_error = None

    def execute(self, sql, params=()):
        assert not self.closed
        assert not params
        operation, marker = sql.rsplit(" ", 1)
        assert re.fullmatch(r"[a-zA-Z_][a-zA-Z_0-9]{0,63}", marker)
        self.commands.append(operation)
        if operation == "RELEASE SAVEPOINT":
            if marker not in self.markers:
                raise RuntimeError("missing savepoint")
            self.markers.remove(marker)
        else:
            assert operation == "SAVEPOINT"
            assert marker not in self.markers
            if self.fail_arm:
                raise RuntimeError("cannot arm savepoint")
            self.markers.add(marker)

    def close(self):
        self.closed = True
        if self.close_error is not None:
            raise self.close_error


class CashierIssueTransactionTests(unittest.TestCase):
    def setUp(self):
        self.cursor = SavepointCursor()
        self.connection = Mock()
        self.connection.cursor.return_value = self.cursor
        self.db = row(_conn=self.connection)
        self.frappe = row(local=row(db=self.db))

    def witness(self):
        from clinic_ui.runtime.cashier_issue_transaction import _issue_transaction

        return _issue_transaction(self.frappe)

    def tearDown(self):
        self.connection.commit.assert_not_called()
        self.connection.rollback.assert_not_called()

    def assert_inactive(self, verify):
        previous = self.cursor.commands[:]
        with self.assertRaises(guard.PostingDenied):
            verify()
        self.assertEqual(self.cursor.commands, previous)

    def test_probe_releases_existing_marker_then_rearms_and_returns_stable_opaque_token(self):
        with self.witness() as verify:
            marker, = self.cursor.markers
            token = verify()
            self.assertIs(type(token), object)
            self.assertIs(verify(), token)
            self.assertEqual(self.cursor.markers, {marker})
        self.assertFalse(self.cursor.markers)
        self.assertTrue(self.cursor.closed)
        self.assertEqual(self.cursor.commands, [
            "SAVEPOINT", "RELEASE SAVEPOINT", "SAVEPOINT",
            "RELEASE SAVEPOINT", "SAVEPOINT", "RELEASE SAVEPOINT",
        ])
        self.connection.cursor.assert_called_once_with()
        self.assert_inactive(verify)
        other = SavepointCursor()
        self.connection.cursor.return_value = other
        with self.witness() as verify:
            self.assertNotIn(marker, other.markers)
            self.assertIsNot(verify(), token)

    def test_db_or_connection_replacement_permanently_invalidates_without_sql(self):
        for target, attr in ((self.frappe.local, "db"), (self.db, "_conn")):
            with self.subTest(attribute=attr):
                with self.assertRaises(guard.PostingDenied), self.witness() as verify:
                    previous = self.cursor.commands[:]
                    original = getattr(target, attr)
                    replacement = row(_conn=self.connection) if attr == "db" else Mock()
                    setattr(target, attr, replacement)
                    try:
                        with self.assertRaises(guard.PostingDenied):
                            verify()
                    finally:
                        setattr(target, attr, original)
                    self.assertEqual(self.cursor.commands, previous)
                    self.assert_inactive(verify)
                self.assertTrue(self.cursor.closed)
                self.cursor = SavepointCursor()
                self.connection.cursor.return_value = self.cursor

    def test_setup_sql_failure_closes_cursor_without_yielding(self):
        self.cursor.fail_arm = True
        with self.assertRaises(guard.PostingDenied), self.witness():
            self.fail("failed setup yielded a probe")
        self.assertTrue(self.cursor.closed)
        self.assertEqual(self.cursor.commands, ["SAVEPOINT"])

    def test_rearm_failure_denies_and_never_retries(self):
        with self.assertRaises(guard.PostingDenied), self.witness() as verify:
            self.cursor.fail_arm = True
            with self.assertRaises(guard.PostingDenied):
                verify()
            self.cursor.fail_arm = False
            self.assert_inactive(verify)
        self.assertTrue(self.cursor.closed)
        self.assertFalse(self.cursor.markers)

    def test_terminal_release_denies_missing_marker_and_closes_cursor(self):
        with self.assertRaises(guard.PostingDenied), self.witness() as verify:
            verify()
            self.cursor.markers.clear()
        self.assertEqual(self.cursor.commands[-1], "RELEASE SAVEPOINT")
        self.assertTrue(self.cursor.closed)
        self.assert_inactive(verify)

    def test_exceptional_exit_closes_cursor_without_probing_or_masking_caller_error(self):
        original = ValueError("caller error")
        self.cursor.close_error = RuntimeError("close error")
        with self.assertRaises(ValueError) as caught, self.witness() as verify:
            raise original
        self.assertIs(caught.exception, original)
        self.assertEqual(self.cursor.commands, ["SAVEPOINT"])
        self.assertTrue(self.cursor.closed)
        self.assert_inactive(verify)

    def test_actual_admission_and_boundary_detect_change_before_and_after_each_write(self):
        for change_at, expected in (
            ("before insert", []),
            ("after insert", ["insert"]),
            ("before update", ["insert"]),
            ("after update", ["insert", "update"]),
            ("no change", ["insert", "update"]),
        ):
            with self.subTest(change_at=change_at):
                self.check_boundary_change(change_at, expected)

    def check_boundary_change(self, change_at, expected):
        case = fixture.CashierIssueAdmissionTests()
        self.addCleanup(case.doCleanups)
        case.setUp()
        self.cursor = SavepointCursor()
        case.connection.cursor.side_effect = [self.cursor, case.cursor]
        self.frappe = case.scope["gateway"].frappe
        self.frappe.local = row(db=self.frappe.db)
        self.frappe.db = row(_conn=case.connection)
        denied_writes = []

        def exercise():
            with self.witness() as verify:
                case.scope["transaction"] = verify()
                case.new_request()
                case.live_scope = lambda: dict(case.scope, transaction=verify())

                def change(timing):
                    if timing == change_at:
                        # Same db, connection and cursor; marker lost in server transaction.
                        self.cursor.markers.clear()

                def insert(doc):
                    case.insert(doc)
                    change("after insert")

                def update(doc):
                    case.calls.append("update")
                    change("after update")

                def write(operation, persist, writer):
                    change(f"before {operation}")
                    if change_at in (f"before {operation}", f"after {operation}"):
                        with self.assertRaises(guard.PostingDenied) as denied:
                            persist(writer)
                        self.assert_inactive(verify)
                        denied_writes.append(operation)
                        raise denied.exception
                    persist(writer)

                with case.posting(), case.admit() as doc:
                    bridge = case.bridge(doc)
                    write("insert", bridge.insert, insert)
                    doc.update(docstatus=1, _action="submit")
                    write("update", bridge.update, update)

        if change_at == "no change":
            exercise()
        else:
            with self.assertRaises(guard.PostingDenied):
                exercise()
            self.assertEqual(denied_writes, [change_at.split()[-1]])
        self.assertEqual([c for c in case.calls if c in ("insert", "update")], expected)
        self.assertTrue(self.cursor.closed)
        case.connection.commit.assert_not_called()
        case.connection.rollback.assert_not_called()
        case.doCleanups()
