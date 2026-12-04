"""Board, meetings, agenda items, attendance and action items (db/migrations/0002_documents.sql)."""

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from .. import models as m
from .. import schemas as s
from ..crud import _get_or_404, crud_router
from ..db import get_db
from ..documents import builders as b

board = crud_router(m.BoardMembership, s.BoardMembershipIn, s.BoardMembershipOut, "/board-memberships",
                    "meetings", filters=("association_id", "party_id", "role"))
meetings = crud_router(m.Meeting, s.MeetingIn, s.MeetingOut, "/meetings", "meetings",
                       filters=("association_id", "meeting_type", "status"))
items = crud_router(m.MeetingItem, s.MeetingItemIn, s.MeetingItemOut, "/meeting-items", "meetings",
                    filters=("meeting_id", "parent_id", "work_order_id"))
attendance = crud_router(m.MeetingAttendance, s.MeetingAttendanceIn, s.MeetingAttendanceOut,
                         "/meeting-attendance", "meetings", filters=("meeting_id", "party_id", "attendance"))
actions = crud_router(m.ActionItem, s.ActionItemIn, s.ActionItemOut, "/action-items", "meetings",
                      filters=("meeting_item_id", "owner_party", "status"))

extra = APIRouter(prefix="/meetings", tags=["meetings"])


@extra.post("/{meeting_id}/items/suggest", response_model=list[s.MeetingItemOut], status_code=201)
def suggest_items(meeting_id: int, db: Session = Depends(get_db)):
    """Store suggested agenda items for a meeting that has none yet: for a board meeting from
    pending work orders, serious defects, agreed sales, arrears and the budget; for a general
    meeting the usual mandatory items. Items keep links to the work orders, defects and sales."""
    meeting: m.Meeting = _get_or_404(db, m.Meeting, meeting_id)
    if db.scalar(select(func.count()).where(m.MeetingItem.meeting_id == meeting.id)):
        raise HTTPException(409, "The meeting already has items")
    lang = b.house_style(db, meeting.association_id).get("language", "da")
    created = []
    for pos, it in enumerate(b.suggest_agenda_items(db, meeting.association_id, meeting.meeting_date,
                                                    meeting.meeting_type, lang), start=1):
        top = m.MeetingItem(meeting_id=meeting.id, position=pos, title=it.title, kind=it.kind,
                            duration_minutes=it.duration, description=it.description,
                            work_order_id=it.work_order_id, deficit_id=it.deficit_id, sale_id=it.sale_id)
        db.add(top)
        db.flush()
        created.append(top)
        for sub_pos, sub in enumerate(it.sub_items, start=1):
            child = m.MeetingItem(meeting_id=meeting.id, parent_id=top.id, position=sub_pos,
                                  title=sub.title, kind=sub.kind, work_order_id=sub.work_order_id,
                                  deficit_id=sub.deficit_id, sale_id=sub.sale_id)
            db.add(child)
            created.append(child)
    db.commit()
    return created


routers = [extra, board, meetings, items, attendance, actions]
