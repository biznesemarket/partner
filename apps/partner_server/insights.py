"""Read-модели месячных сводок проекта (Фаза 3).

Модуль только агрегирует закрытые `day_records` и append-only `adjustments`;
формулы, ставки и доля проекта не пересчитываются. Деньги хранятся в копейках,
доля — Decimal-строка.
"""
from __future__ import annotations

import calendar
from datetime import datetime
from decimal import Decimal
from zoneinfo import ZoneInfo

from sqlalchemy import select
from sqlalchemy.orm import Session

from . import digest, models, projects, service

ZERO = Decimal(0)
HOUR = Decimal(3600)


def resolve_month(month: str | None, project: models.Project) -> str:
    """Месяц YYYY-MM; None — текущий месяц в поясе проекта."""
    if month is None:
        return datetime.now(ZoneInfo(project.timezone)).date().isoformat()[:7]
    return service.parse_month(month)


def _month_end(month: str) -> str:
    year, month_no = (int(part) for part in month.split("-"))
    return f"{month}-{calendar.monthrange(year, month_no)[1]:02d}"


def _share_dec(rec: models.DayRecord) -> Decimal:
    raw = getattr(rec, "share", None)
    try:
        if raw not in (None, "", "0"):
            return Decimal(str(raw))
        return Decimal(str(rec.share_bp or "0")) / 10000
    except ArithmeticError:
        return ZERO


def _dec_or_zero(value) -> Decimal:
    try:
        return Decimal(str(value or "0"))
    except ArithmeticError:
        return ZERO


def _share_text(value: Decimal) -> str:
    if value == ZERO:
        return "0"
    return format(value.normalize(), "f")


def _quantize_pct(value: Decimal) -> str:
    return str((value * 100).quantize(Decimal("0.0001")))


def _rub(cents: int) -> str:
    return _share_text(Decimal(cents) / 100)


def _hours(seconds: int) -> str:
    return _share_text(Decimal(seconds) / HOUR)


def _month_rows(
    db: Session,
    project: models.Project,
    month: str,
    participant_id: str | None,
) -> list[tuple[models.DayRecord, str]]:
    stmt = (
        select(models.DayRecord, models.Participant.display_name)
        .join(
            models.Participant,
            models.Participant.participant_id == models.DayRecord.participant_id,
        )
        .where(models.DayRecord.project_id == project.project_id)
        .where(models.DayRecord.date.like(f"{month}%"))
        .where(models.DayRecord.closed == 1)
    )
    if participant_id is not None:
        stmt = stmt.where(models.DayRecord.participant_id == participant_id)
    return list(db.execute(stmt.order_by(models.DayRecord.date)).all())


def _adjustments_by_day(
    db: Session, day_ids: list[str]
) -> dict[str, tuple[int, Decimal]]:
    result: dict[str, tuple[int, Decimal]] = {}
    if not day_ids:
        return result
    rows = db.execute(
        select(
            models.Adjustment.day_id,
            models.Adjustment.delta_cents,
            models.Adjustment.delta_share,
        ).where(models.Adjustment.day_id.in_(day_ids))
    ).all()
    for day_id, delta_cents, delta_share in rows:
        cents, share = result.get(day_id, (0, ZERO))
        try:
            share_delta = Decimal(str(delta_share or "0"))
        except ArithmeticError:
            share_delta = ZERO
        result[day_id] = (cents + (delta_cents or 0), share + share_delta)
    return result


def _participant_month_row(
    participant_id: str,
    display_name: str,
    days: int,
    paid_seconds: int,
    amount_cents: int,
    delta_cents: int,
    share: Decimal,
    pending: Decimal,
    cap_unmet: Decimal,
    last_activity: str,
) -> dict:
    effective_cents = amount_cents + delta_cents
    return {
        "participant_id": participant_id,
        "display_name": display_name,
        "days": days,
        "paid_seconds": paid_seconds,
        "paid_hours": _hours(paid_seconds),
        "amount_cents": amount_cents,
        "amount_rub": _rub(amount_cents),
        "adjustments_delta_cents": delta_cents,
        "effective_amount_cents": effective_cents,
        "effective_amount_rub": _rub(effective_cents),
        "share": _share_text(share),
        "share_pct": _quantize_pct(share),
        "pending_share": _share_text(pending),
        "pending_pct": _quantize_pct(pending),
        "cap_unmet": _share_text(cap_unmet),
        "last_activity": last_activity,
    }


