"""Fake pinned-Frappe proof for the unwired registration transaction helper.

The fake mirrors only Frappe v16.54 ``Database.commit``/``rollback`` ordering:
reset the opposite callback queues, run the pre-callback queue, issue the
physical statement, start a fresh transaction, then run the FIFO post-callback
queue. No live Frappe import, site, driver, network or database is used.
"""

import unittest
from collections import defaultdict, deque
from types import SimpleNamespace
from types import FunctionType, ModuleType
from unittest import mock

_REGISTRATION_CACHE_SEEN = []


class DriverError(Exception):
    """Test double for a driver failure whose text must never surface."""


class CallbackQueue:
    """Pinned ``CallbackManager``: FIFO deque, ``add``/``run``/``reset``, always truthy."""

    def __init__(self):
        self._functions = deque()

    def add(self, callback):
        self._functions.append(callback)

    def run(self):
        while self._functions:
            self._functions.popleft()()

    def reset(self):
        self._functions.clear()

    def __len__(self):
        return len(self._functions)

    def __bool__(self):
        return True


class FakeDatabase:
    """Pinned v16.54 transaction ordering with switchable failure points."""

    def __init__(self):
        self._conn = object()
        self._cursor = object()
        self._disable_transaction_control = 0
        self.before_commit = CallbackQueue()
        self.after_commit = CallbackQueue()
        self.before_rollback = CallbackQueue()
        self.after_rollback = CallbackQueue()
        self.events = []
        self.commits = 0
        self.rollbacks = 0
        self.transaction_writes = 0
        self.fail_commit = False
        self.fail_rollback = False
        self.fail_begin = False

    def commit(self):
        if self._disable_transaction_control:
            self.events.append("commit_suppressed")
            return
        self.before_rollback.reset()
        self.after_rollback.reset()
        self.before_commit.run()
        self.commits += 1
        self.transaction_writes = 0
        self.events.append("commit_sql")
        if self.fail_commit:
            raise DriverError("commit response lost")
        self.events.append("begin_sql")
        if self.fail_begin:
            raise DriverError("begin failed")
        self.after_commit.run()

    def rollback(self):
        if self._disable_transaction_control:
            self.events.append("rollback_suppressed")
            return
        self.before_commit.reset()
        self.after_commit.reset()
        self.before_rollback.run()
        self.rollbacks += 1
        self.transaction_writes = 0
        self.events.append("rollback_sql")
        if self.fail_rollback:
            raise DriverError("rollback response lost")
        self.events.append("begin_sql")
        if self.fail_begin:
            raise DriverError("begin failed")
        self.after_rollback.run()

    def savepoint(self, name):
        self.events.append("savepoint")
        raise AssertionError("savepoints are outside the helper contract")


class TransactionTestCase(unittest.TestCase):
    queue_names = ("before_commit", "after_commit", "before_rollback", "after_rollback")

    def setUp(self):
        from clinic_ui.runtime import patient_registration_transaction as transaction

        self.transaction = transaction
        self.db = FakeDatabase()

    def snapshot(self, db=None):
        db = self.db if db is None else db
        return tuple(tuple(getattr(db, name)._functions) for name in self.queue_names)

    def assert_untouched(self, db, snapshot, events=()):
        self.assertEqual(db.events, list(events))
        self.assertEqual(self.snapshot(db), snapshot)
        self.assertNotIn("savepoint", db.events)


