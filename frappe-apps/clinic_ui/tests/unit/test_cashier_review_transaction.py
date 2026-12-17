from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock

from clinic_ui.runtime import cashier_review_transaction


CALLBACK_QUEUES = ("before_commit", "after_commit", "before_rollback", "after_rollback")


class CallbackQueue(list):
    def __bool__(self):
        return True

    def cut(self, count):
        detached = self[count:]
        del self[count:]
        return detached


class InvoiceReviewTransactionTests(TestCase):
    def setUp(self):
        self.original_conn = Mock()
        self.original = Mock(_conn=self.original_conn, transaction_writes=7)
        self.fresh_conn = Mock()
        self.fresh = Mock(_conn=None, transaction_writes=0)
        for name in CALLBACK_QUEUES:
            setattr(self.fresh, name, CallbackQueue())
        self.fresh.begin.side_effect = self.open_fresh_connection
        self.response_callback = Mock()
        self.response_queue = CallbackQueue([self.response_callback])
        self.request = SimpleNamespace(after_response=self.response_queue)
        self.local = SimpleNamespace(db=self.original, request=self.request)
        self.frappe = SimpleNamespace(local=self.local, connect=Mock(side_effect=self.bind_fresh_db))
        self.cleanup = Mock()
        self.cleanup.attach_mock(self.fresh_conn.rollback, "rollback")
        self.cleanup.attach_mock(self.fresh.close, "close")
        self.addCleanup(self.assert_original_untouched)

    def bind_fresh_db(self, *, set_admin_as_user):
        self.local.db = self.fresh

    def open_fresh_connection(self, *, read_only):
        self.fresh._conn = self.fresh_conn

    def review(self):
        return cashier_review_transaction.invoice_review_transaction(self.frappe)

    def assert_original_untouched(self):
        self.assertIs(self.local.db, self.original)
        self.assertIs(self.original._conn, self.original_conn)
        self.assertEqual(self.original.transaction_writes, 7)
        self.assertEqual(self.original.mock_calls, [])
        if self.original_conn is not None:
            self.assertEqual(self.original_conn.mock_calls, [])
        self.assertEqual(self.response_queue, [self.response_callback])
        self.response_callback.assert_not_called()
        self.fresh.rollback.assert_not_called()
        self.fresh.commit.assert_not_called()

    def assert_fresh_disposed(self):
        self.assertEqual([entry[0] for entry in self.cleanup.mock_calls], ["rollback", "close"])

    def test_uses_read_only_fresh_db_and_disposes_it_after_success(self):
        self.request.commit_after_response = CallbackQueue([self.response_callback])
        existing_log = [("existing event", {}, "room")]
        self.local._realtime_log = existing_log
        with self.review() as value:
            self.assertIsNone(value)
            self.assertIs(self.local.db, self.fresh)
            self.frappe.connect.assert_called_once_with(set_admin_as_user=False)
            self.fresh.begin.assert_called_once_with(read_only=True)
            self.assertEqual(self.cleanup.mock_calls, [])
        self.assertEqual(self.request.commit_after_response, [self.response_callback])
        self.assertIs(self.local._realtime_log, existing_log)
        self.assertEqual(existing_log, [("existing event", {}, "room")])
        self.assert_fresh_disposed()

    def test_original_connection_may_be_lazy(self):
        self.original._conn = self.original_conn = None
        with self.review():
            self.assertIs(self.fresh._conn, self.fresh_conn)
        self.assert_fresh_disposed()

    def test_connect_failure_before_rebinding_does_not_begin_or_clean_up_original(self):
        self.frappe.connect.side_effect = OSError("connect failed")
        with self.assertRaises(OSError), self.review():
            self.fail("review ran after failed connect")
        self.fresh.begin.assert_not_called()
        self.assertEqual(self.cleanup.mock_calls, [])

    def test_connect_failure_after_rebinding_disposes_fresh_db(self):
        def fail_connect(**kwargs):
            self.bind_fresh_db(**kwargs)
            self.fresh._conn = self.fresh_conn
            raise OSError("connect failed")

        self.frappe.connect.side_effect = fail_connect
        with self.assertRaises(OSError), self.review():
            self.fail("review ran after failed connect")
        self.fresh.begin.assert_not_called()
        self.assert_fresh_disposed()

    def test_begin_failure_after_opening_connection_disposes_fresh_db(self):
        def fail_begin(**kwargs):
            self.open_fresh_connection(**kwargs)
            raise OSError("begin failed")

        self.fresh.begin.side_effect = fail_begin
        with self.assertRaises(OSError), self.review():
            self.fail("review ran after failed begin")
        self.assert_fresh_disposed()

    def test_begin_failure_without_raw_connection_still_closes_db(self):
        self.fresh.begin.side_effect = OSError("begin failed before connect")
        with self.assertRaises(OSError), self.review():
            self.fail("review ran after failed begin")
        self.fresh_conn.rollback.assert_not_called()
        self.fresh.close.assert_called_once_with()

    def test_rejects_same_database_or_raw_connection_without_using_original(self):
        for alias in ("database", "raw before begin", "raw after begin"):
            with self.subTest(alias=alias):
                self.fresh.begin.reset_mock()
                self.fresh.begin.side_effect = self.open_fresh_connection
                self.fresh._conn = None
                self.frappe.connect.side_effect = self.bind_fresh_db
                if alias == "database":
                    self.frappe.connect.side_effect = None
                elif alias == "raw before begin":
                    self.fresh._conn = self.original_conn
                else:
                    self.fresh.begin.side_effect = lambda **_: setattr(self.fresh, "_conn", self.original_conn)
                with self.assertRaises(RuntimeError), self.review():
                    self.fail("review ran with an aliased database or raw connection")
                if alias != "raw after begin":
                    self.fresh.begin.assert_not_called()
                self.assertEqual(self.cleanup.mock_calls, [])
                self.assert_original_untouched()

    def test_restores_original_even_if_rollback_or_close_raises(self):
        for cleanup_step in (self.fresh_conn.rollback, self.fresh.close):
            with self.subTest(cleanup_step=cleanup_step):
                self.cleanup.reset_mock()
                cleanup_step.side_effect = OSError("cleanup failed")
                with self.assertRaises(OSError), self.review():
                    pass
                self.assert_fresh_disposed()
                self.assert_original_untouched()
                cleanup_step.side_effect = None

    def test_rejects_recorded_write_before_returning_success(self):
        with self.assertRaises(RuntimeError), self.review():
            self.fresh.transaction_writes = 1
        self.assert_fresh_disposed()

    def test_rejects_each_pending_transaction_callback_without_running_it(self):
        for name in CALLBACK_QUEUES:
            with self.subTest(queue=name):
                self.cleanup.reset_mock()
                callback = Mock()
                queue = getattr(self.fresh, name)
                with self.assertRaises(RuntimeError), self.review():
                    queue.append(callback)
                callback.assert_not_called()
                self.assert_fresh_disposed()
                queue.clear()

    def test_rejects_and_detaches_only_added_response_callbacks(self):
        callback = Mock()
        with self.assertRaises(RuntimeError), self.review():
            self.response_queue.append(callback)
        callback.assert_not_called()
        self.assert_fresh_disposed()

    def test_rejects_and_detaches_added_callbacks_on_existing_deferred_commit_queue(self):
        existing = Mock()
        callback = Mock()
        queue = CallbackQueue([existing])
        self.request.commit_after_response = queue
        with self.assertRaises(RuntimeError), self.review():
            queue.append(callback)
        self.assertIs(self.request.commit_after_response, queue)
        self.assertEqual(queue, [existing])
        existing.assert_not_called()
        callback.assert_not_called()
        self.assert_fresh_disposed()

    def test_rejects_new_deferred_commit_queue_and_removes_registration(self):
        callback = Mock()
        queue = CallbackQueue([callback])
        with self.assertRaises(RuntimeError), self.review():
            self.request.commit_after_response = queue
            self.response_queue.append(Mock())
        self.assertFalse(hasattr(self.request, "commit_after_response"))
        self.assertEqual(len(queue), 0)
        callback.assert_not_called()
        self.assert_fresh_disposed()

    def test_rejects_and_truncates_added_realtime_events_on_existing_log(self):
        existing = ("existing event", {}, "room")
        log = [existing]
        self.local._realtime_log = log
        with self.assertRaises(RuntimeError), self.review():
            log.append(("review event", {}, "room"))
        self.assertIs(self.local._realtime_log, log)
        self.assertEqual(log, [existing])
        self.assert_fresh_disposed()

    def test_body_failure_discards_new_log_and_response_callback_without_running_it(self):
        callback = Mock()
        queue = CallbackQueue([callback])
        with self.assertRaises(ValueError), self.review():
            self.local._realtime_log = [("review event", {}, "room")]
            self.request.commit_after_response = queue
            self.response_queue.append(callback)
            raise ValueError("review failed")
        self.assertFalse(hasattr(self.local, "_realtime_log"))
        self.assertFalse(hasattr(self.request, "commit_after_response"))
        self.assertEqual(len(queue), 0)
        callback.assert_not_called()
        self.assert_fresh_disposed()
