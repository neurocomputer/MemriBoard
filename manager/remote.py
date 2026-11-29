"""HTTP client for the board exchange server."""

import json
import time
from urllib.parse import urlsplit
from uuid import uuid4

import requests

DEFAULT_ADDRESS = "http://127.0.0.1:12345"
STATUS_READY = 0
STATUS_PROCESSING = 1
STATUS_SUCCESS = 2
STATUS_ERROR = 3
STATUS_FAILURE = 4


class RemoteOperationError(RuntimeError):
    def __init__(self, ticket, reason):
        self.ticket = ticket
        self.reason = reason
        descriptions = {
            "queue_timeout": "Истекло время ожидания: исполнитель не начал команду.",
            "execution_unknown": "Связь или время выполнения истекли. Исход команды неизвестен.",
            "submission_unknown": "Подтверждение отправки потеряно. Исход команды неизвестен.",
            "executor_error": "Исполнитель сообщил об ошибке команды.",
            "operation_missing": "Сервер не нашёл команду. Исход команды неизвестен.",
            "cancelled": "Команда отменена до начала выполнения.",
            "queue_full": "Очередь сервера заполнена.",
            "invalid_duration": "Некорректная длительность команды.",
            "invalid_timeout": "Таймаут выполнения выходит за допустимые границы команды.",
        }
        self.description = descriptions.get(reason, "Сбой обмена с удалённой платой.")
        super().__init__(f"{self.description} ({reason}, {ticket})")


def normalize_address(address):
    address = (address or "").strip().rstrip("/") or DEFAULT_ADDRESS
    if "://" in address:
        return address
    url = f"http://{address}"
    try:
        parts = urlsplit(url)
        if parts.hostname and parts.port is None and not parts.path:
            return f"{url}:12345"
    except ValueError:
        pass
    return url


