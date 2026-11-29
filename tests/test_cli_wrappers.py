"""CLI-обёртки agent-kit и коннекторов: команды, ошибки, redaction.

Обёртки — тонкий слой над сессиями/клиентами; тесты фиксируют контракт
команд (коды выхода, тексты, передачу project_id), не дублируя их логику.
"""
from __future__ import annotations

import pathlib

import pytest
from typer.testing import CliRunner

from partner_agent_kit import cli as agent_cli
from partner_agent_kit.client import PartnerError
from partner_agent_kit.config import AgentConfig, load_config, save_config
from partner_cli.signing import generate_keypair
from partner_connectors import cli as connector_cli
from partner_connectors.sync import SyncError


def _config(tmp_path: pathlib.Path, **overrides) -> pathlib.Path:
    values = {
        "server_url": "http://testserver",
        "participant_id": "dev1",
        "project_id": "partner",
        "buffer_path": str(tmp_path / "agent-buffer.jsonl"),
        "device_private_key_path": str(tmp_path / "device_ed25519.key"),
    }
    values.update(overrides)
    cfg = AgentConfig(**values)
    return save_config(cfg, tmp_path / "agent.yaml")


def test_agent_init_without_device_writes_config(tmp_path):
    path = tmp_path / "agent.yaml"
    result = CliRunner().invoke(
        agent_cli.app,
        [
            "init", "--participant", "dev1", "--server-url", "http://testserver",
            "--project", "partner2", "--no-device", "--config", str(path),
        ],
    )
    assert result.exit_code == 0, result.output
    cfg = load_config(path)
    assert cfg.participant_id == "dev1"
    assert cfg.project_id == "partner2"
    assert cfg.device_id is None


def test_agent_init_registers_device(tmp_path, monkeypatch):
    calls: list[tuple[str, str]] = []

    class FakeClient:
        def __init__(self, url, token, *, project_id=""):
            self.project_id = project_id

        def register_device(self, participant, public_key, label):
            calls.append((participant, public_key, label))
            return {"device_id": "dev-1"}

    monkeypatch.setattr(agent_cli, "PartnerClient", FakeClient)
    path = tmp_path / "agent.yaml"
    result = CliRunner().invoke(
        agent_cli.app,
        [
            "init", "--participant", "dev1", "--server-url", "http://testserver",
            "--device-label", "ноутбук", "--config", str(path),
        ],
    )
    assert result.exit_code == 0, result.output
    cfg = load_config(path)
    assert cfg.device_id == "dev-1"
    assert cfg.device_private_key and len(cfg.device_private_key) == 64
    assert calls[0][0] == "dev1" and calls[0][2] == "ноутбук"
    assert len(calls[0][1]) == 64  # сервер получает только публичный ключ


def test_agent_show_config_redacts_secrets(tmp_path):
    private_hex, _public_hex = generate_keypair()
    path = _config(tmp_path, api_token="api-secret", device_private_key=private_hex)
    result = CliRunner().invoke(
        agent_cli.app, ["show-config", "--config", str(path)]
    )
    assert result.exit_code == 0, result.output
    assert "api-secret" not in result.output
    assert private_hex not in result.output
    assert "***" in result.output


def test_agent_status_local(tmp_path):
    path = _config(tmp_path)
    result = CliRunner().invoke(
        agent_cli.app, ["status", "--local", "--config", str(path)]
    )
    assert result.exit_code == 0, result.output
    assert "Локальная сессия" in result.output
    assert "dev1" in result.output


def test_agent_start_and_stop_with_session(tmp_path, monkeypatch):
    class FakeSession:
        def __init__(self, cfg):
            self.cfg = cfg

        def start(self, **kwargs):
            return "ses-1"

        def flush(self):
            return {"pending": 1, "failed": []}

        def stop(self):
            return {"sent": 2, "pending": 0}

    monkeypatch.setattr(agent_cli, "AgentSession", FakeSession)
    path = _config(tmp_path)
    runner = CliRunner()

    started = runner.invoke(
        agent_cli.app, ["start", "--task", "T-1", "--config", str(path)]
    )
    assert started.exit_code == 0, started.output
    assert "Сессия ses-1" in started.output
    assert "Офлайн: 1" in started.output

    stopped = runner.invoke(agent_cli.app, ["stop", "--config", str(path)])
    assert stopped.exit_code == 0, stopped.output
    assert "Отправлено: 2" in stopped.output


