"""Contracts: статусная машина, форма моделей и генерация документов (Фаза 4)."""
from __future__ import annotations

import hashlib
import pathlib

import pytest
from sqlalchemy import select

from partner_server import auth, contracts, models

MIN_CONTRACT_DATA = {
    "organization": "ООО ФОНИИ",
    "legal_entity": "ООО",
    "jurisdiction": "РФ",
    "participant": "Разработчик",
    "project": "Партнер",
    "rate_rub_per_hour": "500",
    "cash_share_pct": "0",
    "payment_terms": "ежемесячно",
    "tax_terms": "НДФЛ",
    "fixation_terms": "по снапшоту",
    "appendix_ref": "A-1",
}

# Редактируемые поля формы; остальное create_contract берет из проекта.
MIN_CONTRACT_DATA_EDITABLE = {
    "organization": "ООО ФОНИИ",
    "legal_entity": "ООО",
    "jurisdiction": "РФ",
    "payment_terms": "ежемесячно",
    "tax_terms": "НДФЛ",
    "fixation_terms": "по снапшоту",
    "appendix_ref": "A-1",
}


def make_user(s, *, email="dev1@example.com"):
    user = models.User(
        user_id=f"usr-{auth.hash_token(email)[:12]}",
        email=email, password_hash=auth.hash_password("strong-pass-1"),
        name="Разработчик", status="active", created_at=auth.now_iso(),
    )
    s.add(user)
    s.commit()
    return user


def make_draft(s, project, participant_id="dev1"):
    if s.get(models.ProjectMember, f"pm-{participant_id}") is None:
        s.add(models.ProjectMember(
            member_id=f"pm-{participant_id}", project_id=project.project_id,
            participant_id=participant_id, role="developer",
            created_at="2026-12-01T00:00:00+00:00",
        ))
        s.commit()
    return contracts.create_contract(
        s, project, participant_id=participant_id, kind="contract",
        data=MIN_CONTRACT_DATA_EDITABLE, actor="user:usr-1",
    )


def sent_contract(s):
    project = s.get(models.Project, "partner")
    contract = make_draft(s, project)
    s.get(models.Participant, "dev1").user_id = make_user(s).user_id
    s.commit()
    return contracts.send_contract(s, contract, actor="user:usr-1")


def contract_event_types(s, contract):
    return [e.type for e in s.scalars(
        select(models.ContractEvent)
        .where(models.ContractEvent.contract_id == contract.contract_id)
        .order_by(models.ContractEvent.created_at, models.ContractEvent.event_id)
    ).all()]


def _add_member(session, participant_id):
    session.add(
        models.ProjectMember(
            member_id=f"pm-{participant_id}",
            project_id="partner",
            participant_id=participant_id,
            role="developer",
            created_at="2026-12-01T00:00:00+00:00",
        )
    )


def test_status_machine_allows_only_declared_transitions():
    assert contracts.can_transition("draft", "sent") is True
    assert contracts.can_transition("sent", "viewed") is True
    assert contracts.can_transition("sent", "signed") is True
    assert contracts.can_transition("sent", "sent") is True       # resend
    assert contracts.can_transition("viewed", "signed") is True
    assert contracts.can_transition("viewed", "expired") is True
    for terminal in ("signed", "declined", "expired"):
        assert contracts.can_transition(terminal, "sent") is False
        assert contracts.can_transition(terminal, "signed") is False
    assert contracts.can_transition("draft", "viewed") is False


def test_contract_defaults_and_event_shape(factory):
    with factory() as s:
        c = models.Contract(
            contract_id="cnt-1", tenant_id="fonii", project_id="partner",
            participant_id="dev1", kind="contract", status="draft",
            template_version="2.0", created_by="user:usr-1",
            created_at="2026-12-05T00:00:00+00:00",
            updated_at="2026-12-05T00:00:00+00:00",
        )
        s.add(c)
        s.add(models.ContractEvent(
            event_id="evt-1", contract_id="cnt-1", tenant_id="fonii",
            project_id="partner", type="created", actor="user:usr-1",
            payload_json={}, created_at="2026-12-05T00:00:00+00:00",
        ))
        s.commit()
        assert s.get(models.Contract, "cnt-1").status == "draft"
        assert s.get(models.ContractEvent, "evt-1").type == "created"


