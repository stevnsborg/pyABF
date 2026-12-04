"""Rebuild docs/data-model.html from a database that has db/schema.sql applied.

    python docs/extract_schema.py postgresql://postgres:postgres@localhost:5432/oa
"""
import json, re, sys
from pathlib import Path

import psycopg

DOCS = Path(__file__).resolve().parent
conn = psycopg.connect(sys.argv[1] if len(sys.argv) > 1 else "postgresql://postgres:postgres@localhost:5432/oa")
q = lambda s: conn.execute(s).fetchall()
tables = {}
for sch, tbl in q("""select table_schema, table_name from information_schema.tables
                    where table_schema in ('oa','pii') and table_type='BASE TABLE'"""):
    tables[tbl] = {"schema": sch, "columns": []}
for sch, tbl, col, typ, nul, dflt, gen in q("""
    select c.table_schema, c.table_name, c.column_name,
           format_type(a.atttypid, a.atttypmod), c.is_nullable, c.column_default, c.generation_expression
    from information_schema.columns c
    join pg_attribute a on a.attrelid = (quote_ident(c.table_schema)||'.'||quote_ident(c.table_name))::regclass
                       and a.attname = c.column_name
    where c.table_schema in ('oa','pii') order by c.table_name, c.ordinal_position"""):
    if tbl not in tables: continue
    typ = typ.replace("timestamp with time zone","timestamptz").replace("character varying","varchar").replace("character(64)","char(64)")
    d = None
    if gen: d = "= " + gen
    elif dflt and "nextval" not in dflt:
        d = re.sub(r"::\w+( \w+)?", "", dflt)
    tables[tbl]["columns"].append({"name": col, "type": typ, "null": nul == "YES", "default": d})
# identity
for tbl, col in q("""select table_name, column_name from information_schema.columns
                     where table_schema in ('oa','pii') and is_identity='YES'"""):
    for c in tables[tbl]["columns"]:
        if c["name"] == col: c["default"] = "identity"
fks = []
for rel, conname, kind, cols, frel, fcols, defn in q("""
    select conrelid::regclass::text, conname, contype,
           array(select attname from unnest(conkey) with ordinality k(n,o) join pg_attribute on attrelid=conrelid and attnum=k.n order by k.o),
           confrelid::regclass::text,
           array(select attname from unnest(confkey) with ordinality k(n,o) join pg_attribute on attrelid=confrelid and attnum=k.n order by k.o),
           pg_get_constraintdef(oid)
    from pg_constraint where connamespace in ('oa'::regnamespace,'pii'::regnamespace)"""):
    t = rel.split(".")[-1]
    if t not in tables: continue
    if kind == "p":
        for c in tables[t]["columns"]:
            if c["name"] in cols: c["pk"] = True
    elif kind == "f":
        ft = frel.split(".")[-1]
        m = re.search(r"ON DELETE (CASCADE|SET NULL)", defn)
        fks.append({"from": t, "cols": cols, "to": ft, "tocols": fcols, "onDelete": m.group(1) if m else None})
        for c in tables[t]["columns"]:
            if c["name"] == cols[0]:
                c.setdefault("fk", ft)
    elif kind == "u":
        for c in tables[t]["columns"]:
            if c["name"] in cols and len(cols) == 1: c["unique"] = True
    elif kind == "c":
        m = re.search(r"\((\w+) = ANY \(ARRAY\[(.*?)\]\)\)", defn)
        if m:
            vals = re.findall(r"'([^']*)'", m.group(2))
            for c in tables[t]["columns"]:
                if c["name"] == m.group(1): c["values"] = vals
        else:
            tables[t].setdefault("checks", []).append(defn)
    elif kind == "x":
        tables[t].setdefault("checks", []).append(defn)
# composite FKs: keep only the leading column pairing for drawing
for f in fks:
    if len(f["cols"]) > 1: f["cols"], f["tocols"] = f["cols"][:1], f["tocols"][:1]
# dedupe (unit has both simple FK association_id and composite ones)
seen=set(); out=[]
for f in fks:
    k=(f["from"],f["cols"][0],f["to"])
    if k not in seen: seen.add(k); out.append(f)
data = json.dumps({"tables": tables, "fks": out}, separators=(",", ":"))
template = (DOCS / "data-model.template.html").read_text()
(DOCS / "data-model.html").write_text(template.replace("/*DATA*/", data))
print(len(tables), "tables", len(out), "fks", sum(len(t["columns"]) for t in tables.values()), "columns")
