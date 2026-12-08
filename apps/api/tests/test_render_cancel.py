"""POST /render/{id}/cancel: a queued export is cancelled outright, a running
one is flagged for the worker to stop, a finished one is left alone, and a
stranger gets 404 (never 403)."""

from __future__ import annotations

from app.db import SessionLocal
from app.models import RenderJob, VideoProject
from tests.helpers import client, other_client


def _job(status: str) -> str:
    pid = client.post("/projects", json={"name": "cancel"}).json()["id"]
    db = SessionLocal()
    try:
        vp = VideoProject(project_id=pid, graph_version=1, edit_spec_json={})
        db.add(vp)
        db.commit()
        job = RenderJob(video_project_id=vp.id, status=status)
        db.add(job)
        db.commit()
        return job.id
    finally:
        db.close()


def test_cancel_by_status():
    for before, after in (("pending", "cancelled"), ("running", "cancelling"),
                          ("done", "done"), ("error", "error")):
        jid = _job(before)
        r = client.post(f"/render/{jid}/cancel")
        assert r.status_code == 200 and r.json()["status"] == after, (before, r.json())
        assert client.get(f"/render/{jid}").json()["status"] == after


def test_a_stranger_cannot_cancel():
    jid = _job("running")
    assert other_client.post(f"/render/{jid}/cancel").status_code == 404
    assert client.get(f"/render/{jid}").json()["status"] == "running"
