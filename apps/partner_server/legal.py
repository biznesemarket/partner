"""Юридический модуль (M7, legal-module.md): опциональный блок поверх учета.

Принцип модуля (legal-module.md §1): продукт полностью работает при
legal.enabled: false — учет, дайджесты, споры и снапшоты ни от чего
юридического не зависят. Юридические обещания живут в договорах, не в коде
(§5, красная линия): код знает только «расчетную долю / долю-баллы».

M7.1 снапшоты долей: раз в месяц итоги закрепляются — payload_json +
sha256 (canonical JSON) + git-якорь. Снапшот append-only: повтор за тот
же месяц с измененными числами — конфликт snapshot_conflict.
M7.2 экспорт юристу: один bundle — политика без персональных данных,
снапшоты, гейты, вопросы юристу, шаблоны документов (M7.4, редакционные,
без логики).
M7.3 гейты G-01…G-09: включение legal.enabled: true возможно только при
всех снятых гейтах; иначе отказ с перечнем незакрытых.
"""
from __future__ import annotations

import calendar
import contextlib
import hashlib
import json
import os
import pathlib
import re
import subprocess
import tempfile
import time
import uuid
from collections.abc import Iterator
from datetime import datetime, timezone
from decimal import Decimal

import yaml
from sqlalchemy import select
from sqlalchemy.orm import Session

from . import models, notify, pdf, service
from .config import settings

# ---------- M7.3: гейты G-01…G-09 (legal-module.md §5) ----------

GATES: dict[str, dict] = {
    "G-01": {"subject": "Денежная часть вознаграждения (cash_share_pct)", "priority": "P0"},
    "G-02": {"subject": "Конструкция обещания доли (фантомная доля в договоре)", "priority": "P0"},
    "G-03": {"subject": "Публичные формулировки продукта и сайта", "priority": "P1"},
    "G-04": {"subject": "Хранение и защита данных", "priority": "P0"},
    "G-05": {"subject": "Договорная база участника (договор + CLA + NDA)", "priority": "P0"},
    "G-06": {"subject": "Налоги (НДФЛ, взносы, УСН-ограничения)", "priority": "P0"},
    "G-07": {"subject": "Персональные данные и трансграничная передача", "priority": "P0"},
    "G-08": {"subject": "Пакет фиксации (создание нового ООО по снапшоту)", "priority": "P2"},
    "G-09": {"subject": "Шаблоны писем и дополнений: версия и утверждение юристом", "priority": "P1"},
}

# Вопросы юристу — постоянный список пакета экспорта (legal-module.md §7)
QUESTIONS_TO_LAWYER = [
    "Подтвердите конструкцию фантомной доли (доля-баллы) в договоре участника: "
    "не является ли она обещанием доли в ООО до фиксации (красная линия §5)?",
    "Формулировки денежной части: cash_share_pct выплачивается как гонорар "
    "или как часть вклада — какой договор нужен для каждой трактовки (G-01)?",
    "Налоговый режим начислений времени × ставка: НДФЛ и взносы при "
    "выплате cash, момент признания для доли-баллов (G-06)?",
    "Достаточно ли CLA до первого принятого вклада для ст. 1296 ГК РФ "
    "(отчуждение исключительных прав заказчику) (G-05, §6)?",
    "Порядок фиксации по месячному снапшоту при создании ООО: договор "
    "участников / корпоративный договор / опционные соглашения — какие из "
    "них обязательны в нашей юрисдикции (G-08)?",
    "Требуется ли уведомление Роскомнадзора и допустима ли трансграничная "
    "передача при текущей схеме хранения (G-07)?",
]


class LegalError(service.DomainError):
    """Ошибка юридического модуля — тот же контракт, что у сервисных ошибок."""


@contextlib.contextmanager
def _state_lock(path: pathlib.Path, *, timeout: float = 5.0) -> Iterator[None]:
    """Межпроцессная блокировка read-modify-write для legal.yaml (T-04).

    Блокируется отдельный `.lock`-файл, чтобы атомарная замена самого
    legal.yaml не ломала удерживаемый дескриптор. Ожидание ограничено:
    вместо зависания API получает `legal_state_busy` (409).
    """
    lock_path = path.with_name(path.name + ".lock")
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    handle = lock_path.open("a+b")
    try:
        if handle.tell() == 0:
            handle.write(b"0")
            handle.flush()
        deadline = time.monotonic() + timeout
        while True:
            try:
                if os.name == "nt":
                    import msvcrt

                    handle.seek(0)
                    msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
                else:
                    import fcntl

                    fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except OSError as err:
                if time.monotonic() >= deadline:
                    raise LegalError(
                        "legal_state_busy",
                        f"{path.name} занят другим обновлением; повторите позже",
                    ) from err
                time.sleep(0.02)
        try:
            yield
        finally:
            try:
                if os.name == "nt":
                    import msvcrt

                    handle.seek(0)
                    msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
                else:
                    import fcntl

                    fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
            except OSError:
                pass
    finally:
        handle.close()


