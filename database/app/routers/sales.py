from datetime import date, timedelta
from decimal import Decimal

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import select, text
from sqlalchemy.orm import Session

from .. import models as m
from .. import schemas as s
from ..crud import _get_or_404, crud_router
from ..db import get_db

views = APIRouter(prefix="/sales", tags=["sales"])


@views.get("/summary", response_model=list[s.SaleSummary])
def sales_summary(association_id: int | None = None, unit_type: str | None = None,
                  date_from: date | None = None, date_to: date | None = None,
                  status: str | None = "completed", db: Session = Depends(get_db)):
    """One row per sale with purchase price and price per m2. Filter by unit type code and period."""
    sql = "SELECT v.* FROM oa.v_sale_summary v JOIN oa.unit u ON u.id = v.unit_id WHERE true"
    params: dict = {}
    for cond, key, val in [("u.association_id = :a", "a", association_id), ("v.unit_type = :t", "t", unit_type),
                           ("v.takeover_date >= :f", "f", date_from), ("v.takeover_date <= :to", "to", date_to),
                           ("v.status = :st", "st", status)]:
        if val is not None:
            sql += f" AND {cond}"
            params[key] = val
    return [r._mapping for r in db.execute(text(sql + " ORDER BY v.takeover_date"), params)]


@views.post("/{sale_id}/complete", response_model=s.SaleOut)
def complete_sale(sale_id: int, db: Session = Depends(get_db)):
    """Mark a sale completed and move ownership on the takeover date:
    sellers' ownership ends, buyers' ownership starts (linked to this sale)."""
    sale: m.Sale = _get_or_404(db, m.Sale, sale_id)
    if sale.status != "agreed":
        raise HTTPException(409, f"Sale is {sale.status}")
    if not any(p.role == "buyer" for p in sale.parties):
        raise HTTPException(422, "Add at least one buyer party before completing")
    if not any(a.kind == "purchase_price" for a in sale.amounts):
        raise HTTPException(422, "Add a purchase_price amount before completing")
    buyer_share = sum((p.share for p in sale.parties if p.role == "buyer"), Decimal(0))
    if buyer_share != 1:
        raise HTTPException(422, f"Buyer shares sum to {buyer_share}, expected 1")

    takeover = sale.takeover_date
    current = db.scalars(select(m.Ownership).where(
        m.Ownership.unit_id == sale.unit_id,
        m.Ownership.valid_from < takeover,
        (m.Ownership.valid_to.is_(None)) | (m.Ownership.valid_to > takeover),
    )).all()
    for o in current:
        o.valid_to = takeover
    for p in sale.parties:
        if p.role == "buyer":
            db.add(m.Ownership(unit_id=sale.unit_id, party_id=p.party_id, share=p.share,
                               valid_from=takeover, sale_id=sale.id))
    if sale.area_m2_at_sale is None:
        sale.area_m2_at_sale = db.get(m.Unit, sale.unit_id).area_m2
    sale.status = "completed"
    db.commit()
    db.refresh(sale)
    return sale


amounts = APIRouter(prefix="/sales/{sale_id}/amounts", tags=["sales"])


@amounts.post("", response_model=s.SaleAmountOut, status_code=201)
def add_amount(sale_id: int, body: s.SaleAmountIn, db: Session = Depends(get_db)):
    _get_or_404(db, m.Sale, sale_id)
    obj = m.SaleAmount(sale_id=sale_id, **body.model_dump())
    db.add(obj)
    db.commit()
    return obj


@amounts.delete("/{amount_id}", status_code=204)
def delete_amount(sale_id: int, amount_id: int, db: Session = Depends(get_db)):
    obj = db.get(m.SaleAmount, amount_id)
    if obj is None or obj.sale_id != sale_id:
        raise HTTPException(404, "Amount not found on this sale")
    db.delete(obj)
    db.commit()


parties = APIRouter(prefix="/sales/{sale_id}/parties", tags=["sales"])


@parties.post("", response_model=s.SalePartyIn, status_code=201)
def add_party(sale_id: int, body: s.SalePartyIn, db: Session = Depends(get_db)):
    sale = _get_or_404(db, m.Sale, sale_id)
    if sale.status != "agreed":
        raise HTTPException(409, "Parties can only change while the sale is 'agreed'")
    obj = m.SaleParty(sale_id=sale_id, **body.model_dump())
    db.add(obj)
    db.commit()
    return obj


sales = crud_router(m.Sale, s.SaleIn, s.SaleOut, "/sales", "sales",
                    filters=("unit_id", "status", "sale_type"),
                    nested={"parties": m.SaleParty, "amounts": m.SaleAmount})

routers = [views, amounts, parties, sales]
