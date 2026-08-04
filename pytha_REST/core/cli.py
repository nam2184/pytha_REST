"""The ``pytha-REST`` command line: openapi.json in, a Lua pymsg client out.

Four subcommands, all taking the document as their first argument:

    pytha-REST generate openapi.json -o client.lua
    pytha-REST trace    openapi.json get_types
    pytha-REST list     openapi.json
    pytha-REST check    openapi.json

``generate`` is implied when the first argument is not a subcommand, so ``pytha-REST openapi.json``
does the obvious thing.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

from . import luagen, trace as tracing
from .contract import Contract, ContractError, build_contract, load_document
from .naming import validate

VERSION = "0.1.0"

COMMANDS = ("generate", "trace", "list", "check")


def default_namespace(title: str) -> str:
    """A Lua namespace derived from the service title.

    "Cabinet Configurator pymsg API" -> "cabinet_configurator_client". The noise words are dropped
    because every service here is a pymsg api; keeping them would make every generated namespace
    end in the same two tokens.
    """
    words = [word.lower() for word in re.split(r"[^0-9A-Za-z]+", title) if word]
    words = [word for word in words if word not in {"pymsg", "api", "rest", "service"}]
    slug = "_".join(words) or "pymsg"
    if slug[0].isdigit():
        slug = "_" + slug
    if not slug.endswith("client"):
        slug += "_client"
    return slug


def _summarise(contract: Contract) -> list[str]:
    """A human-readable operation table for ``list``."""
    width = max(len(operation.operation_id) for operation in contract.operations)
    lines = [
        f"{contract.title} {contract.version}",
        f"topic {contract.topic}  api_version {contract.api_version}",
        f"{len(contract.operations)} operation(s)",
        "",
    ]
    for operation in contract.operations:
        args = [f"<{param.name}>" for param in operation.path_params]
        fields = len(operation.query) + len(operation.body)
        if fields:
            args.append(f"opts({fields})")
        flags = "".join(
            [
                "M" if operation.mutating else " ",
                "S" if operation.needs_session else " ",
                "G" if operation.needs_geometry else " ",
            ]
        )
        signature = ", ".join(args)
        lines.append(f"  {flags}  {operation.operation_id.ljust(width)}  {signature}")
    lines += ["", "  flags: M mutating, S needs session, G touches geometry"]
    return lines


def _common_parser() -> argparse.ArgumentParser:
    """The document plus the addressing overrides, shared by every subcommand."""
    parent = argparse.ArgumentParser(add_help=False)
    parent.add_argument("spec", help="path to the OpenAPI 3.1 document (openapi.json)")
    parent.add_argument(
        "--namespace",
        help="Lua global the client is attached to; defaults to a slug of the service title",
    )
    parent.add_argument(
        "--topic",
        help=(
            "override the pymsg topic. Must be the long form PUBLISHER-GUID/TOPIC -- a bare topic "
            "resolves against the CALLING plugin's guid and finds nothing"
        ),
    )
    parent.add_argument("--publisher", help="override the publisher guid")
    parent.add_argument(
        "--api-version", type=int, help="override the envelope api_version the client sends"
    )
    parent.add_argument("--quiet", action="store_true", help="suppress notes on stderr")
    return parent


def build_parser() -> argparse.ArgumentParser:
    common = _common_parser()
    parser = argparse.ArgumentParser(
        prog="pytha-REST",
        description=(
            "Generate a Lua pymsg client from an OpenAPI 3.1 document exported by schemagen. "
            "The transport is pymsg, not HTTP: method and path are addressing only."
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=(
            "examples:\n"
            "  pytha-REST generate openapi.json -o cabinet_client.lua\n"
            "  pytha-REST list openapi.json\n"
            "  pytha-REST check openapi.json\n"
            "  pytha-REST trace openapi.json get_cabinets_type base limit=10\n"
            "\n"
            "  pytha-REST openapi.json          is short for  pytha-REST generate openapi.json\n"
        ),
    )
    parser.add_argument("--version", action="version", version=f"pytha-REST {VERSION}")
    subparsers = parser.add_subparsers(dest="command", metavar="COMMAND")

    generate = subparsers.add_parser(
        "generate",
        parents=[common],
        help="write the Lua client (the default command)",
        description="Write the Lua client. Implied when no subcommand is given.",
    )
    generate.add_argument(
        "-o",
        "--out",
        help="output file; defaults to <namespace>.lua, and '-' writes to stdout",
    )

    subparsers.add_parser(
        "list",
        parents=[common],
        help="print the operations the document declares",
        description="Print the operations the document declares, and exit.",
    )
    subparsers.add_parser(
        "check",
        parents=[common],
        help="validate the document and report notes, writing nothing",
        description="Validate the document and report notes. Writes nothing. Exits 2 on a problem.",
    )

    trace = subparsers.add_parser(
        "trace",
        parents=[common],
        help="run one operation and print the message it would send",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        description=(
            "Run one operation through the generated client against a stubbed pymsg and print the "
            "message it would send. Writes no file. Needs `pip install lupa`.\n\n"
            "Exit code is the call's own outcome -- 0 succeeded, 1 did not, 2 the trace could not "
            "be set up -- so this doubles as a smoke test."
        ),
        epilog=(
            "arguments:\n"
            "  The first N tokens are the path parameters, in path order; every token after that is\n"
            "  key=value for the flat opts table. Values are read as JSON when they parse and as\n"
            "  plain strings otherwise, so limit=10 is a number and base is a string. Path values\n"
            "  are consumed positionally first, so one containing '=' needs no escaping.\n"
            "\n"
            "examples:\n"
            "  pytha-REST trace openapi.json get_types\n"
            "  pytha-REST trace openapi.json get_cabinets_type base limit=10\n"
            "  pytha-REST trace openapi.json get_cabinets_type_name base 'My Unit' source=local\n"
            "  pytha-REST trace openapi.json post_geometry 'from={\"type\":\"base\"}' stamp=false\n"
            "  pytha-REST trace openapi.json get_types --transport-error 'plugin is busy'\n"
            "  pytha-REST trace openapi.json get_types --no-handler\n"
        ),
    )
    trace.add_argument("operation", help="the operation id to call (see `pytha-REST list`)")
    trace.add_argument(
        "args",
        nargs="*",
        help="path parameters in path order, then key=value opts",
    )
    trace.add_argument(
        "--response",
        metavar="JSON",
        help=(
            "the payload the stubbed service returns. An object with ok=false or a status >= 400 is "
            "answered on pymsg's failure channel, matching the router"
        ),
    )
    trace.add_argument(
        "--transport-error",
        metavar="MESSAGE",
        help="simulate pymsg failing to deliver (its string channel)",
    )
    trace.add_argument(
        "--no-handler",
        action="store_true",
        help="simulate no plugin providing the service",
    )
    trace.add_argument(
        "--json",
        action="store_true",
        help="emit the trace as JSON instead of a report",
    )
    return parser


def _load(args) -> tuple[Contract, list[str], str]:
    """Read the document and settle the namespace. Raises ContractError."""
    document = load_document(args.spec)
    contract, warnings = build_contract(
        document,
        topic=args.topic,
        publisher=args.publisher,
        api_version=args.api_version,
        source=Path(args.spec).name,
    )
    validate(contract)
    namespace = args.namespace or default_namespace(contract.title)
    return contract, warnings, namespace


def _report(warnings: list[str], quiet: bool) -> None:
    if quiet:
        return
    for warning in warnings:
        print(f"pytha-REST: note: {warning}", file=sys.stderr)


def _run_generate(args, contract: Contract, warnings: list[str], namespace: str) -> int:
    source, emit_warnings = luagen.generate(
        contract, namespace=namespace, generator=f"pytha-REST {VERSION}"
    )
    _report(warnings + emit_warnings, args.quiet)

    destination = args.out or f"{namespace}.lua"
    if destination == "-":
        sys.stdout.write(source)
        return 0

    target = Path(destination)
    try:
        if target.parent and not target.parent.exists():
            target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(source, encoding="utf-8", newline="\n")
    except OSError as exc:
        print(f"pytha-REST: could not write {target}: {exc}", file=sys.stderr)
        return 1

    print(
        f"pytha-REST: wrote {target} -- {len(contract.operations)} operation(s) on '{namespace}'",
        file=sys.stderr,
    )
    return 0


def _run_check(args, contract: Contract, warnings: list[str], namespace: str) -> int:
    _, emit_warnings = luagen.generate(contract, namespace=namespace)
    warnings = warnings + emit_warnings
    _report(warnings, args.quiet)
    print(
        f"pytha-REST: {args.spec} is generatable -- {len(contract.operations)} operation(s), "
        f"namespace '{namespace}', {len(warnings)} note(s)",
        file=sys.stderr,
    )
    return 0


def _run_trace(args, contract: Contract, namespace: str) -> int:
    """Execute one operation and report the message it produced.

    Exit code is the call's own outcome (0 succeeded, 1 did not) so a trace can be dropped straight
    into a smoke test; 2 stays reserved for "the trace could not be set up at all".
    """
    response = None
    if args.response:
        try:
            response = json.loads(args.response)
        except json.JSONDecodeError as exc:
            print(f"pytha-REST: --response is not valid JSON: {exc}", file=sys.stderr)
            return 2

    try:
        result = tracing.trace(
            contract,
            namespace=namespace,
            operation_id=args.operation,
            tokens=args.args,
            response=response,
            transport_error=args.transport_error,
            no_handler=args.no_handler,
        )
    except tracing.TraceError as exc:
        print(f"pytha-REST: {exc}", file=sys.stderr)
        return 2

    if args.json:
        print(json.dumps(result, indent=2, sort_keys=True, ensure_ascii=False))
    else:
        print("\n".join(tracing.render(result)))
    return 0 if result["ok"] else 1


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)

    # `pytha-REST openapi.json` means `pytha-REST generate openapi.json`. Only a bare first argument is
    # promoted, so `--version` and `--help` still reach the top-level parser.
    if argv and argv[0] not in COMMANDS and not argv[0].startswith("-"):
        argv.insert(0, "generate")

    parser = build_parser()
    args = parser.parse_args(argv)
    if not args.command:
        parser.print_help(sys.stderr)
        return 2

    try:
        contract, warnings, namespace = _load(args)
    except ContractError as exc:
        print(f"pytha-REST: {exc}", file=sys.stderr)
        return 2

    if args.command == "generate":
        return _run_generate(args, contract, warnings, namespace)
    if args.command == "list":
        _report(warnings, args.quiet)
        print("\n".join(_summarise(contract)))
        return 0
    if args.command == "check":
        return _run_check(args, contract, warnings, namespace)
    return _run_trace(args, contract, namespace)