def _replace_with_retry(src: str, dst: pathlib.Path, *, timeout: float = 5.0) -> None:
    """os.replace с коротким retry: на Windows читатель может держать файл."""
    deadline = time.monotonic() + timeout
    while True:
        try:
            os.replace(src, dst)
            return
        except PermissionError:
            if time.monotonic() >= deadline:
                raise
            time.sleep(0.02)


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def default_state() -> dict:
    """Свежее состояние: модуль выключен, все гейты открыты."""
    return {
        "legal": {
            "enabled": False,
            "enabled_at": None,
            "enabled_by": None,
            # Шаблоны документов: без утверждения юристом PDF не генерируется.
            "template_version": None,
            "approved_by_lawyer": False,
            "approved_at": None,
            "pdf_enabled": False,
        },
        "gates": {
            gid: {"status": "open", "evidence": "", "actor": None, "updated_at": None}
            for gid in GATES
        },
    }


def load_state(path: pathlib.Path) -> dict:
    """Чтение состояния; отсутствующий или битый файл = состояние по умолчанию."""
    raw: str | None = None
    for attempt in range(6):
        try:
            raw = path.read_text(encoding="utf-8")
            break
        except PermissionError:
            # Windows: замена файла может кратко пересечься с чтением.
            if attempt == 5:
                return default_state()
            time.sleep(0.01)
        except OSError:
            return default_state()
    try:
        data = yaml.safe_load(raw)
    except yaml.YAMLError:
        return default_state()
    if not isinstance(data, dict):
        return default_state()
    state = default_state()
    legal = data.get("legal") or {}
    state["legal"].update(
        {
            k: legal.get(k)
            for k in (
                "enabled",
                "enabled_at",
                "enabled_by",
                "template_version",
                "approved_by_lawyer",
                "approved_at",
                "pdf_enabled",
            )
        }
    )
    gates_in = data.get("gates") or {}
    for gid, entry in state["gates"].items():
        src = gates_in.get(gid) or {}
        entry.update(
            {k: src.get(k) for k in ("status", "evidence", "actor", "updated_at")}
        )
    return state


def save_state(path: pathlib.Path, state: dict) -> None:
    """Атомарная запись состояния: tmp-файл в том же каталоге + os.replace."""
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = yaml.safe_dump(state, allow_unicode=True, sort_keys=True)
    fd, tmp_name = tempfile.mkstemp(
        prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent)
    )
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(payload)
            handle.flush()
            os.fsync(handle.fileno())
        if path.exists():
            os.chmod(tmp_name, path.stat().st_mode & 0o777)
        _replace_with_retry(tmp_name, path)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(tmp_name)
        raise


def gate_report(state: dict) -> list[dict]:
    """Отчет по гейтам для API/CLI: предмет и приоритет — из GATES."""
    report = []
    for gid, meta in GATES.items():
        entry = state["gates"].get(gid, {})
        report.append(
            {
                "gate_id": gid,
                "subject": meta["subject"],
                "priority": meta["priority"],
                "status": entry.get("status") or "open",
                "evidence": entry.get("evidence") or "",
                "actor": entry.get("actor"),
                "updated_at": entry.get("updated_at"),
            }
        )
    return report


def unclosed_gates(state: dict) -> list[str]:
    """Гейты со статусом != done — включение модуля заблокировано."""
    return sorted(gid for gid in GATES if state["gates"].get(gid, {}).get("status") != "done")


def template_status(state: dict) -> dict:
    """Готовность шаблонов: PDF/email генерируются только после утверждения."""
    legal = state.get("legal") or {}
    approved = bool(legal.get("approved_by_lawyer"))
    version = legal.get("template_version")
    pdf_enabled = bool(legal.get("pdf_enabled"))
    allowed = bool(approved and version and pdf_enabled)
    return {
        "approved_by_lawyer": approved,
        "template_version": version,
        "approved_at": legal.get("approved_at"),
        "pdf_enabled": pdf_enabled,
        "generation_allowed": allowed,
        "reason": None if allowed else "template_not_approved",
    }


def set_gate(
    path: pathlib.Path,
    gate_id: str,
    *,
    status: str,
    evidence: str,
    actor: str,
) -> dict:
    """Юрист снимает (или возвращает) гейт. Статусы: open | done."""
    if gate_id not in GATES:
        raise LegalError("unknown_gate", f"гейт {gate_id!r} неизвестен — ожидается G-01…G-09")
    if status not in ("open", "done"):
        raise LegalError("bad_gate_status", "status должен быть open или done")
    if status == "done" and len(evidence) < 5:
        raise LegalError(
            "gate_evidence_required",
            "для снятия гейта нужно описание основания (≥5 символов): документ, дата, подписант",
        )
    with _state_lock(path):
        state = load_state(path)
        state["gates"][gate_id] = {
            "status": status,
            "evidence": evidence,
            "actor": actor,
            "updated_at": _now_iso(),
        }
        save_state(path, state)
    return {"gate_id": gate_id, **state["gates"][gate_id], "subject": GATES[gate_id]["subject"]}


