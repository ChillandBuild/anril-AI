""""Save now" skips the batching wait of new work, never the retry wait of work that already failed."""
from app.companion.release_b_engines.contract import Owner
from app.companion.release_b_engines.jobs import JobQueue


def test_save_now_waits_out_a_retry_but_not_a_batch(tmp_path):
    t = [1000.0]
    q = JobQueue(tmp_path / "jobs.sqlite3", clock=lambda: t[0])
    me = Owner("t", "a", "u", "c")
    q.enqueue("k1", me, "mem0_oss", {"x": 1}, not_before=t[0] + 600)        # batching wait
    assert [j.key for j in q.claim_batch("w", only=me)] == ["k1"]          # save now: goes at once
    q.retry_later([type("J", (), {"seq": 1, "attempts": 1})()], "w", "budget")  # failed: retry later
    assert q.claim_batch("w", only=me) == []                                # save now respects the wait
    t[0] += 10_000
    assert [j.key for j in q.claim_batch("w", only=me)] == ["k1"]
    q.close()


def test_save_now_and_new_messages_never_cut_a_retry_short(tmp_path):
    t = [1000.0]
    q = JobQueue(tmp_path / "jobs.sqlite3", clock=lambda: t[0])
    me = Owner("t", "a", "u", "c")
    q.enqueue("A", me, "mem0_oss", {"x": 1})
    [a] = q.claim_batch("w", only=me)
    q.retry_later([a], "w", "budget")                       # A now waits out a retry
    wait_until = q._conn.execute("SELECT not_before FROM rb_jobs WHERE key='A'").fetchone()[0]
    assert wait_until > t[0]
    q.enqueue("B", me, "mem0_oss", {"x": 2})                 # a new message arrives
    q.schedule_owner(me, at=t[0] + 1)                         # batching wants to run soon
    assert q._conn.execute("SELECT not_before FROM rb_jobs WHERE key='A'").fetchone()[0] == wait_until
    assert q.claim_batch("w", only=me) == []                  # save now waits too: never B before A
    t[0] = wait_until + 1
    assert [j.key for j in q.claim_batch("w", only=me)] == ["A", "B"]   # in order, once A's wait is over
    q.close()


def test_queue_keeps_conversation_and_engine_boundaries_in_fifo_order(tmp_path):
    queue = JobQueue(tmp_path / "jobs.sqlite3")
    first = Owner("t", "a", "u", "first")
    second = Owner("t", "a", "u", "second")
    queue.enqueue("1", first, "mem0_oss", {})
    queue.enqueue("2", second, "mem0_oss", {})
    queue.enqueue("3", first, "mem0_oss", {})
    queue.enqueue("4", first, "old_engine", {})
    for key in ("1", "2", "3", "4"):
        jobs = queue.claim_batch("worker")
        assert [job.key for job in jobs] == [key]
        assert queue.done(jobs, "worker")
    assert queue.claim_batch("worker") == []
    queue.close()


def test_expired_lease_cannot_start_a_write_under_a_reused_worker_name(tmp_path):
    now = [1000.0]
    queue = JobQueue(tmp_path / "jobs.sqlite3", clock=lambda: now[0])
    person = Owner("t", "a", "u", "c")
    queue.enqueue("message", person, "mem0_oss", {})
    [expired] = queue.claim_batch("worker", lease_seconds=1)
    now[0] += 2
    [replacement] = queue.claim_batch("worker")
    assert not queue.begin_write(expired, "worker")
    assert queue.begin_write(replacement, "worker")
    assert queue.turn_states("t", "a", ["message"]) == {"message": "writing"}
    queue.close()
