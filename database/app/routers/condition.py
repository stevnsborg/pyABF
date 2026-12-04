from fastapi import APIRouter, Depends
from sqlalchemy import text
from sqlalchemy.orm import Session

from .. import models as m
from .. import schemas as s
from ..crud import crud_router
from ..db import get_db

improvements = crud_router(m.UnitImprovement, s.ImprovementIn, s.ImprovementOut, "/improvements",
                           "condition", filters=("unit_id", "category", "approved", "paid_by"))
deficits = crud_router(m.Deficit, s.DeficitIn, s.DeficitOut, "/deficits", "condition",
                       filters=("unit_id", "building_id", "status", "severity", "responsibility"))

report = APIRouter(tags=["condition"])


@report.get("/reports/condition", response_model=list[s.UnitCondition])
def condition_report(association_id: int, db: Session = Depends(get_db)):
    """Open deficits and improvement value for every unit."""
    rows = db.execute(text("""SELECT c.* FROM oa.v_unit_condition c JOIN oa.unit u ON u.id = c.unit_id
                              WHERE u.association_id = :a ORDER BY c.unit_no"""), {"a": association_id})
    return [r._mapping for r in rows]


routers = [report, improvements, deficits]