def enable(path: pathlib.Path) -> dict:
    """Включение legal.enabled: true — только при всех снятых гейтах (M7.3).

    Иначе LegalError legal_gates_not_cleared с перечнем незакрытых гейтов.
    """
    with _state_lock(path):
        state = load_state(path)
        unclosed = unclosed_gates(state)
        if state["legal"].get("enabled"):
            return {"status": "duplicate", "enabled": True, "unclosed": unclosed}
        if unclosed:
            raise LegalError(
                "legal_gates_not_cleared",
                "юридический модуль включить нельзя: не сняты гейты " + ", ".join(unclosed)
                + " — их снимает юрист до включения (legal-module.md §4)",
            )
        state["legal"]["enabled"] = True
        state["legal"]["enabled_at"] = _now_iso()
        state["legal"]["enabled_by"] = "lawyer"
        save_state(path, state)
    return {"status": "enabled", "enabled": True, "enabled_at": state["legal"]["enabled_at"], "unclosed": []}


# ---------- M7.1: месячный снапшот долей ----------


def _git_anchor() -> str | None:
    """Якорь в git: короткий SHA текущего HEAD; вне репозитория — None."""
    try:
        out = subprocess.run(
            ["git", "rev-parse", "HEAD"],
            capture_output=True, text=True, timeout=5, check=True,
        )
        return out.stdout.strip() or None
    except Exception:  # noqa: BLE001 — вне репозитория якоря нет
        return None


def _canonical(obj) -> str:
    return json.dumps(obj, sort_keys=True, ensure_ascii=False)


def build_month_snapshot(
    sess: Session,
    project: models.Project,
    month: str,
    *,
    actor: str,
) -> dict:
    """Месячный снапшот: вклад ₽ и расчетные доли всех участников (M7.1).

    Числа только из day_records (закрытые дни, append-only) и adjustments —
    воспроизводимы из БД, как в дайджестах M6. sha256 считается по canonical
    JSON payload (created_at и git_ref в хеш не входят). Повторный вызов:
    тот же sha — duplicate; изменившиеся числа — snapshot_conflict (снапшот
    иммутабелен; правки — только новый месяц).
    """
    try:
        service.parse_month(month)
    except service.DomainError as err:
        raise LegalError(err.code, err.message) from err

    rows = sess.execute(
        select(models.DayRecord)
        .join(models.Participant, models.DayRecord.participant_id == models.Participant.participant_id)
        .where(models.Participant.tenant_id == project.tenant_id)
        .where(models.DayRecord.project_id == project.project_id)
        .where(models.DayRecord.date.like(f"{month}%"))
        .where(models.DayRecord.closed == 1)
        .order_by(models.DayRecord.date)
    ).scalars().all()
    if not rows:
        raise LegalError(
            "no_days", f"за {month} нет закрытых дней — снапшот строится по закрытым дням"
        )

    day_ids = [r.day_id for r in rows]
    adj_delta: dict[str, int] = {}
    for a in sess.scalars(select(models.Adjustment).where(models.Adjustment.day_id.in_(day_ids))).all():
        adj_delta[a.day_id] = adj_delta.get(a.day_id, 0) + a.delta_cents

    participants: dict[str, dict] = {}
    for r in rows:
        p = participants.setdefault(
            r.participant_id,
            {"participant_id": r.participant_id, "days": 0, "paid_seconds": 0,
             "amount_cents": 0, "cash_cents": 0, "equity_cents": 0,
             "adjustments_delta_cents": 0, "share": Decimal(0),
             "pending_share": Decimal(0), "cap_unmet": Decimal(0)},
        )
        p["days"] += 1
        p["paid_seconds"] += r.paid_seconds
        p["amount_cents"] += r.amount_cents
        p["cash_cents"] += r.cash_cents
        p["equity_cents"] += r.equity_cents
        p["adjustments_delta_cents"] += adj_delta.get(r.day_id, 0)
        share = r.share
        if share in (None, "", "0"):
            share = Decimal(r.share_bp or 0) / 10000
        p["share"] += Decimal(str(share))
        p["pending_share"] += Decimal(str(r.pending_share or 0))
        p["cap_unmet"] += Decimal(str(r.cap_unmet or 0))
    for p in participants.values():
        p["share"] = str(p["share"].quantize(Decimal("0.000000000000000001")))
        p["share_bp"] = str((Decimal(p["share"]) * 10000).quantize(Decimal("0.0001")))
        p["share_pct"] = str((Decimal(p["share"]) * 100).quantize(Decimal("0.0001")))
        p["pending_share"] = str(p["pending_share"])
        p["cap_unmet"] = str(p["cap_unmet"])
        p["amount_rub"] = str(Decimal(p["amount_cents"]) / 100)
        p["effective_amount_cents"] = p["amount_cents"] + p["adjustments_delta_cents"]

    totals_paid = sum(r.paid_seconds for r in rows)
    totals_amount = sum(r.amount_cents for r in rows)
    totals_share = sum(Decimal(p["share"]) for p in participants.values())
    totals_share_bp = (totals_share * 10000).quantize(Decimal("0.0001"))
    valuation_rub = max(
        (r.valuation_rub or 0) for r in rows
    )
    year, month_no = (int(part) for part in month.split("-"))
    month_end = f"{month}-{calendar.monthrange(year, month_no)[1]:02d}"
    project_view = service.project_equity(sess, project, month_end)
    pol, _, _ = service.load_policy(sess, project.project_id)

    payload = {
        "kind": "month_snapshot",
        "project_id": project.project_id,
        "tenant_id": project.tenant_id,
        "month": month,
        "tz": rows[-1].tz,
        "policy_version": pol.policy_version,
        "policy_sha256": pol.sha256,
        "valuation_rub": valuation_rub,
        "accrued_share_month": str(totals_share),
        "accrued_bp_month": str(totals_share_bp),
        "founder_share": project_view["founder_share"],
        "cap_unmet": project_view["cap_unmet"],
        "pending_share": project_view["pending_share"],
        "participants": [participants[k] for k in sorted(participants)],
        "totals": {
            "days": len(rows),
            "paid_seconds": totals_paid,
            "paid_hours": str(Decimal(totals_paid) / 3600),
            "amount_cents": totals_amount,
            "amount_rub": str(Decimal(totals_amount) / 100),
            "share": str(totals_share),
            "share_bp": str(totals_share_bp),
            "share_pct": str((totals_share * 100).quantize(Decimal("0.0001"))),
        },
    }
    sha = hashlib.sha256(_canonical(payload).encode("utf-8")).hexdigest()
    snapshot_id = f"snap-{project.project_id}-{month}"

    existing = sess.get(models.Snapshot, snapshot_id)
    if existing is not None:
        if existing.sha256 == sha:
            return {
                "status": "duplicate", "snapshot_id": snapshot_id, "month": month,
                "sha256": sha, "git_ref": existing.git_ref,
            }
        raise LegalError(
            "snapshot_conflict",
            f"снапшот {snapshot_id} уже закреплен с другим содержимым (sha {existing.sha256[:12]}…) "
            "— снапшот иммутабелен; изменения месяца фиксируются следующим снапшотом",
        )

    sess.add(
        models.Snapshot(
            snapshot_id=snapshot_id,
            month=month,
            sha256=sha,
            git_ref=_git_anchor(),
            created_at=_now_iso(),
            payload_json=payload,
        )
    )
    sess.commit()
    return {
        "status": "created", "snapshot_id": snapshot_id, "month": month,
        "sha256": sha, "git_ref": sess.get(models.Snapshot, snapshot_id).git_ref,
        "participants": len(participants),
    }