def test_render_document_creates_pdf_without_notification(legal_ready, factory):
    from sqlalchemy import func, select

    from partner_server import legal

    with factory() as s:
        project = s.get(models.Project, "partner")
        before = s.scalar(select(func.count()).select_from(models.Notification))
        result = legal.render_document(
            s, project, kind="contract", recipient="dev@example.com",
            data={
                "organization": "ООО ФОНИИ", "legal_entity": "ООО",
                "jurisdiction": "РФ", "participant": "Разработчик",
                "project": "Партнер", "rate_rub_per_hour": "500",
                "cash_share_pct": "0", "payment_terms": "ежемесячно",
                "tax_terms": "НДФЛ", "fixation_terms": "по снапшоту",
                "appendix_ref": "A-1",
            },
            actor="user:usr-1", contract_id="cnt-1",
        )
        after = s.scalar(select(func.count()).select_from(models.Notification))
        doc = s.get(models.LegalDocument, result["document_id"])
        assert doc is not None and doc.contract_id == "cnt-1"
        assert before == after
        assert pathlib.Path(result["pdf_path"]).exists()
        assert result["sha256"] == hashlib.sha256(
            pathlib.Path(result["pdf_path"]).read_bytes()
        ).hexdigest()


def test_deliver_document_queues_email_with_attachment(legal_ready, factory):
    from partner_server import legal

    with factory() as s:
        project = s.get(models.Project, "partner")
        result = legal.render_document(
            s, project, kind="contract", recipient="dev@example.com",
            data=MIN_CONTRACT_DATA, actor="user:usr-1",
        )
        delivery = legal.deliver_document(
            s, result["document_id"], recipient="dev@example.com", text="Подпишите"
        )
        n = s.get(models.Notification, delivery["notification_id"])
        assert n is not None
        assert n.kind == "legal_document"
        assert n.attachment_path == result["pdf_path"]
        assert n.recipient == "dev@example.com"


def test_create_contract_renders_draft_and_links_document(legal_ready, factory):
    with factory() as s:
        project = s.get(models.Project, "partner")
        _add_member(s, "dev1")
        s.commit()
        contract = contracts.create_contract(
            s, project, participant_id="dev1", kind="contract",
            data=MIN_CONTRACT_DATA_EDITABLE, actor="user:usr-1",
        )
        assert contract.status == "draft"
        assert contract.template_version == "2.0"
        doc = contracts.draft_document(s, contract)
        assert doc is not None and doc.contract_id == contract.contract_id
        events = s.scalars(
            select(models.ContractEvent)
            .where(models.ContractEvent.contract_id == contract.contract_id)
            .order_by(models.ContractEvent.created_at)
        ).all()
        assert [e.type for e in events] == ["created"]


def test_create_contract_removes_document_when_insert_fails(
    legal_ready, factory, monkeypatch
):
    from partner_server.config import settings

    with factory() as s:
        project = s.get(models.Project, "partner")
        _add_member(s, "dev1")
        s.commit()

        def fail_now():
            raise RuntimeError("insert failed")

        monkeypatch.setattr(contracts, "_now_iso", fail_now)
        with pytest.raises(RuntimeError):
            contracts.create_contract(
                s, project, participant_id="dev1", kind="contract",
                data=MIN_CONTRACT_DATA_EDITABLE, actor="user:usr-1",
            )
        assert s.scalars(select(models.LegalDocument)).all() == []
        assert list(pathlib.Path(settings.legal_docs_dir).glob("*.pdf")) == []


def test_create_contract_rejects_foreign_tenant_participant(legal_ready, factory):
    with factory() as s:
        project = s.get(models.Project, "partner")
        s.add(models.Tenant(tenant_id="other", name="Другая компания"))
        s.add(
            models.Participant(
                participant_id="dev-other", tenant_id="other",
                display_name="Чужой участник",
            )
        )
        s.commit()
        with pytest.raises(contracts.ContractError) as err:
            contracts.create_contract(
                s, project, participant_id="dev-other", kind="contract",
                data=MIN_CONTRACT_DATA_EDITABLE, actor="user:usr-1",
            )
        assert err.value.code == "participant_not_found"
        assert err.value.status == 404
        with pytest.raises(contracts.ContractError) as err:
            contracts.create_contract(
                s, project, participant_id="missing", kind="contract",
                data=MIN_CONTRACT_DATA_EDITABLE, actor="user:usr-1",
            )
        assert err.value.code == "participant_not_found"
        assert err.value.status == 404


