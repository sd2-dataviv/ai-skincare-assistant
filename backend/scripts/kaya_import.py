"""Import past records from the Kaya app (docs/10-kaya-import.md).

    python -m scripts.kaya_import            # dry run: report what would be imported, keep nothing
    python -m scripts.kaya_import --apply    # import (safe to run again: only new or changed records are added)

Needs KAYA_IMPORT_ENABLED=true and KAYA_DATABASE_URL (and KAYA_MEDIA_URL for pictures) in backend/.env.
"""
import argparse
import asyncio
import sys

from app.config import get_settings
from app.db import dispose_engine
from app.integrations.kaya import get_kaya_source
from app.services.kaya_import import run_import


async def main(apply: bool, show: int) -> int:
    s = get_settings()
    if not s.kaya_import_enabled or not s.kaya_database_url:
        print("The Kaya import is off: set KAYA_IMPORT_ENABLED=true and KAYA_DATABASE_URL in backend/.env.")
        return 2
    source = get_kaya_source()
    try:
        out = await run_import(source, dry_run=not apply, copy_media=source.media_configured)
    finally:
        await source.close()
        await dispose_engine()
    print(f"{'Import' if apply else 'Dry run (nothing kept)'}: {out['status']}")
    for k, v in sorted(out["counts"].items()):
        print(f"  {k:<26} {v}")
    problems = out["problems"]
    if problems:
        print(f"\n{len(problems)} note(s){' (first ' + str(show) + ')' if len(problems) > show else ''}:")
        for p in problems[:show]:
            print(f"  [{p['level']}] {p['patient'] + ': ' if p['patient'] else ''}{p['message']}")
    if not apply:
        print("\nRun again with --apply to import.")
    return 0 if out["status"] == "ok" else 1


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--apply", action="store_true", help="import (without it: a dry run)")
    ap.add_argument("--show", type=int, default=60, help="how many notes to print")
    args = ap.parse_args()
    sys.exit(asyncio.run(main(args.apply, args.show)))
