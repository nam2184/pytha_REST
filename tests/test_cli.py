"""The command line surface."""

from __future__ import annotations

import json

import pytest

from pytha_REST.core.cli import default_namespace, main
from tests.conftest import SAMPLE, TOPIC


@pytest.fixture
def spec_file(tmp_path):
    target = tmp_path / "openapi.json"
    target.write_text(json.dumps(SAMPLE), encoding="utf-8")
    return target


@pytest.mark.parametrize(
    "title,expected",
    [
        ("Cabinet Configurator pymsg API", "cabinet_configurator_client"),
        ("Estimator REST Service", "estimator_client"),
        ("pymsg API", "pymsg_client"),
        ("3D Tools", "_3d_tools_client"),
        ("Report Client", "report_client"),
    ],
)
def test_default_namespace(title, expected):
    assert default_namespace(title) == expected


def test_generates_to_an_explicit_path(spec_file, tmp_path, capsys):
    out = tmp_path / "client.lua"
    assert main(["generate", str(spec_file), "-o", str(out)]) == 0
    source = out.read_text(encoding="utf-8")
    assert "function M.get_root(opts)" in source
    assert f'M.TOPIC = "{TOPIC}"' in source


def test_default_output_name_follows_the_namespace(spec_file, tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    assert main([str(spec_file)]) == 0
    assert (tmp_path / "sample_client.lua").exists()


def test_namespace_can_be_overridden(spec_file, tmp_path):
    out = tmp_path / "c.lua"
    assert main(["generate", str(spec_file), "--namespace", "cc", "-o", str(out)]) == 0
    assert "if not cc then cc = {} end" in out.read_text(encoding="utf-8")


def test_writes_to_stdout(spec_file, capsys):
    assert main(["generate", str(spec_file), "-o", "-"]) == 0
    assert "GENERATED FILE" in capsys.readouterr().out


def test_missing_parent_directory_is_created(spec_file, tmp_path):
    out = tmp_path / "nested" / "deep" / "client.lua"
    assert main(["generate", str(spec_file), "-o", str(out)]) == 0
    assert out.exists()


def test_list_prints_operations_and_writes_nothing(spec_file, tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    assert main(["list", str(spec_file)]) == 0
    out = capsys.readouterr().out
    assert "get_things_kind_name" in out
    assert "<kind>, <name>" in out
    assert list(tmp_path.glob("*.lua")) == []


def test_list_marks_mutating_and_session_flags(spec_file, capsys):
    main(["list", str(spec_file)])
    lines = capsys.readouterr().out.split("\n")
    mutating = next(line for line in lines if "patch_things_kind_parts" in line)
    session = next(line for line in lines if "get_things_kind_name" in line)
    assert mutating.strip().startswith("M")
    assert "S" in session


def test_check_validates_without_writing(spec_file, tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    assert main(["check", str(spec_file)]) == 0
    assert "generatable" in capsys.readouterr().err
    assert list(tmp_path.glob("*.lua")) == []


def test_a_missing_topic_exits_two(tmp_path, capsys):
    document = json.loads(json.dumps(SAMPLE))
    del document["x-pymsg"]
    target = tmp_path / "openapi.json"
    target.write_text(json.dumps(document), encoding="utf-8")

    assert main(["generate", str(target), "-o", str(tmp_path / "c.lua")]) == 2
    assert "no pymsg topic" in capsys.readouterr().err


def test_a_bare_topic_override_exits_two(spec_file, tmp_path, capsys):
    assert main(["generate", str(spec_file), "--topic", "CABINET-API-1", "-o", str(tmp_path / "c.lua")]) == 2
    assert "guid-qualified" in capsys.readouterr().err


def test_a_missing_file_exits_two(tmp_path, capsys):
    assert main(["generate", str(tmp_path / "nope.json"), "-o", str(tmp_path / "c.lua")]) == 2
    assert "no such file" in capsys.readouterr().err


def test_quiet_suppresses_notes(spec_file, tmp_path, capsys):
    main(["generate", str(spec_file), "-o", str(tmp_path / "c.lua"), "--quiet"])
    assert "note:" not in capsys.readouterr().err


def test_notes_are_reported_by_default(spec_file, tmp_path, capsys):
    main(["generate", str(spec_file), "-o", str(tmp_path / "c.lua")])
    assert "per ITEM" in capsys.readouterr().err


def test_the_real_document_generates_with_no_flags(tmp_path, capsys, real_document):
    """The committed document carries its own x-pymsg block, so nothing has to be supplied.

    This is the whole point of the addressing block: a freshly exported document is self-describing,
    and a caller never has to be told the topic out of band.
    """
    target = tmp_path / "real.json"
    target.write_text(json.dumps(real_document), encoding="utf-8")
    out = tmp_path / "c.lua"

    assert main(["generate", str(target), "-o", str(out)]) == 0
    assert "13 operation(s)" in capsys.readouterr().err

    source = out.read_text(encoding="utf-8")
    assert f'M.TOPIC = "{TOPIC}"' in source
    assert "M.API_VERSION = 2" in source


def test_a_document_stripped_of_addressing_is_refused(tmp_path, capsys, real_document):
    """And if the block is missing, the generator refuses rather than guessing a topic."""
    del real_document["x-pymsg"]
    target = tmp_path / "real.json"
    target.write_text(json.dumps(real_document), encoding="utf-8")

    assert main(["generate", str(target), "-o", str(tmp_path / "c.lua")]) == 2
    assert "no pymsg topic" in capsys.readouterr().err

    # ...but an explicit --topic still gets you there.
    assert (
        main(
            ["generate", str(target), "--topic", TOPIC, "--api-version", "2",
             "-o", str(tmp_path / "c.lua")]
        )
        == 0
    )