def _totals_row(participants: list[dict]) -> dict:
    paid_seconds = sum(row["paid_seconds"] for row in participants)
    amount_cents = sum(row["amount_cents"] for row in participants)
    delta_cents = sum(row["adjustments_delta_cents"] for row in participants)
    share = sum((Decimal(row["share"]) for row in participants), ZERO)
    pending = sum((Decimal(row["pending_share"]) for row in participants), ZERO)
    cap_unmet = sum((Decimal(row["cap_unmet"]) for row in participants), ZERO)
    effective_cents = amount_cents + delta_cents
    return {
        "days": sum(row["days"] for row in participants),
        "paid_seconds": paid_seconds,
        "paid_hours": _hours(paid_seconds),
        "amount_cents": amount_cents,
        "amount_rub": _rub(amount_cents),
        "adjustments_delta_cents": delta_cents,
        "effective_amount_cents": effective_cents,
        "effective_amount_rub": _rub(effective_cents),
        "share": _share_text(share),
        "share_pct": _quantize_pct(share),
        "pending_share": _share_text(pending),
        "pending_pct": _quantize_pct(pending),
        "cap_unmet": _share_text(cap_unmet),
        "last_activity": max(
            (row["last_activity"] for row in participants), default=None
        ),
    }


def project_month(
    db: Session,
    project: models.Project,
    month: str,
    *,
    participant_id: str | None = None,
) -> dict:
    """Месячная сводка проекта по закрытым дням с корректировками."""
    month = resolve_month(month, project)
    rows = _month_rows(db, project, month, participant_id)
    deltas = _adjustments_by_day(db, [rec.day_id for rec, _ in rows])

    buckets: dict[str, dict] = {}
    for rec, display_name in rows:
        delta_cents, delta_share = deltas.get(rec.day_id, (0, ZERO))
        bucket = buckets.get(rec.participant_id)
        if bucket is None:
            bucket = {
                "participant_id": rec.participant_id,
                "display_name": display_name,
                "days": 0,
                "paid_seconds": 0,
                "amount_cents": 0,
                "delta_cents": 0,
                "share": ZERO,
                "pending": ZERO,
                "cap_unmet": ZERO,
                "last_activity": rec.date,
            }
            buckets[rec.participant_id] = bucket
        bucket["days"] += 1
        bucket["paid_seconds"] += rec.paid_seconds
        bucket["amount_cents"] += rec.amount_cents
        bucket["delta_cents"] += delta_cents
        bucket["share"] += _share_dec(rec) + delta_share
        bucket["pending"] += _dec_or_zero(rec.pending_share)
        bucket["cap_unmet"] += _dec_or_zero(rec.cap_unmet)
        if rec.date > bucket["last_activity"]:
            bucket["last_activity"] = rec.date

    participants = [
        _participant_month_row(
            bucket["participant_id"],
            bucket["display_name"],
            bucket["days"],
            bucket["paid_seconds"],
            bucket["amount_cents"],
            bucket["delta_cents"],
            bucket["share"],
            bucket["pending"],
            bucket["cap_unmet"],
            bucket["last_activity"],
        )
        for _, bucket in sorted(buckets.items())
    ]
    equity = (
        None
        if participant_id is not None
        else service.project_equity(db, project, _month_end(month))
    )
    return {
        "month": month,
        "project_id": project.project_id,
        "participants": participants,
        "totals": _totals_row(participants),
        "equity": equity,
    }


