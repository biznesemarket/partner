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

import csv
import io
import uuid
from datetime import datetime, timezone
from decimal import ROUND_HALF_UP, Decimal
from zoneinfo import ZoneInfo

from sqlalchemy import select
from sqlalchemy.orm import Session

from . import insights, models, projects, service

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


# ---------- экспорт ----------

EXPORT_HEADERS = [
    "Месяц",
    "Проект",
    "Участник",
    "Дней",
    "Часов",
    "Начислено, ₽",
    "Денежная часть, ₽",
    "Доля, %",
    "Снапшот, %",
    "Δ доли, п.п.",
    "Запланировано, ₽",
    "Утверждено, ₽",
    "Выплачено, ₽",
    "К выплате, ₽",
]
_EXPORT_MONEY = Decimal("0.01")
_EXPORT_HOURS = Decimal("0.01")
_EXPORT_XLSX_WIDTHS = (10, 26, 26, 7, 9, 16, 18, 10, 11, 12, 18, 17, 15, 15)
_EXPORT_AMOUNT_COLUMNS = (6, 7, 11, 12, 13, 14)
_EXPORT_PCT_COLUMNS = (8, 9, 10)
_EXPORT_HOURS_COLUMN = 5
_FORMULA_CHARS = ("=", "+", "-", "@")


def _has_formula_lead(value: str) -> bool:
    """Первый непробельный/неуправляющий символ — формульный."""
    for char in value:
        if char.isspace() or ord(char) < 32 or ord(char) == 127:
            continue
        return char in _FORMULA_CHARS
    return False


def _safe_text(value):
    """Защита от формул: ведущий апостроф для =/+/−/@ и их «кавычных» форм."""
    if not isinstance(value, str):
        return value
    if value[:1] == "'" and value[1:2] in _FORMULA_CHARS:
        return "'" + value
    if _has_formula_lead(value):
        return "'" + value
    return value


def _export_money(cents: int) -> Decimal:
    return (Decimal(cents or 0) / 100).quantize(
        _EXPORT_MONEY, rounding=ROUND_HALF_UP
    )


def _export_hours(seconds: int) -> Decimal:
    return (Decimal(seconds or 0) / 3600).quantize(
        _EXPORT_HOURS, rounding=ROUND_HALF_UP
    )


def _export_pct(value) -> Decimal | str:
    if value in (None, ""):
        return ""
    return Decimal(str(value)).quantize(PCT)


def export_table(accruals: dict) -> list[list[object]]:
    """Строки выгрузки начислений без итоговой строки (итоги — в API).

    В этой выгрузке «Начислено» — полное эффективное начисление
    (денежная часть + доля, cash + equity), «Денежная часть» — только
    денежная часть, «К выплате» — начислено деньгами минус выплачено
    (`unpaid_cents`), а не остаток `due_cents` (он вычитает ещё
    запланированные и утверждённые выплаты). Итоги остаются в сводке API.

    Текстовые значения возвращаются как есть; CSV/XLSX-writer'ы
    экранируют их через `_safe_text`.
    """
    month = accruals.get("month") or ""
    table: list[list[object]] = []
    for row in accruals.get("rows", []):
        table.append(
            [
                month,
                row.get("project_name") or "",
                row.get("participant_name") or "",
                int(row.get("days") or 0),
                _export_hours(row.get("paid_seconds") or 0),
                _export_money(row.get("effective_amount_cents") or 0),
                _export_money(row.get("cash_accrued_cents") or 0),
                _export_pct(row.get("share_pct")),
                _export_pct(row.get("snapshot_share_pct")),
                _export_pct(row.get("snapshot_share_delta_pct")),
                _export_money(row.get("planned_cents") or 0),
                _export_money(row.get("approved_cents") or 0),
                _export_money(row.get("paid_cents") or 0),
                _export_money(row.get("unpaid_cents") or 0),
            ]
        )
    return table


def csv_bytes(rows: list[list[object]]) -> bytes:
    """CSV с BOM и `;` для Excel: детерминированный порядок строк."""
    buffer = io.StringIO(newline="")
    writer = csv.writer(buffer, delimiter=";", lineterminator="\r\n")
    writer.writerow(EXPORT_HEADERS)
    for row in rows:
        writer.writerow([_safe_text(cell) for cell in row])
    return ("\ufeff" + buffer.getvalue()).encode("utf-8")