class CommitTests(TransactionTestCase):
    def test_commit_is_true_only_after_physical_commit_and_its_own_marker(self):
        self.assertIs(self.transaction.commit_transaction(self.db, quiescent=True), True)
        self.assertEqual(self.db.events, ["commit_sql", "begin_sql"])
        self.assertEqual(self.db.commits, 1)
        self.assertEqual(self.db.rollbacks, 0)
        self.assertEqual(self.snapshot(), ((), (), (), ()))

    def test_commit_marker_runs_before_callbacks_armed_after_it(self):
        seen = []

        def registrar():
            self.db.after_commit.add(lambda: seen.append("after_marker"))

        self.db.after_commit.add(registrar)
        self.assertIs(self.transaction.commit_transaction(self.db), True)
        self.assertEqual(seen, ["after_marker"])
        self.assertEqual(self.db.commits, 1)

    def test_each_commit_uses_a_fresh_marker(self):
        self.assertIs(self.transaction.commit_transaction(self.db), True)
        self.assertIs(self.transaction.commit_transaction(self.db), True)
        self.assertEqual(self.db.commits, 2)
        self.assertEqual(self.snapshot(), ((), (), (), ()))

    def test_suppressed_transaction_control_is_false_without_physical_work(self):
        unrelated = lambda: None
        self.db.after_commit.add(unrelated)
        snapshot = self.snapshot()
        self.db._disable_transaction_control = 1

        self.assertIs(self.transaction.commit_transaction(self.db), False)

        self.assert_untouched(self.db, snapshot)
        self.assertEqual(self.db.commits, 0)
        self.assertEqual(self.db._disable_transaction_control, 1)

    def test_quiescent_commit_refuses_any_pending_native_callback(self):
        for name in self.queue_names:
            with self.subTest(queue=name):
                db = FakeDatabase()
                unrelated = lambda: None
                getattr(db, name).add(unrelated)
                snapshot = self.snapshot(db)

                self.assertIs(self.transaction.commit_transaction(db, quiescent=True), False)

                self.assert_untouched(db, snapshot)
                self.assertEqual(db.commits, 0)

    def test_write_commit_runs_queued_before_commit_callbacks(self):
        seen = []
        self.db.before_commit.add(lambda: seen.append("before"))

        self.assertIs(self.transaction.commit_transaction(self.db), True)

        self.assertEqual(seen, ["before"])
        self.assertEqual(self.db.events, ["commit_sql", "begin_sql"])

    def test_write_commit_allows_approved_existing_after_commit_side_effects(self):
        seen = []
        self.db.after_commit.add(lambda: seen.append("side_effect"))

        self.assertIs(self.transaction.commit_transaction(self.db), True)

        self.assertEqual(seen, ["side_effect"])
        self.assertEqual(self.db.events, ["commit_sql", "begin_sql"])

    def test_physical_commit_failure_is_false_without_retry_or_rollback(self):
        self.db.fail_commit = True

        self.assertIs(self.transaction.commit_transaction(self.db), False)

        self.assertEqual(self.db.events, ["commit_sql"])
        self.assertEqual(self.db.commits, 1)
        self.assertEqual(self.db.rollbacks, 0)
        self.assertEqual(self.snapshot(), ((), (), (), ()))

    def test_begin_failure_after_physical_commit_is_false(self):
        self.db.fail_begin = True

        self.assertIs(self.transaction.commit_transaction(self.db), False)

        self.assertEqual(self.db.events, ["commit_sql", "begin_sql"])
        self.assertEqual(self.db.commits, 1)
        self.assertEqual(self.snapshot(), ((), (), (), ()))

    def test_earlier_callback_failure_is_false_and_leaves_no_marker(self):
        def refuse():
            raise DriverError("private native failure")

        self.db.after_commit.add(refuse)

        self.assertIs(self.transaction.commit_transaction(self.db), False)

        self.assertEqual(self.db.events, ["commit_sql", "begin_sql"])
        self.assertEqual(self.db.commits, 1)
        self.assertEqual(self.snapshot(), ((), (), (), ()))

    def test_later_callback_failure_is_false_even_after_the_marker(self):
        seen = []

        def registrar():
            self.db.after_commit.add(lambda: seen.append("later"))
            self.db.after_commit.add(lambda: refuse())

        def refuse():
            raise DriverError("later failure")

        self.db.after_commit.add(registrar)

        self.assertIs(self.transaction.commit_transaction(self.db), False)

        self.assertEqual(seen, ["later"])
        self.assertEqual(self.db.events, ["commit_sql", "begin_sql"])
        self.assertEqual(self.db.commits, 1)

    def test_connection_swap_before_the_marker_is_false(self):
        for attribute in ("_conn", "_cursor"):
            with self.subTest(attribute=attribute):
                db = FakeDatabase()
                identity = getattr(db, attribute)

                def swap(database=db, name=attribute):
                    setattr(database, name, object())

                db.before_commit.add(swap)

                self.assertIs(self.transaction.commit_transaction(db), False)

                self.assertEqual(db.events, ["commit_sql", "begin_sql"])
                self.assertEqual(db.commits, 1)
                self.assertIsNot(getattr(db, attribute), identity)

    def test_connection_swap_after_the_marker_is_false(self):
        for attribute in ("_conn", "_cursor"):
            with self.subTest(attribute=attribute):
                db = FakeDatabase()
                identity = getattr(db, attribute)

                def registrar(database=db, name=attribute):
                    database.after_commit.add(
                        lambda: setattr(database, name, object())
                    )

                db.after_commit.add(registrar)

                self.assertIs(self.transaction.commit_transaction(db), False)

                self.assertEqual(db.events, ["commit_sql", "begin_sql"])
                self.assertEqual(db.commits, 1)
                self.assertIsNot(getattr(db, attribute), identity)

    def test_replaced_callback_manager_is_false(self):
        pending = self.db.after_commit._functions
        self.db.before_commit.add(lambda: setattr(self.db, "after_commit", CallbackQueue()))

        self.assertIs(self.transaction.commit_transaction(self.db), False)

        self.assertEqual(self.db.events, ["commit_sql", "begin_sql"])
        self.assertEqual(len(pending), 0)

    def test_callback_reset_before_the_marker_is_false(self):
        self.db.after_commit.add(self.db.after_commit.reset)

        self.assertIs(self.transaction.commit_transaction(self.db), False)

        self.assertEqual(self.db.events, ["commit_sql", "begin_sql"])
        self.assertEqual(self.snapshot(), ((), (), (), ()))

    def test_unsupported_database_surface_refuses_without_calling(self):
        def replace_queue(db):
            db.after_commit = type(
                "Queue", (), {"_functions": [], "add": lambda self, callback: None}
            )()

        def drop_queue(db):
            del db.before_commit

        def drop_connection(db):
            db._conn = None

        def drop_cursor(db):
            db._cursor = None

        def unlink_commit(db):
            db.commit = None

        for mutate in (
            replace_queue,
            drop_queue,
            drop_connection,
            drop_cursor,
            unlink_commit,
        ):
            with self.subTest(mutator=mutate.__name__):
                db = FakeDatabase()
                mutate(db)
                self.assertIs(self.transaction.commit_transaction(db), False)
                self.assertEqual(db.events, [])
                self.assertEqual(db.commits, 0)
        self.assertIs(self.transaction.commit_transaction(None), False)

    def test_commit_method_is_never_replaced(self):
        commit = self.db.commit

        self.assertIs(self.transaction.commit_transaction(self.db), True)

        self.assertEqual(self.db.commit, commit)
        self.assertNotIn("commit", self.db.__dict__)

    def test_failed_attempt_never_arms_a_later_commit(self):
        self.db.fail_commit = True
        self.assertIs(self.transaction.commit_transaction(self.db), False)
        self.db.fail_commit = False

        self.assertIs(self.transaction.commit_transaction(self.db), True)

        self.assertEqual(self.db.commits, 2)
        self.assertEqual(self.snapshot(), ((), (), (), ()))