def _time_day_row(
    rec: models.DayRecord,
    display_name: str,
    delta_cents: int,
    share: Decimal,
    day_flags: list[dict],
    day_disputes: list[models.Dispute],
) -> dict:
    effective_cents = rec.amount_cents + delta_cents
    pending = _dec_or_zero(rec.pending_share)
    return {
        "date": rec.date,
        "participant_id": rec.participant_id,
        "display_name": display_name,
        "paid_seconds": rec.paid_seconds,
        "paid_hours": _hours(rec.paid_seconds),
        "amount_cents": rec.amount_cents,
        "amount_rub": _rub(rec.amount_cents),
        "effective_amount_cents": effective_cents,
        "effective_amount_rub": _rub(effective_cents),
        "share": _share_text(share),
        "share_pct": _quantize_pct(share),
        "pending_share": _share_text(pending),
        "pending_pct": _quantize_pct(pending),
        "cap_unmet": _share_text(_dec_or_zero(rec.cap_unmet)),
        "flags": day_flags,
        "disputes": [
            {"dispute_id": dispute.dispute_id, "status": dispute.status}
            for dispute in day_disputes
        ],
    }


def project_time(
    db: Session,
    project: models.Project,
    month: str,
    *,
    participant_id: str | None = None,
) -> dict:
    """Дни месяца с флагами и спорами для вкладки «Время и флаги»."""
    month = resolve_month(month, project)
    rows = _month_rows(db, project, month, participant_id)
    day_ids = [rec.day_id for rec, _ in rows]
    deltas = _adjustments_by_day(db, day_ids)

    flags_by_day: dict[str, list[dict]] = {}
    disputes_by_day: dict[str, list[models.Dispute]] = {}
    if day_ids:
        for day_id, code, detail in db.execute(
            select(models.Flag.day_id, models.Flag.code, models.Flag.detail).where(
                models.Flag.day_id.in_(day_ids)
            )
        ).all():
            flags_by_day.setdefault(day_id, []).append(
                {"code": code, "detail": detail}
            )
        for dispute in db.scalars(
            select(models.Dispute).where(models.Dispute.day_id.in_(day_ids))
        ).all():
            disputes_by_day.setdefault(dispute.day_id, []).append(dispute)

    days: list[dict] = []
    flags: list[dict] = []
    disputes: list[dict] = []
    for rec, display_name in rows:
        delta_cents, delta_share = deltas.get(rec.day_id, (0, ZERO))
        share = _share_dec(rec) + delta_share
        effective_cents = rec.amount_cents + delta_cents
        day_flags = sorted(flags_by_day.get(rec.day_id, []), key=lambda f: f["code"])
        day_disputes = sorted(
            disputes_by_day.get(rec.day_id, []), key=lambda d: d.dispute_id
        )
        days.append(
            _time_day_row(
                rec, display_name, delta_cents, share, day_flags, day_disputes
            )
        )
        for flag in day_flags:
            flags.append(
                {
                    "day_id": rec.day_id,
                    "date": rec.date,
                    "participant_id": rec.participant_id,
                    "display_name": display_name,
                    "code": flag["code"],
                    "detail": flag["detail"],
                    "paid_hours": _hours(rec.paid_seconds),
                    "amount_rub": _rub(rec.amount_cents),
                    "effective_amount_rub": _rub(effective_cents),
                }
            )
        for dispute in day_disputes:
            disputes.append(
                {
                    "dispute_id": dispute.dispute_id,
                    "day_id": rec.day_id,
                    "date": rec.date,
                    "participant_id": rec.participant_id,
                    "display_name": display_name,
                    "status": dispute.status,
                    "opened_by": dispute.opened_by,
                    "opened_at": dispute.opened_at,
                    "window_deadline": dispute.window_deadline,
                    "reason": dispute.reason,
                    "decided_by": dispute.decided_by,
                    "decided_at": dispute.decided_at,
                    "resolution": dispute.resolution,
                }
            )

    days.sort(key=lambda row: (row["date"], row["participant_id"]))
    flags.sort(key=lambda row: (row["date"], row["participant_id"], row["code"]))
    disputes.sort(
        key=lambda row: (row["date"], row["participant_id"], row["dispute_id"])
    )
    return {
        "month": month,
        "project_id": project.project_id,
        "days": days,
        "flags": flags,
        "disputes": disputes,
    }


