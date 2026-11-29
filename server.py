"""Server for exchanging board tasks and results."""

import json
import os
import sqlite3
from contextlib import closing
from pathlib import Path
from tempfile import gettempdir
from math import isfinite
from dataclasses import dataclass
from hashlib import sha256
from secrets import compare_digest
from threading import Lock
from time import monotonic, time
from uuid import uuid4

from flask import Flask, jsonify, request
from flask_cors import CORS

server = Flask(__name__)
CORS(server)

statuses = {"READY": 0, "PROCESSING": 1, "SUCCESS": 2, "ERROR": 3, "FAILURE": 4}
STATUS_READY = statuses["READY"]
STATUS_PROCESSING = statuses["PROCESSING"]
STATUS_SUCCESS = statuses["SUCCESS"]
STATUS_ERROR = statuses["ERROR"]
STATUS_FAILURE = statuses["FAILURE"]


class Session:
    def __init__(self, key_digest, creation_id=None):
        self.key_digest = key_digest
        self.creation_id = creation_id
        self.status = STATUS_READY
        self.tasks = []
        self.results = []
        self.operations = {}

    def compare_key(self, key):
        return compare_digest(self.key_digest, digest_key(key))


sessions = {}
session_ids = {}
lock = Lock()
storage = None


def digest_key(key):
    return sha256(key.encode("utf-8")).hexdigest()


def snapshot(session):
    return json.dumps({
        "key_digest": session.key_digest,
        "creation_id": session.creation_id,
        "status": session.status,
        "operations": {ticket: vars(operation) for ticket, operation in session.operations.items()},
    }, allow_nan=False)


def save_session(session_id, state):
    with storage:
        storage.execute(
            "INSERT INTO sessions (id, state, saved_at) VALUES (?, ?, ?) "
            "ON CONFLICT(id) DO UPDATE SET state=excluded.state, saved_at=excluded.saved_at",
            (session_id, state, time() - monotonic()),
        )


def restore_session(state, clock_shift=0, *, restarting=False):
    data = json.loads(state)
    session = Session(data["key_digest"], data["creation_id"])
    session.status = data["status"]
    now = monotonic()
    for ticket, fields in data["operations"].items():
        operation = Operation(**fields)
        operation.queue_deadline += clock_shift
        if operation.claim_deadline:
            operation.claim_deadline += clock_shift
        if operation.execution_deadline:
            operation.execution_deadline += clock_shift
        if operation.finished_at is not None:
            operation.finished_at += clock_shift
        if restarting and operation.status == STATUS_PROCESSING:
            operation.finish(STATUS_FAILURE, now, "execution_unknown")
        elif restarting and operation.status == STATUS_READY:
            operation.claim = operation.worker = None
        session.operations[ticket] = operation
    return session


def configure_storage(path):
    global storage
    connection = sqlite3.connect(path, timeout=5, check_same_thread=False)
    with connection:
        connection.execute(
            "CREATE TABLE IF NOT EXISTS sessions "
            "(id TEXT PRIMARY KEY, state TEXT NOT NULL, saved_at REAL NOT NULL)"
        )
    loaded = {
        session_id: restore_session(state, offset - (time() - monotonic()), restarting=True)
        for session_id, state, offset in connection.execute("SELECT id, state, saved_at FROM sessions")
    }
    if storage is not None:
        storage.close()
    storage = connection
    sessions.clear()
    sessions.update(loaded)
    session_ids.clear()
    session_ids.update((session.key_digest, session_id) for session_id, session in loaded.items())



def reply(status=STATUS_SUCCESS, **fields):
    return jsonify(status=status, **fields)


def json_object():
    data = request.get_json(silent=True)
    return data if isinstance(data, dict) else {}


def session_key(data):
    key = data.get("secret_key")
    if isinstance(key, str) and key.strip():
        try:
            key.encode("utf-8")
        except UnicodeEncodeError:
            return None
        return key
    return None


@server.get("/")
def home():
    return "Сервер готов к работе!"


@server.post("/ping")
def ping():
    return reply()


