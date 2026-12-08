"""Per-request `env` on POST /execute: validated, merged over stored vars, never logged.

Runs without Docker: the executor and env manager are replaced with fakes.
Run with: pytest --noconftest tests/test_request_env.py
"""
import sys
import types

# services.docker_client connects to Docker at import time; this test needs none.
_stub = types.ModuleType("services.docker_client")
_stub.docker_client = None
_stub.get_docker_client = lambda: None
sys.modules.setdefault("services.docker_client", _stub)

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import ValidationError

from models.schemas import CodeExecutionRequest


def test_schema_accepts_valid_env():
    r = CodeExecutionRequest(code="print(1)", env={"GITHUB_TOKEN": "x", "_A1": ""})
    assert r.env == {"GITHUB_TOKEN": "x", "_A1": ""}
    assert CodeExecutionRequest(code="print(1)").env is None


@pytest.mark.parametrize("name", ["1BAD", "A-B", "A B", "PATH", "LD_PRELOAD", "PYTHONPATH", "SUPAKILN_WORKER_TOKEN", "NODE_OPTIONS"])
def test_schema_rejects_bad_names(name):
    with pytest.raises(ValidationError):
        CodeExecutionRequest(code="print(1)", env={name: "x"})


def test_schema_rejects_oversize():
    with pytest.raises(ValidationError):
        CodeExecutionRequest(code="x", env={f"K{i}": "v" for i in range(101)})
    with pytest.raises(ValidationError):
        CodeExecutionRequest(code="x", env={"BIG": "v" * (256 * 1024 + 1)})


class FakeExecutor:
    def __init__(self):
        self.calls = []
        self.containers = {}
        self.web_service_containers = {}

    def execute_code(self, **kw):
        self.calls.append(kw)
        return {"success": True, "output": "ok", "error": None, "container_id": "c1"}


class FakeEnvManager:
    def get_all_variables(self, owner_user_id=None):
        return {"STORED": "s", "SHARED": "stored"}


class FakeDB:
    def __init__(self):
        self.added = []

    def add(self, obj):
        self.added.append(obj)

    def commit(self):
        pass


@pytest.fixture
def client(monkeypatch):
    from routers import execution
    from database import get_db
    from auth import current_user

    fake_exec = FakeExecutor()
    fake_db = FakeDB()
    monkeypatch.setattr(execution, "get_code_executor", lambda: fake_exec)
    monkeypatch.setattr(execution, "get_env_manager", lambda: FakeEnvManager())

    app = FastAPI()
    app.include_router(execution.router)
    app.dependency_overrides[get_db] = lambda: fake_db
    app.dependency_overrides[current_user] = lambda: type("U", (), {"id": 7, "is_admin": False})()
    return TestClient(app), fake_exec, fake_db


def test_execute_merges_request_env_over_stored(client):
    c, ex, db = client
    r = c.post("/execute", json={"code": "print(1)", "env": {"SHARED": "request", "TOKEN": "t0p-s3cret"}})
    assert r.status_code == 200, r.text
    assert ex.calls[-1]["env_vars"] == {"STORED": "s", "SHARED": "request", "TOKEN": "t0p-s3cret"}
    # The execution log never contains the per-request values.
    for row in db.added:
        for v in vars(row).values():
            assert "t0p-s3cret" not in str(v)


def test_execute_without_env_uses_stored_only(client):
    c, ex, _ = client
    assert c.post("/execute", json={"code": "print(1)"}).status_code == 200
    assert ex.calls[-1]["env_vars"] == {"STORED": "s", "SHARED": "stored"}


def test_execute_rejects_bad_env(client):
    c, ex, _ = client
    r = c.post("/execute", json={"code": "print(1)", "env": {"LD_PRELOAD": "/tmp/x.so"}})
    assert r.status_code == 422
    assert ex.calls == []
