"""Shared brand packages: only an admin can share one; then every user can see and
apply it, but only its owner or an admin can change or delete it."""

from __future__ import annotations

from tests.helpers import client, make_client, other_client

admin_client = make_client("admin@example.com", name="Admin")


def _ids(c) -> set[str]:
    return {p["id"] for p in c.get("/packages").json()}


def test_only_an_admin_can_share_and_then_everyone_sees_it():
    pkg = admin_client.post("/packages", json={"name": "Company", "settings": {}}).json()
    assert pkg["shared"] is False and pkg["can_edit"] is True
    assert pkg["id"] not in _ids(client)
    assert client.get(f"/packages/{pkg['id']}").status_code == 404

    # a user can't share someone else's hidden package (404), nor their own (403)
    assert client.put(f"/packages/{pkg['id']}/share", json={"shared": True}).status_code == 404
    mine = client.post("/packages", json={"name": "Mine", "settings": {}}).json()
    assert client.put(f"/packages/{mine['id']}/share", json={"shared": True}).status_code == 403

    r = admin_client.put(f"/packages/{pkg['id']}/share", json={"shared": True})
    assert r.status_code == 200 and r.json()["shared"] is True
    assert pkg["id"] in _ids(client) and pkg["id"] in _ids(other_client)
    seen = client.get(f"/packages/{pkg['id']}").json()
    assert seen["shared"] is True and seen["can_edit"] is False

    # seen, not editable
    assert client.put(f"/packages/{pkg['id']}", json={"name": "Hijack", "settings": {}}).status_code == 404
    assert client.delete(f"/packages/{pkg['id']}").status_code == 404
    assert client.put(f"/packages/{pkg['id']}/share", json={"shared": False}).status_code == 403

    # unsharing hides it again; a user's own package is unaffected throughout
    admin_client.put(f"/packages/{pkg['id']}/share", json={"shared": False})
    assert pkg["id"] not in _ids(client)
    assert mine["id"] in _ids(client) and mine["id"] not in _ids(other_client)


def test_a_shared_packages_logo_can_be_used_in_any_users_video(monkeypatch):
    import app.routers.video as video_router
    from app.db import SessionLocal
    from app.models import VideoProject, WorkflowGraphRow

    monkeypatch.setattr(video_router, "enqueue_voice_track", lambda *a, **k: None)
    pid = client.post("/projects", json={"name": "shared brand"}).json()["id"]
    with SessionLocal() as db:
        db.add(WorkflowGraphRow(project_id=pid, version=1, graph_json={"version": 1, "title": "t", "steps": []}))
        db.add(VideoProject(project_id=pid, graph_version=1, edit_spec_json={"segments": []}))
        db.commit()
    pkg = admin_client.post("/packages", json={"name": "Brand", "settings": {}}).json()["id"]

    def patch():
        return client.patch(f"/projects/{pid}/video",
                            json={"edit_spec": {"segments": [], "brand": {"logo_key": f"packages/{pkg}/logo.png"}}})

    assert patch().status_code == 422  # not shared yet
    admin_client.put(f"/packages/{pkg}/share", json={"shared": True})
    assert patch().status_code == 200