def render_month_snapshot(payload: dict, sha256: str, git_ref: str | None) -> str:
    """Детерминированный текст снапшота — подписываемый лист экспорта юристу."""
    lines = [
        f"Снапшот долей {payload['month']} — проект {payload['project_id']} ({payload['tz']})",
        f"Политика: v{payload['policy_version']} (sha256 {payload['policy_sha256'][:12]}…)",
        f"Оценка проекта: {payload['valuation_rub']} ₽",
        f"Начислено за месяц: {payload['accrued_bp_month']} бп "
        f"({payload['totals']['share_pct']} %); доля основателя: {payload['founder_share']}",
        "",
        f"{'Участник':<20} {'Дней':>5} {'Часы':>10} {'Вклад, ₽':>12} {'Доля, %':>10}",
    ]
    for p in payload["participants"]:
        lines.append(
            f"{p['participant_id']:<20} {p['days']:>5} {Decimal(p['paid_seconds']) / 3600:>10} "
            f"{p['amount_rub']:>12} {p['share_pct']:>10}"
        )
    t = payload["totals"]
    lines += [
        "",
        f"Итого: {t['days']} дн., {t['paid_hours']} ч, {t['amount_rub']} ₽, "
        f"доля {t['share_pct']} % ({t['share_bp']} бп)",
        f"Лимит 100%: pending {payload['pending_share']}, cap_unmet {payload['cap_unmet']}",
        "",
        "Примечание: это расчетная доля проекта (доля-баллы), а не доля в ООО; "
        "фиксация — по процедуре legal-module.md §2 после снятия гейтов.",
        "",
        f"sha256 снапшота: {sha256}",
        f"git-якорь: {git_ref or '—'}",
    ]
    return "\n".join(lines)


