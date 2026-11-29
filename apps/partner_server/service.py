"""Сервисный слой M4–M6: прием heartbeat, сборка/закрытие дня, дайджест-хук.

Golden-parity (M4 DoD): числа дней считаются ТОЛЬКО через partner_cli.calc —
той же нормативной реализацией, что закреплена тестами T-01..T-12.
Сервер лишь превращает записи БД в Interval и вызывает calc.calc_day.
"""
from __future__ import annotations

import hashlib
import json
import logging
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from zoneinfo import ZoneInfo

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from partner_cli import calc, equity

from . import antifraud
from . import audit as audit_log
from . import connectors
from . import models
from .config import settings

ZERO = Decimal(0)
ONE = Decimal(1)

VALID_CLASSES = {
    calc.CLASS_ACTIVE,
    calc.CLASS_SUPERVISED,
    calc.CLASS_AUTONOMOUS,
    calc.CLASS_IDLE,
}

log = logging.getLogger("partner.service")

# Верхняя граница одного heartbeat-интервала. Кит режет интервалы по
# локальным полуночам, поэтому легальное событие всегда короче суток;
# 48 ч оставляет запас на DST/ручной импорт и не позволяет одним запросом
# заставить local_pieces/close_catch_up перебирать годы.
MAX_INTERVAL_HOURS = 48


class DomainError(Exception):
    """Ожидаемая ошибка домена → HTTP 4xx с осмысленным текстом.

    status — явный HTTP-статус (например 402 для лицензионного отказа);
    по умолчанию статус вычисляется по коду в routes.domain_error_status.
    """

    def __init__(self, code: str, message: str, status: int | None = None):
        self.code, self.message = code, message
        self.status = status
        super().__init__(f"{code}: {message}")


def _license_guard() -> None:
    """M9.1: лицензионный гейт перед закрытием дня (licensing.py).

    invalid/expired → DomainError license_invalid/license_expired (HTTP 402);
    demo/active/grace — разрешено. Импорт локальный: licensing не зависит
    от service, а service не должен тянуть его на каждый вызов.
    """
    from . import licensing
    from .config import settings

    st = licensing.current_state(settings)
    if st.state in ("demo", "active", "grace"):
        return
    raise DomainError(
        f"license_{st.state}",
        f"закрытие дня запрещено состоянием лицензии ({st.state}); "
        "чтение и экспорт доступны — данные клиента принадлежат клиенту",
        status=402,
    )


# ---------- время ----------


def parse_utc(s: str) -> datetime:
    """ISO 8601 → aware datetime UTC. Поддержка суффикса Z и смещений.

    Некорректная строка — управляемая ошибка домена (HTTP 4xx), а не
    ValueError из datetime.fromisoformat, который раньше давал 500.
    """
    if not isinstance(s, str):
        raise DomainError("bad_datetime", f"ожидается ISO 8601 строка: {s!r}")
    try:
        dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
    except (TypeError, ValueError) as err:
        raise DomainError("bad_datetime", f"некорректная дата/время ISO 8601: {s!r}") from err
    if dt.tzinfo is None:
        raise DomainError("bad_datetime", f"ожидается aware ISO 8601 UTC: {s!r}")
    return dt.astimezone(timezone.utc)


def parse_date(date_iso: str) -> datetime:
    """Дата YYYY-MM-DD → naive datetime; ошибка домена вместо 500.

    Формат канонический (4-2-2): strptime сам по себе принимает «2026-1-1»,
    а такой день дал бы отдельный day_id и обошел бы сравнение с today.
    """
    if not (
        isinstance(date_iso, str)
        and len(date_iso) == 10
        and date_iso[4] == "-"
        and date_iso[7] == "-"
        and date_iso.replace("-", "").isdigit()
    ):
        raise DomainError("bad_date", f"ожидается дата YYYY-MM-DD: {date_iso!r}")
    try:
        return datetime.strptime(date_iso, "%Y-%m-%d")
    except ValueError as err:
        raise DomainError("bad_date", f"ожидается дата YYYY-MM-DD: {date_iso!r}") from err


def interval_duration_ok(start: datetime, end: datetime) -> bool:
    return end - start <= timedelta(hours=MAX_INTERVAL_HOURS)


def parse_month(month: str) -> str:
    """Месяц YYYY-MM с реальным номером месяца; иначе DomainError bad_month."""
    if (
        not isinstance(month, str)
        or len(month) != 7
        or month[4] != "-"
        or not (month[:4] + month[5:]).isdigit()
    ):
        raise DomainError("bad_month", f"ожидается формат YYYY-MM, получено {month!r}")
    try:
        datetime.strptime(month, "%Y-%m")
    except ValueError as err:
        raise DomainError("bad_month", f"некорректный месяц: {month!r}") from err
    return month


def local_pieces(start_utc: datetime, end_utc: datetime, tz: ZoneInfo):
    """Разрез интервала [start,end) на локальные (дата, секунда_от_00:00).

    Интервал, пересекающий полночь пояса проекта, попадает в два дня (T-05).
    """
    cur = start_utc.astimezone(tz)
    stop = end_utc.astimezone(tz)
    while cur < stop:
        day_start = cur.replace(hour=0, minute=0, second=0, microsecond=0)
        day_end = day_start + timedelta(days=1)
        seg_end = min(stop, day_end)
        start_s = int((cur - day_start).total_seconds())
        end_s = start_s + int((seg_end - cur).total_seconds())
        yield day_start.date().isoformat(), start_s, end_s
        cur = seg_end


# ---------- политика ----------


def load_policy(
    sess: Session, project_id: str
) -> tuple[models.Policy, calc.Policy, dict]:
    """Активная политика проекта: calc.Policy для калькулятора + params."""
    pol = sess.scalars(
        select(models.Policy)
        .where(models.Policy.project_id == project_id)
        .order_by(models.Policy.policy_version.desc())
        .limit(1)
    ).first()
    if pol is None:
        raise DomainError("no_policy", f"для проекта {project_id!r} нет политики")
    params = dict(pol.params_json or {})
    try:
        rate_rub = Decimal(str(params.get("rate_rub_per_hour", 500)))
        calc_pol = calc.Policy(
            rate_cents_per_hour=int(rate_rub * 100),
            valuation_rub=int(params.get("valuation_rub", 10_000_000)),
            daily_cap_hours=float(params.get("daily_cap_hours", 16.0)),
            cash_share_pct=float(params.get("cash_share_pct", 0.0)),
        )
    except (TypeError, ValueError, ArithmeticError) as err:
        raise DomainError(
            "bad_policy",
            f"политика {pol.policy_id!r} содержит нечисловой параметр: {err}",
        ) from err
    return pol, calc_pol, params


