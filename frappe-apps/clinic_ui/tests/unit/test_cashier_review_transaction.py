from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock

from clinic_ui.runtime import cashier_review_transaction


CALLBACK_QUEUES = ("before_commit", "after_commit", "before_rollback", "after_rollback")


class CallbackQueue:
    def __init__(self, callbacks=()):
        self.callbacks = list(callbacks)

    def __len__(self):
        return len(self.callbacks)

    def __bool__(self):
        return True

    def add(self, callback):
        self.callbacks.append(callback)

    def cut(self, count):
        detached = self.callbacks[count:]
        del self.callbacks[count:]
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
        self.assertEqual(self.response_queue.callbacks, [self.response_callback])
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
        self.assertEqual(self.request.commit_after_response.callbacks, [self.response_callback])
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

    def test_rejects_rebound_database_and_disposes_only_review_database(self):
        replacement = Mock(_conn=Mock())
        with self.assertRaises(RuntimeError), self.review():
            self.local.db = replacement
        self.assert_fresh_disposed()
        self.assertEqual(replacement.mock_calls, [])
        self.assertEqual(replacement._conn.mock_calls, [])

    def test_rejects_raw_connection_swap_and_disposes_begun_connection(self):
        for replacement in (Mock(), self.original_conn, None):
            with self.subTest(replacement=replacement):
                self.fresh_conn = Mock()
                self.fresh._conn = None
                with self.assertRaises(RuntimeError), self.review():
                    self.assertIs(self.fresh._conn, self.fresh_conn)
                    self.fresh._conn = replacement
                self.fresh_conn.rollback.assert_called_once_with()
                self.fresh_conn.close.assert_called_once_with()
                self.fresh.close.assert_not_called()
                if replacement is not None:
                    self.assertEqual(replacement.mock_calls, [])

    def test_raw_swap_does_not_touch_newly_opened_original_connection(self):
        self.original._conn = self.original_conn = None
        with self.assertRaises(RuntimeError), self.review():
            self.original._conn = self.original_conn = Mock()
            self.fresh._conn = self.original_conn
        self.fresh_conn.rollback.assert_called_once_with()
        self.fresh_conn.close.assert_called_once_with()
        self.fresh.close.assert_not_called()

    def test_body_failure_after_connection_swap_still_disposes_begun_connection(self):
        with self.assertRaises(ValueError), self.review():
            self.fresh._conn = self.original_conn
            raise ValueError("review failed")
        self.fresh_conn.rollback.assert_called_once_with()
        self.fresh.close.assert_not_called()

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
                    queue.add(callback)
                callback.assert_not_called()
                self.assert_fresh_disposed()
                queue.cut(0)

    def test_rejects_and_detaches_only_added_response_callbacks(self):
        callback = Mock()
        with self.assertRaises(RuntimeError), self.review():
            self.response_queue.add(callback)
        callback.assert_not_called()
        self.assert_fresh_disposed()

    def test_rejects_and_detaches_added_callbacks_on_existing_deferred_commit_queue(self):
        existing = Mock()
        callback = Mock()
        queue = CallbackQueue([existing])
        self.request.commit_after_response = queue
        with self.assertRaises(RuntimeError), self.review():
            queue.add(callback)
        self.assertIs(self.request.commit_after_response, queue)
        self.assertEqual(queue.callbacks, [existing])
        existing.assert_not_called()
        callback.assert_not_called()
        self.assert_fresh_disposed()

    def test_rejects_new_deferred_commit_queue_and_removes_registration(self):
        callback = Mock()
        queue = CallbackQueue([callback])
        with self.assertRaises(RuntimeError), self.review():
            self.request.commit_after_response = queue
            self.response_queue.add(Mock())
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
            self.response_queue.add(callback)
            raise ValueError("review failed")
        self.assertFalse(hasattr(self.local, "_realtime_log"))
        self.assertFalse(hasattr(self.request, "commit_after_response"))
        self.assertEqual(len(queue), 0)
        callback.assert_not_called()
        self.assert_fresh_disposed()

    def test_rejects_empty_new_request_queues_and_realtime_log(self):
        for owner, name, replacement in (
            (self.request, "after_response", CallbackQueue()),
            (self.request, "commit_after_response", CallbackQueue()),
            (self.local, "_realtime_log", []),
        ):
            with self.subTest(name=name):
                if name == "after_response":
                    del owner.after_response
                with self.assertRaises(RuntimeError), self.review():
                    setattr(owner, name, replacement)
                self.assertFalse(hasattr(owner, name))

    def test_restores_replaced_queues_and_log_on_success_or_body_failure(self):
        existing_event = ("existing event", {}, "room")
        review_event = ("review event", {}, "room")
        for body_fails in (False, True):
            with self.subTest(body_fails=body_fails):
                commit = CallbackQueue([self.response_callback])
                log = [existing_event]
                self.request.commit_after_response = commit
                self.local._realtime_log = log
                review_callback = Mock()
                response_replacement = CallbackQueue([review_callback])
                commit_replacement = CallbackQueue([review_callback])
                replacement_log = [review_event]
                with self.assertRaises(ValueError if body_fails else RuntimeError), self.review():
                    self.response_queue.add(review_callback)
                    commit.add(review_callback)
                    log.append(review_event)
                    self.request.after_response = response_replacement
                    self.request.commit_after_response = commit_replacement
                    self.local._realtime_log = replacement_log
                    if body_fails:
                        raise ValueError("review failed")
                self.assertIs(self.request.after_response, self.response_queue)
                self.assertIs(self.request.commit_after_response, commit)
                self.assertIs(self.local._realtime_log, log)
                self.assertEqual(commit.callbacks, [self.response_callback])
                self.assertEqual(log, [existing_event])
                self.assertEqual(len(response_replacement), 0)
                self.assertEqual(len(commit_replacement), 0)
                review_callback.assert_not_called()

    def test_restores_prior_contents_when_original_queues_are_emptied(self):
        second_callback = Mock()
        commit = CallbackQueue([self.response_callback, second_callback])
        event = ("existing event", {}, "room")
        log = [event]
        self.request.commit_after_response = commit
        self.local._realtime_log = log
        with self.assertRaises(RuntimeError), self.review():
            self.response_queue.cut(0)
            commit.cut(0)
            log.clear()
        self.assertEqual(commit.callbacks, [self.response_callback, second_callback])
        second_callback.assert_not_called()
        self.assertEqual(log, [event])

    def test_replaced_request_queue_does_not_drain_original_database_callbacks(self):
        for name in CALLBACK_QUEUES:
            with self.subTest(name=name):
                callback = Mock()
                queue = CallbackQueue([callback])
                setattr(self.original, name, queue)
                with self.assertRaises(RuntimeError), self.review():
                    self.request.after_response = queue
                self.assertIs(self.request.after_response, self.response_queue)
                self.assertEqual(queue.callbacks, [callback])
                callback.assert_not_called()

    def test_restores_nested_realtime_payload_without_replacing_unchanged_event(self):
        for body_fails in (False, True):
            with self.subTest(body_fails=body_fails):
                changed = ("event", {"message": {"items": ["original"]}}, "room")
                unchanged = ("other event", {"data": []}, "room")
                log = [changed, unchanged]
                self.local._realtime_log = log
                with self.assertRaises(ValueError if body_fails else RuntimeError), self.review():
                    changed[1]["message"]["items"].append("review mutation")
                    if body_fails:
                        raise ValueError("review failed")
                self.assertIs(self.local._realtime_log, log)
                self.assertEqual(log[0], ("event", {"message": {"items": ["original"]}}, "room"))
                self.assertIs(log[1], unchanged)

    def test_rejects_rebound_request_and_restores_original_even_on_body_failure(self):
        for body_fails in (False, True):
            with self.subTest(body_fails=body_fails):
                with self.assertRaises(ValueError if body_fails else RuntimeError), self.review():
                    self.local.request = SimpleNamespace()
                    if body_fails:
                        raise ValueError("review failed")
                self.assertIs(self.local.request, self.request)

    def test_preserves_difference_between_absent_request_and_none(self):
        del self.local.request
        with self.assertRaises(RuntimeError), self.review():
            self.local.request = None
        self.assertFalse(hasattr(self.local, "request"))

        self.local.request = None
        with self.assertRaises(RuntimeError), self.review():
            del self.local.request
        self.assertIsNone(self.local.request)