@server.post("/start_session")
@server.post("/join_session")
def open_session():
    data = json_object()
    key = session_key(data)
    if key is None:
        return reply(STATUS_FAILURE)
    key_digest = digest_key(key)
    with lock:
        session_id = session_ids.get(key_digest)
        if request.path == "/start_session":
            creation_id = data.get("creation_id")
            if creation_id is not None and not valid_identifier(creation_id):
                return reply(STATUS_FAILURE)
            if session_id is None:
                session_id = uuid4().hex
                session = Session(key_digest, creation_id)
                if storage is not None:
                    save_session(session_id, snapshot(session))
                sessions[session_id] = session
                session_ids[key_digest] = session_id
            elif creation_id is None or sessions[session_id].creation_id != creation_id:
                return reply(STATUS_FAILURE)
        elif session_id is None:
            return reply(STATUS_FAILURE)
        return reply(data=session_id, session_id=session_id)


def session_operation(operation):
    def handle():
        data = json_object()
        session_id = data.get("session_id")
        key = session_key(data)
        if not isinstance(session_id, str) or key is None:
            return reply(STATUS_FAILURE)
        with lock:
            session = sessions.get(session_id)
            if session is None or not session.compare_key(key):
                return reply(STATUS_FAILURE)
            if storage is None or operation.__name__ not in PERSISTED_OPERATIONS:
                return operation(session, data)
            if operation.__name__ == "claim_operation" and not any(
                item.status == STATUS_READY for item in session.operations.values()
            ):
                return reply(busy=any(
                    item.status == STATUS_PROCESSING or item.reason == "execution_unknown"
                    for item in session.operations.values()
                ), legacy_pending=bool(session.tasks))
            previous = snapshot(session)
            try:
                result = operation(session, data)
                current = snapshot(session)
                if current != previous:
                    save_session(session_id, current)
            except (sqlite3.Error, ValueError):
                restored = restore_session(previous)
                session.status = restored.status
                session.operations = restored.operations
                raise
            return result

    server.post(f"/{operation.__name__}", endpoint=operation.__name__)(handle)
    return handle


def put_item(storage, data):
    ticket = data.get("ticket")
    if "data" not in data or (ticket is not None and not isinstance(ticket, str)):
        return reply(STATUS_FAILURE)
    storage.append((ticket, data["data"]))
    return reply()


def get_item(storage, ticket=None):
    for index in range(len(storage) - 1, -1, -1):
        item_ticket, _ = storage[index]
        if ticket is None or item_ticket == ticket:
            item_ticket, value = storage.pop(index)
            return reply(data=value, ticket=item_ticket)
    return reply(STATUS_FAILURE)


@session_operation
def put_task(session, data):
    return put_item(session.tasks, data)


@session_operation
def check_tasks_storage(session, data):
    return reply(STATUS_SUCCESS if session.tasks else STATUS_FAILURE)


@session_operation
def get_task(session, data):
    return get_item(session.tasks)


@session_operation
def put_result(session, data):
    return put_item(session.results, data)


@session_operation
def check_results_storage(session, data):
    return reply(STATUS_SUCCESS if session.results else STATUS_FAILURE)


@session_operation
def get_result(session, data):
    return get_item(session.results, data.get("ticket"))


@session_operation
def clean_all(session, data):
    session.tasks.clear()
    session.results.clear()
    now = monotonic()
    for operation in session.operations.values():
        operation.refresh(now)
        if operation.status == STATUS_READY:
            operation.finish(STATUS_FAILURE, now, "cancelled")
    return reply()


@session_operation
def set_status(session, data):
    status = data.get("data")
    if type(status) is not int or status not in statuses.values():
        return reply(STATUS_FAILURE)
    session.status = status
    return reply()


@session_operation
def get_status(session, data):
    return reply(data=session.status)



MAX_QUEUE_TIMEOUT = 3600
MAX_PROCESSING_TIMEOUT = 86400
PROCESSING_MARGIN = 60
CLAIM_TIMEOUT = 12


def configured_timeout(name, default, ceiling):
    value = float(os.environ.get(name, default))
    if not 0 < value <= ceiling:
        raise ValueError(f"{name} must be greater than zero and at most {ceiling} seconds")
    return value