class RemoteConnect:
    def __init__(self, timeout=3):
        self.uri = DEFAULT_ADDRESS
        self.timeout = timeout
        self.session_id = None
        self.connection_error = None
        self._secret_key = None
        self._legacy = False
        self._worker_id = uuid4().hex

    def _http_request(self, endpoint, method="POST", **body):
        return requests.request(
            method, f"{self.uri}/{endpoint}", json=body or None,
            timeout=self.timeout, allow_redirects=False,
        )

    def _request(self, endpoint, method="POST", **body):
        try:
            response = self._http_request(endpoint, method=method, **body)
            response.raise_for_status()
            data = response.json()
        except (requests.RequestException, ValueError, TypeError):
            return {}
        return data if isinstance(data, dict) else {}

    def ping(self, address=None):
        self.uri = normalize_address(address)
        return (
            self._request("ping").get("status") == STATUS_SUCCESS
            or self._request("ping", method="GET").get("status") == "ok"
        )

    def connect(self, address=None, secret_key=None, *, create=False, reuse_existing=False):
        self.uri = normalize_address(address)
        self.session_id = None
        self.connection_error = None
        self._secret_key = None
        self._legacy = False
        if secret_key is None and not create:
            self._legacy = self._request("ping", method="GET").get("status") == "ok"
            return self._legacy
        if not isinstance(secret_key, str) or not secret_key.strip():
            self.connection_error = "Введите ключ безопасности."
            return False
        endpoint = "start_session" if create else "join_session"
        credentials = {"secret_key": secret_key}
        if create:
            credentials["creation_id"] = uuid4().hex
        for _ in range(3):
            try:
                response = self._http_request(endpoint, **credentials)
            except (requests.exceptions.InvalidURL, requests.exceptions.InvalidSchema, ValueError):
                self.connection_error = "Некорректный адрес сервера."
                return False
            except requests.RequestException:
                continue
            if response.status_code == 200:
                break
            if 500 <= response.status_code < 600:
                continue
            self.connection_error = f"Сервер не поддерживает вход по ключу (HTTP {response.status_code})."
            return False
        else:
            self.connection_error = "Сервер не ответил на запрос входа. Проверьте адрес и доступность порта."
            return False
        try:
            data = response.json()
        except ValueError:
            data = None
        if not isinstance(data, dict):
            self.connection_error = "По указанному адресу сервер не поддерживает вход по ключу."
            return False
        session_id = data.get("session_id")
        if data.get("status") == STATUS_FAILURE:
            if create and reuse_existing:
                return self.connect(address, secret_key)
            self.connection_error = (
                "Сессия с таким ключом уже существует. Нажмите «Войти по ключу»."
                if create else "На этом сервере нет сессии с указанным ключом."
            )
            return False
        if data.get("status") != STATUS_SUCCESS or not isinstance(session_id, str):
            self.connection_error = "Сервер вернул несовместимый ответ при входе по ключу."
            return False
        self.session_id = session_id
        self._secret_key = secret_key
        return True

    def _exchange(self, endpoint, **body):
        if self.session_id is None:
            return {}
        return self._request(
            endpoint, session_id=self.session_id, secret_key=self._secret_key, **body
        )

    def send_task(self, task, *, ticket=None):
        return self._exchange("put_task", data=task, ticket=ticket).get("status") == STATUS_SUCCESS

    def check_data(self, mode="result"):
        endpoints = {"result": "check_results_storage", "task": "check_tasks_storage"}
        endpoint = endpoints.get(mode)
        if endpoint is None:
            return False
        if self._legacy:
            return self._request(endpoint, method="GET").get("status") == "ok"
        return self._exchange(endpoint).get("status") == STATUS_SUCCESS

    def get_result(self, *, ticket=None):
        response = self._exchange("get_result", ticket=ticket)
        return response.get("status") == STATUS_SUCCESS, response.get("data", [])

    def receive_task(self):
        if self._legacy:
            task = self._request("get_task", method="GET").get("data")
            return task is not None, task, None
        response = self._exchange("get_task")
        return (
            response.get("status") == STATUS_SUCCESS,
            response.get("data", []),
            response.get("ticket"),
        )

    def get_task(self):
        ok, task, _ = self.receive_task()
        return ok, task

    def send_result(self, res, *, ticket=None):
        try:
            result = [value.tolist() if hasattr(value, "tolist") else value for value in res]
        except (TypeError, ValueError):
            return False
        if self._legacy:
            return self._request("put_result", result=result).get("status") == "saved"
        return self._exchange("put_result", data=result, ticket=ticket).get("status") == STATUS_SUCCESS


    def claim_task(self):
        if self._legacy:
            ok, task, ticket = self.receive_task()
            return ok, task, ticket, None
        # Recover a claim whose original response was lost using the same worker ID.
        response = self._exchange("claim_operation", worker=self._worker_id)
        if "claim" in response:
            return True, response["data"], response["ticket"], response["claim"]
        if response.get("busy") is False and response.get("legacy_pending"):
            ok, task, ticket = self.receive_task()
            return ok, task, ticket, None
        return False, None, None, None

    def confirm_task(self, ticket, claim):
        if claim is None:
            return True
        for _ in range(3):
            sent_at = time.monotonic()
            response = self._exchange("acknowledge_operation", ticket=ticket, claim=claim)
            if response:
                return (
                    response.get("operation_status") == STATUS_PROCESSING
                    and response["remaining"] > time.monotonic() - sent_at
                )
        return False

    def complete_task(self, result, *, ticket, claim, error=False):
        if claim is None:
            return self.send_result((0, 0) if error else result, ticket=ticket)
        try:
            result = None if error else [
                value.tolist() if hasattr(value, "tolist") else value for value in result
            ]
            if not error:
                if not result:
                    raise ValueError("empty board result")
                json.dumps(result, allow_nan=False)
        except (TypeError, ValueError):
            result = None
            error = True
        response = self._retry(
            "finish_operation", ticket=ticket, claim=claim, data=result,
            operation_status=STATUS_ERROR if error else STATUS_SUCCESS,
        )
        return response.get("status") == STATUS_SUCCESS if response else None

    def _retry(self, endpoint, **body):
        for _ in range(3):
            response = self._exchange(endpoint, **body)
            if response:
                return response
        return {}

    def execute(self, task, *, timeout=None, queue_timeout=None):
        try:
            return True, self.execute_checked(task, timeout=timeout, queue_timeout=queue_timeout)
        except RemoteOperationError:
            return False, []

    def execute_checked(self, task, *, timeout=None, queue_timeout=None):
        ticket = uuid4().hex
        options = {}
        if queue_timeout is not None:
            options["queue_timeout"] = queue_timeout
        if timeout is not None:
            options["execution_timeout"] = timeout
        response = self._retry("submit_operation", ticket=ticket, data=task, **options)
        # A missing response can mean the server has already accepted the command.
        if not response:
            raise RemoteOperationError(ticket, "submission_unknown")
        if response.get("status") != STATUS_SUCCESS:
            raise RemoteOperationError(ticket, response.get("reason", "exchange_failure"))
        execution_budget = response["execution_timeout"] if response["operation_status"] == STATUS_READY else 0
        deadline = time.monotonic() + response["remaining"] + execution_budget + self.timeout
        while True:
            if response.get("status") != STATUS_SUCCESS:
                raise RemoteOperationError(ticket, response.get("reason", "exchange_failure"))
            status = response.get("operation_status")
            if status == STATUS_SUCCESS:
                return response["data"]
            if status in (STATUS_ERROR, STATUS_FAILURE):
                raise RemoteOperationError(ticket, response.get("reason") or "exchange_failure")
            if status == STATUS_PROCESSING:
                deadline = min(deadline, time.monotonic() + response["remaining"] + self.timeout)
            if time.monotonic() >= deadline:
                raise RemoteOperationError(ticket, "execution_unknown")
            poll_interval = 0.1
            if status == STATUS_PROCESSING:
                remaining = response["remaining"]
                elapsed = response["execution_timeout"] - remaining
                if elapsed >= 2 and remaining > 10:
                    poll_interval = 1
            time.sleep(min(poll_interval, max(0, deadline - time.monotonic())))
            response = self._exchange("read_operation", ticket=ticket)
            while not response and time.monotonic() < deadline:
                time.sleep(min(0.5, max(0, deadline - time.monotonic())))
                response = self._exchange("read_operation", ticket=ticket)
            if not response:
                raise RemoteOperationError(ticket, "execution_unknown")
