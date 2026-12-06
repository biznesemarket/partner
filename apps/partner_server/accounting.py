"""Бухгалтерия (Фаза 5): статусы выплат, начисления и сверка со снапшотом.

Модель — partner_server.models.Payout; здесь допустимые переходы и
метки для API/UI. Терминальные статусы (paid, cancelled) не имеют
исходящих переходов. Выплата — append/status-запись: удаление запрещено,
изменение фиксируется в аудите, а не в отдельном журнале событий.

`month_accruals` только агрегирует закрытые `day_records`, append-only
`adjustments` и выплаты; формулы ставки/доли не пересчитываются. Денежная
часть корректировки делится по правилу ADR-0029, общая сумма не меняется.
"""
from __future__ import annotations

from datetime import datetime, timezone
from decimal import ROUND_HALF_UP, Decimal
from zoneinfo import ZoneInfo

from sqlalchemy import select
from sqlalchemy.orm import Session

from . import insights, models, service

ZERO = Decimal(0)
CENT = Decimal(1)
PCT = Decimal("0.0001")

PAYOUT_STATUSES = ("planned", "approved", "paid", "cancelled")
PAYOUT_STATUS_LABELS = {
    "planned": "Запланирована",
    "approved": "Утверждена",
    "paid": "Выплачена",
    "cancelled": "Отменена",
}
_ALLOWED = {
    "planned": {"approved", "cancelled"},
    "approved": {"paid", "cancelled"},
    "paid": set(),
    "cancelled": set(),
}


class AccountingError(Exception):
    def __init__(self, code, message, status=400):
        super().__init__(message)
        self.code, self.message, self.status = code, message, status


def can_transition(current: str, target: str) -> bool:
    return target in _ALLOWED.get(current, set())


def default_month(db: Session, project_id: str | None = None) -> str:
    """Текущий месяц YYYY-MM: в поясе проекта либо в UTC."""
    if project_id is None:
        return datetime.now(timezone.utc).strftime("%Y-%m")
    project = db.get(models.Project, project_id)
    if project is None:
        raise AccountingError(
            "project_not_found", f"проект {project_id!r} не найден", 404
        )
    return datetime.now(ZoneInfo(project.timezone)).strftime("%Y-%m")


def _cash_delta(day: models.DayRecord, delta_cents: int) -> int:
    """Денежная часть корректировки: ROUND_HALF_UP(delta * cash / amount)."""
    if not day.amount_cents:
        return 0
    value = (
        Decimal(delta_cents)
        * Decimal(day.cash_cents or 0)
        / Decimal(day.amount_cents)
    ).quantize(CENT, rounding=ROUND_HALF_UP)
    return int(value)


def _snapshot_entries(
    db: Session,
    cache: dict[str, dict[str, dict]],
    project_id: str,
    month: str,
) -> dict[str, dict]:
    entries = cache.get(project_id)
    if entries is not None:
        return entries
    snapshot = db.get(models.Snapshot, f"snap-{project_id}-{month}")
    entries = {}
    if snapshot is not None:
        for item in (snapshot.payload_json or {}).get("participants", []):
            participant_id = item.get("participant_id")
            if participant_id is not None:
                entries[str(participant_id)] = item
    cache[project_id] = entries
    return entries


def _snapshot_fields(
    entry: dict | None, live_share_pct: str
) -> tuple[str | None, int | None, str | None]:
    """Поля сверки: доля снапшота, сумма и дельта к live-доле (4 знака)."""
    if entry is None:
        return None, None, None
    raw_pct = entry.get("share_pct")
    if raw_pct in (None, ""):
        raw_share = entry.get("share")
        raw_pct = (
            Decimal(str(raw_share)) * 100 if raw_share not in (None, "") else None
        )
    amount_cents = entry.get("amount_cents")
    if raw_pct is None:
        return None, amount_cents, None
    snapshot_pct = Decimal(str(raw_pct)).quantize(PCT)
    delta = (Decimal(live_share_pct) - snapshot_pct).quantize(PCT)
    return str(snapshot_pct), amount_cents, str(delta)


