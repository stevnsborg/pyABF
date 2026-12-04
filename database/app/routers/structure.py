from fastapi import APIRouter, Depends
from sqlalchemy import select, text
from sqlalchemy.orm import Session

from .. import models as m
from .. import schemas as s
from ..crud import _get_or_404, crud_router
from ..db import get_db

associations = crud_router(m.Association, s.AssociationIn, s.AssociationOut, "/associations", "structure")
buildings = crud_router(m.Building, s.BuildingIn, s.BuildingOut, "/buildings", "structure",
                        filters=("association_id",))
unit_types = crud_router(m.UnitType, s.UnitTypeIn, s.UnitTypeOut, "/unit-types", "structure",
                         filters=("association_id", "category"))
units = crud_router(m.Unit, s.UnitIn, s.UnitOut, "/units", "structure",
                    filters=("association_id", "building_id", "unit_type_id", "active"))

# Per-unit read models that join several tables.
unit_views = APIRouter(prefix="/units", tags=["structure"])


@unit_views.get("/{unit_id}/owners", response_model=list[s.OwnershipOut])
def unit_owners(unit_id: int, current_only: bool = True, db: Session = Depends(get_db)):
    """Owners as pseudonymous party ids. Full history with current_only=false."""
    _get_or_404(db, m.Unit, unit_id)
    stmt = select(m.Ownership).where(m.Ownership.unit_id == unit_id)
    if current_only:
        stmt = stmt.where(text("valid_from <= current_date AND (valid_to IS NULL OR valid_to > current_date)"))
    return db.scalars(stmt.order_by(m.Ownership.valid_from)).all()


@unit_views.get("/{unit_id}/balance", response_model=s.UnitBalance)
def unit_balance(unit_id: int, db: Session = Depends(get_db)):
    _get_or_404(db, m.Unit, unit_id)
    row = db.execute(text("SELECT * FROM oa.v_unit_balance WHERE unit_id = :u"), {"u": unit_id}).one()
    return row._mapping


@unit_views.get("/{unit_id}/condition", response_model=s.UnitCondition)
def unit_condition(unit_id: int, db: Session = Depends(get_db)):
    _get_or_404(db, m.Unit, unit_id)
    row = db.execute(text("SELECT * FROM oa.v_unit_condition WHERE unit_id = :u"), {"u": unit_id}).one()
    return row._mapping


@unit_views.get("/{unit_id}/sales", response_model=list[s.SaleSummary])
def unit_sales(unit_id: int, db: Session = Depends(get_db)):
    _get_or_404(db, m.Unit, unit_id)
    rows = db.execute(text("SELECT * FROM oa.v_sale_summary WHERE unit_id = :u ORDER BY takeover_date"),
                      {"u": unit_id})
    return [r._mapping for r in rows]


routers = [associations, buildings, unit_types, unit_views, units]