def policy_float(params: dict, key: str, default: float) -> float:
    """Числовой параметр политики; битое значение — 422, не 500."""
    try:
        return float(params.get(key, default))
    except (TypeError, ValueError) as err:
        raise DomainError(
            "bad_policy", f"параметр политики {key!r} не является числом"
        ) from err


def rate_version_for(sess: Session, policy_id: str, date_iso: str):
    """Версия ставки, действующая на дату; задним числом не ставится (V-02)."""
    rows = sess.scalars(
        select(models.RateVersion)
        .where(models.RateVersion.policy_id == policy_id)
        .where(models.RateVersion.effective_from <= date_iso)
        .order_by(models.RateVersion.effective_from.desc())
        .limit(1)
    ).first()
    return rows


def project_rate_for(
    sess: Session, project_id: str, participant_id: str, date_iso: str
) -> tuple[int, int]:
    """Ставка дня (коп./ч) и номер версии.

    Приоритет: индивидуальная ставка участника → ставка проекта →
    устаревшая ставка политики → дефолт 500 ₽/ч.
    """
    participant_rate = sess.scalars(
        select(models.ParticipantRate)
        .where(models.ParticipantRate.project_id == project_id)
        .where(models.ParticipantRate.participant_id == participant_id)
        .where(models.ParticipantRate.effective_from <= date_iso)
        .order_by(models.ParticipantRate.effective_from.desc())
        .limit(1)
    ).first()
    if participant_rate is not None:
        return participant_rate.value_cents, _version_count(
            sess,
            models.ParticipantRate,
            models.ParticipantRate.project_id == project_id,
            models.ParticipantRate.effective_from <= date_iso,
        )

    project_rate = sess.scalars(
        select(models.ProjectRate)
        .where(models.ProjectRate.project_id == project_id)
        .where(models.ProjectRate.effective_from <= date_iso)
        .order_by(models.ProjectRate.effective_from.desc())
        .limit(1)
    ).first()
    if project_rate is not None:
        return project_rate.value_cents, _version_count(
            sess,
            models.ProjectRate,
            models.ProjectRate.project_id == project_id,
            models.ProjectRate.effective_from <= date_iso,
        )

    policy = sess.scalars(
        select(models.Policy)
        .where(models.Policy.project_id == project_id)
        .order_by(models.Policy.policy_version.desc())
        .limit(1)
    ).first()
    if policy is not None:
        legacy = rate_version_for(sess, policy.policy_id, date_iso)
        if legacy is not None:
            return legacy.value_cents, 1
        params = dict(policy.params_json or {})
        try:
            return int(Decimal(str(params.get("rate_rub_per_hour", 500))) * 100), 1
        except (TypeError, ValueError, ArithmeticError):
            pass
    return 50_000, 1


def valuation_for(
    sess: Session, project_id: str, date_iso: str
) -> tuple[int, int]:
    """Оценка проекта (₽) и номер версии на дату.

    Приоритет: проектная версия оценки → устаревшая версия политики →
    параметр политики → 10 млн ₽.
    """
    row = sess.scalars(
        select(models.ProjectValuation)
        .where(models.ProjectValuation.project_id == project_id)
        .where(models.ProjectValuation.effective_from <= date_iso)
        .order_by(models.ProjectValuation.effective_from.desc())
        .limit(1)
    ).first()
    if row is not None:
        return row.value_rub, _version_count(
            sess,
            models.ProjectValuation,
            models.ProjectValuation.project_id == project_id,
            models.ProjectValuation.effective_from <= date_iso,
        )

    policy = sess.scalars(
        select(models.Policy)
        .where(models.Policy.project_id == project_id)
        .order_by(models.Policy.policy_version.desc())
        .limit(1)
    ).first()
    if policy is not None:
        legacy = sess.scalars(
            select(models.ValuationVersion)
            .where(models.ValuationVersion.policy_id == policy.policy_id)
            .where(models.ValuationVersion.effective_from <= date_iso)
            .order_by(models.ValuationVersion.effective_from.desc())
            .limit(1)
        ).first()
        if legacy is not None:
            return legacy.value_rub, 1
        params = dict(policy.params_json or {})
        try:
            return int(params.get("valuation_rub", 10_000_000)), 1
        except (TypeError, ValueError):
            pass
    return 10_000_000, 1


def _version_count(sess: Session, model, *conditions) -> int:
    from sqlalchemy import func

    count = sess.scalar(select(func.count()).select_from(model).where(*conditions))
    return max(1, int(count or 0))


# ---------- изоляция tenants (threat-model §4: deny by default) ----------


def ensure_same_tenant(project: models.Project, participant: models.Participant) -> None:
    """Кросс-тенантный запрос запрещен: 403 + инцидент в аудите."""
    if participant.tenant_id != project.tenant_id:
        raise DomainError("cross_tenant_denied", "участник и проект принадлежат разным организациям")


# ---------- прием heartbeat ----------


