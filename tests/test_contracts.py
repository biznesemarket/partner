"""Contracts: статусная машина, форма моделей и генерация документов (Фаза 4)."""
from __future__ import annotations

import hashlib
import pathlib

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
