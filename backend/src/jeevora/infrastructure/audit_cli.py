"""`jeevora-audit-verify`: verifies every organisation's audit hash chain in a database and exits non-zero on a break.

Used by the restore drill (a restored backup must still verify) and by operators after an incident. It reads the
database named by JEEVORA_DATABASE_URL (or --database-url) with the audit key from the usual settings, so a Key Vault
key is fetched the same way as for the API.
"""

import argparse
import json
import sys

from jeevora.application.audit import verify_all_organisations
from jeevora.config import load_settings
from jeevora.observability.logging import configure_logging
from jeevora.runtime import build_runtime


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--database-url", help="database to verify (default: JEEVORA_DATABASE_URL)")
    args = parser.parse_args(argv)
    settings = load_settings()
    configure_logging(settings.log_level, settings.effective_log_format, settings.environment, sys.stderr)
    rt = build_runtime(settings, args.database_url)
    try:
        results = verify_all_organisations(rt)
    finally:
        rt.engine.dispose()
    print(
        json.dumps(
            [
                {
                    "organisation": str(r.org_id),
                    "ok": r.ok,
                    "rows": r.rows_checked,
                    "headSeq": r.last_seq,
                    "headHash": r.head_hash,
                    "firstBreakSeq": r.first_break_seq,
                    "problem": r.problem,
                }
                for r in results
            ],
            indent=2,
        )  # fmt: skip
    )
    return 0 if all(r.ok for r in results) else 1


if __name__ == "__main__":
    raise SystemExit(main())