def snapshot_markdown(payload: dict, sha256: str, git_ref: str | None) -> str:
    """Подписываемый лист снапшота: заголовок + текст + место подписи."""
    return (
        "# Снапшот долей (подписываемый экспорт)\n\n"
        + render_month_snapshot(payload, sha256, git_ref)
        + "\n\n---\n\n"
        "Подпись директора: ____________________  Дата: ____________\n"
        "Подпись юриста (гейты сняты): ____________________  Дата: ____________\n"
    )


# ---------- M7.4: шаблоны фиксации (редакционные, без логики) ----------

# Красная линия legal-module.md §5: до фиксации — только «расчетная доля /
# доля-баллы»; обещание доли в ООО появляется в договоре после снятия гейтов.

PARTICIPANT_AGREEMENT_MD = """# Договор о вступлении в проект (шаблон, версия 2.0)

> Шаблон без юридической силы до отметки «утверждён юристом».
> Заполняется юристом после снятия гейтов G-01, G-02, G-05, G-06
> (legal-module.md §5). Данные сторон — в закрытом контуре.

Стороны: {{organization}} ({{legal_entity}}, {{jurisdiction}}) и участник {{participant}}.

1. Предмет. Участник осуществляет вклад времени (и, при согласии, денежных
   средств) в проект {{project}}. Вклад времени измеряется системой учета
   «Партнер»: активное время человека, время агента под наблюдением и
   автономного агента по единой ставке {{rate_rub_per_hour}} ₽/ч.
2. Вознаграждение — денежная часть. {{cash_share_pct}} % суммы дня
   выплачивается деньгами {{payment_terms}}. Налоги удерживаются
   {{tax_terms}} (гейт G-06).
3. Вознаграждение — доля проекта. Остальная часть дня увеличивает
   расчетную долю участника в проекте. Доля дня фиксируется как
   `equity_day / valuation_day`; прошлые доли не переписываются.
   При росте оценки рублёвая стоимость растет, доля остается. При падении
   действует рублёвый порог по каждому дню; убыток принимает основатель.
   До фиксации расчетная доля не является долей в уставном капитале и
   не дает корпоративных прав (гейт G-02).
4. Лимит 100%. Сумма долей участников проекта не превышает 100%.
   Новые начисления сверх лимита получают статус pending; нехватка из-за
   порога фиксируется как cap_unmet отдельной корректирующей записью.
5. Фиксация. По месячному снапшоту (sha256 указан в снапшоте) стороны
   при создании юридического лица или ином событии фиксации оформляют:
   договор участников / корпоративный договор / опционные соглашения.
   Порядок и сроки — {{fixation_terms}}.
6. Исключительные права. Результаты работ отчуждаются заказчику
   (ст. 1296 ГК РФ); соглашение об отчуждении (CLA) подписано до первого
   принятого вклада (гейт G-05).
7. Вестинг. Если стороны согласовали вестинг, он оформляется отдельным
   приложением {{appendix_ref}} и не меняет расчетную долю в системе.
8. Прочие условия: конфиденциальность, персональные данные (гейт G-07),
   статус good/bad leaver — по приложению {{appendix_ref}}.

Подписи: ________________
"""

WEEKLY_EQUITY_LETTER_MD = """# Еженедельное письмо о росте доли (шаблон, версия 2.0)

> Шаблон без юридической силы до отметки «утверждён юристом».
> Отправляется в {{weekly_email_day}} по поясу проекта.

Участник: {{participant}}. Проект: {{project}}. Период: {{period}}.

1. Оплачиваемое время за неделю: {{paid_hours}} ч.
2. Начислено: {{amount_rub}} ₽; денежная часть: {{cash_rub}} ₽;
   в долю: {{equity_rub}} ₽.
3. Доля за неделю: {{share_pct}} %. Текущая доля в проекте: {{current_pct}} %.
4. Оценка проекта: {{valuation_rub}} ₽. Vmax: {{vmax_rub}} ₽.
5. Pending: {{pending_pct}} %; cap_unmet: {{cap_unmet_pct}} %.
6. Прошлые начисления не переписываются. Расчетная доля — не доля в ООО
   до юридической фиксации.

Подписи: ________________
"""

REVALUATION_LETTER_MD = """# Письмо о переоценке проекта (шаблон, версия 2.0)

> Шаблон без юридической силы до отметки «утверждён юристом».
> Направляется участникам не позднее чем за {{notice_days}} дней.

Проект: {{project}}. Дата переоценки: {{effective_from}}.

1. Старая оценка: {{old_valuation_rub}} ₽. Новая оценка: {{new_valuation_rub}} ₽.
2. Начисленные рубли: {{current_rub_before}} ₽ → {{current_rub_after}} ₽.
3. Базовая доля: {{base_pct}} %. Текущая доля: {{current_pct}} %.
4. Если новая оценка ниже Vmax, действует рублёвый порог: рублёвая
   стоимость начислений сохраняется, текущий процент растет; убыток
   принимает основатель. При восстановлении оценки процент возвращается
   к базовому.
5. Новые дни получают Vmax на дату старта и не наследуют прошлый максимум.
6. Pending: {{pending_pct}} %; cap_unmet: {{cap_unmet_pct}} %.

Подписи: ________________
"""

