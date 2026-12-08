"""Проверки исходников руководств «Партнер кодер» без сборки PDF/DOCX."""
from __future__ import annotations

import pathlib
import sys

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))


def _manuals():
    import build_manuals

    return [build_manuals._read_manual(spec) for spec in build_manuals.MANUALS]


def test_manual_sources_exist_and_are_approved():
    for manual in _manuals():
        assert manual.path.is_file(), manual.spec.source
        assert manual.status.lower() == "approved", manual.spec.source
        assert manual.meta.get("Версия"), manual.spec.source
        assert manual.meta.get("Дата"), manual.spec.source


def test_links_and_vendor_isolation():
    import build_manuals

    errors = build_manuals.check_manuals(_manuals())
    assert errors == []


def test_cheatsheets_are_one_page_sources():
    for manual in _manuals():
        if manual.spec.kind == "cheatsheet":
            assert "одна страница" in manual.meta.get("Формат", "").lower()


def test_docs_site_excludes_vendor_manuals(tmp_path):
    import build_docs_site

    published, _ = build_docs_site.build(ROOT, tmp_path / "site")
    pages = list((tmp_path / "site").glob("*.html"))
    assert pages
    assert not any("11-manuals__vendor" in page.name for page in pages)
    assert not any("09-delivery" in page.name for page in pages)
    assert any("11-manuals__README" in page.name for page in pages)
    assert published > 0
    readme = (tmp_path / "site" / "docs__11-manuals__README.html").read_text(encoding="utf-8")
    assert 'href="docs__11-manuals__customer__02-administrator.html"' in readme
    assert 'href="customer/02-administrator.md"' not in readme


def test_docs_site_has_manuals_group():
    import build_docs_site

    assert "11-manuals" in build_docs_site.GROUP_TITLES
    assert "Партнер" in build_docs_site.GROUP_TITLES["11-manuals"]


def test_client_zip_has_no_vendor_prefix():
    import build_manuals

    assert build_manuals.CLIENT_ZIP_NAME.endswith(".zip")
    assert build_manuals.VENDOR_PREFIX == "docs/11-manuals/vendor/"
    for spec in build_manuals.MANUALS:
        if spec.audience == "client":
            assert not spec.source.startswith(build_manuals.VENDOR_PREFIX)
