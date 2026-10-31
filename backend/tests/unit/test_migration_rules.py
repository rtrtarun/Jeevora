from pathlib import Path

import pytest

from jeevora.infrastructure import migrations
from tests.support.migration_rules import CONTRACT_MARKER, check_file, check_source

VERSIONS = Path(migrations.__file__).parent / "versions"
# Shipped before the rule existed (published on GitHub as the first release). The rule applies from 0010.
LEGACY = {f"{n:04d}" for n in range(1, 10)}


def _new_migrations() -> list[Path]:
    return sorted(p for p in VERSIONS.glob("[0-9]*.py") if p.name[:4] not in LEGACY)


def test_there_are_migrations_covered_by_the_rule() -> None:
    names = [p.name for p in _new_migrations()]
    assert any(n.startswith("0010") for n in names), names


@pytest.mark.parametrize("path", _new_migrations(), ids=lambda p: p.name)
def test_new_migrations_only_expand(path: Path) -> None:
    assert check_file(path) == [], f"{path.name} breaks expand-and-contract; see docs/ARCHITECTURE.md 12.3"


@pytest.mark.parametrize(
    "statement,expected",
    [
        ('op.drop_table("x")', "drop_table"),
        ('op.drop_column("t", "c")', "drop_column"),
        ('op.rename_table("a", "b")', "rename_table"),
        ('op.alter_column("t", "c", new_column_name="d")', "renames or retypes"),
        ('op.alter_column("t", "c", type_=sa.Text())', "renames or retypes"),
        ('op.alter_column("t", "c", nullable=False)', "NOT NULL"),
        ('op.add_column("t", sa.Column("c", sa.Integer(), nullable=False))', "NOT NULL column"),
        ('op.add_column("t", sa.Column("c", sa.Integer(), nullable=False, server_default=None))', "NOT NULL column"),
        ('batch.drop_column("c")', "drop_column"),
    ],
)
def test_the_checker_rejects_what_would_break_the_previous_release(statement: str, expected: str) -> None:
    violations = check_source(f"def upgrade():\n    {statement}\n")
    assert violations and expected in violations[0].message


@pytest.mark.parametrize(
    "statement",
    [
        'op.create_table("t", sa.Column("id", sa.Uuid(), primary_key=True))',
        'op.add_column("t", sa.Column("c", sa.Integer()))',
        'op.add_column("t", sa.Column("c", sa.Integer(), nullable=False, server_default="0"))',
        'op.create_index("ix", "t", ["c"])',
        'op.alter_column("t", "c", nullable=True)',
    ],
)
def test_the_checker_allows_additive_changes(statement: str) -> None:
    assert check_source(f"def upgrade():\n    {statement}\n") == []


def test_a_declared_contract_step_is_allowed_and_downgrade_is_not_checked() -> None:
    doc = f'"""{CONTRACT_MARKER} remove column c (unused since release 1.4)."""'
    declared = doc + '\ndef upgrade():\n    op.drop_column("t", "c")\n'
    assert check_source(declared) == []
    only_downgrade = 'def upgrade():\n    pass\ndef downgrade():\n    op.drop_table("t")\n'
    assert check_source(only_downgrade) == []