def test_agent_flush_reports_rejected(tmp_path, monkeypatch):
    class FakeSession:
        def __init__(self, cfg):
            pass

        def flush(self):
            return {
                "sent": 1,
                "pending": 0,
                "failed": [{"key": "ev-1", "code": "duplicate_seq"}],
            }

    monkeypatch.setattr(agent_cli, "AgentSession", FakeSession)
    path = _config(tmp_path)
    result = CliRunner().invoke(agent_cli.app, ["flush", "--config", str(path)])
    assert result.exit_code == 0, result.output
    assert "ev-1" in result.output and "duplicate_seq" in result.output


def test_agent_day_error_is_exit_1(tmp_path, monkeypatch):
    class FakeClient:
        def __init__(self, *args, **kwargs):
            pass

        def get_day(self, date, participant_id):
            raise PartnerError("сервер недоступен")

    monkeypatch.setattr(agent_cli, "PartnerClient", FakeClient)
    path = _config(tmp_path)
    result = CliRunner().invoke(
        agent_cli.app, ["day", "2026-11-12", "--config", str(path)]
    )
    assert result.exit_code == 1
    assert "сервер недоступен" in result.output


def test_agent_mcp_starts_stdio_server(tmp_path, monkeypatch):
    called: list[str] = []

    class FakeMCPServer:
        def __init__(self, cfg):
            self.cfg = cfg

        def serve_stdio(self):
            called.append(self.cfg.project_id)

    monkeypatch.setattr(agent_cli, "MCPServer", FakeMCPServer)
    path = _config(tmp_path, project_id="partner2")
    result = CliRunner().invoke(agent_cli.app, ["mcp", "--config", str(path)])
    assert result.exit_code == 0, result.output
    assert called == ["partner2"]


def test_agent_invalid_config_is_exit_1(tmp_path):
    path = tmp_path / "agent.yaml"
    result = CliRunner().invoke(
        agent_cli.app, ["status", "--local", "--config", str(path)]
    )
    assert result.exit_code == 1
    assert "participant_id не задан" in result.output


def test_agent_device_register_saves_secret(tmp_path, monkeypatch):
    class FakeClient:
        def __init__(self, *args, **kwargs):
            pass

        def register_device(self, participant, public_key, label):
            return {"device_id": "dev-2"}

    monkeypatch.setattr(agent_cli, "PartnerClient", FakeClient)
    path = _config(tmp_path)
    result = CliRunner().invoke(
        agent_cli.app, ["device-register", "--label", "new", "--config", str(path)]
    )
    assert result.exit_code == 0, result.output
    cfg = load_config(path)
    assert cfg.device_id == "dev-2"
    assert cfg.device_private_key and len(cfg.device_private_key) == 64


def test_agent_heartbeat_pause_resume(tmp_path, monkeypatch):
    calls: list[object] = []

    class FakeSession:
        def __init__(self, cfg):
            pass

        def heartbeat(self, signals, idle_sec=None):
            calls.append((signals, idle_sec))
            return [{"seq": 0}]

        def flush(self):
            return {"pending": 0, "failed": []}

        def pause(self):
            calls.append("pause")

        def resume(self):
            calls.append("resume")

    monkeypatch.setattr(agent_cli, "AgentSession", FakeSession)
    path = _config(tmp_path)
    runner = CliRunner()

    beat = runner.invoke(
        agent_cli.app,
        ["heartbeat", "--input", "3", "--tool-calls", "2", "--idle-sec", "5",
         "--config", str(path)],
    )
    assert beat.exit_code == 0, beat.output
    assert "Heartbeat: 1" in beat.output
    assert calls[0][1] == 5.0

    assert runner.invoke(agent_cli.app, ["pause", "--config", str(path)]).exit_code == 0
    assert runner.invoke(agent_cli.app, ["resume", "--config", str(path)]).exit_code == 0
    assert calls[-2:] == ["pause", "resume"]


def test_agent_run_daemon(tmp_path, monkeypatch):
    def fake_run(config, **kwargs):
        return {
            "session_id": "ses-run",
            "ticks": 2,
            "heartbeats": 2,
            "flush": {"pending": 0},
        }

    monkeypatch.setattr(agent_cli, "run_daemon", fake_run)
    path = _config(tmp_path)
    result = CliRunner().invoke(
        agent_cli.app, ["run", "--iterations", "2", "--config", str(path)]
    )
    assert result.exit_code == 0, result.output
    assert "ses-run" in result.output and "2 тиков" in result.output


