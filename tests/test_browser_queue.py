import threading
import time

import pytest

from app.acquire.gates import BrowserWorker


def _worker():
    w = BrowserWorker()
    w._context = lambda: None  # no real browser needed
    return w


def test_timeout_counts_from_start_not_queue():
    w = _worker()
    results, errors = [], []

    def task(ctx, i):
        time.sleep(0.5)
        return i

    def call(i):
        try:
            results.append(w.run(task, i, timeout=0.9))
        except Exception as ex:  # pragma: no cover - the bug this guards against
            errors.append(ex)

    ts = [threading.Thread(target=call, args=(i,)) for i in range(4)]
    for t in ts:
        t.start()
    for t in ts:
        t.join()
    assert not errors and sorted(results) == [0, 1, 2, 3]  # 4 x 0.5 s queued, each within 0.9 s of starting


def test_gave_up_task_is_not_run_later():
    w = _worker()
    ran = []

    def slow(ctx):
        time.sleep(0.6)

    def mark(ctx):
        ran.append(1)

    threading.Thread(target=w.run, args=(slow,)).start()
    time.sleep(0.05)
    with pytest.raises(TimeoutError):
        w.run(mark, queue_timeout=0.2)
    time.sleep(0.8)
    assert ran == []