def _payout_sums(
    db: Session,
    *,
    tenant_id: str,
    month: str,
    project_id: str | None,
    participant_id: str | None,
) -> dict[tuple[str, str], dict[str, int]]:
    stmt = select(models.Payout).where(
        models.Payout.tenant_id == tenant_id,
        models.Payout.month == month,
    )
    if project_id is not None:
        stmt = stmt.where(models.Payout.project_id == project_id)
    if participant_id is not None:
        stmt = stmt.where(models.Payout.participant_id == participant_id)
    sums: dict[tuple[str, str], dict[str, int]] = {}
    for payout in db.scalars(stmt).all():
        key = (payout.project_id, payout.participant_id)
        bucket = sums.setdefault(key, {status: 0 for status in PAYOUT_STATUSES})
        bucket[payout.status] = bucket.get(payout.status, 0) + (
            payout.amount_cents or 0
        )
    return sums


def _accrual_row(
    bucket: dict,
    payout: dict[str, int],
    snapshot_entry: dict | None,
) -> dict:
    planned = payout.get("planned", 0)
    approved = payout.get("approved", 0)
    paid = payout.get("paid", 0)
    committed = planned + approved + paid
    cash_accrued = bucket["cash_accrued_cents"]
    share = bucket["share"]
    share_pct = insights._quantize_pct(share)
    snapshot_pct, snapshot_amount, snapshot_delta = _snapshot_fields(
        snapshot_entry, share_pct
    )
    return {
        "project_id": bucket["project_id"],
        "project_name": bucket["project_name"],
        "participant_id": bucket["participant_id"],
        "participant_name": bucket["participant_name"],
        "days": bucket["days"],
        "paid_seconds": bucket["paid_seconds"],
        "paid_hours": insights._hours(bucket["paid_seconds"]),
        "amount_cents": bucket["amount_cents"],
        "adjustments_delta_cents": bucket["adjustments_delta_cents"],
        "effective_amount_cents": bucket["amount_cents"]
        + bucket["adjustments_delta_cents"],
        "cash_accrued_cents": cash_accrued,
        "equity_accrued_cents": bucket["equity_accrued_cents"],
        "share": insights._share_text(share),
        "share_pct": share_pct,
        "snapshot_share_pct": snapshot_pct,
        "snapshot_amount_cents": snapshot_amount,
        "snapshot_share_delta_pct": snapshot_delta,
        "planned_cents": planned,
        "approved_cents": approved,
        "paid_cents": paid,
        "committed_cents": committed,
        "due_cents": max(cash_accrued - committed, 0),
        "unpaid_cents": cash_accrued - paid,
        "has_cash_share": bucket["cash_cents"] > 0,
    }


def _accrual_totals(rows: list[dict]) -> dict:
    paid_seconds = sum(row["paid_seconds"] for row in rows)
    share = sum((Decimal(row["share"]) for row in rows), ZERO)
    snapshots = [
        row["snapshot_amount_cents"]
        for row in rows
        if row["snapshot_amount_cents"] is not None
    ]
    return {
        "days": sum(row["days"] for row in rows),
        "paid_seconds": paid_seconds,
        "paid_hours": insights._hours(paid_seconds),
        "amount_cents": sum(row["amount_cents"] for row in rows),
        "adjustments_delta_cents": sum(
            row["adjustments_delta_cents"] for row in rows
        ),
        "effective_amount_cents": sum(
            row["effective_amount_cents"] for row in rows
        ),
        "cash_accrued_cents": sum(row["cash_accrued_cents"] for row in rows),
        "equity_accrued_cents": sum(row["equity_accrued_cents"] for row in rows),
        "share": insights._share_text(share),
        "share_pct": insights._quantize_pct(share),
        "snapshot_amount_cents": sum(snapshots) if snapshots else None,
        "planned_cents": sum(row["planned_cents"] for row in rows),
        "approved_cents": sum(row["approved_cents"] for row in rows),
        "paid_cents": sum(row["paid_cents"] for row in rows),
        "committed_cents": sum(row["committed_cents"] for row in rows),
        "due_cents": sum(row["due_cents"] for row in rows),
        "unpaid_cents": sum(row["unpaid_cents"] for row in rows),
        "has_cash_share": any(row["has_cash_share"] for row in rows),
    }