def ingest_heartbeat(
    sess: Session,
    *,
    event_id: str,
    session_id: str,
    seq: int,
    cls: str,
    start_utc: str,
    end_utc: str,
    received_at: datetime,
    signals: dict | None = None,
) -> dict:
    """Идемпотентный прием: повтор event_id возвращает duplicate без записи.

    Сервер не суммирует перекрывающиеся интервалы — union делается при сборке
    дня (T-04, R3). Пустые/обращенные интервалы отклоняются.
    """
    if cls not in VALID_CLASSES:
        raise DomainError("bad_class", f"класс {cls!r} не входит в {sorted(VALID_CLASSES)}")
    start = parse_utc(start_utc)
    end = parse_utc(end_utc)
    if end <= start:
        raise DomainError("bad_interval", "end_utc должен быть позже start_utc")
    if not interval_duration_ok(start, end):
        raise DomainError(
            "interval_too_long",
            f"интервал длиннее {MAX_INTERVAL_HOURS} ч: {start_utc} → {end_utc}; "
            "агент обязан резать интервалы по локальной полуночи",
        )

    existing = sess.get(models.Heartbeat, event_id)
    if existing is not None:
        # T-3 (threat-model): replay — повтор не записывается, инцидент в журнале
        session = sess.get(models.Session, session_id)
        project = (
            sess.get(models.Project, session.project_id) if session is not None else None
        )
        audit_log.incident(
            sess,
            code="replay",
            entity="heartbeats",
            entity_id=event_id,
            meta={"session_id": session_id, "seq": seq},
            tenant_id=project.tenant_id if project is not None else None,
            project_id=project.project_id if project is not None else None,
        )
        return {"status": "duplicate", "event_id": event_id}

    session = sess.get(models.Session, session_id)
    if session is None:
        raise DomainError("no_session", f"сессия {session_id!r} не найдена")

    dup_seq = sess.scalars(
        select(models.Heartbeat).where(
            models.Heartbeat.session_id == session_id,
            models.Heartbeat.seq == seq,
        )
    ).first()
    if dup_seq is not None:
        project = sess.get(models.Project, session.project_id)
        audit_log.incident(
            sess,
            code="duplicate_seq",
            entity="heartbeats",
            entity_id=event_id,
            meta={"session_id": session_id, "seq": seq},
            tenant_id=project.tenant_id if project is not None else None,
            project_id=project.project_id if project is not None else None,
        )
        raise DomainError(
            "duplicate_seq", f"seq={seq} для сессии {session_id!r} уже записан"
        )

    received_at_iso = received_at.isoformat(timespec="seconds")
    if received_at.tzinfo is None:
        received_at = received_at.replace(tzinfo=timezone.utc)
    received_at_utc = received_at.astimezone(timezone.utc).isoformat(timespec="seconds")

    sess.add(
        models.Heartbeat(
            event_id=event_id,
            session_id=session_id,
            seq=seq,
            received_at=received_at_iso,
            received_at_utc=received_at_utc,
            signals=signals,
        )
    )
    sess.add(
        models.Interval(
            interval_id=event_id,
            session_id=session_id,
            cls=cls,
            start_utc=start.isoformat(timespec="seconds"),
            end_utc=end.isoformat(timespec="seconds"),
        )
    )
    try:
        sess.commit()
    except IntegrityError:
        # Гонка двух одновременных retry агента: pre-check выше не видит
        # чужую незакоммиченную строку, а уникальный индекс видит. После
        # rollback отвечаем идемпотентно, не отдавая 500.
        sess.rollback()
        if sess.get(models.Heartbeat, event_id) is not None:
            audit_log.incident(
                sess, code="replay", entity="heartbeats", entity_id=event_id,
                meta={"session_id": session_id, "seq": seq, "race": True},
            )
            return {"status": "duplicate", "event_id": event_id}
        if sess.scalars(
            select(models.Heartbeat).where(
                models.Heartbeat.session_id == session_id,
                models.Heartbeat.seq == seq,
            )
        ).first() is not None:
            audit_log.incident(
                sess, code="duplicate_seq", entity="heartbeats", entity_id=event_id,
                meta={"session_id": session_id, "seq": seq, "race": True},
            )
            raise DomainError(
                "duplicate_seq", f"seq={seq} для сессии {session_id!r} уже записан"
            )
        raise
    return {"status": "accepted", "event_id": event_id}


# ---------- сборка дня ----------


def day_id_for(project: models.Project, participant_id: str, date_iso: str) -> str:
    """Идентификатор закрытого дня в разрезе проекта (v1.2).

    Исторические записи v1.0/v1.1 имели формат ``participant|date``; они
    продолжают читаться через find_day_record (обратная совместимость).
    """
    return f"{project.project_id}|{participant_id}|{date_iso}"


def find_day_record(
    sess: Session, project: models.Project, participant_id: str, date_iso: str
) -> models.DayRecord | None:
    """Найти день проекта: сначала новый project-scoped id, затем legacy.

    Legacy-запись другого проекта не возвращается: для второго проекта
    создается отдельная запись с project-scoped id (issue #4).
    """
    rec = sess.get(models.DayRecord, day_id_for(project, participant_id, date_iso))
    if rec is not None:
        return rec
    legacy = sess.get(
        models.DayRecord, f"{participant_id}|{date_iso}"
    )
    if legacy is not None and (
        legacy.project_id is None or legacy.project_id == project.project_id
    ):
        return legacy
    return None


def day_intervals(
    sess: Session, project: models.Project, participant_id: str, date_iso: str
) -> tuple[list[antifraud.Piece], list[str], bool]:
    """Фрагменты дня в секундах от 00:00 пояса проекта + флаги источника.

    Правила на стыке БД и калькулятора:
    - сессия без task_ref (no_task_link) → класс idle, не оплачивается;
    - сессия без агента оплачивается по той же ставке (ADR-0027 R1.5);
    - пересечение интервалов не суммируется — union в calc.calc_day;
    - heartbeat присоединяется по interval_id=event_id — детекты M5 видят
      received_at и signals.
    """
    tz = ZoneInfo(project.timezone)
    flags: list[str] = []
    # Локальная полночь date_iso в поясе проекта (аудит-фикс F4: раньше
    # сюда попадала полночь UTC, переведенная в пояс, — для поясов с
    # отрицательным смещением окно дня сдвигалось на сутки назад).
    day_start = datetime.fromisoformat(date_iso + "T00:00:00").replace(tzinfo=tz)
    # Полночь следующего дня — через дату (+1 день), а не timedelta: при
    # переходе на летнее/зимнее время сутки длятся 23/25 ч.
    next_date = (day_start + timedelta(days=1)).date()
    window_end = datetime.fromisoformat(next_date.isoformat() + "T00:00:00").replace(
        tzinfo=tz
    )
    # Аудит-фикс F4 (P2): нижняя граница окна. Раньше запрос грузил ВСЮ историю
    # интервалов участника (только верхняя граница), и compute_day замедлялся
    # линейно с ростом журнала, а close_catch_up — квадратично. Точная нижняя
    # граница — end_utc (не start_utc!): интервал попадает в день D
    # ⟺ он пересекает локальную полночь D, то есть
    # start_utc < полночь(D+1) И end_utc > полночь(D) — в UTC.
    # Это корректно и для интервалов, пересекающих полночь (T-05).
    lower_iso = day_start.astimezone(timezone.utc).isoformat(timespec="seconds")
    upper_iso = window_end.astimezone(timezone.utc).isoformat(timespec="seconds")

    rows = sess.execute(
        select(models.Interval, models.Session, models.Heartbeat)
        .join(models.Session, models.Interval.session_id == models.Session.session_id)
        .join(
            models.Heartbeat,
            models.Heartbeat.event_id == models.Interval.interval_id,
            isouter=True,
        )
        .where(models.Session.participant_id == participant_id)
        .where(models.Session.project_id == project.project_id)
        .where(models.Interval.end_utc > lower_iso)
        .where(models.Interval.start_utc < upper_iso)
    ).all()

    pieces: list[antifraud.Piece] = []
    agent_attached = True
    for iv, session, hb in rows:
        if not session.task_ref:
            flags.append("no_task_link")
        if not session.agent_attached:
            agent_attached = False
        start = parse_utc(iv.start_utc)
        end = parse_utc(iv.end_utc)
        cls = calc.CLASS_IDLE if not session.task_ref else iv.cls
        received = parse_utc(hb.received_at) if hb is not None else None
        for d, s, e in local_pieces(start, end, tz):
            if d == date_iso:
                pieces.append(
                    antifraud.Piece(
                        interval=calc.Interval(s, e, cls),
                        cls=cls,
                        start_dt=start,
                        end_dt=end,
                        signals=(hb.signals if hb is not None else None),
                        received_at=received,
                    )
                )
    flags = sorted(set(flags))
    return pieces, flags, agent_attached


