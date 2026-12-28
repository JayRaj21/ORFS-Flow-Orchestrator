from importlib import metadata

import pytest

from flow_orchestrator import cli


def _version_output(capsys):
    with pytest.raises(SystemExit) as exc:
        cli.main(["--version"])
    assert exc.value.code == 0
    return capsys.readouterr().out


def test_version_comes_from_package_metadata(capsys):
    assert _version_output(capsys) == f"flow-orch {metadata.version('orfs-flow-orchestrator')}\n"


def test_version_without_install_metadata(monkeypatch, capsys):
    def missing(name):
        raise metadata.PackageNotFoundError(name)

    monkeypatch.setattr(cli.metadata, "version", missing)
    assert _version_output(capsys) == "flow-orch unknown (package not installed)\n"
