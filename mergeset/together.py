"""Several checks at the same time, each in a working copy of its own.

A search waits for one check before it chooses the next. When the machine can run more
than one, the sets a search may need next are known (``culpa.ahead``), and
:func:`run_together` runs them side by side. The checks run in threads, since each one is
a program that this process only waits for.

An interrupt reaches the main thread only, so it is passed on: every check still running
is ended, with the programs it started, before the interrupt goes up
(:func:`mergeset.validation.ended_by`).

>>> dict(run_together(str.upper, ["a", "b", "c"], at_once=2)) == {"a": "A", "b": "B", "c": "C"}
True
"""

from __future__ import annotations

import threading
from concurrent.futures import ThreadPoolExecutor, as_completed
from contextvars import copy_context
from typing import Callable, Hashable, Iterator, List, Sequence, Tuple, TypeVar

from mergeset.validation import Stop, ended_by

Asked = TypeVar("Asked", bound=Hashable)
Answer = TypeVar("Answer")


def run_together(
    run: Callable[[Asked], Answer], asked: Sequence[Asked], *, at_once: int
) -> Iterator[Tuple[Asked, Answer]]:
    """``(question, run(question))`` for each of ``asked``, as they finish.

    At most ``at_once`` run at the same time. When one raises, or the caller is
    interrupted or stops reading, those not started never start, those running are ended,
    and the generator returns only when they have: nothing is left behind. One more
    interrupt while they are given time to end kills them. A ``run`` that starts its
    programs other than through :func:`mergeset.validation.run_tree` cannot be ended, and
    is waited for.
    """
    stop = Stop()
    why: List[BaseException] = []  # the first is why the others were ended
    running: List[Asked] = []
    changed = threading.Condition()

    def one(question: Asked) -> Answer:
        with changed:
            running.append(question)
        try:
            if stop.asked.is_set():
                raise KeyboardInterrupt
            try:
                with ended_by(stop):
                    return run(question)
            except BaseException as exc:
                why.append(exc)
                stop.asked.set()  # here, or this thread takes the next question first
                raise
        finally:
            with changed:
                running.remove(question)
                changed.notify_all()

    def wait_for_all() -> None:
        # Not for the threads: until Python 3.13 a join that is interrupted takes its
        # thread for ended. Nor for the futures: an interrupted `submit` loses its own.
        with changed:
            changed.wait_for(lambda: not running)

    pool = ThreadPoolExecutor(max_workers=at_once, thread_name_prefix="mergeset")
    try:
        # In the caller's context, whose own `ended_by` then ends these too.
        questions = {
            pool.submit(copy_context().run, one, question): question
            for question in asked
        }
        for finished in as_completed(questions):
            if finished.exception() is not None:
                raise why[0]
            yield questions[finished], finished.result()
    finally:
        try:
            stop.asked.set()  # whatever is taken from the queue from here on ends at once
            pool.shutdown(wait=False, cancel_futures=True)
            wait_for_all()
        except BaseException:
            stop.asked.set()
            stop.now.set()
            wait_for_all()
            raise


__all__ = ["run_together"]
