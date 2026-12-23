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
from typing import Callable, Hashable, Iterator, Sequence, Tuple, TypeVar

from mergeset.validation import ended_by

Asked = TypeVar("Asked", bound=Hashable)
Answer = TypeVar("Answer")


def run_together(
    run: Callable[[Asked], Answer], asked: Sequence[Asked], *, at_once: int
) -> Iterator[Tuple[Asked, Answer]]:
    """``(question, run(question))`` for each of ``asked``, as they finish.

    At most ``at_once`` run at the same time. When one raises, or the caller is
    interrupted or stops reading, those not started never start, those running are ended,
    and the generator returns only when they have: nothing is left behind. A ``run`` that
    does not go through :func:`mergeset.validation.run_tree` cannot be ended, and is
    waited for.
    """
    stop = threading.Event()

    def one(question: Asked) -> Answer:
        with ended_by(stop):
            return run(question)

    pool = ThreadPoolExecutor(max_workers=at_once, thread_name_prefix="mergeset")
    try:
        questions = {pool.submit(one, question): question for question in asked}
        for finished in as_completed(questions):
            yield questions[finished], finished.result()
    except BaseException:
        stop.set()
        raise
    finally:
        pool.shutdown(wait=True, cancel_futures=True)


__all__ = ["run_together"]