def _day_window(project: models.Project, date_iso: str) -> tuple[str, str]:
    """UTC-границы локального дня проекта [00:00, 24:00)."""
    tz = ZoneInfo(project.timezone)
    day_start = datetime.fromisoformat(date_iso + "T00:00:00").replace(tzinfo=tz)
    next_date = (day_start + timedelta(days=1)).date()
    window_end = datetime.fromisoformat(next_date.isoformat() + "T00:00:00").replace(
        tzinfo=tz
    )
    return (
        day_start.astimezone(timezone.utc).isoformat(timespec="seconds"),
        window_end.astimezone(timezone.utc).isoformat(timespec="seconds"),
    )


def _no_output_flag(
    sess: Session,
    project: models.Project,
    participant_id: str,
    date_iso: str,
    pieces: list[antifraud.Piece],
    paid_hours: Decimal,
) -> list[str]:
    """time-accounting.md §флаги: >3 оплач. ч при нуле коммитов/диффов/инструментов.

    Флаг не меняет начисление. Учитываются только факты, привязанные к
    ветке/задаче сессий этого участника, и tool_calls из сигналов heartbeat.
    """
    if paid_hours <= Decimal("3"):
        return []
    tool_calls = 0
    for piece in pieces:
        try:
            tool_calls += max(0, int((piece.signals or {}).get("tool_calls", 0) or 0))
        except (TypeError, ValueError):
            continue
    lower_iso, upper_iso = _day_window(project, date_iso)
    rows = sess.execute(
        select(models.Session.branch, models.Session.task_ref)
        .join(models.Interval, models.Interval.session_id == models.Session.session_id)
        .where(models.Session.participant_id == participant_id)
        .where(models.Session.project_id == project.project_id)
        .where(models.Interval.end_utc > lower_iso)
        .where(models.Interval.start_utc < upper_iso)
    ).all()
    branches = {row.branch for row in rows if row.branch}
    task_refs = {connectors.task_key(row.task_ref) for row in rows if row.task_ref}
    activity = connectors.output_activity(
        sess, project.project_id, lower_iso, upper_iso, branches, task_refs
    )
    outputs = tool_calls + activity["commits"] + activity["pull_requests"] + activity["diff_lines"]
    return [] if outputs else ["no_output"]


def _day_share(rec: models.DayRecord) -> Decimal:
    """Доля дня: новое поле share, иначе legacy share_bp."""
    raw = getattr(rec, "share", None)
    if raw not in (None, "", "0"):
        try:
            return Decimal(str(raw))
        except ArithmeticError:
            pass
    try:
        return Decimal(str(rec.share_bp or "0")) / 10000
    except ArithmeticError:
        return ZERO


def _share_deltas(sess: Session, day_ids: list[str] | None = None) -> dict[str, Decimal]:
    """Сумма delta_share по корректировкам (append-only)."""
    stmt = select(models.Adjustment.day_id, models.Adjustment.delta_share)
    if day_ids is not None:
        if not day_ids:
            return {}
        stmt = stmt.where(models.Adjustment.day_id.in_(day_ids))
    result: dict[str, Decimal] = {}
    for day_id, delta in sess.execute(stmt).all():
        try:
            result[day_id] = result.get(day_id, ZERO) + Decimal(str(delta or "0"))
        except ArithmeticError:
            continue
    return result


def base_share_total(
    sess: Session, project_id: str, *, exclude_day_id: str | None = None
) -> Decimal:
    """Сумма принятых базовых долей проекта (без pending и порога)."""
    rows = sess.execute(
        select(models.DayRecord.day_id, models.DayRecord.share, models.DayRecord.share_bp)
        .where(models.DayRecord.project_id == project_id)
        .where(models.DayRecord.closed == 1)
    ).all()
    deltas = _share_deltas(sess, [row.day_id for row in rows])
    total = ZERO
    for day_id, share, share_bp in rows:
        if exclude_day_id is not None and day_id == exclude_day_id:
            continue
        try:
            value = Decimal(str(share)) if share not in (None, "", "0") else (
                Decimal(str(share_bp or "0")) / 10000
            )
        except ArithmeticError:
            value = ZERO
        total += value + deltas.get(day_id, ZERO)
    return total


def free_base_share(
    sess: Session, project_id: str, *, exclude_day_id: str | None = None
) -> Decimal:
    """Свободный остаток до 100% для новых базовых долей."""
    return max(ZERO, ONE - base_share_total(sess, project_id, exclude_day_id=exclude_day_id))


def _cross_project_overlap(
    sess: Session,
    project: models.Project,
    participant_id: str,
    date_iso: str,
    pieces: list[antifraud.Piece],
) -> bool:
    """Есть ли у участника сессия другого проекта, пересекающаяся по времени."""
    if not pieces:
        return False
    lower_iso, upper_iso = _day_window(project, date_iso)
    rows = sess.execute(
        select(models.Interval.start_utc, models.Interval.end_utc)
        .join(models.Session, models.Interval.session_id == models.Session.session_id)
        .where(models.Session.participant_id == participant_id)
        .where(models.Session.project_id != project.project_id)
        .where(models.Interval.end_utc > lower_iso)
        .where(models.Interval.start_utc < upper_iso)
    ).all()
    if not rows:
        return False
    current = [(piece.start_dt, piece.end_dt) for piece in pieces]
    for start_iso, end_iso in rows:
        start = parse_utc(start_iso)
        end = parse_utc(end_iso)
        for cur_start, cur_end in current:
            if start < cur_end and cur_start < end:
                return True
    return False


