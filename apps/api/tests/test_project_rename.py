"""Renaming a project: owners and collaborators can, strangers get 404, and the
name is locked so the pipeline's auto-title never overwrites it."""

from __future__ import annotations

from app.db import SessionLocal
from app.models import Project, VideoProject
from tests.helpers import client, other_client


def test_rename_sets_the_name_and_locks_it():
    pid = client.post("/projects", json={"name": "Screen Recording 2026-11-04"}).json()["id"]
    r = client.patch(f"/projects/{pid}", json={"name": "  Create an API key  "})
    assert r.status_code == 200 and r.json()["name"] == "Create an API key"
    assert client.get(f"/projects/{pid}").json()["name"] == "Create an API key"
    db = SessionLocal()
    try:
        assert db.get(Project, pid).name_locked == 1
    finally:
        db.close()


def test_rename_carries_into_the_video_title():
    pid = client.post("/projects", json={"name": "old"}).json()["id"]
    db = SessionLocal()
    try:
        db.add(VideoProject(project_id=pid, graph_version=1,
                            edit_spec_json={"title": "old", "segments": []}))
        db.commit()
    finally:
        db.close()
    assert client.patch(f"/projects/{pid}", json={"name": "New name"}).status_code == 200
    db = SessionLocal()
    try:
        vp = db.query(VideoProject).filter_by(project_id=pid).one()
        assert vp.edit_spec_json == {"title": "New name", "segments": []}
    finally:
        db.close()


def test_rename_rejects_blank_and_strangers():
    pid = client.post("/projects", json={"name": "mine"}).json()["id"]
    assert client.patch(f"/projects/{pid}", json={"name": "   "}).status_code == 422
    assert client.patch(f"/projects/{pid}", json={"name": ""}).status_code == 422
    assert other_client.patch(f"/projects/{pid}", json={"name": "taken"}).status_code == 404
    assert client.get(f"/projects/{pid}").json()["name"] == "mine"