AMENDMENT_MD = """# Дополнение к договору (шаблон, версия 2.0)

> Шаблон без юридической силы до отметки «утверждён юристом».
> Оформляет смену ставки или процента; прошлые начисления не меняются.

Стороны: {{organization}} и участник {{participant}}. Проект: {{project}}.

1. С {{effective_from}} действует ставка {{rate_rub_per_hour}} ₽/ч
   (индивидуальная / проектная).
2. Доля, зафиксированная до этой даты, не переписывается.
3. Новые дни считаются по новой ставке и оценке на дату закрытия.
4. Оценка проекта на дату дополнения: {{valuation_rub}} ₽.
5. Основание: {{reason}}. Утвердил: {{approved_by}}.

Подписи: ________________
"""

OPTION_AGREEMENT_MD = """# Опционное соглашение (шаблон, версия 2.0)

> Шаблон без юридической силы. Подключается юристом при событии фиксации
> (создание ООО / раунд / выход) по снятию гейта G-08.

Стороны: {{legal_entity}} и участник {{participant}}.

1. Организация предоставляет участнику право (опцион) требовать оформления
   долей/акций пропорционально расчетной доле на дату опорного снапшота
   {{snapshot_month}} (sha256 {{snapshot_sha256}}).
2. Опорным значением считается расчетная доля участника из снапшота
   проекта; переоценки после опорной даты — по {{repricing_terms}}.
3. Условия исполнения: {{exercise_terms}}. Вестинг, если согласован,
   оформляется отдельным приложением и не меняет расчетную долю системы.
4. Налоговые последствия исполнения — {{tax_terms}} (гейт G-06).

Подписи: ________________
"""

LOAN_AGREEMENT_MD = """# Соглашение о займе (шаблон, версия 2.0)

> Альтернативная конструкция фиксации денежного вклада партнера:
> вклад оформляется займом организации (legal-module.md §2), доля-баллы
> не образуются. Шаблон без юридической силы; гейт G-01.

Стороны: {{participant}} (займодавец) и {{legal_entity}} (заемщик).

1. Сумма займа: {{loan_amount}} ₽. Передача — {{transfer_terms}}.
2. Проценты: {{interest_terms}}. Срок: {{loan_term}}.
3. Погашение: денежными средствами; зачет встречных требований — только
   по письменному соглашению сторон.
4. Займ не является вкладом в долю проекта и не увеличивает расчетную
   долю, если стороны прямо не указали иное в приложении {{appendix_ref}}.

Подписи: ________________
"""

NEWCO_FIXATION_MD = """# Пакет фиксации по снапшоту (чек-лист, версия 2.0)

> Создание нового ООО по месячному снапшоту (legal-module.md §2, C6).
> Заполняется юристом; гейт G-08 (P2). Шаблон без юридической силы.

Опорный снапшот: {{snapshot_month}}, sha256 {{snapshot_sha256}},
git-якорь {{snapshot_git_ref}}.

1. [ ] Снапшот подписан директором и участниками (листы экспорта).
2. [ ] Гейты G-01…G-08 сняты, G-09 (шаблоны писем) — в работе.
3. [ ] Создано юридическое лицо: {{legal_entity}}, {{jurisdiction}}.
4. [ ] Договор участников / корпоративный договор — распределение долей
       по опорному снапшоту; доля основателя — остаток до 100%.
5. [ ] Опционные соглашения для участников, чья фиксация отложена.
6. [ ] Перечисление долей не нарушает требования закона к обществам
       в юрисдикции {{jurisdiction}}.
7. [ ] Архив пакета юристу (export-legal) сохранен в закрытом контуре;
       персональные данные в git не попали.
"""

LEGAL_TEMPLATES: dict[str, str] = {
    "templates/participant-agreement.md": PARTICIPANT_AGREEMENT_MD,
    "templates/weekly-equity-letter.md": WEEKLY_EQUITY_LETTER_MD,
    "templates/revaluation-letter.md": REVALUATION_LETTER_MD,
    "templates/amendment.md": AMENDMENT_MD,
    "templates/option-agreement.md": OPTION_AGREEMENT_MD,
    "templates/loan-agreement.md": LOAN_AGREEMENT_MD,
    "templates/newco-fixation-checklist.md": NEWCO_FIXATION_MD,
}


# ---------- M7.2: экспорт юристу ----------


def _policy_public(sess: Session, project: models.Project) -> dict:
    """Политика без персональных данных: параметры, версии, sha256."""
    pol, _, params = service.load_policy(sess, project.project_id)
    return {
        "policy_id": pol.policy_id,
        "policy_version": pol.policy_version,
        "sha256": pol.sha256,
        "created_at": pol.created_at,
        "params": params,
    }