class RollbackTests(TransactionTestCase):
    def test_rollback_is_true_only_after_physical_rollback_and_its_own_marker(self):
        self.assertIs(self.transaction.rollback_transaction(self.db), True)
        self.assertEqual(self.db.events, ["rollback_sql", "begin_sql"])
        self.assertEqual(self.db.rollbacks, 1)
        self.assertEqual(self.db.commits, 0)
        self.assertEqual(self.snapshot(), ((), (), (), ()))

    def test_rollback_runs_existing_native_rollback_callbacks_first(self):
        seen = []

        def native():
            seen.append("native")
            self.db.after_rollback.add(lambda: seen.append("after_marker"))

        self.db.after_rollback.add(native)

        self.assertIs(self.transaction.rollback_transaction(self.db), True)

        self.assertEqual(seen, ["native", "after_marker"])
        self.assertEqual(self.db.events, ["rollback_sql", "begin_sql"])

    def test_suppressed_rollback_is_false_without_physical_work(self):
        unrelated = lambda: None
        self.db.after_rollback.add(unrelated)
        snapshot = self.snapshot()
        self.db._disable_transaction_control = 1

        self.assertIs(self.transaction.rollback_transaction(self.db), False)

        self.assert_untouched(self.db, snapshot)
        self.assertEqual(self.db.rollbacks, 0)

    def test_physical_rollback_failure_is_false_without_retry_or_commit(self):
        self.db.fail_rollback = True

        self.assertIs(self.transaction.rollback_transaction(self.db), False)

        self.assertEqual(self.db.events, ["rollback_sql"])
        self.assertEqual(self.db.rollbacks, 1)
        self.assertEqual(self.db.commits, 0)
        self.assertEqual(self.snapshot(), ((), (), (), ()))

    def test_begin_failure_after_physical_rollback_is_false(self):
        self.db.fail_begin = True

        self.assertIs(self.transaction.rollback_transaction(self.db), False)

        self.assertEqual(self.db.events, ["rollback_sql", "begin_sql"])
        self.assertEqual(self.db.rollbacks, 1)
        self.assertEqual(self.snapshot(), ((), (), (), ()))

    def test_before_rollback_failure_is_false_and_leaves_no_marker(self):
        def refuse():
            raise DriverError("private rollback failure")

        self.db.before_rollback.add(refuse)

        self.assertIs(self.transaction.rollback_transaction(self.db), False)

        self.assertEqual(self.db.events, [])
        self.assertEqual(self.db.rollbacks, 0)
        self.assertEqual(self.snapshot(), ((), (), (), ()))

    def test_later_rollback_callback_failure_is_false_even_after_the_marker(self):
        seen = []

        def native():
            self.db.after_rollback.add(lambda: seen.append("later"))
            self.db.after_rollback.add(lambda: refuse())

        def refuse():
            raise DriverError("later rollback failure")

        self.db.after_rollback.add(native)

        self.assertIs(self.transaction.rollback_transaction(self.db), False)

        self.assertEqual(seen, ["later"])
        self.assertEqual(self.db.events, ["rollback_sql", "begin_sql"])
        self.assertEqual(self.db.rollbacks, 1)

    def test_rollback_refuses_open_work_left_by_a_callback(self):
        def write():
            self.db.transaction_writes = 1

        self.db.after_rollback.add(write)

        self.assertIs(self.transaction.rollback_transaction(self.db), False)

        self.assertEqual(self.db.events, ["rollback_sql", "begin_sql"])
        self.assertEqual(self.db.rollbacks, 1)

    def test_rollback_connection_swap_before_the_marker_is_false(self):
        for attribute in ("_conn", "_cursor"):
            with self.subTest(attribute=attribute):
                db = FakeDatabase()
                identity = getattr(db, attribute)

                def swap(database=db, name=attribute):
                    setattr(database, name, object())

                db.before_rollback.add(swap)

                self.assertIs(self.transaction.rollback_transaction(db), False)

                self.assertEqual(db.events, ["rollback_sql", "begin_sql"])
                self.assertEqual(db.rollbacks, 1)
                self.assertIsNot(getattr(db, attribute), identity)

    def test_unsupported_database_surface_refuses_without_calling(self):
        def replace_queue(db):
            db.after_rollback = type(
                "Queue", (), {"_functions": [], "add": lambda self, callback: None}
            )()

        def drop_queue(db):
            del db.before_rollback

        def drop_connection(db):
            db._conn = None

        def drop_cursor(db):
            db._cursor = None

        def unlink_rollback(db):
            db.rollback = None

        for mutate in (
            replace_queue,
            drop_queue,
            drop_connection,
            drop_cursor,
            unlink_rollback,
        ):
            with self.subTest(mutator=mutate.__name__):
                db = FakeDatabase()
                mutate(db)
                self.assertIs(self.transaction.rollback_transaction(db), False)
                self.assertEqual(db.events, [])
                self.assertEqual(db.rollbacks, 0)
        self.assertIs(self.transaction.rollback_transaction(None), False)

    def test_rollback_method_is_never_replaced(self):
        rollback = self.db.rollback

        self.assertIs(self.transaction.rollback_transaction(self.db), True)

        self.assertEqual(self.db.rollback, rollback)
        self.assertNotIn("rollback", self.db.__dict__)


