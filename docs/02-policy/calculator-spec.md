# Спецификация калькулятора вкладов

| Поле | Значение |
|---|---|
| Код | POLICY-CALC |
| Версия | 2.0 |
| Дата | 2026-11-28 |
| Заменяет | 1.0 (R1/R5/R7/R12/R15, пул и коэффициенты) |
| Связанные | ADR-0027, time-accounting, equity-model, policy-schema, apps/partner_cli/calc.py, apps/partner_cli/equity.py |

## 1. Назначение и границы

Калькулятор превращает поток событий времени в дневные начисления по
правилам политики. Он не интерпретирует содержимое кода и не оценивает
«сложность»: единственная его функция — детерминированное применение
правил R1–R12.

Две части ядра:

- `partner_cli.calc` — время и рубли дня (секунды, кап, ставка);
- `partner_cli.equity` — доля проекта, `Vmax`, порог, лимит 100%,
  `pending`/`cap_unmet`, доля основателя.

Обе части используют целые секунды, копейки и `Decimal`/`Fraction`;
float в денежных значениях запрещен.

## 2. Точность и округление

| Объект | Единица | Правило |
|---|---|---|
| Интервалы времени | секунды | целые, разрезаются по границе суток |
| Часы | часы | секунды / 3600 |
| Денежные суммы | копейки | целые; ROUND_HALF_UP на последнем шаге формулы |
| Доля | доля единицы | `Decimal` с 18 знаками; в отчетах — проценты с 4 знаками |
| `Vmax`, оценка | рубли | целые |

## 3. Входные данные

| Вход | Источник |
|---|---|
| Сессии и heartbeats | agent-kit → сервер |
| Политика проекта | `policies.params_json` (policy-schema.md) |
| Ставка дня | индивидуальная ставка участника или ставка проекта на дату |
| Оценка дня | версия оценки проекта на дату |
| Дневной кап | `daily_cap_hours` (дефолт 16) |
| Календарь дня | пояс проекта |

## 4. Правила (машиночитаемые)

```text
R1 (pay): amount_cents = ROUND_HALF_UP(paid_seconds × rate_cents / 3600)
    paid_seconds — active + supervised + autonomous после капа
R2 (one_rate): ручная работа, работа с агентом и автономный агент
    оплачиваются одной ставкой; коэффициентов режимов нет
R3 (union): пересекающиеся интервалы одного человека в одном проекте
    объединяются; между проектами union не делается
R4 (split): интервалы режутся по границе суток пояса проекта
R5 (cap): total_paid ≤ daily_cap_hours × 3600;
    приоритет усечения autonomous → supervised → active
R6 (idle): idle и сессии без task_ref не оплачиваются
R7 (cash): cash_cents = ROUND_HALF_UP(amount_cents × cash_share_pct / 100);
    equity_cents = amount_cents − cash_cents
R8 (share): share_day = equity_cents / 100 / valuation_day;
    фиксируется в момент закрытия дня, прошлые доли не переписываются
R9 (revalue): current_rub_i = share_i × max(V_now, Vmax_i);
    Vmax_i — максимум оценки с даты дня; новый день получает Vmax = V_day
R10 (limit): сумма базовых долей ≤ 100%; новый день сверх лимита —
    share=0/pending или доступная часть + pending_share; уже принятые
    доли не уменьшаются
R11 (floor_cap): если порог требует больше 100%, прирост распределяется
    пропорционально между участниками (tie — participant_id), остаток —
    cap_unmet отдельной корректирующей записью
R12 (late): события позже late_grace_hours → late_rejected;
    в грейсе при закрытом дне → компенсирующая запись денег и доли
```

## 5. Псевдокод

```python
def calc_day(person, date, policy, sessions):
    intervals = classify(sessions, policy.time)        # time-accounting §3
    intervals = union_parallel(intervals, person)      # R3
    intervals = split_by_midnight(intervals)           # R4
    paid = apply_daily_cap(intervals, policy.time)     # R5
    rate = rate_for(person, project, date)             # project or individual
    amount = round_half_up(paid * rate / 3600)         # R1
    equity = amount - cash(amount, cash_share_pct)     # R7
    valuation = valuation_for(project, date)
    share = equity / 100 / valuation                   # R8
    return DayRecord(paid, amount, equity, share, valuation, vmax=valuation)
```

Проектная агрегация:

```python
def project_view(entries, valuation_now):
    base = sum(e.share for e in entries)
    requested = {p: max(0, sum(e.current_rub(v_now) for e in entries_p) / v_now - base_p)}
    allocated, unmet = allocate_floor_increase(base_by_participant, requested)
    founder = 1 - sum(base + allocated)
    return ...
```

## 6. Выходы

| Выход | Потребитель |
|---|---|
| DayRecord (paid_seconds, amount_cents, equity_cents, share, valuation, vmax, pending_share, cap_unmet) | БД, дайджест, git-якорь |
| Проектная сводка (доли, рубли, Vmax, pending, cap_unmet, доля основателя) | дашборд, директор, юрист |
| Месячный снапшот (агрегаты + SHA-256 дневных записей) | git, юрист (06-legal) |
| Объяснение `partner explain` | участник, директор, спор |

## 7. Приемочные тесты

- P-01…P-08 (equity-model §9, ADR-0027 §7) — golden-примеры долей;
- S-01…S-12 (time-accounting §13) — время, кап, ручная работа, простой,
  сессии без задачи, полночь, грейс, пересечение проектов;
- сценарии продажи/переоценки/капа — интеграционные тесты.

Тесты и документация меняются в одном PR — расхождение недопустимо.

## 8. Вне рамок v1

- анализ качества кода как множитель ставки (k_quality отменен);
- режим fixed_price (цена задачи);
- межпроектный union и вычитание пересечений;
- вестинг, cliff и активные месяцы (отдельный юридический слой);
- автоматическое создание юрлица и подписание документов.

## История изменений

| Версия | Дата | Изменение |
|---|---|---|
| 1.0 | 2026-11-13 | Правила R1–R16, привязка к тестам и скелету calc.py |
| 2.0 | 2026-11-28 | ADR-0027: R1–R12, единая ставка, проектная доля, Vmax, лимит 100% |
