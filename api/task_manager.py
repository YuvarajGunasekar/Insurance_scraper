"""Thread-safe, bounded in-memory task registry for background scraper jobs."""

from __future__ import annotations

import logging
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field, replace
from datetime import datetime, timezone
from enum import StrEnum
from threading import Lock
from typing import Callable
from uuid import UUID, uuid4

from config.settings import _get_int as _settings_int


class TaskStatus(StrEnum):
    PENDING = "pending"
    RUNNING = "running"
    COMPLETED = "completed"
    FAILED = "failed"


@dataclass(slots=True)
class ScrapeTask:
    task_id: UUID
    website_url: str
    scrape_type: str
    status: TaskStatus
    created_at: datetime
    updated_at: datetime
    result_summary: str | None = None
    error: str | None = None
    dedupe_token: str = field(default="", repr=False)


@dataclass(frozen=True, slots=True)
class TaskSubmission:
    task: ScrapeTask
    deduplicated: bool


def _int_env(name: str, default: int, *, min_value: int = 0) -> int:
    """Read an integer setting from the environment, using None for no minimum."""
    effective_min = min_value if min_value > 0 else None
    return _settings_int(name, default, min_value=effective_min)


class TaskManager:
    """Queue background scraper jobs through a bounded worker thread with history pruning."""

    def __init__(self, logger: logging.Logger) -> None:
        self._logger = logger
        self._cooldown_seconds = float(_int_env("SCRAPE_COOLDOWN_SECONDS", 5, min_value=0))
        self._max_history = _int_env("TASK_MAX_HISTORY", 500, min_value=10)
        self._retention_seconds = _int_env("TASK_RETENTION_SECONDS", 3600, min_value=60)
        self._max_text_length = _int_env("MAX_TASK_TEXT_LENGTH", 1000, min_value=100)
        self._executor = ThreadPoolExecutor(
            max_workers=1, thread_name_prefix="scrape-task"
        )
        self._lock = Lock()
        self._tasks: dict[UUID, ScrapeTask] = {}
        self._running_task_id: UUID | None = None
        self._last_completed_at: datetime | None = None
        self._last_completed_task_id: UUID | None = None

    def submit(
        self,
        website_url: str,
        scrape_type: str,
        work: Callable[[], str],
        *,
        dedupe_token: str,
    ) -> TaskSubmission:
        """Accept at most one scrape job at a time and honor cooldown/dedupe window."""
        with self._lock:
            now = datetime.now(timezone.utc)
            self._prune_locked(now)

            if self._running_task_id is not None:
                active = self._tasks.get(self._running_task_id)
                if active and active.status in {TaskStatus.PENDING, TaskStatus.RUNNING}:
                    self._logger.info(
                        "Scrape already active | task_id=%s | status=%s",
                        active.task_id,
                        active.status,
                    )
                    return TaskSubmission(replace(active), deduplicated=True)

            if (
                self._cooldown_seconds > 0
                and self._last_completed_at is not None
                and self._last_completed_task_id is not None
                and (now - self._last_completed_at).total_seconds() < self._cooldown_seconds
            ):
                completed = self._tasks.get(self._last_completed_task_id)
                if completed and (
                    not dedupe_token
                    or not completed.dedupe_token
                    or completed.dedupe_token == dedupe_token
                ):
                    return TaskSubmission(replace(completed), deduplicated=True)

            task = ScrapeTask(
                task_id=uuid4(),
                website_url=website_url,
                scrape_type=scrape_type,
                status=TaskStatus.PENDING,
                created_at=now,
                updated_at=now,
                dedupe_token=dedupe_token,
            )
            self._tasks[task.task_id] = task
            self._running_task_id = task.task_id
            self._executor.submit(self._execute, task.task_id, work)
            self._logger.info(
                "Scrape task accepted | task_id=%s | url=%s | type=%s",
                task.task_id,
                website_url,
                scrape_type,
            )
            return TaskSubmission(replace(task), deduplicated=False)

    def get(self, task_id: UUID) -> ScrapeTask | None:
        """Return a snapshot of a task, if it exists."""
        with self._lock:
            task = self._tasks.get(task_id)
            return replace(task) if task else None

    def shutdown(self) -> None:
        """Stop accepting jobs and cancel work that has not started."""
        self._executor.shutdown(wait=False, cancel_futures=True)

    def _prune_locked(self, now: datetime) -> None:
        terminal_statuses = {TaskStatus.COMPLETED, TaskStatus.FAILED}
        expired = [
            tid
            for tid, task in self._tasks.items()
            if task.status in terminal_statuses
            and tid != self._last_completed_task_id
            and (now - task.updated_at).total_seconds() > self._retention_seconds
        ]
        for tid in expired:
            del self._tasks[tid]

        if len(self._tasks) > self._max_history:
            removable = sorted(
                (
                    task
                    for tid, task in self._tasks.items()
                    if task.status in terminal_statuses and tid != self._last_completed_task_id
                ),
                key=lambda item: item.updated_at,
            )
            excess = len(self._tasks) - self._max_history
            for task in removable[:excess]:
                self._tasks.pop(task.task_id, None)

    def _execute(self, task_id: UUID, work: Callable[[], str]) -> None:
        """Run a task in the background thread and update its status."""
        with self._lock:
            task = self._tasks[task_id]
            task.status = TaskStatus.RUNNING
            task.updated_at = datetime.now(timezone.utc)
            self._running_task_id = task_id
            website_url = task.website_url

        self._logger.info(
            "Scrape task started | operation=scrape | task_id=%s | url=%s",
            task_id,
            website_url,
        )

        try:
            result_summary = work()
        except BaseException as exc:
            self._logger.exception(
                "Scrape task failed | operation=scrape | task_id=%s | error=%s",
                task_id,
                exc,
            )
            with self._lock:
                task = self._tasks[task_id]
                task.status = TaskStatus.FAILED
                task.error = str(exc)[: self._max_text_length]
                task.updated_at = datetime.now(timezone.utc)
                self._last_completed_task_id = task_id
                self._last_completed_at = task.updated_at
                self._running_task_id = None
            if isinstance(exc, (KeyboardInterrupt, SystemExit)):
                raise
        else:
            with self._lock:
                task = self._tasks[task_id]
                task.status = TaskStatus.COMPLETED
                task.result_summary = result_summary[: self._max_text_length]
                task.updated_at = datetime.now(timezone.utc)
                self._last_completed_task_id = task_id
                self._last_completed_at = task.updated_at
                self._running_task_id = None
            self._logger.info(
                "Scrape task completed | operation=scrape | task_id=%s | url=%s",
                task_id,
                website_url,
            )
