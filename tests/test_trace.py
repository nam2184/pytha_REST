"""The --trace command.

Trace runs the real generated client, so these tests are checking the tracer's plumbing --
argument parsing, channel selection, exit codes, reporting -- rather than re-checking client
behaviour that test_client_runtime.py already covers.
"""

from __future__ import annotations

import json

import pytest

from pytha_REST.core.cli import main
from pytha_REST.core.trace import TraceError, parse_token, split_arguments, trace
from pytha_REST.core.contract import build_contract
from tests.conftest import SAMPLE, TOPIC

pytest.importorskip("lupa")


@pytest.fixture
def spec_file(tmp_path):
    target = tmp_path / "openapi.json"
    target.write_text(json.dumps(SAMPLE), encoding="utf-8")
    return target


@pytest.fixture
def contract():
    built, _ = build_contract(SAMPLE)
    return built


# ---------------------------------------------------------------------------
# Argument parsing
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "text,expected",
    [
        ("base", "base"),
        ("My Unit", "My Unit"),
        ("10", 10),
        ("1.5", 1.5),
        ("true", True),
        ("false", False),
        ('{"a":1}', {"a": 1}),
        ('["x","y"]', ["x", "y"]),
        ("", ""),
        ("not/json", "not/json"),
    ],
)
def test_parse_token(text, expected):
    assert parse_token(text) == expected


def test_path_values_are_consumed_positionally_then_opts():
    positional, opts, notes = split_arguments(["base", "My Unit", "source=local", "limit=5"], 2)
    assert positional == ["base", "My Unit"]
    assert opts == {"source": "local", "limit": 5}
    assert notes == []


def test_a_path_value_may_contain_an_equals_sign():
    """Positional consumption comes first precisely so this needs no escaping."""
    positional, opts, _ = split_arguments(["a=b", "mode=fast"], 1)
    assert positional == ["a=b"]
    assert opts == {"mode": "fast"}


def test_too_few_arguments_is_an_error():
    with pytest.raises(TraceError, match="takes 2 path parameter"):
        split_arguments(["only-one"], 2)


def test_a_stray_token_is_an_error():
    with pytest.raises(TraceError, match="not key=value"):
        split_arguments(["base", "stray"], 1)


def test_null_is_reported_as_unsendable():
    """A Lua table cannot hold nil, so there is no way to express an explicit null."""
    _, opts, notes = split_arguments(["f=null"], 0)
    assert opts == {}
    assert any("unsendable" in note for note in notes)


# ---------------------------------------------------------------------------
# Tracing
# ---------------------------------------------------------------------------


def test_trace_reports_the_message_that_would_be_sent(contract):
    result = trace(
        contract,
        namespace="t",
        operation_id="get_things_kind_name",
        tokens=["widget", "left", "mode=fast"],
    )
    assert result["ok"] is True
    message = result["sent"][-1]
    assert message["topic"] == TOPIC
    assert message["subject"]["method"] == "GET"
    assert message["subject"]["path"] == "/things/widget/left"
    assert message["subject"]["query"]["mode"] == "fast"
    assert message["value"]["api_version"] == 2


def test_trace_records_path_params_by_name(contract):
    result = trace(
        contract, namespace="t", operation_id="get_things_kind_name",
        tokens=["widget", "left", "mode=fast"],
    )
    assert result["path_params"] == {"kind": "widget", "name": "left"}


def test_trace_shows_a_local_rejection_and_no_message(contract):
    result = trace(
        contract, namespace="t", operation_id="get_things_kind_name",
        tokens=["widget", "left", "mode=sideways"],
    )
    assert result["ok"] is False
    assert result["value"]["kind"] == "client"
    assert result["sent"] == []


def test_trace_can_simulate_a_service_refusal(contract):
    result = trace(
        contract, namespace="t", operation_id="get_root", tokens=[],
        response={"status": 409, "ok": False, "error": {"code": "no_session", "message": "none"}},
    )
    assert result["ok"] is False
    assert result["value"]["kind"] == "api"
    assert result["value"]["status"] == 409
    assert result["value"]["code"] == "no_session"
    # It still went out -- the service answered.
    assert len(result["sent"]) == 1


def test_a_status_of_400_or_more_selects_the_failure_channel(contract):
    """Mirrors pymsg/response.lua rather than needing a separate flag."""
    result = trace(contract, namespace="t", operation_id="get_root", tokens=[],
                   response={"status": 500, "error": {"code": "internal", "message": "x"}})
    assert result["ok"] is False
    assert result["value"]["kind"] == "api"


def test_trace_can_simulate_a_transport_failure(contract):
    result = trace(contract, namespace="t", operation_id="get_root", tokens=[],
                   transport_error="plugin is busy")
    assert result["ok"] is False
    assert result["value"]["kind"] == "transport"
    assert result["value"]["message"] == "plugin is busy"


def test_trace_can_simulate_no_handler(contract):
    result = trace(contract, namespace="t", operation_id="get_root", tokens=[], no_handler=True)
    assert result["ok"] is False
    assert result["value"]["kind"] == "transport"
    assert result["sent"] == []


