"""Lua-safe names, and the collisions that must be caught before emitting.

Everything here exists because Lua will happily accept a generated file that is subtly wrong: a
parameter named ``type`` shadows the ``type()`` the validator calls, two operations that slug to
the same id silently overwrite each other, and a field present in both query and body would be
routed to whichever surface the generator happened to check first. Each of those is a hard error
or a rename here rather than a bug in someone's plugin.
"""

from __future__ import annotations

import re

from .contract import Contract, ContractError, Operation

#: Lua 5.3 reserved words. Using one as an identifier is a syntax error.
LUA_KEYWORDS = frozenset(
    """
    and break do else elseif end false for function goto if in local nil not or repeat return
    then true until while
    """.split()
)

#: Globals the generated client itself calls. A shadowed ``type`` or ``pairs`` inside a function
#: that also validates its arguments is the kind of bug that surfaces months later, so parameters
#: with these names get renamed even though Lua permits them.
LUA_SHADOWED = frozenset(
    """
    assert error getmetatable ipairs next pairs pcall rawequal rawget rawlen rawset select
    setmetatable tonumber tostring type unpack xpcall
    math os string table utf8
    pytha pyui pyio pymsg pyux pymath pygeo pydim pyplot pyloc pyvec
    """.split()
)

#: Names the generated client defines on its own namespace. An operation that claimed one of these
#: would REPLACE it -- and because the wrappers are emitted after the core, an operation called
#: `invoke` becomes a one-line function whose body calls itself. That compiles perfectly and
#: recurses until the stack goes, which is exactly the kind of failure worth refusing outright.
#:
#: Derived ids can never land here (they all start with a method prefix), so this only ever fires
#: on an explicit operationId.
LUA_CLIENT_RESERVED = frozenset(
    """
    invoke handlers available use selected forget hooks middleware list
    TOPIC PUBLISHER API_VERSION STORAGE_KEY GENERATOR SERVICE SERVICE_VERSION OPERATIONS
    """.split()
)

#: Identifiers the generated file already binds in the scope a wrapper's arguments land in.
#:
#: ``opts`` is the dangerous one: a path parameter of that name yields
#: ``function M.op(opts, opts)``, which Lua happily accepts -- the second binding silently wins --
#: so the path value disappears and the opts table is used as a path segment. ``M`` is nearly as
#: bad: it shadows the module local, so the wrapper's own ``M.invoke`` call indexes a string.
#:
#: The rest are the prelude's file-scope locals. They are harmless for today's one-line wrapper
#: body, but they cost nothing to reserve and stop a future change to that body from becoming a
#: name-capture bug.
LUA_GENERATED = frozenset(
    """
    M SPECS opts EMPTY state fail TYPE_LABEL label_of is_integer type_matches joined one_of
    check_field path_segment stored_address resolve send
    """.split()
)

_IDENT = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


def is_lua_identifier(name: str) -> bool:
    """True when ``name`` can be written bare in Lua source."""
    return bool(_IDENT.match(name)) and name not in LUA_KEYWORDS


def lua_argument_name(name: str) -> str:
    """A safe function-parameter name for a path parameter.

    Non-identifier characters collapse to underscores; keywords and shadowed globals gain a
    trailing one. ``type`` becomes ``type_``, which is why generated signatures read
    ``get_cabinets_type(type_, opts)``.
    """
    safe = re.sub(r"[^A-Za-z0-9_]", "_", name)
    if not safe or safe[0].isdigit():
        safe = "_" + safe
    if safe in LUA_KEYWORDS or safe in LUA_SHADOWED or safe in LUA_GENERATED:
        safe += "_"
    return safe


def lua_argument_names(names: list[str]) -> list[str]:
    """Safe AND mutually distinct argument names for one operation's path parameters.

    Making each name safe individually is not enough: ``opts`` and ``opts_`` both sanitise to
    ``opts_``, which would put the same identifier twice in one signature -- legal Lua where the
    second binding wins, so a path value would silently vanish. Collisions grow another underscore
    until they are unique.
    """
    out: list[str] = []
    used: set[str] = set()
    for name in names:
        candidate = lua_argument_name(name)
        while candidate in used:
            candidate += "_"
        used.add(candidate)
        out.append(candidate)
    return out


def check_operation_ids(contract: Contract) -> None:
    """Every operation id must be a usable, unique Lua field name.

    Duplicates are fatal: the generated file assigns ``M.<id>`` per operation, so a collision
    means the second definition silently replaces the first and one endpoint becomes unreachable
    with no error anywhere.
    """
    seen: dict[str, Operation] = {}
    problems: list[str] = []
    for operation in contract.operations:
        name = operation.operation_id
        if not is_lua_identifier(name):
            problems.append(
                f"{operation.route}: operationId '{name}' is not a valid Lua identifier, so "
                f"M.{name} cannot be written. Give the route an explicit operation_id."
            )
            continue
        if name in LUA_CLIENT_RESERVED:
            problems.append(
                f"{operation.route}: operationId '{name}' is already part of the generated "
                f"client's own surface, and defining it would replace M.{name}. Give the route an "
                "explicit operation_id."
            )
            continue
        previous = seen.get(name)
        if previous is not None:
            problems.append(
                f"operationId '{name}' is used by both {previous.route} and {operation.route}; "
                "one would overwrite the other. Give one of them an explicit operation_id."
            )
            continue
        seen[name] = operation
    if problems:
        raise ContractError("\n".join(problems))


def check_field_collisions(contract: Contract) -> None:
    """No operation may name the same field in both query and body.

    The flat opts table is the whole point of the generated signature -- the caller says
    ``{ limit = 10 }`` and never thinks about which surface it rides on. That only works while the
    mapping from name to surface is unambiguous, so an overlap is a contract problem to fix at the
    route, not something to paper over with a precedence rule.
    """
    problems: list[str] = []
    for operation in contract.operations:
        overlap = {item.name for item in operation.query} & {item.name for item in operation.body}
        if overlap:
            names = ", ".join(sorted(overlap))
            problems.append(
                f"{operation.route}: '{names}' is declared in both query and body. A flat opts "
                "table cannot tell them apart -- rename one at the route."
            )
    if problems:
        raise ContractError("\n".join(problems))


def validate(contract: Contract) -> None:
    """Run every pre-emit check."""
    check_operation_ids(contract)
    check_field_collisions(contract)
