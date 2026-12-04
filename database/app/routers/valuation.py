"""Valuation reports (vurderingsrapporter) and the deductions (fradrag) registered on a unit
(db/migrations/0003_vat_and_valuation.sql)."""

from decimal import Decimal

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import delete, select, text
from sqlalchemy.orm import Session

from .. import models as m
from .. import schemas as s
from ..crud import _get_or_404, crud_router
from ..db import get_db

reports = crud_router(m.ValuationReport, s.ValuationReportIn, s.ValuationReportOut, "/valuation-reports",
                      "valuation", filters=("unit_id", "sale_id", "status", "purpose"),
                      nested={"items": m.ValuationItem})
items = crud_router(m.ValuationItem, s.ValuationItemNew, s.ValuationItemOut, "/valuation-items", "valuation",
                    filters=("report_id", "kind", "status", "deficit_id"))

extra = APIRouter(tags=["valuation"])


def registered_deductions(db: Session, unit_id: int) -> s.UnitDeductions:
    """The deductions registered on a unit: the open deduction items of its latest final report."""
    rows = [s.UnitDeduction.model_validate(r._mapping) for r in db.execute(text(
        "SELECT * FROM oa.v_unit_deduction WHERE unit_id = :u ORDER BY item_ref NULLS LAST, valuation_item_id"),
        {"u": unit_id})]
    report = db.scalars(select(m.ValuationReport).where(
        m.ValuationReport.unit_id == unit_id, m.ValuationReport.status == "final")
        .order_by(m.ValuationReport.report_date.desc(), m.ValuationReport.id.desc())).first()
    return s.UnitDeductions(unit_id=unit_id, report_id=report.id if report else None,
                            report_date=report.report_date if report else None,
                            total=sum((r.amount for r in rows), Decimal(0)), items=rows)


@extra.get("/units/{unit_id}/deductions", response_model=s.UnitDeductions)
def unit_deductions(unit_id: int, db: Session = Depends(get_db)):
    """Deductions registered on the unit (andel) from its latest final valuation report,
    excluding items that have been remedied or waived."""
    _get_or_404(db, m.Unit, unit_id)
    return registered_deductions(db, unit_id)


APPLY_KINDS = {"deduction": "deduction", "improvement": "improvements", "chattels": "chattels"}


@extra.post("/valuation-reports/{report_id}/apply", response_model=s.SaleOut)
def apply_to_sale(report_id: int, sale_id: int | None = None,
                  kinds: list[s.ValuationItemKind] = Query(["deduction"]),
                  db: Session = Depends(get_db)):
    """Copy the report's registered items onto the sale as sale amounts, one row per item
    (deductions as kind 'deduction'; with kinds=improvement / chattels also those).
    Amounts copied earlier from a valuation report are replaced, so this can be repeated
    when an item is remedied or the report is superseded."""
    report: m.ValuationReport = _get_or_404(db, m.ValuationReport, report_id)
    if report.status != "final":
        raise HTTPException(409, f"The report is {report.status}; only a final report can be applied")
    if (sale_id or report.sale_id) is None:
        raise HTTPException(422, "Give sale_id, or link the report to a sale")
    sale: m.Sale = _get_or_404(db, m.Sale, sale_id or report.sale_id)
    if sale.unit_id != report.unit_id:
        raise HTTPException(422, "The report and the sale are for different units")
    if sale.status != "agreed":
        raise HTTPException(409, f"Sale is {sale.status}; amounts can only change while it is 'agreed'")

    db.execute(delete(m.SaleAmount).where(m.SaleAmount.sale_id == sale.id,
                                          m.SaleAmount.valuation_item_id.is_not(None),
                                          m.SaleAmount.kind.in_([APPLY_KINDS[k] for k in kinds])))
    for it in report.items:
        if it.kind in kinds and it.status == "registered" and it.amount > 0:
            label = f"{it.item_ref} {it.title}" if it.item_ref else it.title
            db.add(m.SaleAmount(sale_id=sale.id, kind=APPLY_KINDS[it.kind], amount=it.amount,
                                description=label, valuation_item_id=it.id))
    if report.sale_id is None:
        report.sale_id = sale.id
    db.commit()
    db.refresh(sale)
    return sale


routers = [extra, reports, items]
