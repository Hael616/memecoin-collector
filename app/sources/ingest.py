"""Bounded signature ingestion queue with explicit backpressure."""

from __future__ import annotations

import asyncio
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass

from app.config import (
    FAILED_SIGNATURE_RETRY_SECONDS,
    INGEST_QUEUE_MAXSIZE,
    INGEST_WORKER_COUNT,
)
from app.observability import get_logger, increment, set_gauge, wallet_label
from app.sources.solana import rpc_cooldown_remaining

log = get_logger(__name__)


@dataclass(frozen=True)
class SignatureEvent:
    signature: str
    received_wall_time: float
    received_monotonic: float
    ingest_mode: str = "wss"
    wallet: str = ""


ProcessFn = Callable[[SignatureEvent], Awaitable[bool]]


class SignatureIngestQueue:
    """Bound between event sources and signature processing.

    Live WebSocket events and backfill both enqueue here. When the queue is
    full, new work is dropped and counted; the signature is left unseen so the
    backfill poller can recover it later. Workers process signatures without
    blocking the WebSocket reader or the observation checkpoints.
    """

    def __init__(
        self,
        process: ProcessFn,
        *,
        maxsize: int = INGEST_QUEUE_MAXSIZE,
        worker_count: int = INGEST_WORKER_COUNT,
    ):
        self.process = process
        self.maxsize = max(1, maxsize)
        self.worker_count = max(1, worker_count)
        self.queue: asyncio.Queue[SignatureEvent] = asyncio.Queue(self.maxsize)
        self.scheduled_signatures: set[str] = set()
        self.failed_signatures: dict[str, float] = {}
        self._workers: list[asyncio.Task] = []

    @property
    def depth(self) -> int:
        return self.queue.qsize()

    @property
    def running(self) -> bool:
        return bool(self._workers)

    def blocked(self, signature: str) -> bool:
        if signature in self.scheduled_signatures:
            return True
        return self.failed_signatures.get(signature, 0) > time.monotonic()

    def enqueue(self, event: SignatureEvent) -> bool:
        if event.signature in self.scheduled_signatures:
            increment("signature_queue_duplicate")
            return False
        if self.queue.full():
            increment("signature_queue_dropped", reason="full")
            set_gauge("signature_queue_depth", self.queue.qsize())
            log.warning(
                "signature_queue_dropped",
                signature=event.signature,
                wallet=wallet_label(event.wallet) if event.wallet else None,
                source=event.ingest_mode,
                reason="queue_full",
                depth=self.queue.qsize(),
                maxsize=self.maxsize,
            )
            return False
        self.scheduled_signatures.add(event.signature)
        self.queue.put_nowait(event)
        increment("signature_queue_enqueued", source=event.ingest_mode)
        set_gauge("signature_queue_depth", self.queue.qsize())
        return True

    async def _worker(self) -> None:
        while True:
            event = await self.queue.get()
            increment("signature_queue_dequeued")
            set_gauge("signature_queue_depth", self.queue.qsize())
            resolved = False
            try:
                resolved = await self.process(event)
            except asyncio.CancelledError:
                raise
            except Exception as error:
                increment("transaction_tasks_failed")
                log.error(
                    "transaction_task_failed",
                    signature=event.signature,
                    reason="task_error",
                    error=str(error),
                )
                resolved = False
            finally:
                self.queue.task_done()
                self._release(event.signature, resolved)

    def _release(self, signature: str, resolved: bool) -> None:
        self.scheduled_signatures.discard(signature)
        if resolved:
            self.failed_signatures.pop(signature, None)
            return
        retry_after = FAILED_SIGNATURE_RETRY_SECONDS
        cooldown = rpc_cooldown_remaining()
        if cooldown > 0:
            retry_after = cooldown + 1.0
        self.failed_signatures[signature] = time.monotonic() + retry_after

    async def start(self) -> None:
        if self._workers:
            return
        self._workers = [
            asyncio.create_task(
                self._worker(), name=f"signature-worker-{index}"
            )
            for index in range(self.worker_count)
        ]
        set_gauge("signature_queue_depth", self.queue.qsize())

    async def stop(self) -> None:
        for worker in self._workers:
            worker.cancel()
        if self._workers:
            await asyncio.gather(*self._workers, return_exceptions=True)
        self._workers = []
