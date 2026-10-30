import uuid

# The organisation every pre-tenancy row belongs to. A deployment with one programme keeps using it.
DEFAULT_ORG_ID = uuid.UUID("00000000-0000-0000-0000-000000000001")
DEFAULT_ORG_CODE = "default"

# Stable id of workflow definition `pathway-a` version 1, seeded by migration 0002.
PATHWAY_A_V1_ID = uuid.UUID("00000000-0000-0000-0000-0000000000a1")
PATHWAY_CODE = "pathway-a"