def compute_day(
    sess: Session,
    project: models.Project,
    participant_id: str,
    date_iso: str,
) -> dict:
    """Расчет дня без записи в БД (preview). Время — calc, доля — equity."""
    parse_date(date_iso)
    pol, calc_pol, params = load_policy(sess, project.project_id)
    pieces, flags, agent_attached = day_intervals(
        sess, project, participant_id, date_iso
    )

    raw, fraud_flags = antifraud.apply(
        pieces,
        night_spike_hours=policy_float(params, "night_spike_hours", 6.0),
        max_clock_skew_sec=policy_float(params, "max_clock_skew_sec", 120.0),
        grace_hours=settings.grace_hours,
    )
    flags = flags + fraud_flags
    rate_cents, rate_version = project_rate_for(
        sess, project.project_id, participant_id, date_iso
    )
    valuation_rub, valuation_version = valuation_for(
        sess, project.project_id, date_iso
    )
    day_policy = calc.Policy(
        rate_cents_per_hour=rate_cents,
        valuation_rub=valuation_rub,
        daily_cap_hours=calc_pol.daily_cap_hours,
        cash_share_pct=calc_pol.cash_share_pct,
    )
    try:
        result = calc.calc_day(raw, day_policy)
    except calc.CalcError as err:
        raise DomainError(err.code, err.message) from err
    flags = flags + _no_output_flag(
        sess, project, participant_id, date_iso, pieces, result.paid_hours
    )
    if _cross_project_overlap(sess, project, participant_id, date_iso, pieces):
        flags.append("cross_project_overlap")

    cash_cents, equity_cents = calc.cash_split(
        result.amount_cents, day_policy.cash_share_pct
    )
    requested_share = (
        Decimal(equity_cents) / 100 / Decimal(valuation_rub)
    )
    existing = find_day_record(sess, project, participant_id, date_iso)
    free = free_base_share(
        sess,
        project.project_id,
        exclude_day_id=existing.day_id if existing is not None else None,
    )
    accepted_share = min(requested_share, free)
    pending_share = max(ZERO, requested_share - accepted_share)
    accepted_share = equity.quantize_share(accepted_share)
    pending_share = equity.quantize_share(pending_share)
    if accepted_share == ZERO:
        accepted_share = ZERO
    if pending_share == ZERO:
        pending_share = ZERO
    if pending_share > ZERO:
        flags.append("cap_pending")
    share_bp = (accepted_share * 10000).quantize(Decimal("0.0001"))
    share_pct = (accepted_share * 100).quantize(Decimal("0.0001"))
    pending_pct = (pending_share * 100).quantize(Decimal("0.0001"))

    return {
        "participant_id": participant_id,
        "date": date_iso,
        "tz": project.timezone,
        "paid_hours": str(result.paid_hours),
        "paid_seconds": result.paid_seconds,
        "amount_cents": result.amount_cents,
        "amount_rub": str(result.amount_rub),
        "cash_cents": cash_cents,
        "equity_cents": equity_cents,
        "rate_cents": rate_cents,
        "rate_rub": str(Decimal(rate_cents) / 100),
        "rate_version": rate_version,
        "valuation_rub": valuation_rub,
        "valuation_version": valuation_version,
        "requested_share": str(requested_share),
        "share": str(accepted_share),
        "share_pct": str(share_pct),
        "share_bp": str(share_bp),
        "pending_share": str(pending_share),
        "pending_pct": str(pending_pct),
        "cap_unmet": "0",
        "vmax_rub": valuation_rub,
        "free_base_share": str(free),
        "flags": sorted(set(flags + result.flags)),
        "breakdown": result.breakdown,
        "intervals_raw": len(raw),
        "policy_version": pol.policy_version,
        "agent_attached": agent_attached,
        "cash_share_pct": day_policy.cash_share_pct,
    }


