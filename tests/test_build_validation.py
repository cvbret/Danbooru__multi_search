from __future__ import annotations

import io
import re
import tarfile
import zipfile
from pathlib import Path
from unittest.mock import patch

import pytest

from scripts import verify_build


LINUX_PACKAGE_PATTERN = re.compile(
    r"^\s+(lib[0-9A-Za-z.+-]+)(?:\s+\\)?\s*$",
    re.MULTILINE,
)


def _linux_packages(path: Path) -> set[str]:
    return set(LINUX_PACKAGE_PATTERN.findall(path.read_text(encoding="utf-8")))


def test_current_python_keeps_virtual_environment_launcher_path(
    tmp_path: Path,
    monkeypatch,
) -> None:
    launcher = tmp_path / "environment" / "bin" / "python"
    expected = launcher.absolute()
    monkeypatch.setattr(verify_build.sys, "executable", str(launcher))

    with patch.object(
        Path,
        "resolve",
        side_effect=AssertionError("virtual environment launcher was resolved"),
    ):
        actual = verify_build._current_python()

    assert actual == expected


def test_source_copy_excludes_validation_and_windows_build_trees_but_keeps_production(tmp_path, monkeypatch):
    source = tmp_path / "source"
    production = (
        "pyproject.toml",
        "src/danbooru_multi_search/__init__.py",
        "src/danbooru_multi_search/ui/qml/M2Main.qml",
        "packaging/windows/DanbooruMultiSearch.spec",
        "scripts/check_installed_package.py",
    )
    excluded = (".tools", ".windows-build", ".windows-build-m3-007")
    for name in production:
        path = source / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("production\n", encoding="utf-8")
    for name in excluded:
        path = source / name / "nested" / "artifact.bin"
        path.parent.mkdir(parents=True)
        path.write_bytes(b"validation artifact")
    monkeypatch.setattr(verify_build, "PROJECT_ROOT", source)
    destination = tmp_path / "copied"
    verify_build._copy_project(destination)
    assert {path.relative_to(destination).as_posix() for path in destination.rglob("*") if path.is_file()} == set(production)
    assert all((destination / name).read_text(encoding="utf-8") == "production\n" for name in production)
    assert all(not (destination / name).exists() for name in excluded)


def test_linux_qt_package_lists_match_and_include_runtime_libraries() -> None:
    container_script = verify_build.PROJECT_ROOT / "scripts" / "run_linux_validation.sh"
    workflow = verify_build.PROJECT_ROOT / ".github" / "workflows" / "ci.yml"

    container_packages = _linux_packages(container_script)
    workflow_packages = _linux_packages(workflow)

    assert {"libglib2.0-0t64", "libgssapi-krb5-2"} <= container_packages
    assert workflow_packages == container_packages


def _write_test_wheel(path: Path, qml_members: set[str]) -> None:
    with zipfile.ZipFile(path, mode="w") as archive:
        for member in qml_members:
            archive.writestr(member, "import QtQuick\nItem {}\n")
        archive.writestr(
            "danbooru_multi_search-0.1.0.dist-info/METADATA",
            "\n".join(
                (
                    "Metadata-Version: 2.4",
                    "Name: danbooru-multi-search",
                    "Version: 0.1.0",
                    "Requires-Python: >=3.11,<3.14",
                    "Requires-Dist: PySide6>=6.12,<6.13",
                    "",
                )
            ),
        )
        archive.writestr(
            "danbooru_multi_search-0.1.0.dist-info/entry_points.txt",
            "[console_scripts]\n"
            "danbooru-multi-search = danbooru_multi_search.__main__:main\n",
        )


@pytest.mark.parametrize(
    "missing_member",
    verify_build.EXPECTED_RESOURCE_MEMBERS,
)
def test_wheel_validation_requires_every_qml_file(
    tmp_path: Path,
    missing_member: str,
) -> None:
    wheel = tmp_path / "test.whl"
    members = set(verify_build.EXPECTED_RESOURCE_MEMBERS) - {missing_member}
    _write_test_wheel(wheel, members)

    with pytest.raises(verify_build.ValidationError, match="required QML"):
        verify_build.verify_wheel(wheel)


def _write_test_sdist(
    path: Path,
    source_root: Path,
    missing_member: str,
) -> None:
    required = {"pyproject.toml"}
    required.update(
        item.relative_to(source_root).as_posix()
        for item in (source_root / "src" / "danbooru_multi_search").rglob("*.py")
        if item.is_file()
    )
    required.update(f"src/{member}" for member in verify_build.EXPECTED_RESOURCE_MEMBERS)
    required.remove(missing_member)
    with tarfile.open(path, mode="w:gz") as archive:
        for member in sorted(required):
            data = io.BytesIO(b"placeholder\n")
            info = tarfile.TarInfo(f"danbooru_multi_search-0.1.0/{member}")
            info.size = len(data.getbuffer())
            archive.addfile(info, data)


@pytest.mark.parametrize(
    "missing_member",
    tuple(f"src/{member}" for member in verify_build.EXPECTED_RESOURCE_MEMBERS),
)
def test_source_distribution_validation_requires_every_qml_file(
    tmp_path: Path,
    missing_member: str,
) -> None:
    source_distribution = tmp_path / "test.tar.gz"
    _write_test_sdist(
        source_distribution,
        verify_build.PROJECT_ROOT,
        missing_member,
    )

    with pytest.raises(verify_build.ValidationError, match="missing required files"):
        verify_build.verify_source_distribution(
            source_distribution,
            verify_build.PROJECT_ROOT,
        )


def test_installed_package_check_closes_the_complete_ui_session() -> None:
    source = verify_build.INSTALLED_CHECK_SCRIPT.read_text(encoding="utf-8")

    assert 'contextProperty(\n        "sessionController"\n    )' in source
    assert "ui_session = session_controller.parent()" in source
    assert "ui_session.shutdown()" in source
    assert "controller.shutdown()" not in source