def project_snapshots(
    db: Session, project: models.Project, limit: int = 24
) -> list[dict]:
    """Последние месячные снапшоты проекта (по префиксу snapshot_id)."""
    stmt = (
        select(models.Snapshot)
        .where(
            models.Snapshot.snapshot_id.like(
                f"snap-{project.project_id}-%"
            )
        )
        .order_by(models.Snapshot.month.desc())
        .limit(limit)
    )
    return [
        {
            "snapshot_id": snapshot.snapshot_id,
            "month": snapshot.month,
            "sha256": snapshot.sha256,
            "git_ref": snapshot.git_ref,
            "created_at": snapshot.created_at,
        }
        for snapshot in db.scalars(stmt).all()
    ]


def _participant_equity_zero(
    project_id: str, as_of: str, valuation_rub: int
) -> dict:
    return {
        "project_id": project_id,
        "as_of": as_of,
        "valuation_rub": valuation_rub,
        "current_share": "0",
        "current_pct": "0.0000",
        "current_rub": "0.00",
        "pending_share": "0",
        "pending_pct": "0.0000",
        "cap_unmet": "0",
        "cap_unmet_pct": "0.0000",
    }


def participant_equity(
    db: Session,
    project: models.Project,
    participant_id: str,
    *,
    as_of: str | None = None,
) -> dict:
    """Текущая доля участника в проекте; отсутствие — нули."""
    view = service.project_equity(db, project, as_of)
    row = next(
        (
            item
            for item in view["participants"]
            if item["participant_id"] == participant_id
        ),
        None,
    )
    if row is None:
        return _participant_equity_zero(
            view["project_id"], view["as_of"], view["valuation_rub"]
        )
    return {
        "project_id": view["project_id"],
        "as_of": view["as_of"],
        "valuation_rub": view["valuation_rub"],
        "current_share": row["current_share"],
        "current_pct": row["current_pct"],
        "current_rub": row["current_rub"],
        "pending_share": row["pending_share"],
        "pending_pct": row["pending_pct"],
        "cap_unmet": row["cap_unmet"],
        "cap_unmet_pct": row["cap_unmet_pct"],
    }


def _contribution_row(
    project: models.Project, month_row: dict | None, equity: dict
) -> dict:
    base = {
        "project_id": project.project_id,
        "name": project.name,
        "archived_at": project.archived_at,
        "current_share": equity["current_share"],
        "current_pct": equity["current_pct"],
        "current_rub": equity["current_rub"],
    }
    if month_row is None:
        base.update(
            {
                "days": 0,
                "paid_seconds": 0,
                "paid_hours": "0",
                "amount_cents": 0,
                "amount_rub": "0",
                "effective_amount_cents": 0,
                "effective_amount_rub": "0",
                "share": "0",
                "share_pct": "0.0000",
                "pending_share": "0",
                "pending_pct": "0.0000",
                "cap_unmet": "0",
                "last_activity": None,
            }
        )
        return base
    base.update(
        {
            "days": month_row["days"],
            "paid_seconds": month_row["paid_seconds"],
            "paid_hours": month_row["paid_hours"],
            "amount_cents": month_row["amount_cents"],
            "amount_rub": month_row["amount_rub"],
            "effective_amount_cents": month_row["effective_amount_cents"],
            "effective_amount_rub": month_row["effective_amount_rub"],
            "share": month_row["share"],
            "share_pct": month_row["share_pct"],
            "pending_share": month_row["pending_share"],
            "pending_pct": month_row["pending_pct"],
            "cap_unmet": month_row["cap_unmet"],
            "last_activity": month_row["last_activity"],
        }
    )
    return base