def test_create_contract_rejects_non_member_and_unknown_kind(legal_ready, factory):
    with factory() as s:
        project = s.get(models.Project, "partner")
        with pytest.raises(contracts.ContractError) as err:
            contracts.create_contract(
                s, project, participant_id="dev1", kind="contract",
                data=MIN_CONTRACT_DATA_EDITABLE, actor="user:usr-1",
            )
        assert err.value.code == "participant_not_in_project"
        with pytest.raises(contracts.ContractError) as err:
            contracts.create_contract(
                s, project, participant_id="dev1", kind="lease",
                data=MIN_CONTRACT_DATA_EDITABLE, actor="user:usr-1",
            )
        assert err.value.code == "contract_kind_invalid"


def test_list_contracts_filters_and_serializes(legal_ready, factory):
    with factory() as s:
        project = s.get(models.Project, "partner")
        s.add(
            models.Participant(
                participant_id="dev2", tenant_id="fonii",
                display_name="Разработчик 2",
            )
        )
        _add_member(s, "dev1")
        _add_member(s, "dev2")
        s.commit()
        first = contracts.create_contract(
            s, project, participant_id="dev1", kind="contract",
            data=MIN_CONTRACT_DATA_EDITABLE, actor="user:usr-1",
        )
        second = contracts.create_contract(
            s, project, participant_id="dev2", kind="amendment",
            data={
                **MIN_CONTRACT_DATA_EDITABLE,
                "effective_from": "2026-12-01",
                "valuation_rub": "10000000",
                "reason": "смена ставки",
                "approved_by": "директор",
            },
            actor="user:usr-1",
        )

        def ids(**filters):
            rows = contracts.list_contracts(s, tenant_id="fonii", **filters)
            return {row.contract_id for row in rows}

        assert ids() == {first.contract_id, second.contract_id}
        assert ids(project_id="partner") == {first.contract_id, second.contract_id}
        assert ids(project_id="other") == set()
        assert ids(participant_id="dev1") == {first.contract_id}
        assert ids(status="draft") == {first.contract_id, second.contract_id}
        assert ids(status="signed") == set()

        view = contracts.serialize(s, first)
        assert view["contract_id"] == first.contract_id
        assert view["project_name"] == "Партнер"
        assert view["participant_name"] == "Разработчик"
        assert view["kind"] == "contract"
        assert view["kind_label"] == "Договор"
        assert view["status"] == "draft"
        assert view["status_label"] == "Черновик"
        assert view["document_id"] == first.document_id
        assert view["has_signed_file"] is False
        assert view["created_by"] == "user:usr-1"
        assert contracts.serialize(s, second)["kind_label"] == "Дополнение"


def test_send_requires_email_and_queues_notification(legal_ready, factory):
    with factory() as s:
        project = s.get(models.Project, "partner")
        contract = make_draft(s, project)  # dev1 без user_id
        with pytest.raises(contracts.ContractError) as err:
            contracts.send_contract(s, contract, actor="user:usr-1")
        assert err.value.code == "recipient_email_missing"

        user = make_user(s, email="dev1@example.com")
        s.get(models.Participant, "dev1").user_id = user.user_id
        s.commit()
        sent = contracts.send_contract(s, contract, actor="user:usr-1")
        assert sent.status == "sent"
        assert sent.sent_at and sent.expires_at and sent.reminder_at
        notification = s.scalars(
            select(models.Notification).where(
                models.Notification.project_id == "partner",
                models.Notification.kind == "contract_sent",
            )
        ).one()
        assert notification.recipient == "dev1@example.com"
        assert notification.attachment_path == contracts.draft_document(s, sent).pdf_path
        assert contract_event_types(s, contract) == ["created", "sent"]


def test_resend_only_from_sent_and_keeps_one_contract(legal_ready, factory):
    with factory() as s:
        contract = sent_contract(s)  # helper: draft + user + send
        first_id = contract.contract_id
        contracts.send_contract(s, contract, actor="user:usr-1")
        assert s.get(models.Contract, first_id).contract_id == first_id
        assert contract_event_types(s, contract) == ["created", "sent", "resent"]
        contracts.mark_viewed(s, contract, actor="user:usr-dev")
        with pytest.raises(contracts.ContractError) as err:
            contracts.send_contract(s, contract, actor="user:usr-1")
        assert err.value.code == "contract_status_invalid"
        assert err.value.status == 409


