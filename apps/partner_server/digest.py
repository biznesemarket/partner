"""Дайджесты (дневной и месячный): числа только из БД.

- суммы — из day_records (закрытый день, append-only) и adjustments;
- доля дня — зафиксированная `share` + компенсации `delta_share`;
- текущая доля проекта — из service.project_equity (Vmax, порог, лимит 100%);
- флаги — из таблицы flags; спорные интервалы — из открытых споров дня.
Текст дайджеста рендерится детерминированно и попадает в уведомление/CLI.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from decimal import Decimal
from zoneinfo import ZoneInfo

from sqlalchemy import select
from sqlalchemy.orm import Session

from partner_cli import calc

from . import models, service


class DigestError(service.DomainError):
    """Ошибка дайджеста — тот же контракт, что у сервисных ошибок."""


def _day_share(rec: models.DayRecord) -> Decimal:
    raw = getattr(rec, "share", None)
    if raw not in (None, "", "0"):
        try:
            return Decimal(str(raw))
        except ArithmeticError:
            pass
    try:
        return Decimal(str(rec.share_bp or "0")) / 10000
    except ArithmeticError:
        return Decimal(0)


# ---------- дневной дайджест ----------


def day_digest(sess: Session, project: models.Project, participant_id: str, date_iso: str) -> dict:
    """Дайджест закрытого дня: часы по классам, ₽, доля, pending, флаги."""
    rec = service.find_day_record(sess, project, participant_id, date_iso)
    if rec is None or not rec.closed:
        raise DigestError(
            "day_not_closed",
            f"день {date_iso} участника {participant_id!r} не закрыт — дайджест строится по закрытым дням",
        )
    if rec.project_id != project.project_id:
        raise DigestError(
            "day_other_project",
            f"день {rec.day_id} принадлежит проекту {rec.project_id!r}, а не {project.project_id!r}",
        )
    day_id = rec.day_id

    flags = sorted(
        sess.scalars(select(models.Flag.code).where(models.Flag.day_id == day_id)).all()
    )

    adj_rows = sess.scalars(
        select(models.Adjustment).where(models.Adjustment.day_id == day_id)
    ).all()
    adjustments = [
        {
            "adjustment_id": a.adjustment_id,
            "delta_cents": a.delta_cents,
            "delta_share": a.delta_share,
            "reason": a.reason,
            "approved_by": a.approved_by,
            "created_at": a.created_at,
        }
        for a in adj_rows
    ]
    delta_cents = sum(a.delta_cents for a in adj_rows)
    delta_share = sum((Decimal(str(a.delta_share or "0")) for a in adj_rows), Decimal(0))

    disputes = [
        {"dispute_id": d.dispute_id, "status": d.status, "opened_by": d.opened_by,
         "reason": d.reason, "interval_refs": d.interval_refs or []}
        for d in sess.scalars(
            select(models.Dispute)
            .where(models.Dispute.day_id == day_id)
            .order_by(models.Dispute.opened_at)
        ).all()
    ]
    disputed_intervals = sorted({i for d in disputes for i in d["interval_refs"]})

    # Часы по классам: пересборка из БД через тот же калькулятор.
    computed = service.compute_day(sess, project, participant_id, date_iso)
    effective_cents = rec.amount_cents + delta_cents
    if computed["amount_cents"] not in (rec.amount_cents, effective_cents):
        raise DigestError(
            "day_mismatch",
            "пересчет дня расходится с закрытой записью и корректировками — проверьте целостность БД",
        )
    auto_recompute = any(
        a["approved_by"] == "system-late-events" for a in adjustments
    )
    if computed["paid_seconds"] != rec.paid_seconds and not auto_recompute:
        raise DigestError(
            "day_mismatch",
            "пересчет часов расходится с закрытой записью без компенсации — проверьте целостность БД",
        )
    recomputed = computed["paid_seconds"] != rec.paid_seconds

    share = _day_share(rec) + delta_share
    valuation_rub = rec.valuation_rub or computed.get("valuation_rub") or 0
    vmax_rub = rec.vmax_rub or valuation_rub
    amount_cents = effective_cents
    return {
        "kind": "day_digest",
        "participant_id": participant_id,
        "project_id": project.project_id,
        "date": date_iso,
        "tz": rec.tz,
        "hours_by_class": {cls: computed["breakdown"].get(cls, "0") for cls in calc.PAID_CLASSES},
        "paid_seconds": rec.paid_seconds,
        "paid_hours": str(Decimal(rec.paid_seconds) / calc.H),
        "recomputed_paid_seconds": computed["paid_seconds"] if recomputed else None,
        "recomputed_amount_cents": computed["amount_cents"] if recomputed else None,
        "amount_cents": rec.amount_cents,
        "amount_rub": str(Decimal(rec.amount_cents) / 100),
        "adjustments": adjustments,
        "adjustments_delta_cents": delta_cents,
        "adjustments_delta_share": str(delta_share),
        "effective_amount_cents": amount_cents,
        "effective_amount_rub": str(Decimal(amount_cents) / 100),
        "cash_cents": rec.cash_cents,
        "equity_cents": rec.equity_cents,
        "rate_cents": rec.rate_cents,
        "rate_rub": str(Decimal(rec.rate_cents or 0) / 100),
        "valuation_rub": valuation_rub,
        "vmax_rub": vmax_rub,
        "share": str(share),
        "share_pct": str((share * 100).quantize(Decimal("0.0001"))),
        "share_bp": str((share * 10000).quantize(Decimal("0.0001"))),
        "pending_share": rec.pending_share or "0",
        "pending_pct": str(
            (Decimal(rec.pending_share or "0") * 100).quantize(Decimal("0.0001"))
        ),
        "cap_unmet": rec.cap_unmet or "0",
        "flags": flags,
        "disputes": disputes,
        "disputed_intervals": disputed_intervals,
        "rate_version": rec.rate_version,
        "valuation_version": rec.valuation_version,
        "policy_version": rec.policy_version,
        "sha256": rec.sha256_input,
    }


def render_day_digest(d: dict) -> str:
    """Детерминированный текст дайджеста дня."""
    cls_names = {
        calc.CLASS_ACTIVE: "человек",
        calc.CLASS_SUPERVISED: "агент под наблюдением",
        calc.CLASS_AUTONOMOUS: "автономный агент",
    }
    lines = [
        f"Дайджест дня {d['date']} — {d['participant_id']} (проект {d['project_id']}, {d['tz']})",
        f"Оплачиваемое время: {d['paid_hours']} ч",
    ]
    for cls in calc.PAID_CLASSES:
        lines.append(f"  {cls_names[cls]} ({cls}): {d['hours_by_class'].get(cls, '0')} ч")
    lines.append(
        f"Начислено: {d['amount_rub']} ₽ "
        f"(cash {str(Decimal(d['cash_cents']) / 100)} ₽ / доли {str(Decimal(d['equity_cents']) / 100)} ₽)"
    )
    lines.append(
        f"Ставка: {d['rate_rub']} ₽/ч · оценка: {d['valuation_rub']} ₽ · Vmax: {d['vmax_rub']} ₽"
    )
    lines.append(f"Доля дня: {d['share_pct']} % ({d['share_bp']} бп)")
    if Decimal(d.get("pending_share", "0")) > 0:
        lines.append(
            f"Лимит 100%: {d['pending_pct']} % доли ожидает решения директора (pending)"
        )
    if Decimal(d.get("cap_unmet", "0")) > 0:
        lines.append(f"Не начислено из-за лимита: {d['cap_unmet']} доли (cap_unmet)")
    if d["adjustments"]:
        lines.append(f"Корректировки: {d['adjustments_delta_cents'] / 100:+.2f} ₽ → итог {d['effective_amount_rub']} ₽")
    if d.get("recomputed_paid_seconds") is not None:
        lines.append(
            "Поздние события: пересчет "
            f"{Decimal(d['recomputed_paid_seconds']) / calc.H} ч / "
            f"{Decimal(d['recomputed_amount_cents']) / 100} ₽; "
            "закрытая запись не изменена, разница учтена корректировкой (ADR-0021)"
        )
    if d["flags"]:
        lines.append(f"Флаги: {', '.join(d['flags'])}")
    if d["disputed_intervals"]:
        lines.append(f"Спорные интервалы: {', '.join(d['disputed_intervals'])}")
    lines.append(
        f"Версии: ставка r{d['rate_version']}, оценка v{d['valuation_version']}, "
        f"политика v{d['policy_version']}; sha256 {d['sha256'][:12]}…"
    )
    return "\n".join(lines)


# ---------- месячный дайджест ----------


def _month_unclosed_days(
    sess: Session, project: models.Project, participant_id: str, month: str, tz: ZoneInfo
) -> list[str]:
    """Дни месяца с интервалами, но без закрытой записи."""
    month_start = datetime.fromisoformat(month + "-01T00:00:00").replace(tzinfo=tz)
    next_month = (month_start.replace(day=28) + timedelta(days=4)).replace(day=1)
    lower_iso = month_start.astimezone(timezone.utc).isoformat(timespec="seconds")
    upper_iso = next_month.astimezone(timezone.utc).isoformat(timespec="seconds")
    rows = sess.execute(
        select(models.Interval.start_utc, models.Interval.end_utc)
        .join(models.Session, models.Interval.session_id == models.Session.session_id)
        .where(models.Session.participant_id == participant_id)
        .where(models.Session.project_id == project.project_id)
        .where(models.Interval.end_utc > lower_iso)
        .where(models.Interval.start_utc < upper_iso)
    ).all()
    dates = set()
    for start_s, end_s in rows:
        start = service.parse_utc(start_s).astimezone(tz)
        end = service.parse_utc(end_s).astimezone(tz)
        cur = start
        while cur < end:
            if cur.date().isoformat().startswith(month):
                dates.add(cur.date().isoformat())
            cur = (cur + timedelta(days=1)).replace(hour=0, minute=0, second=0, microsecond=0)
    closed = {
        r.date
        for r in sess.scalars(
            select(models.DayRecord)
            .where(models.DayRecord.participant_id == participant_id)
            .where(models.DayRecord.project_id == project.project_id)
            .where(models.DayRecord.date.like(f"{month}%"))
            .where(models.DayRecord.closed == 1)
        ).all()
    }
    return sorted(dates - closed)


def month_digest(sess: Session, project: models.Project, participant_id: str, month: str) -> dict:
    """Итог месяца: часы, вклад ₽, доли, pending, cap_unmet, проект."""
    try:
        service.parse_month(month)
    except service.DomainError as err:
        raise DigestError(err.code, err.message) from err
    rows = sess.scalars(
        select(models.DayRecord)
        .where(models.DayRecord.participant_id == participant_id)
        .where(models.DayRecord.project_id == project.project_id)
        .where(models.DayRecord.date.like(f"{month}%"))
        .where(models.DayRecord.closed == 1)
        .order_by(models.DayRecord.date)
    ).all()
    if not rows:
        raise DigestError(
            "no_days",
            f"за {month} у участника {participant_id!r} нет закрытых дней",
        )

    paid_seconds = sum(r.paid_seconds for r in rows)
    amount_cents = sum(r.amount_cents for r in rows)
    cash_cents = sum(r.cash_cents for r in rows)
    equity_cents = sum(r.equity_cents for r in rows)
    day_ids = [r.day_id for r in rows]
    adj_rows = sess.scalars(
        select(models.Adjustment).where(models.Adjustment.day_id.in_(day_ids))
    ).all()
    delta_cents = sum(a.delta_cents for a in adj_rows)
    delta_share = sum((Decimal(str(a.delta_share or "0")) for a in adj_rows), Decimal(0))
    share_month = sum((_day_share(r) for r in rows), Decimal(0)) + delta_share
    pending_month = sum((Decimal(str(r.pending_share or "0")) for r in rows), Decimal(0))
    cap_unmet_month = sum((Decimal(str(r.cap_unmet or "0")) for r in rows), Decimal(0))

    open_disputes = sess.scalars(
        select(models.Dispute)
        .join(models.DayRecord, models.Dispute.day_id == models.DayRecord.day_id)
        .where(models.Dispute.participant_id == participant_id)
        .where(models.Dispute.project_id == project.project_id)
        .where(models.Dispute.status == "open")
        .where(models.DayRecord.date.like(f"{month}%"))
    ).all()

    tz_name = rows[-1].tz
    pending = {
        "open_disputes": [d.dispute_id for d in open_disputes],
        "unclosed_days": _month_unclosed_days(
            sess, project, participant_id, month, ZoneInfo(tz_name)
        ),
    }
    project_view = service.project_equity(sess, project)

    return {
        "kind": "month_digest",
        "participant_id": participant_id,
        "project_id": project.project_id,
        "month": month,
        "days": len(rows),
        "paid_seconds": paid_seconds,
        "paid_hours": str(Decimal(paid_seconds) / calc.H),
        "amount_cents": amount_cents,
        "amount_rub": str(Decimal(amount_cents) / 100),
        "adjustments_delta_cents": delta_cents,
        "effective_amount_rub": str(Decimal(amount_cents + delta_cents) / 100),
        "cash_cents": cash_cents,
        "equity_cents": equity_cents,
        "share": str(share_month),
        "share_bp": str((share_month * 10000).quantize(Decimal("0.0001"))),
        "share_pct": str((share_month * 100).quantize(Decimal("0.0001"))),
        "pending_share": str(pending_month),
        "pending_pct": str((pending_month * 100).quantize(Decimal("0.0001"))),
        "cap_unmet": str(cap_unmet_month),
        "pending": pending,
        "project": project_view,
        "days_detail": [
            {"date": r.date, "paid_seconds": r.paid_seconds,
             "amount_cents": r.amount_cents,
             "rate_cents": r.rate_cents,
             "valuation_rub": r.valuation_rub,
             "share": r.share,
             "pending_share": r.pending_share,
             "cap_unmet": r.cap_unmet}
            for r in rows
        ],
    }


def render_month_digest(m: dict) -> str:
    """Детерминированный текст месячного дайджеста."""
    p = m["project"]
    lines = [
        f"Итог месяца {m['month']} — {m['participant_id']} (проект {m['project_id']})",
        f"Закрыто дней: {m['days']}; оплачиваемое время: {m['paid_hours']} ч",
        f"Вклад: {m['amount_rub']} ₽" + (
            f" (с корректировками {m['effective_amount_rub']} ₽)"
            if m["adjustments_delta_cents"]
            else ""
        ),
        f"Доля за месяц: {m['share_pct']} % ({m['share_bp']} бп)",
        f"Оценка проекта: {p['valuation_rub']} ₽; доля разработчиков: {p['developer_pct']} %; "
        f"доля основателя: {p['founder_pct']} %; свободно: {p['free_base_pct']} %",
        f"Pending: {m['pending_pct']} %; cap_unmet: {p['cap_unmet_pct']} %",
        f"Ожидают: споры {len(m['pending']['open_disputes'])}, незакрытых дней {len(m['pending']['unclosed_days'])}",
    ]
    if m["pending"]["open_disputes"]:
        lines.append(f"  открытые споры: {', '.join(m['pending']['open_disputes'])}")
    if m["pending"]["unclosed_days"]:
        lines.append(f"  незакрытые дни: {', '.join(m['pending']['unclosed_days'])}")
    return "\n".join(lines)