QUEUE_TIMEOUT = configured_timeout("MEMRIBOARD_QUEUE_TIMEOUT", 45, MAX_QUEUE_TIMEOUT)
PROCESSING_TIMEOUT = configured_timeout(
    "MEMRIBOARD_PROCESSING_TIMEOUT", 120, MAX_PROCESSING_TIMEOUT
)
RESULT_RETENTION = 600
MAX_ACTIVE_OPERATIONS = 1024
MAX_RETAINED_RESULTS = 4096
PERSISTED_OPERATIONS = {
    "submit_operation", "claim_operation", "acknowledge_operation",
    "finish_operation", "clean_all", "set_status",
}


@dataclass
class Operation:
    task: dict
    queue_deadline: float
    execution_timeout: float
    status: int = STATUS_READY
    claim: str | None = None
    worker: str | None = None
    claim_deadline: float = 0
    execution_deadline: float = 0
    finished_at: float | None = None
    reason: str | None = None
    result: list | None = None

    def finish(self, status, now, reason=None, result=None):
        self.status = status
        self.finished_at = now
        self.reason = reason
        self.result = result

    def refresh(self, now):
        if self.status == STATUS_READY:
            if now >= self.queue_deadline:
                self.finish(STATUS_FAILURE, now, "queue_timeout")
            elif self.claim is not None and now >= self.claim_deadline:
                self.claim = self.worker = None
        elif self.status == STATUS_PROCESSING and now >= self.execution_deadline:
            self.finish(STATUS_FAILURE, now, "execution_unknown")

    def response(self, now):
        deadline = self.execution_deadline if self.status == STATUS_PROCESSING else self.queue_deadline
        return reply(
            operation_status=self.status,
            remaining=max(0, deadline - now) if self.finished_at is None else 0,
            reason=self.reason, data=self.result, execution_timeout=self.execution_timeout,
        )


def prune_results(session, now):
    completed = []
    for ticket, operation in session.operations.items():
        if operation.finished_at is None or operation.reason == "execution_unknown":
            continue
        completed.append((operation.finished_at, ticket))
    excess = len(completed) - MAX_RETAINED_RESULTS
    if excess > 0:
        for _, ticket in sorted(completed)[:excess]:
            del session.operations[ticket]
    for finished_at, ticket in completed:
        if now - finished_at >= RESULT_RETENTION:
            session.operations.pop(ticket, None)


def refresh_operations(session, now):
    for operation in session.operations.values():
        operation.refresh(now)
    prune_results(session, now)


def valid_identifier(value):
    return isinstance(value, str) and 0 < len(value) <= 64


def valid_timeout(value, ceiling):
    return type(value) in (int, float) and 0 < value <= ceiling


def task_duration(task):
    duration = 0.0
    for field, units_per_second in (("t_ms", 1000), ("t_us", 1_000_000)):
        value = task.get(field, 0)
        if type(value) not in (int, float) or not 0 <= value <= MAX_PROCESSING_TIMEOUT * units_per_second:
            return None
        duration += value / units_per_second
    return duration if isfinite(duration) else None


@session_operation
def submit_operation(session, data):
    ticket = data.get("ticket")
    task = data.get("data")
    queue_timeout = data.get("queue_timeout", QUEUE_TIMEOUT)
    if not valid_identifier(ticket) or not isinstance(task, dict):
        return reply(STATUS_FAILURE, reason="invalid_task")
    duration = task_duration(task)
    if duration is None:
        return reply(STATUS_FAILURE, reason="invalid_duration")
    execution_timeout = data.get("execution_timeout")
    if execution_timeout is None:
        execution_timeout = max(PROCESSING_TIMEOUT, duration + PROCESSING_MARGIN)
    if (
        not valid_timeout(queue_timeout, MAX_QUEUE_TIMEOUT)
        or not valid_timeout(execution_timeout, MAX_PROCESSING_TIMEOUT)
        or execution_timeout <= duration
    ):
        return reply(STATUS_FAILURE, reason="invalid_timeout")
    now = monotonic()
    refresh_operations(session, now)
    operation = session.operations.get(ticket)
    if operation is not None:
        if operation.task != task:
            return reply(STATUS_FAILURE, reason="ticket_conflict")
        return operation.response(now)
    active = sum(
        operation.finished_at is None or operation.reason == "execution_unknown"
        for operation in session.operations.values()
    )
    if active >= MAX_ACTIVE_OPERATIONS:
        return reply(STATUS_FAILURE, reason="queue_full")
    operation = Operation(task, now + queue_timeout, execution_timeout)
    session.operations[ticket] = operation
    return operation.response(now)


