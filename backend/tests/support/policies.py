from types import ModuleType

from jeevora.infrastructure.migrations import seed_pathway_a_v1, seed_pathway_a_v2
from jeevora.workflows.policy import WorkflowPolicy

SEEDS: dict[int, ModuleType] = {1: seed_pathway_a_v1, 2: seed_pathway_a_v2}


def policy_from_seed(version: int, sla_overrides: dict[str, int] | None = None) -> WorkflowPolicy:
    """A policy built from the frozen seed snapshot of a version, with no database."""
    seed = SEEDS[version]
    return WorkflowPolicy.from_rows(
        seed.DEFINITION_CODE, seed.DEFINITION_VERSION, seed.STAGES, seed.TRANSITIONS, seed.EVIDENCE, sla_overrides
    )
