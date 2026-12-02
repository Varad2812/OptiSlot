"""Opt-in parity checks against the isolated cloud schema, using disposable projects."""
from __future__ import annotations

import hashlib
import os
import sqlite3
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from contextlib import nullcontext
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.service import DEMO_MDB, Service
from store.db import Store
from store.import_sqlite import import_database
from store.postgres import PostgresStore
from store.request_scope import PostgresRequestScope


@pytest.fixture
def cloud():
    url = os.environ.get("OPTISLOT_POSTGRES_TEST_URL")
    if not url:
        pytest.skip("Set OPTISLOT_POSTGRES_TEST_URL to run cloud storage parity checks")
    store = PostgresStore(url)
    pid = "verification-" + uuid.uuid4().hex
    assert store.get_project(pid) is None
    try:
        yield store, pid
    finally:
        # This UUID project was created by this test, never imported user data.
        store.delete_project(pid)


def test_store_parity_and_restart(cloud, tmp_path, monkeypatch):
    monkeypatch.setattr("app.service.now", lambda: "2026-12-02T00:00:00Z")
    remote, pid = cloud
    local = Store(tmp_path / "original.db")
    data = DEMO_MDB.read_bytes()
    try:
        for store in (local, remote):
            svc = Service(store)
            scope = store.atomic() if isinstance(store, PostgresStore) else nullcontext()
            with scope:
                svc.create_project(pid, "Storage parity", data, DEMO_MDB.name)
                store.put(pid, "mixed", {"unicode": "Δ ₹", "none": None, "list": [False, 0, ""]})
                store.append("decisions", pid, "same timestamp", {"n": 1})
                store.append("decisions", pid, "same timestamp", {"n": 2})
        with remote.atomic():
            service = Service(remote)
            cloud_result = service.result(service.get(pid))
            assert remote.get_file(pid, "mdb_a") == data
            assert remote.get(pid, "mixed") == local.get(pid, "mixed")
            assert remote.get(pid, "missing", {"fallback": True}) == {"fallback": True}
            assert remote.log("decisions", pid, -1) == local.log("decisions", pid, -1)
            assert remote.ruleset_versions(pid) == local.ruleset_versions(pid)
        service = Service(local)
        local_result = service.result(service.get(pid))
        assert cloud_result.certificate.output_sha256 == local_result.certificate.output_sha256
        assert cloud_result.certificate.mdb_sha256 == hashlib.sha256(data).hexdigest()
        # A fresh store and service simulate a backend restart with no process cache.
        restarted = PostgresStore(remote.url)
        with restarted.atomic():
            service = Service(restarted)
            result = service.result(service.get(pid))
            assert result.certificate.output_sha256 == local_result.certificate.output_sha256
            assert restarted.get_file(pid, "mdb_a") == data
    finally:
        local.conn.close()


def test_cache_refresh_concurrent_updates_and_rollback(cloud):
    store, pid = cloud
    with store.atomic():
        Service(store).create_project(pid, "Original name", DEMO_MDB.read_bytes(), DEMO_MDB.name)

    def application():
        service = Service(PostgresStore(store.url))
        app = FastAPI()
        app.add_middleware(PostgresRequestScope, get_service=lambda: service)

        @app.get("/api/name")
        def name():
            return {"name": service.get(pid).project.name}

        @app.post("/api/name")
        def change(payload: dict):
            project = service.store.get_project(pid)
            project["name"] = payload["name"]
            service.store.put_project(pid, project)
            if payload.get("fail"):
                raise RuntimeError("intentional verification failure")
            return {"name": project["name"]}

        @app.post("/api/counter")
        def increment():
            value = service.store.get(pid, "counter", 0)
            time.sleep(0.02)
            service.store.put(pid, "counter", value + 1)
            return {"value": value + 1}

        return app

    with TestClient(application(), raise_server_exceptions=False) as a, TestClient(application(), raise_server_exceptions=False) as b:
        assert a.get("/api/name").json() == {"name": "Original name"}
        assert b.post("/api/name", json={"name": "Updated by another instance"}).status_code == 200
        assert a.get("/api/name").json() == {"name": "Updated by another instance"}
        assert b.post("/api/name", json={"name": "Must roll back", "fail": True}).status_code == 500
        assert a.get("/api/name").json() == {"name": "Updated by another instance"}
        with ThreadPoolExecutor(max_workers=2) as pool:
            futures = [pool.submit(client.post, "/api/counter") for client in (a, b)]
            assert all(f.result().status_code == 200 for f in futures)
        assert store.get(pid, "counter") == 2


def test_existing_api_suite_with_cloud_storage(cloud, monkeypatch):
    import app.main as main
    from tests import test_api

    store, pid = cloud
    service = Service(store)
    with store.atomic():
        service.create_project(pid, "Demo — VIT Sample", DEMO_MDB.read_bytes(), DEMO_MDB.name)
    monkeypatch.setattr(main, "svc", service)

    class ProjectClient:
        def __init__(self, client):
            self.client = client

        def __getattr__(self, method):
            def request(path, **kwargs):
                path = path.replace("/api/projects/demo", f"/api/projects/{pid}")
                if path == "/api/verify-file":
                    kwargs["params"] = {**kwargs.get("params", {}), "project_id": pid}
                return getattr(self.client, method)(path, **kwargs)
            return request

    with TestClient(main.app) as client:
        wrapped = ProjectClient(client)
        for name, check in vars(test_api).items():
            if name.startswith("test_") and callable(check):
                check(wrapped)
                print(f"cloud compatibility: {name} passed", flush=True)


def test_import_refuses_existing_cloud_records(cloud, tmp_path):
    store, pid = cloud
    original = Store(tmp_path / "source.db")
    original.put_project(pid, {"name": "Keep original SQLite"})
    original.conn.close()
    before = store.list_projects()
    with pytest.raises(ValueError, match="not empty"):
        import_database(tmp_path / "source.db", store)
    assert store.list_projects() == before
    with sqlite3.connect((tmp_path / "source.db").as_uri() + "?mode=ro", uri=True) as connection:
        assert connection.execute("SELECT count(*) FROM projects").fetchone()[0] == 1