def test_agent_status_remote(tmp_path, monkeypatch):
    class FakeClient:
        def __init__(self, *args, **kwargs):
            pass

        def get_status(self, participant_id, month):
            return {
                "month": month or "2026-11",
                "paid_hours_month": "4",
                "amount_rub_month": "2000",
                "share_bp_month": "2",
            }

    monkeypatch.setattr(agent_cli, "PartnerClient", FakeClient)
    path = _config(tmp_path)
    result = CliRunner().invoke(
        agent_cli.app, ["status", "--month", "2026-11", "--config", str(path)]
    )
    assert result.exit_code == 0, result.output
    assert "2026-11" in result.output and "4" in result.output


def test_agent_explain_prints_json(tmp_path, monkeypatch):
    class FakeClient:
        def __init__(self, *args, **kwargs):
            pass

        def explain_day(self, date, participant_id):
            return {"date": date, "participant_id": participant_id}

    monkeypatch.setattr(agent_cli, "PartnerClient", FakeClient)
    path = _config(tmp_path)
    result = CliRunner().invoke(
        agent_cli.app, ["explain", "2026-11-12", "--config", str(path)]
    )
    assert result.exit_code == 0, result.output
    assert "2026-11-12" in result.output


def test_connector_sync_repo_success(monkeypatch):
    seen: dict = {}

    class FakeConnector:
        def __init__(self, repo, token, base_url):
            seen.update(repo=repo, token=token, base_url=base_url)

    def fake_sync(connector, *, server_url, project_id, api_token):
        seen.update(server_url=server_url, project_id=project_id, api_token=api_token)
        return {"status": "accepted", "facts": 2, "linked_sessions": ["s1"]}

    monkeypatch.setattr(connector_cli, "GitHubConnector", FakeConnector)
    monkeypatch.setattr(connector_cli, "sync", fake_sync)
    result = CliRunner().invoke(
        connector_cli.app,
        [
            "sync-repo", "--repo", "acme/partner", "--project", "partner2",
            "--server-url", "http://server", "--token", "api-token",
        ],
    )
    assert result.exit_code == 0, result.output
    assert "accepted" in result.output and "фактов 2" in result.output
    assert seen["project_id"] == "partner2"
    assert seen["server_url"] == "http://server"


def test_connector_sync_repo_requires_api_url_for_forgejo():
    result = CliRunner().invoke(
        connector_cli.app, ["sync-repo", "--repo", "acme/partner", "--forge", "forgejo"]
    )
    assert result.exit_code == 1
    assert "нужен --api-url" in result.output


def test_connector_sync_repo_unknown_forge():
    result = CliRunner().invoke(
        connector_cli.app, ["sync-repo", "--repo", "acme/partner", "--forge", "svn"]
    )
    assert result.exit_code == 1
    assert "github | forgejo | gitea" in result.output


def test_connector_sync_repo_reports_sync_error(monkeypatch):
    class FakeConnector:
        def __init__(self, *args, **kwargs):
            pass

    def broken_sync(*args, **kwargs):
        raise SyncError("сервер отклонил импорт")

    monkeypatch.setattr(connector_cli, "GitHubConnector", FakeConnector)
    monkeypatch.setattr(connector_cli, "sync", broken_sync)
    result = CliRunner().invoke(
        connector_cli.app, ["sync-repo", "--repo", "acme/partner"]
    )
    assert result.exit_code == 1
    assert "сервер отклонил импорт" in result.output


@pytest.mark.parametrize(
    ("forge", "symbol"),
    [("forgejo", "ForgejoConnector"), ("gitea", "GiteaConnector")],
)
def test_connector_sync_repo_selfhosted_forges(monkeypatch, forge, symbol):
    seen: dict = {}

    class FakeConnector:
        def __init__(self, repo, token, base_url):
            seen.update(repo=repo, token=token, base_url=base_url)

    monkeypatch.setattr(connector_cli, symbol, FakeConnector)
    monkeypatch.setattr(
        connector_cli,
        "sync",
        lambda *args, **kwargs: {
            "status": "accepted",
            "facts": 0,
            "linked_sessions": [],
        },
    )
    result = CliRunner().invoke(
        connector_cli.app,
        [
            "sync-repo", "--repo", "acme/partner", "--forge", forge,
            "--api-url", "https://git.example",
        ],
    )
    assert result.exit_code == 0, result.output
    assert seen["base_url"] == "https://git.example"
