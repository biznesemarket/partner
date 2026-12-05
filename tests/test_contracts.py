"""Contracts: статусная машина, форма моделей и генерация документов (Фаза 4)."""
from __future__ import annotations

import hashlib
import pathlib

import pytest
from sqlalchemy import select

from partner_server import contracts, models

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