def test_remind_sent_and_viewed_only(legal_ready, factory):
    with factory() as s:
        contract = sent_contract(s)
        contracts.remind_contract(s, contract, actor="user:usr-1")
        assert contract.status == "sent"
        assert contract_event_types(s, contract) == ["created", "sent", "reminded"]
        assert s.scalars(
            select(models.Notification).where(models.Notification.kind == "contract_reminder")
        ).one() is not None
        contracts.mark_viewed(s, contract, actor="user:usr-dev")
        contracts.remind_contract(s, contract, actor="user:usr-1")
        assert contract.status == "viewed"


def test_view_is_idempotent_and_expire_due(legal_ready, factory):
    with factory() as s:
        contract = sent_contract(s)
        contracts.mark_viewed(s, contract, actor="user:usr-dev")
        contracts.mark_viewed(s, contract, actor="user:usr-dev")
        assert contract.status == "viewed"
        assert contract_event_types(s, contract) == ["created", "sent", "viewed"]
        contract.expires_at = "2020-01-01T00:00:00+00:00"
        s.commit()
        changed = contracts.expire_due(s, [contract])
        assert changed == [contract]
        assert contract.status == "expired"
        assert contract_event_types(s, contract)[-1] == "expired"


def test_list_expired_includes_due_sent_rows(legal_ready, factory):
    with factory() as s:
        contract = sent_contract(s)
        contract.expires_at = "2020-01-01T00:00:00+00:00"
        s.commit()
        rows = contracts.list_contracts(s, tenant_id="fonii", status="expired")
        assert [row.contract_id for row in rows] == [contract.contract_id]
        assert rows[0].status == "expired"
        assert contract_event_types(s, contract)[-1] == "expired"


def test_list_sent_excludes_due_rows_expired_in_same_call(legal_ready, factory):
    with factory() as s:
        contract = sent_contract(s)
        contract.expires_at = "2020-01-01T00:00:00+00:00"
        s.commit()
        assert contracts.list_contracts(s, tenant_id="fonii", status="sent") == []
        assert contract.status == "expired"


@pytest.mark.parametrize("state", ["draft", "expired", "signed"])
def test_remind_rejects_invalid_statuses(legal_ready, factory, state):
    with factory() as s:
        project = s.get(models.Project, "partner")
        contract = make_draft(s, project)
        contract.status = state
        s.commit()
        with pytest.raises(contracts.ContractError) as err:
            contracts.remind_contract(s, contract, actor="user:usr-1")
        assert err.value.code == "contract_status_invalid"
        assert err.value.status == 409


@pytest.mark.parametrize("state", ["draft", "expired", "signed"])
def test_mark_viewed_rejects_invalid_statuses(legal_ready, factory, state):
    with factory() as s:
        project = s.get(models.Project, "partner")
        contract = make_draft(s, project)
        contract.status = state
        s.commit()
        with pytest.raises(contracts.ContractError) as err:
            contracts.mark_viewed(s, contract, actor="user:usr-dev")
        assert err.value.code == "contract_status_invalid"
        assert err.value.status == 409


def test_expire_due_ignores_non_expirable_and_not_due(legal_ready, factory):
    with factory() as s:
        project = s.get(models.Project, "partner")
        past = "2020-01-01T00:00:00+00:00"
        future = "2999-01-01T00:00:00+00:00"
        draft = make_draft(s, project)
        draft.expires_at = past
        signed = make_draft(s, project)
        signed.status = "signed"
        signed.expires_at = past
        declined = make_draft(s, project)
        declined.status = "declined"
        declined.expires_at = past
        sent = make_draft(s, project)
        sent.status = "sent"
        sent.expires_at = future
        viewed = make_draft(s, project)
        viewed.status = "viewed"
        viewed.expires_at = future
        s.commit()
        rows = [draft, signed, declined, sent, viewed]
        assert contracts.expire_due(s, rows) == []
        assert [c.status for c in rows] == [
            "draft", "signed", "declined", "sent", "viewed",
        ]


def test_send_after_expiry_returns_409(legal_ready, factory):
    with factory() as s:
        contract = sent_contract(s)
        contract.expires_at = "2020-01-01T00:00:00+00:00"
        s.commit()
        with pytest.raises(contracts.ContractError) as err:
            contracts.send_contract(s, contract, actor="user:usr-1")
        assert err.value.code == "contract_status_invalid"
        assert err.value.status == 409
        assert contract.status == "expired"
        assert contract_event_types(s, contract)[-1] == "expired"
