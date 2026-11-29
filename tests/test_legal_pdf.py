"""PDF/email юридического модуля: approval-workflow, генерация, вложение.

Проверяется:
- без утверждения шаблонов PDF не генерируется (template_not_approved);
- юрист утверждает версию шаблонов, G-09 закрывается;
- PDF создается с кириллицей, sha256 и записью в legal_documents;
- письмо получает PDF-вложение (проверка MIME через fake SMTP);
- отсутствие полей шаблона — управляемая ошибка, а не 500.
"""
from __future__ import annotations

import hashlib
import pathlib
import re
from email.message import EmailMessage

import pytest

from partner_server import legal, models, notify, pdf
from partner_server.config import settings


@pytest.fixture()
def legal_file(tmp_path):
    path = tmp_path / "legal.yaml"
    old = settings.legal_file
    object.__setattr__(settings, "legal_file", str(path))
    yield path
    object.__setattr__(settings, "legal_file", old)


def approve(client, version="2.0"):
    r = client.post(
        "/v1/legal/templates/approve",
        json={"version": version, "actor": "юрист", "pdf_enabled": True,
              "evidence": "шаблоны проверены"},
    )
    assert r.status_code == 200, r.text
    return r.json()


def sample_data(template: str) -> dict:
    """Все поля шаблона с осмысленными значениями."""
    names = sorted(set(re.findall(r"{{\s*([A-Za-z0-9_]+)\s*}}", template)))
    data = {name: "—" for name in names}
    data.update(
        {
            "organization": "ООО «ФОНИИ»",
            "participant": "dev1",
            "project": "Партнер",
            "legal_entity": "ООО «ФОНИИ»",
            "jurisdiction": "Российская Федерация",
            "rate_rub_per_hour": "500",
            "cash_share_pct": "0",
            "fixed": "по договору",
            "payment_terms": "ежемесячно",
            "tax_terms": "НДФЛ",
            "fixation_terms": "по снапшоту",
            "appendix_ref": "Приложение 1",
            "period": "2026-11-10 — 2026-11-16",
            "paid_hours": "40",
            "amount_rub": "20000",
            "cash_rub": "0",
            "equity_rub": "20000",
            "share_pct": "0.2000",
            "current_pct": "0.2000",
            "valuation_rub": "10000000",
            "vmax_rub": "10000000",
            "pending_pct": "0",
            "cap_unmet_pct": "0",
            "notice_days": "3",
            "effective_from": "2026-12-01",
            "old_valuation_rub": "10000000",
            "new_valuation_rub": "20000000",
            "current_rub_before": "20000",
            "current_rub_after": "40000",
            "base_pct": "0.2000",
            "reason": "переоценка",
            "approved_by": "директор",
            "snapshot_month": "2026-11",
            "snapshot_sha256": "a" * 64,
            "snapshot_git_ref": "abc123",
            "repricing_terms": "по текущей оценке",
            "exercise_terms": "по решению сторон",
            "loan_amount": "100000",
            "transfer_terms": "на счёт",
            "interest_terms": "0%",
            "loan_term": "12 месяцев",
            "weekly_email_day": "понедельник",
        }
    )
    return data


def test_pdf_requires_lawyer_approval(client, legal_file):
    data = sample_data(legal.PARTICIPANT_AGREEMENT_MD)
    r = client.post(
        "/v1/legal/documents",
        json={"project_id": "partner", "kind": "contract", "recipient": "dev1",
              "data": data, "actor": "директор"},
    )
    assert r.status_code == 403
    assert r.json()["detail"]["code"] == "template_not_approved"

    approved = approve(client)
    assert approved["generation_allowed"] is True
    assert approved["template_version"] == "2.0"


def test_generate_contract_pdf_and_email_attachment(client, legal_file, factory, monkeypatch):
    approve(client)
    data = sample_data(legal.PARTICIPANT_AGREEMENT_MD)

    class FakeSMTP:
        instances: list["FakeSMTP"] = []

        def __init__(self, host, port, timeout=None):
            self.host, self.port, self.timeout = host, port, timeout
            self.message: EmailMessage | None = None
            FakeSMTP.instances.append(self)

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def starttls(self):
            pass

        def login(self, user, password):
            pass

        def send_message(self, message):
            self.message = message

    old_host = settings.smtp_host
    old_to = settings.smtp_to
    old_starttls = settings.smtp_starttls
    object.__setattr__(settings, "smtp_host", "smtp.example")
    object.__setattr__(settings, "smtp_to", "lawyer@example")
    object.__setattr__(settings, "smtp_starttls", False)
    monkeypatch.setattr(notify.smtplib, "SMTP", FakeSMTP)
    FakeSMTP.instances.clear()
    try:
        r = client.post(
            "/v1/legal/documents",
            json={"project_id": "partner", "kind": "contract", "recipient": "dev1",
                  "data": data, "actor": "директор"},
        )
        assert r.status_code == 201, r.text
        result = r.json()
        assert result["email_delivered"] is True
        path = pathlib.Path(result["pdf_path"])
        assert path.exists()
        raw = path.read_bytes()
        assert raw.startswith(b"%PDF")
        assert len(raw) > 1500
        assert path.name.endswith(".pdf")
        assert result["sha256"] == hashlib.sha256(raw).hexdigest()

        smtp = FakeSMTP.instances[-1]
        assert smtp.message is not None
        attachments = [
            part for part in smtp.message.walk()
            if part.get_content_type() == "application/pdf"
        ]
        assert attachments, "PDF не приложен к письму"
        assert attachments[0].get_filename().endswith(".pdf")
        assert attachments[0].get_payload(decode=True).startswith(b"%PDF")

        with factory() as s:
            rows = s.query(models.LegalDocument).all()
            assert len(rows) == 1
            assert rows[0].sha256 == result["sha256"]
            n = s.get(models.Notification, result["notification_id"])
            assert n.attachment_name.endswith(".pdf")
            assert n.attachment_path.endswith(".pdf")

        listing = client.get(
            "/v1/legal/documents", params={"project_id": "partner"}
        ).json()["documents"]
        assert listing[0]["document_id"] == result["document_id"]
    finally:
        object.__setattr__(settings, "smtp_host", old_host)
        object.__setattr__(settings, "smtp_to", old_to)
        object.__setattr__(settings, "smtp_starttls", old_starttls)


def test_missing_template_field_is_controlled(client, legal_file):
    approve(client)
    r = client.post(
        "/v1/legal/documents",
        json={"project_id": "partner", "kind": "contract", "recipient": "dev1",
              "data": {"participant": "dev1"}, "actor": "директор"},
    )
    assert r.status_code == 422
    assert r.json()["detail"]["code"] == "missing_template_field"


def test_unknown_document_kind(client, legal_file):
    approve(client)
    r = client.post(
        "/v1/legal/documents",
        json={"project_id": "partner", "kind": "nope", "recipient": "dev1",
              "data": {}, "actor": "директор"},
    )
    assert r.status_code == 422
    assert r.json()["detail"]["code"] == "unknown_document_kind"


def test_render_markdown_pdf_cyrillic(tmp_path):
    path = tmp_path / "test.pdf"
    pdf.render_markdown_pdf(
        "# Договор\n\nПроект «Партнер»: доля 0,5%.\n\n- пункт один\n- пункт два\n",
        path,
        title="Проверка",
    )
    assert path.read_bytes().startswith(b"%PDF")
    assert path.stat().st_size > 1000
