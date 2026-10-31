"""Expand-and-contract check for Alembic migrations (plan item P2.10).

A migration must leave the previous release working, because a rollback runs the old image on the new schema. So
`upgrade()` may add (tables, nullable or defaulted columns, indexes) but not remove or reshape what the old release
uses. A release whose job is to remove something names itself with `Contract step:` in the migration's docstring,
which is only acceptable once the release before it no longer uses the thing.
"""

import ast
from dataclasses import dataclass
from pathlib import Path

CONTRACT_MARKER = "Contract step:"
_FORBIDDEN = {"drop_table", "drop_column", "rename_table", "drop_constraint"}


@dataclass(frozen=True)
class Violation:
    line: int
    message: str


def _is_false(node: ast.expr | None) -> bool:
    return isinstance(node, ast.Constant) and node.value is False


def _kw(call: ast.Call, name: str) -> ast.expr | None:
    """The argument's expression, or None when it is absent or literally `None`."""
    value = next((k.value for k in call.keywords if k.arg == name), None)
    return None if isinstance(value, ast.Constant) and value.value is None else value


def check_source(source: str) -> list[Violation]:
    """Violations in the `upgrade()` function of one migration; empty when the file is a declared contract step."""
    tree = ast.parse(source)
    if CONTRACT_MARKER in (ast.get_docstring(tree) or ""):
        return []
    upgrade = next((n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "upgrade"), None)
    if upgrade is None:
        return [Violation(1, "no upgrade() function")]
    found: list[Violation] = []
    for node in ast.walk(upgrade):
        if not isinstance(node, ast.Call) or not isinstance(node.func, ast.Attribute):
            continue
        name = node.func.attr
        if name in _FORBIDDEN:
            found.append(Violation(node.lineno, f"{name} removes something the previous release may use"))
        elif name == "alter_column":
            if _kw(node, "new_column_name") is not None or _kw(node, "type_") is not None:
                found.append(Violation(node.lineno, "alter_column renames or retypes a column"))
            if _is_false(_kw(node, "nullable")):
                found.append(Violation(node.lineno, "alter_column makes a column NOT NULL"))
        elif name == "add_column":
            for arg in node.args:
                if (
                    isinstance(arg, ast.Call)
                    and getattr(arg.func, "attr", "") == "Column"
                    and _is_false(_kw(arg, "nullable"))
                    and _kw(arg, "server_default") is None
                ):
                    found.append(Violation(node.lineno, "add_column adds a NOT NULL column without a server default"))
    return found


def check_file(path: Path) -> list[Violation]:
    return check_source(path.read_text())