def _payload_sha(participant_id: str, date_iso: str, computed: dict) -> str:
    payload = json.dumps(
        {
            "participant": participant_id,
            "date": date_iso,
            "paid_seconds": computed["paid_seconds"],
            "amount_cents": computed["amount_cents"],
            "equity_cents": computed.get("equity_cents", 0),
            "rate_cents": computed.get("rate_cents", 0),
            "valuation_rub": computed.get("valuation_rub", 0),
            "share": computed.get("share", "0"),
            "pending_share": computed.get("pending_share", "0"),
            "flags": computed["flags"],
            "breakdown": computed["breakdown"],
        },
        sort_keys=True,
        ensure_ascii=False,
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _recompute_adjustment_id(
    day_id: str, sha: str, effective_cents: int | None = None
) -> str:
    """Детерминированный id компенсации пересчета: идемпотентность (ADR-0021).

    Базовый ключ — day_id|sha. Если та же компенсация уже была, но база
    успела измениться (возврат данных после другой компенсации), добавляется
    суффикс эффективной суммы — отдельная обратная запись.
    """
    key = f"{day_id}|{sha}"
    if effective_cents is not None:
        key = f"{key}|{effective_cents}"
    return f"adj-recalc-{hashlib.sha256(key.encode('utf-8')).hexdigest()[:24]}"


def _compensate_reclose(
    sess: Session,
    project: models.Project,
    rec: models.DayRecord,
    computed: dict,
    sha: str,
) -> dict:
    """Пересчет закрытого дня: запись не меняется, разница — adjustment.

    ADR-0021: принятое начисление неизменяемо. Если поздние события в грейсе
    изменили расчет, создается компенсирующая запись на дельту (append-only);
    повторный пересчет с тем же sha идемпотентен по детерминированному id.
    """
    adjustments = sess.scalars(
        select(models.Adjustment).where(models.Adjustment.day_id == rec.day_id)
    ).all()
    effective_cents = rec.amount_cents + sum(a.delta_cents for a in adjustments)
    effective_share = _day_share(rec) + sum(
        (Decimal(str(a.delta_share or "0")) for a in adjustments), ZERO
    )
    computed_share = Decimal(str(computed.get("share", "0")))
    share_unchanged = computed_share == effective_share
    base_id = _recompute_adjustment_id(rec.day_id, sha)
    existing = sess.get(models.Adjustment, base_id)
    if (
        existing is not None
        and computed["amount_cents"] == effective_cents
        and share_unchanged
    ):
        result = get_day(sess, project, rec.participant_id, rec.date)
        result.update(
            {
                "status": "duplicate_compensation",
                "adjustment_id": base_id,
                "delta_cents": existing.delta_cents,
                "delta_share": existing.delta_share,
                "recomputed_amount_cents": computed["amount_cents"],
                "recomputed_paid_seconds": computed["paid_seconds"],
                "recomputed_sha256": sha,
            }
        )
        return result

    if (
        existing is None
        and sha == rec.sha256_input
        and computed["amount_cents"] == effective_cents
        and share_unchanged
    ):
        result = get_day(sess, project, rec.participant_id, rec.date)
        result.update(
            {
                "status": "duplicate",
                "sha256": rec.sha256_input,
                "recomputed_sha256": sha,
            }
        )
        return result

    # База изменилась после прежней компенсации (например, возврат данных):
    # отдельный id, чтобы append-only история сохранила обратную запись.
    adj_id = (
        base_id
        if existing is None
        else _recompute_adjustment_id(rec.day_id, sha, effective_cents)
    )
    already = sess.get(models.Adjustment, adj_id)
    if already is not None:
        result = get_day(sess, project, rec.participant_id, rec.date)
        result.update(
            {
                "status": "duplicate_compensation",
                "adjustment_id": adj_id,
                "delta_cents": already.delta_cents,
                "delta_share": already.delta_share,
                "recomputed_amount_cents": computed["amount_cents"],
                "recomputed_paid_seconds": computed["paid_seconds"],
                "recomputed_sha256": sha,
            }
        )
        return result

    delta_cents = computed["amount_cents"] - effective_cents
    delta_share = equity.quantize_share(computed_share - effective_share)
    now_iso = datetime.now(timezone.utc).isoformat(timespec="seconds")
    sess.add(
        models.Adjustment(
            adjustment_id=adj_id,
            day_id=rec.day_id,
            delta_cents=delta_cents,
            delta_share=str(delta_share),
            reason=(
                "автоматическая компенсация пересчета закрытого дня: "
                f"sha {rec.sha256_input[:12]}… → {sha[:12]}…, "
                f"часы {rec.paid_seconds} → {computed['paid_seconds']}, "
                f"доля {effective_share} → {computed_share}"
            ),
            approved_by="system-late-events",
            created_at=now_iso,
        )
    )
    # Флаги только добавляются: исходные доказательства не удаляются.
    known_flags = {
        f.code
        for f in sess.scalars(
            select(models.Flag).where(models.Flag.day_id == rec.day_id)
        ).all()
    }
    for code in computed["flags"]:
        if code not in known_flags:
            sess.add(
                models.Flag(
                    day_id=rec.day_id,
                    code=code,
                    detail=computed["breakdown"].get("note"),
                )
            )
    try:
        sess.commit()
    except IntegrityError:
        # Параллельный пересчет создал ту же детерминированную компенсацию.
        sess.rollback()
        duplicate = sess.get(models.Adjustment, adj_id)
        if duplicate is None:
            raise
        result = get_day(sess, project, rec.participant_id, rec.date)
        result.update(
            {
                "status": "duplicate_compensation",
                "adjustment_id": adj_id,
                "delta_cents": duplicate.delta_cents,
                "delta_share": duplicate.delta_share,
                "recomputed_amount_cents": computed["amount_cents"],
                "recomputed_paid_seconds": computed["paid_seconds"],
                "recomputed_sha256": sha,
            }
        )
        return result
    audit_log.record(
        sess,
        actor="system-dayclose",
        entity="day_records",
        entity_id=rec.day_id,
        action="day.reclose_compensated",
        old_value={
            "sha256": rec.sha256_input,
            "paid_seconds": rec.paid_seconds,
            "amount_cents": rec.amount_cents,
            "share": str(effective_share),
            "effective_amount_cents": effective_cents,
        },
        new_value={
            "sha256": sha,
            "paid_seconds": computed["paid_seconds"],
            "amount_cents": computed["amount_cents"],
            "delta_cents": delta_cents,
            "delta_share": str(delta_share),
            "adjustment_id": adj_id,
        },
        meta={"reason": "late_events_or_recompute", "day_id": rec.day_id},
        tenant_id=project.tenant_id,
        project_id=project.project_id,
    )
    result = get_day(sess, project, rec.participant_id, rec.date)
    result.update(
        {
            "status": "compensated",
            "adjustment_id": adj_id,
            "delta_cents": delta_cents,
            "delta_share": str(delta_share),
            "recomputed_amount_cents": computed["amount_cents"],
            "recomputed_paid_seconds": computed["paid_seconds"],
            "recomputed_sha256": sha,
        }
    )
    return result


def close_day(
    sess: Session,
    project: models.Project,
    participant_id: str,
    date_iso: str,
) -> dict:
    """Закрытие дня (ADR-0017, ADR-0021): запись неизменяема после закрытия.

    Идемпотентный повтор с тем же расчетом возвращает duplicate. Если после
    закрытия пришли события в грейсе и пересчет изменился — создается
    компенсирующая запись (adjustment), а day_record не перезаписывается.
    """
    # M9.1: лицензия invalid/expired блокирует новые закрытия; чтение,
    # экспорт и снятие системы не блокируются («данные клиента — у клиента»).
    parse_date(date_iso)
    # День закрывается только после локальной полуночи (ADR-0017): иначе
    # можно вручную закрыть еще не закончившийся день и начислить будущие
    # интервалы. Автоматический close_catch_up и так закрывает только прошлое.
    today_local = datetime.now(ZoneInfo(project.timezone)).date().isoformat()
    if date_iso >= today_local:
        raise DomainError(
            "day_not_finished",
            f"день {date_iso} еще не закончился в поясе {project.timezone} "
            f"(сегодня {today_local}) — закрытие после 00:00",
            status=422,
        )
    _license_guard()
    computed = compute_day(sess, project, participant_id, date_iso)
    rec = find_day_record(sess, project, participant_id, date_iso)
    day_id = rec.day_id if rec is not None else day_id_for(project, participant_id, date_iso)
    cash_cents = computed["cash_cents"]
    equity_cents = computed["equity_cents"]
    sha = _payload_sha(participant_id, date_iso, computed)

    if rec is not None and rec.project_id and rec.project_id != project.project_id:
        raise DomainError(
            "day_other_project",
            f"день {day_id} уже принадлежит проекту {rec.project_id!r}",
            status=409,
        )
    if rec is not None and rec.closed:
        return _compensate_reclose(sess, project, rec, computed, sha)
    if rec is None:
        rec = models.DayRecord(day_id=day_id)
        sess.add(rec)
    rec.participant_id = participant_id
    rec.project_id = project.project_id
    rec.date = date_iso
    rec.tz = computed["tz"]
    rec.paid_seconds = computed["paid_seconds"]
    rec.amount_cents = computed["amount_cents"]
    rec.cash_cents = cash_cents
    rec.equity_cents = equity_cents
    rec.rate_cents = computed["rate_cents"]
    rec.valuation_rub = computed["valuation_rub"]
    rec.share = computed["share"]
    rec.share_bp = computed["share_bp"]
    rec.vmax_rub = computed["vmax_rub"]
    rec.pending_share = computed["pending_share"]
    rec.cap_unmet = computed.get("cap_unmet", "0")
    rec.rate_version = computed["rate_version"]
    rec.valuation_version = computed["valuation_version"]
    rec.policy_version = computed["policy_version"]
    rec.sha256_input = sha
    rec.closed = 1
    # M8.4: момент закрытия (ISO UTC) — метрика задержки закрытия дня.
    # При повторном закрытии (идемпотентном) не перезаписываем первую запись:
    # closed_at = min(существующий, текущий).
    now_iso = datetime.now(timezone.utc).isoformat(timespec="seconds")
    if rec.closed_at is None or now_iso < rec.closed_at:
        rec.closed_at = now_iso

    sess.query(models.Flag).filter(models.Flag.day_id == day_id).delete()
    for code in computed["flags"]:
        sess.add(
            models.Flag(
                day_id=day_id, code=code, detail=computed["breakdown"].get("note")
            )
        )
    try:
        sess.commit()
    except IntegrityError:
        # Два воркера закрыли один день одновременно: один вставил запись,
        # второй получил конфликт PK. Победитель уже зафиксировал неизменяемый
        # день, поэтому второй идет обычным путем компенсации/duplicate.
        sess.rollback()
        rec2 = find_day_record(sess, project, participant_id, date_iso)
        if rec2 is not None and rec2.closed:
            return _compensate_reclose(sess, project, rec2, computed, sha)
        raise

    # M6.1: дайджест дня сразу после закрытия — в очередь уведомлений.
    # Сеть (SMTP/webhook) не вызывается здесь: доставка не должна задерживать
    # фиксацию начисления; ее выполняет фоновая задача API/планировщик.
    notification_id = None
    try:
        from . import digest, notify  # локальный импорт: digest зависит от service

        d = digest.day_digest(sess, project, participant_id, date_iso)
        notification_id = notify.on_day_closed(
            sess,
            project,
            participant_id,
            date_iso,
            text=digest.render_day_digest(d),
            payload=d,
        )
    except Exception:  # noqa: BLE001 — закрытие дня важнее дайджеста
        log.exception("не удалось поставить дайджест дня %s в очередь", day_id)

    # ADR-0027 R4.2: при нехватке лимита 100% директор получает уведомление.
    if Decimal(computed.get("pending_share", "0")) > ZERO:
        try:
            from . import notify

            notify.queue(
                sess,
                kind="cap_pending",
                recipient="director",
                payload={
                    "project_id": project.project_id,
                    "participant_id": participant_id,
                    "date": date_iso,
                    "pending_share": computed["pending_share"],
                    "pending_pct": computed.get("pending_pct", "0"),
                    "share": computed["share"],
                },
                text=(
                    f"Лимит 100% в проекте {project.project_id}: день {date_iso} "
                    f"участника {participant_id} начислил {computed['share']} доли, "
                    f"{computed['pending_share']} ожидает решения директора."
                ),
                tenant_id=project.tenant_id,
                project_id=project.project_id,
            )
        except Exception:  # noqa: BLE001
            log.exception("не удалось уведомить директора о cap_pending %s", day_id)

    return {
        **computed,
        "day_id": day_id,
        "sha256": sha,
        "closed": True,
        "notification_id": notification_id,
    }


def get_day(
    sess: Session,
    project: models.Project,
    participant_id: str,
    date_iso: str,
) -> dict:
    """Чтение дня: закрытый — из БД (неизменяемый), незакрытый — preview."""
    parse_date(date_iso)
    rec = find_day_record(sess, project, participant_id, date_iso)
    day_id = rec.day_id if rec is not None else day_id_for(project, participant_id, date_iso)
    if rec is not None and rec.closed:
        flags = [
            f.code
            for f in sess.scalars(
                select(models.Flag).where(models.Flag.day_id == day_id)
            )
        ]
        # M6.4: корректировки (append-only) и статус спора поверх закрытого дня
        adj_rows = sess.scalars(
            select(models.Adjustment).where(models.Adjustment.day_id == day_id)
        ).all()
        dispute_rows = sess.scalars(
            select(models.Dispute).where(models.Dispute.day_id == day_id)
        ).all()
        delta = sum(a.delta_cents for a in adj_rows)
        delta_share = sum(
            (Decimal(str(a.delta_share or "0")) for a in adj_rows), ZERO
        )
        day_share = _day_share(rec)
        effective_share = day_share + delta_share
        vmax_rub = rec.vmax_rub or rec.valuation_rub or 0
        today_local = datetime.now(ZoneInfo(project.timezone)).date().isoformat()
        current_valuation, _ = valuation_for(
            sess, project.project_id, today_local
        )
        current_rub = effective_share * Decimal(max(current_valuation, vmax_rub))
        return {
            "participant_id": rec.participant_id,
            "date": rec.date,
            "tz": rec.tz,
            "paid_hours": str(Decimal(rec.paid_seconds) / calc.H),
            "paid_seconds": rec.paid_seconds,
            "amount_cents": rec.amount_cents,
            "amount_rub": str(Decimal(rec.amount_cents) / 100),
            "adjustments": [
                {"adjustment_id": a.adjustment_id, "delta_cents": a.delta_cents,
                 "delta_share": a.delta_share,
                 "reason": a.reason, "approved_by": a.approved_by}
                for a in adj_rows
            ],
            "adjustments_delta_cents": delta,
            "adjustments_delta_share": str(delta_share),
            "effective_amount_cents": rec.amount_cents + delta,
            "effective_amount_rub": str(Decimal(rec.amount_cents + delta) / 100),
            "disputes": [
                {"dispute_id": d.dispute_id, "status": d.status,
                 "interval_refs": d.interval_refs or []}
                for d in dispute_rows
            ],
            "rate_cents": rec.rate_cents,
            "rate_rub": str(Decimal(rec.rate_cents or 0) / 100),
            "valuation_rub": rec.valuation_rub,
            "current_valuation_rub": current_valuation,
            "vmax_rub": vmax_rub,
            "share": str(effective_share),
            "share_pct": str((effective_share * 100).quantize(Decimal("0.0001"))),
            "share_bp": rec.share_bp,
            "pending_share": rec.pending_share or "0",
            "pending_pct": str(
                (Decimal(rec.pending_share or "0") * 100).quantize(Decimal("0.0001"))
            ),
            "cap_unmet": rec.cap_unmet or "0",
            "current_rub": str(current_rub.quantize(Decimal("0.01"))),
            "flags": sorted(flags),
            "rate_version": rec.rate_version,
            "valuation_version": rec.valuation_version,
            "policy_version": rec.policy_version,
            "sha256": rec.sha256_input,
            "closed": True,
        }
    computed = compute_day(sess, project, participant_id, date_iso)
    computed["closed"] = False
    return computed


# ---------- проектная доля (ADR-0027) ----------


def _share_text(value: Decimal) -> str:
    """Decimal доли без экспоненты: ноль — «0», иначе обычная запись."""
    if value == ZERO:
        return "0"
    return format(value.normalize(), "f")


def project_equity(
    sess: Session,
    project: models.Project,
    as_of_date: str | None = None,
) -> dict:
    """Текущая проектная сводка: доли, рубли, Vmax, pending, cap_unmet.

    Базовая доля — сумма зафиксированных `share` с учётом компенсаций.
    Текущая доля считается от текущей оценки с рублёвым порогом по каждому
    дню и жёстким лимитом 100%. Доля основателя — остаток.
    """
    date_iso = as_of_date or datetime.now(ZoneInfo(project.timezone)).date().isoformat()
    parse_date(date_iso)
    valuation_rub, valuation_version = valuation_for(
        sess, project.project_id, date_iso
    )
    rows = sess.scalars(
        select(models.DayRecord)
        .where(models.DayRecord.project_id == project.project_id)
        .where(models.DayRecord.closed == 1)
        .where(models.DayRecord.date <= date_iso)
        .order_by(models.DayRecord.date)
    ).all()
    deltas = _share_deltas(sess, [rec.day_id for rec in rows])
    valuation_history = sess.execute(
        select(models.ProjectValuation.effective_from, models.ProjectValuation.value_rub)
        .where(models.ProjectValuation.project_id == project.project_id)
        .where(models.ProjectValuation.effective_from <= date_iso)
        .order_by(models.ProjectValuation.effective_from)
    ).all()

    entries_by_participant: dict[str, list[equity.EquityEntry]] = {}
    pending_by_participant: dict[str, Decimal] = {}
    for rec in rows:
        share = _day_share(rec) + deltas.get(rec.day_id, ZERO)
        pending = Decimal(str(rec.pending_share or "0"))
        pending_by_participant[rec.participant_id] = (
            pending_by_participant.get(rec.participant_id, ZERO) + pending
        )
        if share <= ZERO:
            entries_by_participant.setdefault(rec.participant_id, [])
            continue
        vmax = rec.vmax_rub or rec.valuation_rub or valuation_rub
        # Переоценка не переписывает день, но поднимает его Vmax: максимум
        # оценки с даты дня до as_of (ADR-0027 R2.2).
        for vdate, vvalue in valuation_history:
            if vdate >= rec.date and vvalue > vmax:
                vmax = vvalue
        entries_by_participant.setdefault(rec.participant_id, []).append(
            equity.EquityEntry(
                entry_id=rec.day_id,
                date=rec.date,
                rate_rub=Decimal(rec.rate_cents or 0) / 100,
                hours=Decimal(rec.paid_seconds) / calc.H,
                share=share,
                valuation_rub=Decimal(rec.valuation_rub or valuation_rub),
                vmax_rub=Decimal(vmax),
                amount_rub=Decimal(rec.equity_cents or 0) / 100,
            )
        )

    view = equity.project_positions(
        entries_by_participant, Decimal(valuation_rub)
    )
    stored_unmet = sum(
        (
            Decimal(str(row.unmet_share or "0"))
            for row in sess.scalars(
                select(models.EquityAdjustment)
                .where(models.EquityAdjustment.project_id == project.project_id)
                .where(models.EquityAdjustment.date <= date_iso)
            ).all()
        ),
        ZERO,
    )
    pending_total = sum(pending_by_participant.values(), ZERO)
    participants = []
    for position in view.participants:
        pending = pending_by_participant.get(position.participant_id, ZERO)
        participants.append(
            {
                "participant_id": position.participant_id,
                "base_share": _share_text(position.base_share),
                "current_share": _share_text(position.current_share),
                "current_pct": str(
                    (position.current_share * 100).quantize(Decimal("0.0001"))
                ),
                "current_rub": str(position.current_rub.quantize(Decimal("0.01"))),
                "cap_unmet": _share_text(position.cap_unmet),
                "cap_unmet_pct": str(
                    (position.cap_unmet * 100).quantize(Decimal("0.0001"))
                ),
                "pending_share": _share_text(pending),
                "pending_pct": str(
                    (pending * 100).quantize(Decimal("0.0001"))
                ),
            }
        )
    return {
        "project_id": project.project_id,
        "as_of": date_iso,
        "valuation_rub": valuation_rub,
        "valuation_version": valuation_version,
        "base_share": _share_text(view.base_share_total),
        "developer_share": _share_text(view.developer_share),
        "developer_pct": str(
            (view.developer_share * 100).quantize(Decimal("0.0001"))
        ),
        "founder_share": _share_text(view.founder_share),
        "founder_pct": str((view.founder_share * 100).quantize(Decimal("0.0001"))),
        "free_base_share": _share_text(view.free_base_share),
        "free_base_pct": str(
            (view.free_base_share * 100).quantize(Decimal("0.0001"))
        ),
        "cap_unmet": _share_text(view.cap_unmet),
        "cap_unmet_pct": str(
            (view.cap_unmet * 100).quantize(Decimal("0.0001"))
        ),
        "stored_cap_unmet": _share_text(stored_unmet),
        "pending_share": _share_text(pending_total),
        "pending_pct": str((pending_total * 100).quantize(Decimal("0.0001"))),
        "participants": participants,
    }


def record_cap_adjustments(
    sess: Session, project: models.Project, valuation_row: models.ProjectValuation
) -> list[str]:
    """Зафиксировать cap_unmet после переоценки (append-only, идемпотентно)."""
    view = project_equity(sess, project, valuation_row.effective_from)
    ids: list[str] = []
    for participant in view["participants"]:
        unmet = Decimal(participant["cap_unmet"])
        if unmet <= ZERO:
            continue
        key = (
            f"{project.project_id}|{valuation_row.effective_from}|"
            f"{participant['participant_id']}|{participant['current_share']}|{unmet}"
        )
        adjustment_id = (
            "eqadj-" + hashlib.sha256(key.encode("utf-8")).hexdigest()[:24]
        )
        if sess.get(models.EquityAdjustment, adjustment_id) is not None:
            ids.append(adjustment_id)
            continue
        requested = Decimal(participant["current_share"]) + unmet
        sess.add(
            models.EquityAdjustment(
                adjustment_id=adjustment_id,
                project_id=project.project_id,
                participant_id=participant["participant_id"],
                date=valuation_row.effective_from,
                valuation_rub=valuation_row.value_rub,
                requested_share=_share_text(requested),
                allocated_share=participant["current_share"],
                unmet_share=participant["cap_unmet"],
                reason=(
                    "лимит 100% при переоценке: порог требует больше "
                    f"свободного остатка (V={valuation_row.value_rub} ₽)"
                ),
                created_at=datetime.now(timezone.utc).isoformat(timespec="seconds"),
            )
        )
        ids.append(adjustment_id)
    return ids
