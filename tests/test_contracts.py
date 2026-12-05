"""Contracts: статусная машина и форма моделей (Фаза 4)."""
from __future__ import annotations

from partner_server import contracts, models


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