def build_export_bundle(
    sess: Session,
    project: models.Project,
    *,
    legal_file: pathlib.Path,
) -> dict:
    """Пакет юристу (legal-module.md §7): политика, снапшоты, гейты,
    вопросы юристу, шаблоны M7.4, manifest с sha256 (подписываемый экспорт).

    Персональных данных нет: display_name и контакты не включаются —
    только participant_id, числа учета и параметры политики.
    """
    state = load_state(legal_file)
    snaps = [
        s for s in sess.scalars(select(models.Snapshot)).all()
        if s.snapshot_id.startswith(f"snap-{project.project_id}-")
    ]
    snaps.sort(key=lambda s: s.month)
    snapshots_out = [
        {
            "snapshot_id": s.snapshot_id,
            "month": s.month,
            "sha256": s.sha256,
            "git_ref": s.git_ref,
            "created_at": s.created_at,
            "payload": s.payload_json,
            # Подписываемый лист снапшота (M7.1) — CLI раскладывает его
            # в snapshots/<month>.md
            "text": snapshot_markdown(s.payload_json, s.sha256, s.git_ref),
        }
        for s in snaps
    ]
    gates = gate_report(state)
    bundle_core = {
        "policy": _policy_public(sess, project),
        "snapshots": snapshots_out,
        "gates": gates,
        "legal_enabled": bool(state["legal"].get("enabled")),
    }
    manifest_sha = hashlib.sha256(_canonical(bundle_core).encode("utf-8")).hexdigest()
    return {
        **bundle_core,
        "template_status": template_status(state),
        "questions_to_lawyer": QUESTIONS_TO_LAWYER,
        "templates": dict(LEGAL_TEMPLATES),
        "manifest": {
            "kind": "partner-legal-export",
            "project_id": project.project_id,
            "bundle_sha256": manifest_sha,
            "generated_at": _now_iso(),
            "note": (
                "Пакет предназначен для отправки юристу (legal-module.md §7). "
                "Персональные данные не включены; полные тексты договоров "
                "подключаются как шаблоны M7.4. Подписывается: manifest "
                "(bundle_sha256) и листы снапшотов."
            ),
        },
    }



# ---------- PDF/email: утверждение шаблонов и генерация ----------

DOCUMENT_TEMPLATES: dict[str, str] = {
    "contract": "templates/participant-agreement.md",
    "weekly": "templates/weekly-equity-letter.md",
    "revaluation": "templates/revaluation-letter.md",
    "amendment": "templates/amendment.md",
    "option": "templates/option-agreement.md",
    "loan": "templates/loan-agreement.md",
    "newco": "templates/newco-fixation-checklist.md",
}

DOCUMENT_TITLES = {
    "contract": "Договор о вступлении в проект",
    "weekly": "Еженедельное письмо о росте доли",
    "revaluation": "Письмо о переоценке проекта",
    "amendment": "Дополнение к договору",
    "option": "Опционное соглашение",
    "loan": "Соглашение о займе",
    "newco": "Пакет фиксации по снапшоту",
}


def approve_templates(
    path: pathlib.Path,
    *,
    version: str,
    actor: str,
    pdf_enabled: bool = True,
    evidence: str = "",
) -> dict:
    """Юрист утверждает версию шаблонов; без этого PDF не генерируется.

    Утверждение фиксирует G-09 (шаблоны писем/дополнений) как done.
    """
    if not version or not actor:
        raise LegalError("bad_template_approval", "нужны version и actor")
    with _state_lock(path):
        state = load_state(path)
        now = _now_iso()
        state["legal"].update(
            {
                "template_version": version,
                "approved_by_lawyer": True,
                "approved_at": now,
                "pdf_enabled": bool(pdf_enabled),
            }
        )
        state["gates"]["G-09"] = {
            "status": "done",
            "evidence": evidence
            or f"шаблоны v{version} утверждены юристом {actor} ({now})",
            "actor": actor,
            "updated_at": now,
        }
        save_state(path, state)
    return template_status(state)


_TEMPLATE_FIELD = re.compile(r"{{\s*([A-Za-z0-9_]+)\s*}}")


def render_template(template: str, data: dict) -> str:
    """Подставить {{поля}}; отсутствующее поле — управляемая ошибка."""
    required = sorted(set(_TEMPLATE_FIELD.findall(template)))
    missing = [name for name in required if name not in data]
    if missing:
        raise LegalError(
            "missing_template_field",
            "шаблону не хватает полей: " + ", ".join(missing),
        )

    def replace(match: re.Match) -> str:
        value = data[match.group(1)]
        return "—" if value is None or value == "" else str(value)

    return _TEMPLATE_FIELD.sub(replace, template)