def test_trace_surfaces_warnings(contract):
    result = trace(
        contract, namespace="t", operation_id="get_root", tokens=[],
        response={"status": 200, "ok": True, "body": {}, "warnings": ["catalog X unreadable"]},
    )
    assert result["meta"]["warnings"] == ["catalog X unreadable"]


def test_trace_passes_structured_body_values_through(contract):
    result = trace(
        contract, namespace="t", operation_id="patch_things_kind_parts",
        tokens=["widget", 'set={"depth":580}', "rebuild=true"],
    )
    assert result["ok"] is True
    body = result["sent"][-1]["subject"]["body"]
    assert body["set"] == {"depth": 580}
    assert body["rebuild"] is True


def test_an_unknown_operation_lists_what_exists(contract):
    with pytest.raises(TraceError, match="get_root"):
        trace(contract, namespace="t", operation_id="nope", tokens=[])


def test_trace_does_not_touch_persisted_state(contract):
    """A remembered address from a real session must not change what a trace reports."""
    result = trace(contract, namespace="t", operation_id="get_root", tokens=[])
    assert result["sent"][-1]["address"] == "trace-address-1"


# ---------------------------------------------------------------------------
# Through the CLI
# ---------------------------------------------------------------------------


def test_cli_trace_prints_a_report_and_exits_zero(spec_file, capsys):
    code = main(["trace", str(spec_file), "get_things_kind_name", "widget", "left", "mode=fast"])
    out = capsys.readouterr().out
    assert code == 0
    assert "pymsg.send_message" in out
    assert '"path": "/things/widget/left"' in out
    assert "result      ok" in out


def test_cli_trace_exits_one_when_the_call_fails(spec_file, capsys):
    """So a trace can be dropped straight into a smoke test."""
    code = main(["trace", str(spec_file), "get_things_kind_name", "widget", "left"])
    assert code == 1
    assert "REJECTED LOCALLY" in capsys.readouterr().out


def test_cli_trace_writes_no_file(spec_file, tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    main(["trace", str(spec_file), "get_root"])
    assert list(tmp_path.glob("*.lua")) == []


def test_cli_trace_json_is_machine_readable(spec_file, capsys):
    code = main(["trace", str(spec_file), "get_root", "--json"])
    assert code == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["operation"]["id"] == "get_root"
    assert payload["topic"] == TOPIC
    assert payload["sent"][0]["subject"]["path"] == "/"


def test_cli_unknown_operation_exits_two(spec_file, capsys):
    assert main(["trace", str(spec_file), "nope"]) == 2
    assert "no operation 'nope'" in capsys.readouterr().err


def test_cli_bad_response_json_exits_two(spec_file, capsys):
    assert main(["trace", str(spec_file), "get_root", "--response", "{not json"]) == 2
    assert "not valid JSON" in capsys.readouterr().err


def test_cli_response_must_be_an_object(spec_file, capsys):
    assert main(["trace", str(spec_file), "get_root", "--response", "[1,2]"]) == 2
    assert "must be a JSON object" in capsys.readouterr().err


def test_stray_arguments_to_generate_are_refused(spec_file, capsys):
    """Only `trace` takes call arguments; elsewhere they would be silently ignored while a file
    was written. Since the subcommand split, argparse rejects them itself."""
    with pytest.raises(SystemExit) as excinfo:
        main(["generate", str(spec_file), "stray"])
    assert excinfo.value.code == 2
    assert "unrecognized arguments: stray" in capsys.readouterr().err


def test_trace_needs_an_operation(spec_file, capsys):
    with pytest.raises(SystemExit) as excinfo:
        main(["trace", str(spec_file)])
    assert excinfo.value.code == 2
    assert "operation" in capsys.readouterr().err


def test_a_bare_spec_means_generate(spec_file, tmp_path, monkeypatch):
    """`pytha-REST openapi.json` is the obvious thing, so it does the obvious thing."""
    monkeypatch.chdir(tmp_path)
    assert main([str(spec_file)]) == 0
    assert (tmp_path / "sample_client.lua").exists()


def test_no_arguments_prints_help(capsys):
    assert main([]) == 2
    assert "COMMAND" in capsys.readouterr().err


def test_cli_trace_reports_a_transport_error(spec_file, capsys):
    code = main(["trace", str(spec_file), "get_root", "--transport-error", "busy"])
    assert code == 1
    assert "TRANSPORT FAILURE" in capsys.readouterr().out


def test_cli_trace_reports_no_handler(spec_file, capsys):
    code = main(["trace", str(spec_file), "get_root", "--no-handler"])
    assert code == 1
    out = capsys.readouterr().out
    assert "NOT CALLED" in out
    assert "no installed plugin handles" in out


def test_cli_trace_shows_route_flags(spec_file, capsys):
    main(["trace", str(spec_file), "patch_things_kind_parts", "widget", 'set={"a":1}'])
    assert "MUTATING" in capsys.readouterr().out


def test_cli_trace_works_on_the_real_document(tmp_path, real_document, capsys):
    target = tmp_path / "real.json"
    target.write_text(json.dumps(real_document), encoding="utf-8")
    code = main(
        [
            "trace", str(target), "--quiet",
            "get_cabinets_type_name", "base", "My Unit", "source=local",
        ]
    )
    out = capsys.readouterr().out
    assert code == 0
    assert '"path": "/cabinets/base/My Unit"' in out