@session_operation
def claim_operation(session, data):
    worker = data.get("worker")
    if not valid_identifier(worker):
        return reply(STATUS_FAILURE)
    now = monotonic()
    refresh_operations(session, now)
    for ticket, operation in session.operations.items():
        if operation.status == STATUS_PROCESSING or operation.reason == "execution_unknown":
            return reply(busy=True)
        if operation.status != STATUS_READY:
            continue
        if operation.claim is None:
            operation.claim = uuid4().hex
            operation.worker = worker
            operation.claim_deadline = min(now + CLAIM_TIMEOUT, operation.queue_deadline)
        if operation.worker == worker:
            return reply(ticket=ticket, claim=operation.claim, data=operation.task)
        return reply(busy=True)
    return reply(busy=False, legacy_pending=bool(session.tasks))


@session_operation
def acknowledge_operation(session, data):
    ticket = data.get("ticket")
    operation = session.operations.get(ticket) if valid_identifier(ticket) else None
    if operation is None:
        return reply(STATUS_FAILURE)
    now = monotonic()
    operation.refresh(now)
    if operation.claim is None or operation.claim != data.get("claim"):
        return reply(STATUS_FAILURE)
    if operation.status == STATUS_READY:
        operation.status = STATUS_PROCESSING
        operation.execution_deadline = now + operation.execution_timeout
    if operation.status != STATUS_PROCESSING:
        return reply(STATUS_FAILURE)
    return operation.response(now)


@session_operation
def finish_operation(session, data):
    ticket = data.get("ticket")
    operation = session.operations.get(ticket) if valid_identifier(ticket) else None
    if operation is None or operation.claim is None or operation.claim != data.get("claim"):
        return reply(STATUS_FAILURE)
    now = monotonic()
    operation.refresh(now)
    status = data.get("operation_status")
    result = data.get("data")
    if type(status) is not int or status not in (STATUS_SUCCESS, STATUS_ERROR):
        return reply(STATUS_FAILURE)
    if status == STATUS_SUCCESS and not isinstance(result, list):
        return reply(STATUS_FAILURE)
    reason = "executor_error" if status == STATUS_ERROR else None
    if operation.status == STATUS_PROCESSING or operation.reason == "execution_unknown":
        operation.finish(status, now, reason, result)
        prune_results(session, now)
    if operation.status == status and operation.result == result:
        return operation.response(now)
    return reply(STATUS_FAILURE)


@session_operation
def read_operation(session, data):
    ticket = data.get("ticket")
    now = monotonic()
    operation = session.operations.get(ticket) if valid_identifier(ticket) else None
    if operation is None:
        return reply(STATUS_FAILURE, reason="operation_missing")
    operation.refresh(now)
    return operation.response(now)


def serve():
    port = 12345
    lock_file = Path(gettempdir()) / f"memriboard-server-{port}.lock.sqlite3"
    with closing(sqlite3.connect(lock_file, timeout=0)) as instance_lock:
        try:
            instance_lock.execute("BEGIN IMMEDIATE")
        except sqlite3.OperationalError as error:
            if str(error) == 'database is locked':
                raise SystemExit(f"MemriBoard server is already running on port {port}.") from None
            raise
        default_db = Path(__file__).resolve().with_name(".memriboard-exchange.sqlite3")
        configure_storage(os.environ.get("MEMRIBOARD_EXCHANGE_DB") or default_db)
        try:
            server.run(
                host=os.environ.get("MEMRIBOARD_HOST", "0.0.0.0"),
                port=port,
                use_reloader=False,
            )
        finally:
            storage.close()


if __name__ == "__main__":
    serve()
elif os.environ.get("MEMRIBOARD_EXCHANGE_DB"):
    configure_storage(os.environ["MEMRIBOARD_EXCHANGE_DB"])