class RegistrationWriteFenceTests(TransactionTestCase):
    def _cache_code_and_callback(self, doctype="Patient", name="PAT-1", seen=None):
        global _REGISTRATION_CACHE_SEEN
        _REGISTRATION_CACHE_SEEN = [] if seen is None else seen

        def factory(doctype, name):
            def clear_in_redis():
                _REGISTRATION_CACHE_SEEN.append((doctype, name))

            return clear_in_redis

        callback = factory(doctype, name)
        return callback.__code__, callback

    def _catalog(self, *, flush=None, clear=None, cache_code=None, cache_globals=None):
        flush = (lambda: None) if flush is None else flush
        clear = (lambda: None) if clear is None else clear
        if cache_code is None:
            cache_code, _callback = self._cache_code_and_callback()
        if cache_globals is None:
            cache_globals = globals()
        return {
            "cache_code": cache_code,
            "cache_globals": cache_globals,
            "flush": flush,
            "clear": clear,
        }

    def test_registration_final_commit_refuses_unreviewed_callbacks_without_running_them(self):
        for queue_name in ("before_commit", "after_commit", "before_rollback", "after_rollback"):
            with self.subTest(queue=queue_name):
                db = FakeDatabase()
                seen = []
                getattr(db, queue_name).add(lambda: seen.append("unsafe"))
                with unittest.mock.patch.object(
                    self.transaction, "_registration_callback_catalog", return_value=self._catalog()
                ):
                    self.assertIs(self.transaction.commit_registration_write(
                        SimpleNamespace(db=db, local=SimpleNamespace())
                    ), False)
                self.assertEqual(seen, [])
                self.assertEqual(db.commits, 0)

    def test_registration_final_commit_preserves_targeted_cache_and_strips_exact_realtime(self):
        db = FakeDatabase()
        seen = []
        cache_code, cache_callback = self._cache_code_and_callback(seen=seen)
        cache_flush = lambda: seen.append("broadcast")
        cache_clear = lambda: seen.append("clear-log")
        db.after_commit.add(cache_callback)
        db.after_commit.add(cache_flush)
        db.after_rollback.add(cache_clear)
        local = SimpleNamespace(_realtime_log=[["private-event", {"patient": "PAT-1"}, None]])
        with unittest.mock.patch.object(
            self.transaction,
            "_registration_callback_catalog",
            return_value=self._catalog(flush=cache_flush, clear=cache_clear, cache_code=cache_code),
        ):
            self.assertIs(self.transaction.commit_registration_write(SimpleNamespace(db=db, local=local)), True)
        self.assertEqual(seen, [("Patient", "PAT-1")])
        self.assertFalse(hasattr(local, "_realtime_log"))
        self.assertEqual(db.commits, 1)

    def test_registration_final_commit_rejects_callback_identity_spoof(self):
        db = FakeDatabase()
        seen = []
        cache_code, _allowed = self._cache_code_and_callback()
        spoof = lambda: seen.append("spoof")
        spoof.__module__ = "frappe.realtime"
        spoof.__name__ = "flush_realtime_log"
        db.after_commit.add(spoof)
        local = SimpleNamespace(_realtime_log=[])
        with unittest.mock.patch.object(
            self.transaction,
            "_registration_callback_catalog",
            return_value=self._catalog(cache_code=cache_code),
        ):
            self.assertIs(self.transaction.commit_registration_write(SimpleNamespace(db=db, local=local)), False)
        self.assertEqual(seen, [])
        self.assertEqual(db.commits, 0)

    def test_registration_final_commit_rejects_trusted_code_with_altered_globals(self):
        db = FakeDatabase()
        cache_code, trusted = self._cache_code_and_callback()
        forged = FunctionType(
            cache_code,
            {"_REGISTRATION_CACHE_SEEN": []},
            closure=trusted.__closure__,
        )
        db.after_commit.add(forged)
        with unittest.mock.patch.object(
            self.transaction,
            "_registration_callback_catalog",
            return_value=self._catalog(
                cache_code=cache_code,
                cache_globals=trusted.__globals__,
            ),
        ):
            self.assertIs(
                self.transaction.commit_registration_write(
                    SimpleNamespace(db=db, local=SimpleNamespace())
                ),
                False,
            )
        self.assertEqual(db.commits, 0)

    def test_registration_final_commit_rejects_ambiguous_realtime_log(self):
        db = FakeDatabase()
        seen = []
        with unittest.mock.patch.object(
            self.transaction,
            "_registration_callback_catalog",
            return_value=self._catalog(),
        ):
            self.assertIs(self.transaction.commit_registration_write(
                SimpleNamespace(db=db, local=SimpleNamespace(_realtime_log=object()))
            ), False)
        self.assertEqual(db.commits, 0)

    def _link_count_runtime(self, **local_attributes):
        cache = {}
        frappe = SimpleNamespace(
            db=self.db,
            local=SimpleNamespace(**local_attributes),
            cache=SimpleNamespace(get_value=cache.get, set_value=cache.__setitem__),
        )
        link_count = ModuleType("frappe.model.utils.link_count")
        link_count.__file__ = "/frappe/frappe/model/utils/link_count.py"
        link_count.frappe = frappe
        exec(compile(
            "def flush_local_link_count():\n"
            "    new_links = getattr(frappe.local, '_link_count', None)\n"
            "    if new_links:\n"
            "        counts = frappe.cache.get_value('_link_count') or {}\n"
            "        counts.update(new_links)\n"
            "        frappe.cache.set_value('_link_count', counts)\n"
            "        new_links.clear()\n",
            link_count.__file__,
            "exec",
        ), link_count.__dict__)
        self.enterContext(mock.patch.dict("sys.modules", {link_count.__name__: link_count}))
        self.enterContext(mock.patch.object(
            self.transaction, "_registration_callback_catalog", return_value=self._catalog()
        ))
        return frappe, link_count, cache

    def test_registration_commit_suppresses_native_link_count_cache_write(self):
        unrelated = object()
        frappe, link_count, cache = self._link_count_runtime(
            _link_count=defaultdict(int, {("Patient", "PAT-1"): 1}),
            unrelated=unrelated,
        )
        self.db.after_commit.add(link_count.flush_local_link_count)

        self.assertIs(self.transaction.commit_registration_write(frappe), True)
        self.assertEqual(self.db.commits, 1)
        self.assertEqual(cache, {})
        self.assertIs(frappe.local.unrelated, unrelated)

    def test_registration_commit_refuses_ambiguous_link_count_callbacks(self):
        for case in (
            "duplicate", "before_commit", "before_rollback", "after_rollback",
            "spoofed_identity", "spoofed_export", "malformed_export", "unknown",
        ):
            with self.subTest(case=case):
                self.db = FakeDatabase()
                self._assert_link_count_callback_veto(case)

    def _assert_link_count_callback_veto(self, case):
        frappe, link_count, cache = self._link_count_runtime(
            _link_count=defaultdict(int, {("Patient", "PAT-1"): 1})
        )
        native = link_count.flush_local_link_count
        after_commit = self.db.after_commit
        if case in ("before_commit", "before_rollback", "after_rollback"):
            getattr(self.db, case).add(native)
        elif case == "spoofed_identity":
            after_commit.add(FunctionType(native.__code__, native.__globals__))
        elif case == "spoofed_export":
            spoof = FunctionType(native.__code__, {"__name__": link_count.__name__})
            link_count.flush_local_link_count = spoof
            after_commit.add(spoof)
        elif case == "malformed_export":
            link_count.flush_local_link_count = None
            after_commit.add(None)
        else:
            after_commit.add(native)
            after_commit.add(native if case == "duplicate" else lambda: self.fail("unknown executed"))
        snapshot = self.snapshot()

        self.assertIs(self.transaction.commit_registration_write(frappe), False)
        self.assert_untouched(self.db, snapshot)
        self.assertEqual(cache, {})
        self.assertEqual(frappe.local._link_count, {("Patient", "PAT-1"): 1})

    def test_registration_commit_leaves_link_count_queued_on_invalid_realtime_log(self):
        malformed_log = object()
        frappe, link_count, cache = self._link_count_runtime(_realtime_log=malformed_log)
        self.db.after_commit.add(link_count.flush_local_link_count)
        snapshot = self.snapshot()

        self.assertIs(self.transaction.commit_registration_write(frappe), False)
        self.assert_untouched(self.db, snapshot)
        self.assertIs(frappe.local._realtime_log, malformed_log)
        self.assertEqual(cache, {})


if __name__ == "__main__":
    unittest.main()
