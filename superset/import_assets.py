"""Import Kindling's dashboards-as-code bundle into Superset, overwriting what is there.

    python /app/kindling/import_assets.py /app/kindling/assets/kindling

`superset import-dashboards` never updates charts that already exist, so a regenerated
bundle (build_assets.py) would not reach an existing install. ImportAssetsCommand is
Superset's importer for assets kept under source control: it overwrites databases,
datasets, charts and dashboards by UUID.
"""

from __future__ import annotations

import sys
from pathlib import Path

from flask import g
from superset.app import create_app


def main(root: Path) -> None:
    contents = {p.relative_to(root).as_posix(): p.read_text() for p in root.rglob("*.yaml")}
    with create_app().app_context():
        from superset.commands.importers.v1.assets import ImportAssetsCommand

        from superset import security_manager

        g.user = security_manager.find_user(username="admin")
        ImportAssetsCommand(contents).run()
    print(f"Imported {len(contents)} Kindling asset files from {root}")


if __name__ == "__main__":
    main(Path(sys.argv[1]))