def render_document(
    sess: Session,
    project: models.Project,
    *,
    kind: str,
    recipient: str,
    data: dict,
    actor: str,
    contract_id: str | None = None,
) -> dict:
    """Создать PDF по утвержденному шаблону и запись LegalDocument.

    Письмо не ставится в очередь: доставка — отдельный шаг deliver_document.
    """
    state = load_state(pathlib.Path(settings.legal_file))
    status = template_status(state)
    if not status["generation_allowed"]:
        raise LegalError(
            "template_not_approved",
            "PDF/email отключены: юрист должен утвердить версию шаблонов "
            "(approved_by_lawyer=true, template_version, pdf_enabled=true)",
        )
    if kind not in DOCUMENT_TEMPLATES:
        raise LegalError(
            "unknown_document_kind",
            f"неизвестный документ {kind!r}; доступны: "
            + ", ".join(sorted(DOCUMENT_TEMPLATES)),
        )
    template = LEGAL_TEMPLATES[DOCUMENT_TEMPLATES[kind]]
    rendered = render_template(template, data)
    document_id = f"doc-{uuid.uuid4().hex[:12]}"
    docs_dir = pathlib.Path(settings.legal_docs_dir).expanduser()
    docs_dir.mkdir(parents=True, exist_ok=True)
    pdf_path = docs_dir / f"{document_id}-{kind}.pdf"
    try:
        pdf.render_markdown_pdf(
            rendered, pdf_path, title=f"{DOCUMENT_TITLES.get(kind, kind)} — {project.name}"
        )
    except pdf.PdfError as err:
        raise LegalError(err.code, err.message) from err
    pdf_bytes = pdf_path.read_bytes()
    digest = hashlib.sha256(pdf_bytes).hexdigest()
    sess.add(
        models.LegalDocument(
            document_id=document_id,
            tenant_id=project.tenant_id,
            project_id=project.project_id,
            kind=kind,
            template_version=str(status["template_version"]),
            recipient=recipient,
            data_json=data,
            pdf_path=str(pdf_path),
            sha256=digest,
            notification_id=None,
            contract_id=contract_id,
            created_at=_now_iso(),
        )
    )
    sess.commit()
    return {
        "document_id": document_id,
        "kind": kind,
        "template_version": status["template_version"],
        "pdf_path": str(pdf_path),
        "attachment_name": f"{kind}-{project.project_id}.pdf",
        "sha256": digest,
        "recipient": recipient,
        "actor": actor,
    }


def deliver_document(
    sess: Session,
    document_id: str,
    *,
    recipient: str | None = None,
    text: str | None = None,
    kind: str = "legal_document",
) -> dict:
    """Поставить письмо с PDF-вложением в очередь и доставить по email."""
    document = sess.get(models.LegalDocument, document_id)
    if document is None:
        raise LegalError("document_not_found", f"документ {document_id!r} не найден")
    recipient = recipient or document.recipient
    title = DOCUMENT_TITLES.get(document.kind, document.kind)
    project = sess.get(models.Project, document.project_id)
    project_label = (
        f"{project.name} ({project.project_id})"
        if project is not None
        else document.project_id
    )
    cover = text or (
        f"Документ «{title}» по проекту {project_label} сформирован. "
        f"PDF во вложении; sha256 {document.sha256[:16]}…; "
        f"версия шаблона {document.template_version}. Подписание — вне системы."
    )
    notification_id = notify.queue(
        sess,
        kind=kind,
        recipient=recipient,
        payload={
            "document_id": document.document_id,
            "kind": document.kind,
            "template_version": document.template_version,
            "sha256": document.sha256,
            "pdf_path": document.pdf_path,
        },
        text=cover,
        tenant_id=document.tenant_id,
        project_id=document.project_id,
        attachment_path=document.pdf_path,
        attachment_name=f"{document.kind}-{document.project_id}.pdf",
    )
    document.notification_id = notification_id
    sess.commit()
    delivered = notify.deliver(
        sess, sess.get(models.Notification, notification_id), channels=("email",)
    )
    return {
        "notification_id": notification_id,
        "email_delivered": delivered,
        "recipient": recipient,
    }


def generate_document(
    sess: Session,
    project: models.Project,
    *,
    kind: str,
    recipient: str,
    data: dict,
    actor: str,
) -> dict:
    """Сгенерировать PDF по утвержденному шаблону и доставить письмо."""
    rendered = render_document(
        sess, project, kind=kind, recipient=recipient, data=data, actor=actor
    )
    delivery = deliver_document(sess, rendered["document_id"], recipient=recipient)
    return {**rendered, **delivery, "status": "generated"}


def list_documents(
    sess: Session, project: models.Project, limit: int = 100
) -> list[dict]:
    rows = sess.scalars(
        select(models.LegalDocument)
        .where(models.LegalDocument.project_id == project.project_id)
        .order_by(models.LegalDocument.created_at.desc())
        .limit(limit)
    ).all()
    return [
        {
            "document_id": row.document_id,
            "kind": row.kind,
            "template_version": row.template_version,
            "recipient": row.recipient,
            "sha256": row.sha256,
            "notification_id": row.notification_id,
            "created_at": row.created_at,
        }
        for row in rows
    ]
