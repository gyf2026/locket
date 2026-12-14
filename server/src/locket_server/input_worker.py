"""One reusable local processor per scheduler. The parent exclusively owns leases and SQLite."""
import asyncio
from dataclasses import asdict
from datetime import datetime
import json
import os
import sys
import time

from .inputs import ACTIVE, LEASE_SECONDS, Finding, Inputs, Processor, _read, get_processor, registered_processors


def run_job(job: dict, cache: dict[str, Processor] | None = None) -> dict:
    """Execute one job using only processors registered in ProcessorRegistry."""
    key = job["processor"]
    processor = cache.get(key) if cache is not None else None
    if processor is None:
        processor = get_processor(key)
        if processor is None or getattr(processor, "key", None) != key:
            raise ValueError(f"unregistered processor: {key}")
        if cache is not None:
            cache[key] = processor
    data, digest, _ = _read(job, job["relative"])
    if digest != job["digest"]:
        raise ValueError("digest mismatch")
    result = asdict(processor.describe(data))
    del data
    return {"result": result}


def serve():
    # Only registered trusted processors. Never import a module named by a queue entry.
    cache: dict[str, Processor] = {}
    for line in sys.stdin.buffer:
        try:
            response = run_job(json.loads(line), cache)
        except Exception as exc:
            response = {"error": type(exc).__name__}
        print(json.dumps(response, default=datetime.isoformat), flush=True)


async def database(fn, *args, **kwargs):
    # Drain in-flight writes before shutdown closes the connection.
    task = asyncio.create_task(asyncio.to_thread(fn, *args, **kwargs))
    try:
        return await asyncio.shield(task)
    except asyncio.CancelledError:
        await task
        raise


class InputWorker:
    def __init__(self, inputs: Inputs, *, timeout=90, processors: tuple[str, ...] | None = None):
        self.inputs = inputs
        self.timeout = min(timeout, LEASE_SECONDS - 5)
        self.processors = tuple(processors) if processors is not None else None
        self.child = None

    async def close(self):
        child, self.child = self.child, None
        if child is not None:
            if child.returncode is None:
                try:
                    child.kill()
                except ProcessLookupError:
                    pass
            await child.wait()

    async def _run(self, job):
        if self.child is None or self.child.returncode is not None:
            env = dict(os.environ, OMP_NUM_THREADS="1", OPENBLAS_NUM_THREADS="1", MKL_NUM_THREADS="1")
            self.child = await asyncio.create_subprocess_exec(
                sys.executable, "-m", __name__, stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.DEVNULL, env=env)
        self.child.stdin.write(json.dumps(job).encode() + b"\n")
        await self.child.stdin.drain()
        response = json.loads(await self.child.stdout.readline())
        if "error" in response:
            return None, response["error"]
        values = response["result"]
        if values["occurred_at"]:
            values["occurred_at"] = datetime.fromisoformat(values["occurred_at"])
        return Finding(**values), None

    def current(self, job):
        return self.inputs.enabled() and bool(self.inputs.store._query(
            "SELECT 1" + ACTIVE + " JOIN input_tasks t ON t.version=v.id"
            " WHERE t.id=? AND t.state='running' AND t.lease=? AND t.deadline>?",
            (job["job"], job["lease"], time.time())))

    async def process(self, busy=lambda: False):
        if busy():
            return False
        processors = self.processors if self.processors is not None else registered_processors()
        claim = asyncio.create_task(asyncio.to_thread(self.inputs.claim, processors))
        try:
            job = await asyncio.shield(claim)
        except asyncio.CancelledError:
            if job := await claim:
                await database(self.inputs.release, job)
            raise
        if not job:
            return False
        task = asyncio.create_task(self._run(job))
        try:
            async with asyncio.timeout(self.timeout):
                while not task.done():
                    if busy() or not await database(self.current, job):
                        await database(self.inputs.release, job)
                        return False
                    await asyncio.wait({task}, timeout=0.2)
                body, error = task.result()
        except asyncio.CancelledError:
            await database(self.inputs.release, job)
            raise
        except Exception as exc:
            await self.close()
            body, error = None, type(exc).__name__
        finally:
            if not task.done():
                task.cancel()
                await self.close()
            await asyncio.gather(task, return_exceptions=True)
        return await database(self.inputs.finish, job, body, error=error)


if __name__ == "__main__":
    serve()
