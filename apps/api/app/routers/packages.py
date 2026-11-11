"""Brand Packages — reusable brand kits (intro/outro, logo, fonts, colours) that
skills can reference to brand generated output."""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from app.auth import CurrentUser
from app.db import get_session
from app.models import BrandPackage
from app.ownership import owned_row

router = APIRouter(prefix="/packages", tags=["packages"])


class PackageIn(BaseModel):
    name: str
    settings: dict = Field(default_factory=dict)


class PackageOut(BaseModel):
    id: str
    name: str
    settings: dict
    shared: bool = False
    can_edit: bool = True  # False for someone else's shared package: use it, don't change it


class ShareIn(BaseModel):
    shared: bool


def _can_edit(p: BrandPackage, user) -> bool:
    return p.user_id == user.id or bool(user.is_admin)


def _out(p: BrandPackage, user) -> PackageOut:
    return PackageOut(id=p.id, name=p.name, settings=p.settings_json or {},
                      shared=bool(p.shared), can_edit=_can_edit(p, user))


def visible_package(db: Session, user, package_id: str) -> BrandPackage:
    """A package the caller may see and apply: their own, a shared one, or any for
    an admin. Anything else is 404, like every row you can't see."""
    p = db.get(BrandPackage, package_id)
    if p is None or not (_can_edit(p, user) or p.shared):
        raise HTTPException(status_code=404, detail="package not found")
    return p


@router.get("", response_model=list[PackageOut])
def list_packages(
    user: CurrentUser,
    scope: str = Query(default="mine", pattern="^(mine|all)$"),
    db: Session = Depends(get_session),
) -> list[PackageOut]:
    q = select(BrandPackage).order_by(BrandPackage.created_at.desc())
    if not (scope == "all" and user.is_admin):
        q = q.where(or_(BrandPackage.user_id == user.id, BrandPackage.shared == 1))
    return [_out(p, user) for p in db.scalars(q)]


@router.get("/{package_id}", response_model=PackageOut)
def get_package(
    package_id: str, user: CurrentUser, db: Session = Depends(get_session)
) -> PackageOut:
    return _out(visible_package(db, user, package_id), user)


@router.put("/{package_id}/share", response_model=PackageOut)
def share_package(
    package_id: str, payload: ShareIn, user: CurrentUser, db: Session = Depends(get_session)
) -> PackageOut:
    """Show a package to every user, or stop. Admins only: otherwise anyone could
    put any logo in everyone's brand list."""
    p = visible_package(db, user, package_id)  # 404 first: never confirm a hidden id
    if not user.is_admin:
        raise HTTPException(status_code=403, detail="only an admin can share a package")
    p.shared = 1 if payload.shared else 0
    db.commit()
    db.refresh(p)
    return _out(p, user)


@router.post("", response_model=PackageOut)
def create_package(
    payload: PackageIn, user: CurrentUser, db: Session = Depends(get_session)
) -> PackageOut:
    p = BrandPackage(
        user_id=user.id,
        name=payload.name.strip() or "Untitled package",
        settings_json=payload.settings,
    )
    db.add(p)
    db.commit()
    db.refresh(p)
    return _out(p, user)


@router.put("/{package_id}", response_model=PackageOut)
def update_package(
    package_id: str, payload: PackageIn, user: CurrentUser, db: Session = Depends(get_session)
) -> PackageOut:
    p = owned_row(db, user, BrandPackage, package_id, "package")
    p.name = payload.name.strip() or p.name
    p.settings_json = payload.settings
    db.commit()
    db.refresh(p)
    return _out(p, user)


@router.delete("/{package_id}")
def delete_package(
    package_id: str, user: CurrentUser, db: Session = Depends(get_session)
) -> dict:
    db.delete(owned_row(db, user, BrandPackage, package_id, "package"))
    db.commit()
    return {"ok": True}