def xlsx_bytes(rows: list[list[object]]) -> bytes:
    """XLSX-книга «Выплаты»: числовые суммы, безопасный текст, ширины.

    openpyxl импортируется здесь, а не на уровне модуля: CSV-пути и чтение
    должны работать в установке, обновлённой без extra `xlsx`.
    """
    from openpyxl import Workbook
    from openpyxl.styles import Font
    from openpyxl.utils import get_column_letter

    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "Выплаты"
    sheet.append(EXPORT_HEADERS)
    for cell in sheet[1]:
        cell.font = Font(bold=True)
    for row in rows:
        sheet.append(
            [
                float(cell) if isinstance(cell, Decimal) else _safe_text(cell)
                for cell in row
            ]
        )
    for index, width in enumerate(_EXPORT_XLSX_WIDTHS, start=1):
        sheet.column_dimensions[get_column_letter(index)].width = width
    for row_index in range(2, sheet.max_row + 1):
        for column in _EXPORT_AMOUNT_COLUMNS:
            sheet.cell(row=row_index, column=column).number_format = "0.00"
        for column in _EXPORT_PCT_COLUMNS:
            sheet.cell(row=row_index, column=column).number_format = "0.0000"
        sheet.cell(
            row=row_index, column=_EXPORT_HOURS_COLUMN
        ).number_format = "0.00"
    sheet.freeze_panes = "A2"
    stream = io.BytesIO()
    workbook.save(stream)
    workbook.close()
    return stream.getvalue()


# ---------- выплаты ----------


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _validate_amount(amount_cents: int) -> int:
    if (
        isinstance(amount_cents, bool)
        or not isinstance(amount_cents, int)
        or amount_cents <= 0
    ):
        raise AccountingError(
            "payout_amount_invalid",
            "Сумма выплаты — положительное целое число копеек",
            422,
        )
    return amount_cents


def _normalize_note(note: str | None) -> str:
    if note is None:
        return ""
    if not isinstance(note, str):
        raise AccountingError(
            "payout_note_invalid", "Примечание — строка до 1000 символов", 422
        )
    text = note.strip()
    if len(text) > 1000:
        raise AccountingError(
            "payout_note_invalid", "Примечание — строка до 1000 символов", 422
        )
    return text


def _payout_month(month: str) -> str:
    """Месяц YYYY-MM в едином контракте ошибок выплат (422)."""
    try:
        return service.parse_month(month)
    except service.DomainError as err:
        raise AccountingError(err.code, err.message, 422) from err


def _require_transition(payout: models.Payout, target: str) -> None:
    if not can_transition(payout.status, target):
        raise AccountingError(
            "payout_status_invalid",
            f"нельзя перевести выплату из {payout.status} в {target}",
            409,
        )


