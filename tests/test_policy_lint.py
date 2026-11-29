"""policy_lint не должен падать traceback'ом на битом вводе."""
from __future__ import annotations

from partner_cli.policy_lint import lint


def test_broken_yaml_is_reported_not_raised(tmp_path):
    path = tmp_path / "policy.yaml"
    path.write_text("meta: [unclosed\n", encoding="utf-8")
    errors = lint(str(path))
    assert errors and errors[0].startswith("[yaml]")


def test_non_object_yaml_is_reported_not_raised(tmp_path):
    path = tmp_path / "policy.yaml"
    path.write_text("- just\n- a list\n", encoding="utf-8")
    errors = lint(str(path))
    assert errors and "ожидается YAML-объект" in errors[0]


def test_broken_sections_do_not_crash(tmp_path):
    path = tmp_path / "policy.yaml"
    path.write_text(
        "meta: {}\neconomics: text\ntime: []\nversions: {rate: text}\n",
        encoding="utf-8",
    )
    errors = lint(str(path))
    assert any("versions.rate" in error for error in errors)


def test_non_numeric_fields_do_not_crash(tmp_path):
    path = tmp_path / "policy.yaml"
    path.write_text(
        "meta: {}\n"
        "economics: {rate_rub_per_hour: x, valuation_rub: 10_000_000, "
        "currency: RUB}\n"
        "time: {daily_cap_hours: x}\n"
        "versions:\n"
        "  rate:\n"
        "    - effective_from: 2026-01-01\n"
        "      value: x\n"
        "      reason: причина\n"
        "      approved_by: director\n",
        encoding="utf-8",
    )
    errors = lint(str(path))
    assert errors
    assert any("versions.rate" in error for error in errors)


def test_policy_example_is_valid():
    assert lint("docs/02-policy/policy.example.yaml", as_of_arg="2026-11-28") == []