def _contribution_totals(rows: list[dict]) -> dict:
    paid_seconds = sum(row["paid_seconds"] for row in rows)
    amount_cents = sum(row["amount_cents"] for row in rows)
    effective_cents = sum(row["effective_amount_cents"] for row in rows)
    share = sum((Decimal(row["share"]) for row in rows), ZERO)
    pending = sum((Decimal(row["pending_share"]) for row in rows), ZERO)
    cap_unmet = sum((Decimal(row["cap_unmet"]) for row in rows), ZERO)
    return {
        "projects_count": len(rows),
        "days": sum(row["days"] for row in rows),
        "paid_hours": _hours(paid_seconds),
        "amount_cents": amount_cents,
        "amount_rub": _rub(amount_cents),
        "adjustments_delta_cents": effective_cents - amount_cents,
        "effective_amount_cents": effective_cents,
        "effective_amount_rub": _rub(effective_cents),
        "share": _share_text(share),
        "share_pct": _quantize_pct(share),
        "pending_share": _share_text(pending),
        "pending_pct": _quantize_pct(pending),
        "cap_unmet": _share_text(cap_unmet),
    }


def participant_contributions(
    db: Session, tenant_id: str, participant_id: str, month: str
) -> dict:
    """Вклад участника за месяц по проектам, где он в команде."""
    month = service.parse_month(month)
    member_projects = projects.list_projects(
        db, tenant_id, include_archived=False, participant_id=participant_id
    )
    rows: list[dict] = []
    for project in member_projects:
        summary = project_month(db, project, month, participant_id=participant_id)
        month_row = summary["participants"][0] if summary["participants"] else None
        rows.append(
            _contribution_row(
                project,
                month_row,
                participant_equity(db, project, participant_id),
            )
        )
    return {
        "month": month,
        "participant_id": participant_id,
        "totals": _contribution_totals(rows),
        "projects": rows,
    }


def participant_days(
    db: Session,
    tenant_id: str,
    participant_id: str,
    month: str,
    *,
    project_id: str | None = None,
) -> dict:
    """Дни участника за месяц; сортировка по дате desc, затем проект."""
    month = service.parse_month(month)
    member_projects = projects.list_projects(
        db, tenant_id, include_archived=False, participant_id=participant_id
    )
    days: list[dict] = []
    for project in member_projects:
        if project_id is not None and project.project_id != project_id:
            continue
        summary = project_time(db, project, month, participant_id=participant_id)
        for row in summary["days"]:
            days.append(
                {
                    **row,
                    "project_id": project.project_id,
                    "project_name": project.name,
                }
            )
    days.sort(key=lambda row: row["project_name"])
    days.sort(key=lambda row: row["date"], reverse=True)
    return {
        "month": month,
        "participant_id": participant_id,
        "project_id": project_id,
        "days": days,
    }


def _hm(seconds: int) -> str:
    return f"{seconds // 3600:02d}:{(seconds % 3600) // 60:02d}"


def day_view(
    db: Session,
    project: models.Project,
    participant_id: str,
    date_iso: str,
) -> dict:
    """День участника: расчет/preview, фрагменты, breakdown и дайджест."""
    day = service.get_day(db, project, participant_id, date_iso)
    raw_pieces, _flags, _agent_attached = service.day_intervals(
        db, project, participant_id, date_iso
    )
    pieces = [
        {
            "start_s": piece.interval.start_s,
            "end_s": piece.interval.end_s,
            "cls": piece.cls,
            "seconds": piece.interval.seconds,
            "start_hm": _hm(piece.interval.start_s),
            "end_hm": _hm(piece.interval.end_s),
        }
        for piece in raw_pieces
    ]
    pieces.sort(key=lambda row: (row["start_s"], row["end_s"], row["cls"]))

    digest_data = None
    error = None
    if day.get("closed"):
        try:
            digest_data = digest.day_digest(db, project, participant_id, date_iso)
            digest_data["text"] = digest.render_day_digest(digest_data)
        except digest.DigestError as err:
            error = f"{err.code}: {err.message}"
    breakdown = (
        digest_data["hours_by_class"]
        if digest_data is not None
        else day.get("breakdown", {})
    )
    return {
        "day": day,
        "pieces": pieces,
        "breakdown": breakdown,
        "digest": digest_data,
        "error": error,
    }