def _lock_project(db: Session, project_id: str) -> models.Project:
    """Заблокировать проект и обновить атрибуты из БД.

    `db.get(..., with_for_update=True)` не годится на API-пути: проект уже
    лежит в identity map после проверки контекста, и `Session.get` вернёт
    его без SELECT, то есть без блокировки. Явный `select` всегда делает
    запрос; `populate_existing` обновляет атрибуты из БД.
    """
    locked = db.execute(
        select(models.Project)
        .where(models.Project.project_id == project_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    ).scalar_one_or_none()
    if locked is None:
        raise AccountingError("project_not_found", "Проект не найден", 404)
    return locked


def create_payout(
    db: Session,
    *,
    tenant_id: str,
    project_id: str,
    participant_id: str,
    month: str,
    amount_cents: int,
    note: str | None,
    actor: str,
) -> models.Payout:
    """Создать запланированную выплату в пределах due начисления месяца.

    due считается по закрытым дням, корректировкам и уже созданным выплатам
    (planned/approved/paid). Отмененная выплата освобождает сумму.

    Строка проекта блокируется на время проверки due: на PostgreSQL
    параллельные создания в одном проекте сериализуются. SQLite
    `FOR UPDATE` игнорирует, поэтому защита от переплаты на SQLite не
    межпроцессная.
    """
    month = _payout_month(month)
    amount_cents = _validate_amount(amount_cents)
    note = _normalize_note(note)

    project = _lock_project(db, project_id)
    if project.tenant_id != tenant_id:
        raise AccountingError("project_not_found", "Проект не найден", 404)
    if project.archived_at is not None:
        raise AccountingError("project_archived", "Проект в архиве", 409)
    participant = db.get(models.Participant, participant_id)
    if participant is None or participant.tenant_id != tenant_id:
        raise AccountingError(
            "participant_not_found", "Участник не найден в компании", 404
        )
    if participant.status != "active":
        raise AccountingError("participant_inactive", "Участник неактивен", 422)
    if not projects.is_project_member(db, project, participant_id):
        raise AccountingError(
            "participant_not_in_project",
            "Участник не состоит в команде проекта",
            422,
        )

    accruals = month_accruals(
        db,
        tenant_id=tenant_id,
        month=month,
        project_id=project_id,
        participant_id=participant_id,
    )
    row = accruals["rows"][0] if accruals["rows"] else None
    if row is None or row["cash_accrued_cents"] <= 0:
        raise AccountingError(
            "no_cash_accrued", "За месяц нет денежных начислений", 422
        )
    if amount_cents > row["due_cents"]:
        raise AccountingError(
            "payout_exceeds_due",
            (
                f"сумма {amount_cents} коп. превышает доступное к выплате "
                f"{row['due_cents']} коп."
            ),
            422,
        )

    payout = models.Payout(
        payout_id=f"pay-{uuid.uuid4().hex[:16]}",
        tenant_id=tenant_id,
        project_id=project_id,
        participant_id=participant_id,
        month=month,
        amount_cents=amount_cents,
        status="planned",
        note=note,
        created_by=actor,
        created_at=_now_iso(),
    )
    db.add(payout)
    db.commit()
    return payout


def _lock_payout(db: Session, payout: models.Payout) -> models.Payout:
    """Заблокировать выплату и обновить атрибуты из БД.

    populate_existing обязателен: без него identity map вернул бы старый
    status, и две параллельные транзиции обе прошли бы проверку.
    """
    locked = db.execute(
        select(models.Payout)
        .where(models.Payout.payout_id == payout.payout_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    ).scalar_one_or_none()
    if locked is None:
        raise AccountingError("payout_not_found", "Выплата не найдена", 404)
    return locked


def approve_payout(
    db: Session, payout: models.Payout, *, actor: str
) -> models.Payout:
    payout = _lock_payout(db, payout)
    _require_transition(payout, "approved")
    now = _now_iso()
    payout.status = "approved"
    payout.approved_by = actor
    payout.approved_at = now
    db.commit()
    return payout


def mark_paid(db: Session, payout: models.Payout, *, actor: str) -> models.Payout:
    payout = _lock_payout(db, payout)
    _require_transition(payout, "paid")
    now = _now_iso()
    payout.status = "paid"
    payout.paid_by = actor
    payout.paid_at = now
    db.commit()
    return payout


def cancel_payout(
    db: Session,
    payout: models.Payout,
    *,
    reason: str,
    actor: str,
    allowed_from: tuple[str, ...] | None = None,
) -> models.Payout:
    payout = _lock_payout(db, payout)
    if allowed_from is not None and payout.status not in allowed_from:
        raise AccountingError(
            "payout_status_invalid",
            f"нельзя отменить выплату в статусе {payout.status}",
            409,
        )
    _require_transition(payout, "cancelled")
    text = reason.strip() if isinstance(reason, str) else ""
    if not 5 <= len(text) <= 1000:
        raise AccountingError(
            "payout_reason_invalid",
            "Причина отмены должна быть от 5 до 1000 символов",
            422,
        )
    now = _now_iso()
    payout.status = "cancelled"
    payout.cancelled_by = actor
    payout.cancelled_at = now
    payout.cancel_reason = text
    db.commit()
    return payout


def list_payouts(
    db: Session,
    *,
    tenant_id: str,
    month: str | None = None,
    project_id: str | None = None,
    participant_id: str | None = None,
    status: str | None = None,
) -> list[models.Payout]:
    if month is not None:
        month = _payout_month(month)
    if status is not None and status not in PAYOUT_STATUSES:
        raise AccountingError(
            "payout_status_invalid",
            f"недопустимый статус выплаты {status!r}",
            422,
        )
    stmt = select(models.Payout).where(models.Payout.tenant_id == tenant_id)
    if month is not None:
        stmt = stmt.where(models.Payout.month == month)
    if project_id is not None:
        stmt = stmt.where(models.Payout.project_id == project_id)
    if participant_id is not None:
        stmt = stmt.where(models.Payout.participant_id == participant_id)
    if status is not None:
        stmt = stmt.where(models.Payout.status == status)
    return list(
        db.scalars(
            stmt.order_by(
                models.Payout.created_at.desc(),
                models.Payout.payout_id.desc(),
            )
        ).all()
    )


def serialize_payout(db: Session, payout: models.Payout) -> dict:
    """Представление выплаты для API/UI: имена, метка статуса, рубли."""
    project = db.get(models.Project, payout.project_id)
    participant = db.get(models.Participant, payout.participant_id)
    return {
        "payout_id": payout.payout_id,
        "tenant_id": payout.tenant_id,
        "project_id": payout.project_id,
        "project_name": (
            project.name if project is not None else payout.project_id
        ),
        "participant_id": payout.participant_id,
        "participant_name": (
            participant.display_name
            if participant is not None
            else payout.participant_id
        ),
        "month": payout.month,
        "amount_cents": payout.amount_cents,
        "amount_rub": insights._rub(payout.amount_cents),
        "status": payout.status,
        "status_label": PAYOUT_STATUS_LABELS.get(payout.status, payout.status),
        "note": payout.note or "",
        "created_by": payout.created_by,
        "created_at": payout.created_at,
        "approved_by": payout.approved_by,
        "approved_at": payout.approved_at,
        "paid_by": payout.paid_by,
        "paid_at": payout.paid_at,
        "cancelled_by": payout.cancelled_by,
        "cancelled_at": payout.cancelled_at,
        "cancel_reason": payout.cancel_reason,
    }


def serialize_payout_public(db: Session, payout: models.Payout) -> dict:
    """Публичное представление выплаты для кабинета разработчика.

    Без tenant/actor-идентификаторов и причины отмены: участнику нужны
    только проект, сумма, статус, примечание и даты.
    """
    full = serialize_payout(db, payout)
    keys = (
        "payout_id",
        "project_name",
        "participant_name",
        "month",
        "amount_cents",
        "amount_rub",
        "status",
        "status_label",
        "note",
        "created_at",
        "approved_at",
        "paid_at",
        "cancelled_at",
    )
    return {key: full[key] for key in keys}
