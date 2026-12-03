"""Give anonymous visitors (Superset's Public role) view-only access to Kindling's dashboards.

    python /app/kindling/public_role.py

Run on every start when KINDLING_SUPERSET_PUBLIC=1, after the assets are imported. Instead of
copying Gamma (PUBLIC_ROLE_LIKE), which can create and save charts, open Explore and parts of SQL
Lab, the role gets an explicit list: view dashboards and their charts, apply dashboard filters,
and read the datasets in the Kindling warehouse, nothing else. The warehouse connection itself
is locked down too (DuckDB `enable_external_access=false`), because anyone who can read a chart's
data can send the chart-data API their own SQL expressions.
"""

from __future__ import annotations

from superset.app import create_app

PERMISSIONS = [
    ("can_read", "Dashboard"),
    ("can_read", "Chart"),
    ("can_dashboard", "Superset"),
    ("can_explore_json", "Superset"),
    ("can_time_range", "Api"),
    # Native filters keep each viewer's filter state server-side while they use a dashboard.
    ("can_read", "DashboardFilterStateRestApi"),
    ("can_write", "DashboardFilterStateRestApi"),
    ("can_read", "DashboardPermalinkRestApi"),
    ("menu_access", "Dashboards"),
]
DATABASE = "Kindling warehouse (DuckDB)"


def main() -> None:
    with create_app().app_context():
        from superset.connectors.sqla.models import SqlaTable

        from superset import db
        from superset import security_manager as sm

        role = sm.find_role("Public") or sm.add_role("Public")
        wanted = []
        for perm, view in PERMISSIONS:
            pv = sm.find_permission_view_menu(perm, view)
            if pv is None:
                raise SystemExit(f"Superset has no permission {perm} on {view}; update public_role.py")
            wanted.append(pv)
        datasets = [t for t in db.session.query(SqlaTable).all() if t.database.database_name == DATABASE]
        for t in datasets:
            pv = sm.find_permission_view_menu("datasource_access", t.perm)
            if pv is None:
                raise SystemExit(f"No datasource_access permission for {t.perm}")
            wanted.append(pv)
        role.permissions = wanted
        db.session.commit()
        print(f"Public role: view-only, {len(PERMISSIONS)} permissions and {len(datasets)} datasets")


if __name__ == "__main__":
    main()
