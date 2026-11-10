"""POST /render/{id}/stop: who may stop a render, and what it does to each state."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

from sqlalchemy import update

from app.db import SessionLocal
from app.models import RenderJob, VideoProject
from tests.helpers import anon, client, other_client


def _job(status: str = "pending", **kw) -> str:
    pid = client.post("/projects", json={"name": "stop"}).json()["id"]
    with SessionLocal() as db:
        vp = VideoProject(project_id=pid, graph_version=1, edit_spec_json={})
        db.add(vp)
        db.commit()
        job = RenderJob(video_project_id=vp.id, status=status, **kw)
        db.add(job)
        db.commit()
        return job.id


def _row(job_id: str) -> RenderJob:
    with SessionLocal() as db:
        row = db.get(RenderJob, job_id)
        db.expunge(row)
        return row


def test_queued_job_stops_at_once():
    jid = _job("pending")
    r = client.post(f"/render/{jid}/stop")
    assert r.status_code == 200 and r.json()["status"] == "stopped"
    assert _row(jid).stop_requested == 1


def test_running_job_is_flagged_and_left_for_its_worker():
    jid = _job("running")
    assert client.post(f"/render/{jid}/stop").json()["status"] == "running"
    assert _row(jid).stop_requested == 1


def test_running_job_whose_worker_died_is_closed_here():
    jid = _job("running")
    old = datetime.now(timezone.utc) - timedelta(minutes=10)
    with SessionLocal() as db:
        db.execute(update(RenderJob).where(RenderJob.id == jid).values(updated_at=old))
        db.commit()
    assert client.post(f"/render/{jid}/stop").json()["status"] == "stopped"


def test_finished_job_is_returned_untouched():
    for status in ("done", "error", "stopped"):
        jid = _job(status)
        assert client.post(f"/render/{jid}/stop").json()["status"] == status
        assert not _row(jid).stop_requested


def test_stop_can_be_repeated():
    jid = _job("running")
    assert client.post(f"/render/{jid}/stop").status_code == 200
    assert client.post(f"/render/{jid}/stop").status_code == 200


def test_another_users_job_is_not_found_and_not_stopped():
    jid = _job("running")
    assert other_client.post(f"/render/{jid}/stop").status_code == 404
    assert not _row(jid).stop_requested


def test_anonymous_callers_are_refused():
    jid = _job("running")
    assert anon.post(f"/render/{jid}/stop").status_code == 401
    assert not _row(jid).stop_requested


def test_stopped_job_is_not_shown_as_activity():
    jid = _job("pending")
    client.post(f"/render/{jid}/stop")
    assert all(item["status"] != "stopped" for item in client.get("/activity").json())
