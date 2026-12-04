"""Rebuild docs/data-model.html from a database that has db/schema.sql applied.

    python docs/extract_schema.py postgresql://postgres:postgres@localhost:5432/oa
"""

import json
import re
import sys
from pathlib import Path

import psycopg

DOCS = Path(__file__).resolve().parent
SCHEMAS = "('oa','pii')"
TYPE_ALIASES = {"timestamp with time zone": "timestamptz", "character varying": "varchar",
                "character(64)": "char(64)"}
_KEY_COLUMNS = ("array(select attname from unnest({key}) with ordinality k(n,o) "
                "join pg_attribute on attrelid={rel} and attnum=k.n order by k.o)")


def columns_of(table: dict, names) -> list[dict]:
    return [c for c in table["columns"] if c["name"] in names]


def extract(conn) -> tuple[dict, list]:
    def q(sql: str) -> list[tuple]:
        return conn.execute(sql).fetchall()

    tables = {
        tbl: {"schema": sch, "columns": []}
        for sch, tbl in q(f"""select table_schema, table_name from information_schema.tables
                              where table_schema in {SCHEMAS} and table_type='BASE TABLE'""")
    }
    for tbl, col, typ, nullable, default, generated in q(f"""
        select c.table_name, c.column_name,
               format_type(a.atttypid, a.atttypmod), c.is_nullable, c.column_default, c.generation_expression
        from information_schema.columns c
        join pg_attribute a on a.attrelid = (quote_ident(c.table_schema)||'.'||quote_ident(c.table_name))::regclass
                           and a.attname = c.column_name
        where c.table_schema in {SCHEMAS} order by c.table_name, c.ordinal_position"""):
        if tbl not in tables:
            continue
        for long, short in TYPE_ALIASES.items():
            typ = typ.replace(long, short)
        if generated:
            default = "= " + generated
        elif default and "nextval" not in default:
            default = re.sub(r"::\w+( \w+)?", "", default)
        else:
            default = None
        tables[tbl]["columns"].append({"name": col, "type": typ, "null": nullable == "YES", "default": default})

    for tbl, col in q(f"""select table_name, column_name from information_schema.columns
                          where table_schema in {SCHEMAS} and is_identity='YES'"""):
        for c in columns_of(tables[tbl], [col]):
            c["default"] = "identity"

    fks = []
    for rel, kind, cols, frel, fcols, definition in q(f"""
        select conrelid::regclass::text, contype,
               {_KEY_COLUMNS.format(key="conkey", rel="conrelid")},
               confrelid::regclass::text,
               {_KEY_COLUMNS.format(key="confkey", rel="confrelid")},
               pg_get_constraintdef(oid)
        from pg_constraint where connamespace in ('oa'::regnamespace,'pii'::regnamespace)"""):
        t = rel.split(".")[-1]
        if t not in tables:
            continue
        table = tables[t]
        if kind == "p":
            for c in columns_of(table, cols):
                c["pk"] = True
        elif kind == "f":
            ft = frel.split(".")[-1]
            m = re.search(r"ON DELETE (CASCADE|SET NULL)", definition)
            fks.append({"from": t, "cols": cols, "to": ft, "tocols": fcols, "onDelete": m.group(1) if m else None})
            for c in columns_of(table, cols[:1]):
                c.setdefault("fk", ft)
        elif kind == "u" and len(cols) == 1:
            for c in columns_of(table, cols):
                c["unique"] = True
        elif kind == "c" and (m := re.search(r"\((\w+) = ANY \(ARRAY\[(.*?)\]\)\)", definition)):
            for c in columns_of(table, [m.group(1)]):
                c["values"] = re.findall(r"'([^']*)'", m.group(2))
        elif kind in ("c", "x"):
            table.setdefault("checks", []).append(definition)

    # Composite FKs are drawn by their leading column; keep one edge per (from, column, to).
    edges = {}
    for f in fks:
        f["cols"], f["tocols"] = f["cols"][:1], f["tocols"][:1]
        edges.setdefault((f["from"], f["cols"][0], f["to"]), f)
    return tables, list(edges.values())


if __name__ == "__main__":
    url = sys.argv[1] if len(sys.argv) > 1 else "postgresql://postgres:postgres@localhost:5432/oa"
    with psycopg.connect(url) as conn:
        tables, fks = extract(conn)
    data = json.dumps({"tables": tables, "fks": fks}, separators=(",", ":"))
    template = (DOCS / "data-model.template.html").read_text()
    (DOCS / "data-model.html").write_text(template.replace("/*DATA*/", data))
    print(len(tables), "tables", len(fks), "fks", sum(len(t["columns"]) for t in tables.values()), "columns")
