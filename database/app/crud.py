"""A small factory for the plain list/get/create/patch/delete endpoints."""

from collections.abc import Callable
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.orm import Session

from .db import get_db
from .schemas import partial


def crud_router(
    model: type,
    schema_in: type[BaseModel],
    schema_out: type[BaseModel],
    prefix: str,
    tag: str,
    filters: tuple[str, ...] = (),
    nested: dict[str, type] | None = None,
    delete: bool = True,
    id_type: type = int,
    prepare: Callable[[Session, Any], None] | None = None,
) -> APIRouter:
    """Build CRUD routes for `model`.

    filters: column names accepted as exact-match query parameters on the list endpoint.
    nested:  {field: child model} for list fields in schema_in created together with the parent.
    prepare: called with (db, body) before a create, e.g. to fill defaults; a ValueError is a 422.
    """
    router = APIRouter(prefix=prefix, tags=[tag])
    schema_patch = partial(schema_in, f"{schema_in.__name__}Patch")
    nested = nested or {}

    @router.get("", response_model=list[schema_out])
    def list_items(request: Request, db: Session = Depends(get_db),
                   limit: int = Query(100, le=1000), offset: int = 0):
        stmt = select(model)
        for name in filters:
            if (value := request.query_params.get(name)) is not None:
                column = getattr(model, name)
                stmt = stmt.where(column == _coerce(column, value))
        return db.scalars(stmt.order_by(model.id).limit(limit).offset(offset)).all()

    @router.get("/{item_id}", response_model=schema_out)
    def get_item(item_id: id_type, db: Session = Depends(get_db)):
        return get_or_404(db, model, item_id)

    @router.post("", response_model=schema_out, status_code=201)
    def create_item(body: schema_in, db: Session = Depends(get_db)):  # type: ignore[valid-type]
        if prepare is not None:
            try:
                prepare(db, body)
            except ValueError as e:
                raise HTTPException(422, str(e)) from None
        data = body.model_dump(exclude_unset=True, exclude=set(nested))
        obj = model(**data)
        for field, child in nested.items():
            setattr(obj, field, [child(**c.model_dump()) for c in getattr(body, field)])
        db.add(obj)
        db.commit()
        db.refresh(obj)
        return obj

    @router.patch("/{item_id}", response_model=schema_out)
    def update_item(item_id: id_type, body: schema_patch, db: Session = Depends(get_db)):  # type: ignore[valid-type]
        obj = get_or_404(db, model, item_id)
        for key, value in body.model_dump(exclude_unset=True).items():
            if key in nested:
                raise HTTPException(422, f"'{key}' cannot be patched; use its own endpoint")
            setattr(obj, key, value)
        db.commit()
        db.refresh(obj)
        return obj

    if delete:
        @router.delete("/{item_id}", status_code=204)
        def delete_item(item_id: id_type, db: Session = Depends(get_db)):
            db.delete(get_or_404(db, model, item_id))
            db.commit()

    return router


def _coerce(column, value: str):
    py = column.type.python_type
    if py is bool:
        if value.lower() not in ("true", "false", "1", "0"):
            raise HTTPException(422, f"{column.key} must be true or false")
        return value.lower() in ("true", "1")
    try:
        return py(value)
    except ValueError:
        raise HTTPException(422, f"invalid value for {column.key}: {value!r}") from None


def get_or_404(db: Session, model: type, item_id: Any):
    obj = db.get(model, item_id)
    if obj is None:
        raise HTTPException(404, f"{model.__name__} {item_id} not found")
    return obj
