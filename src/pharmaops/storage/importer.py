"""Step 3 LOAD (setup): build the local DuckDB database from the raw CSVs using the supplied sql/import.sql.

The raw CSVs and the import SQL are never modified: defects stay in the data on purpose
and are handled (and reported) at query time. Usage::

    uv run pharmaops-import            # build/pharmaops.duckdb from ./data
"""

from __future__ import annotations

import argparse
import contextlib
import hashlib
from pathlib import Path

import duckdb

from pharmaops.config import Paths
from pharmaops.ontology.policy import load_policy


def compute_data_version(root: Path) -> str:
    """Content hash of every CSV and ontology file - printed in evidence and eval reports."""
    digest = hashlib.sha256()
    for path in sorted([*(root / "data").glob("*.csv"), *(root / "ontology").glob("*.yaml")]):
        digest.update(path.relative_to(root).as_posix().encode())
        digest.update(path.read_bytes())
    return digest.hexdigest()[:12]


def build_database(data_root: Path, database: Path, import_sql: Path, ontology_dir: Path) -> dict[str, int]:
    """Run the import SQL with ``data_root`` as working directory (the SQL uses relative paths)."""
    database.parent.mkdir(parents=True, exist_ok=True)
    if database.exists():
        database.unlink()
    sql = import_sql.read_text()
    policy = load_policy(ontology_dir)
    with contextlib.chdir(data_root), duckdb.connect(str(database)) as con:
        con.execute(sql)
        tables = {row[0] for row in con.execute("SELECT table_name FROM information_schema.tables").fetchall()}
        missing = [e.table for e in policy.entities.values() if e.table not in tables]
        if missing:
            raise RuntimeError(f"import did not create tables required by entities.yaml: {missing}")
        con.execute("CREATE TABLE _build_info AS SELECT ? AS data_version", [compute_data_version(data_root)])
        return {
            e.table: con.execute(f'SELECT count(*) FROM "{e.table}"').fetchone()[0]  # table names come from the ontology
            for e in policy.entities.values()
        }


def ensure_database(paths: Paths, rebuild: bool = False) -> Path:
    if rebuild or not paths.database.exists():
        build_database(paths.root, paths.database, paths.import_sql, paths.ontology_dir)
    return paths.database


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--root", type=Path, default=Paths().root, help="folder containing data/, sql/, ontology/")
    parser.add_argument("--database", type=Path, default=None)
    args = parser.parse_args()
    paths = Paths(root=args.root.resolve())
    database = args.database or paths.database
    counts = build_database(paths.root, database, paths.import_sql, paths.ontology_dir)
    print(f"Built {database} (data version {compute_data_version(paths.root)})")
    for table, count in counts.items():
        print(f"  {table:<16} {count:>5} rows")


if __name__ == "__main__":
    main()
