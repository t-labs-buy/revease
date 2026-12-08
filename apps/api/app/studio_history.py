"""Which design the owner's last AI Video used, so the next one differs. Shared by
the API and the worker; kept out of studio.py, which does no I/O."""

from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import Project, StudioProject


def previous_design(db: Session, project: Project) -> str | None:
    plans = db.scalars(
        select(StudioProject.plan_json).join(Project, Project.id == StudioProject.project_id)
        .where(Project.user_id == project.user_id, Project.id != project.id)
        .order_by(StudioProject.updated_at.desc()).limit(10)
    )
    return next(((p.get("design") or "glass") for p in plans if p and p.get("scenes")), None)