def month_accruals(
    db: Session,
    *,
    tenant_id: str,
    month: str,
    project_id: str | None = None,
    participant_id: str | None = None,
) -> dict:
    """Начисления месяца по проектам/участникам и сверка со снапшотом."""
    month = service.parse_month(month)
    stmt = (
        select(
            models.DayRecord,
            models.Project.name,
            models.Participant.display_name,
        )
        .join(
            models.Project,
            models.Project.project_id == models.DayRecord.project_id,
        )
        .join(
            models.Participant,
            models.Participant.participant_id
            == models.DayRecord.participant_id,
        )
        .where(models.Project.tenant_id == tenant_id)
        .where(models.Participant.tenant_id == tenant_id)
        .where(models.DayRecord.date.like(f"{month}%"))
        .where(models.DayRecord.closed == 1)
    )
    if project_id is not None:
        stmt = stmt.where(models.DayRecord.project_id == project_id)
    if participant_id is not None:
        stmt = stmt.where(models.DayRecord.participant_id == participant_id)
    day_rows = db.execute(
        stmt.order_by(models.DayRecord.date, models.DayRecord.day_id)
    ).all()

    deltas: dict[str, int] = {}
    share_deltas: dict[str, Decimal] = {}
    day_ids = [rec.day_id for rec, _, _ in day_rows]
    if day_ids:
        adjustments = db.execute(
            select(
                models.Adjustment.day_id,
                models.Adjustment.delta_cents,
                models.Adjustment.delta_share,
            ).where(models.Adjustment.day_id.in_(day_ids))
        ).all()
        for day_id, delta_cents, delta_share in adjustments:
            deltas[day_id] = deltas.get(day_id, 0) + (delta_cents or 0)
            try:
                share_delta = Decimal(str(delta_share or "0"))
            except ArithmeticError:
                share_delta = ZERO
            share_deltas[day_id] = share_deltas.get(day_id, ZERO) + share_delta

    payouts = _payout_sums(
        db,
        tenant_id=tenant_id,
        month=month,
        project_id=project_id,
        participant_id=participant_id,
    )
    snapshot_cache: dict[str, dict[str, dict]] = {}
    buckets: dict[tuple[str, str], dict] = {}
    for rec, project_name, participant_name in day_rows:
        key = (rec.project_id, rec.participant_id)
        bucket = buckets.get(key)
        if bucket is None:
            bucket = {
                "project_id": rec.project_id,
                "project_name": project_name,
                "participant_id": rec.participant_id,
                "participant_name": participant_name,
                "days": 0,
                "paid_seconds": 0,
                "amount_cents": 0,
                "adjustments_delta_cents": 0,
                "cash_cents": 0,
                "cash_accrued_cents": 0,
                "equity_accrued_cents": 0,
                "share": ZERO,
            }
            buckets[key] = bucket
        delta_cents = deltas.get(rec.day_id, 0)
        cash_cents = (rec.cash_cents or 0) + _cash_delta(rec, delta_cents)
        effective_cents = rec.amount_cents + delta_cents
        bucket["days"] += 1
        bucket["paid_seconds"] += rec.paid_seconds
        bucket["amount_cents"] += rec.amount_cents
        bucket["adjustments_delta_cents"] += delta_cents
        bucket["cash_cents"] += rec.cash_cents or 0
        bucket["cash_accrued_cents"] += cash_cents
        bucket["equity_accrued_cents"] += effective_cents - cash_cents
        bucket["share"] += insights._share_dec(rec) + share_deltas.get(
            rec.day_id, ZERO
        )

    rows = [
        _accrual_row(
            bucket,
            payouts.get(key, {}),
            _snapshot_entries(
                db, snapshot_cache, bucket["project_id"], month
            ).get(bucket["participant_id"]),
        )
        for key, bucket in buckets.items()
    ]
    rows.sort(
        key=lambda row: (
            row["project_name"],
            row["participant_name"],
            row["participant_id"],
        )
    )
    return {"month": month, "rows": rows, "totals": _accrual_totals(rows)}
