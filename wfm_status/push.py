"""Write the rebuilt ris_view_data into <schema>.ris_view_kpi, with the rules of db_push/push_to_db.py
(ris_kpi_golden_survey_processed), which pushed these rows in the first place:

  1. A rebuilt row is the same DB row when all VIEW_MATCH columns are equal (values cast to the DB column types, so
     1.0 = 1; an empty value matches NULL). `id` is not used.
  2. Matched row -> UPDATE total_defects_ca, affected_length_ca_m, affected_length_ca_km + updated_at = now(), only
     when one of them differs (rows already the same are not touched).
     No DB row -> listed in ris_view_kpi_not_in_db.csv and NOT written, unless ALLOW_INSERT (.env) is True: then
     INSERTed (VIEW_MATCH + VIEW_VALUES columns; id / created_at / updated_at: the DB defaults). A status update only
     changes the counts of rows that are already there; a row that does not match usually means something else
     changed (e.g. master_upc_project lengths or master_defect_type ids) and needs a look first.
     A rebuilt row matching several DB rows (duplicates already in the DB) stops the push.
  3. Dry run (default): the DB is only read (SELECT); every value is cast to its DB type, so a value the DB would
     reject is reported now. Live (--dry-run false): one transaction, committed only when everything succeeds.

DB credentials: DB_HOST, DB_PORT, DB_NAME, DB_USER, DB_PASSWORD (.env on the server only), DB_SCHEMA.
"""
import logging
import os
import re
import uuid

import pandas as pd

from wfm_status import config

log = logging.getLogger(__name__)

TABLE = "ris_view_kpi"
VIEW_MATCH = ["survey_source_id", "upc", "upc_id", "phase", "cycle", "defect_detected_on", "survey_id",
              "defect_type", "defect_type_id", "status", "upc_length_km", "upc_lane_length_km"]
VIEW_VALUES = ["total_defects_ca", "affected_length_ca_m", "affected_length_ca_km"]
INSERT_COLUMNS = VIEW_MATCH + VIEW_VALUES
TOUCHED = "updated_at"
KEY = "id"
PAGE_SIZE = 1000
INT_TYPES = {"smallint", "integer", "bigint"}


def db_settings():
    missing = [k for k in ("DB_HOST", "DB_NAME", "DB_USER", "DB_PASSWORD") if not os.environ.get(k)]
    if missing:
        raise SystemExit(f"Missing DB settings {missing}: set them in {config.ENV_FILE} (server only) or as "
                         "environment variables")
    return {"host": os.environ["DB_HOST"], "port": int(os.environ.get("DB_PORT") or "5432"),
            "dbname": os.environ["DB_NAME"], "user": os.environ["DB_USER"], "password": os.environ["DB_PASSWORD"]}


def connect():
    import psycopg2
    settings = db_settings()
    log.info("DB: %s@%s:%s/%s schema %s", settings["user"], settings["host"], settings["port"], settings["dbname"],
             config.DB_SCHEMA)
    return psycopg2.connect(connect_timeout=15, application_name="wfm_kpi_status_updation", **settings)


# --- values (push_to_db.py) -----------------------------------------------------------------------------------------

def _text(v):
    return v if isinstance(v, str) and v.strip() != "" else None


def _int_text(v):
    if _text(v) is None:
        return None
    m = re.fullmatch(r"\s*(-?\d+)\.0*\s*", v)
    return m.group(1) if m else v


def _uuid_text(v):
    if _text(v) is None:
        return None
    try:
        return str(uuid.UUID(v.strip()))
    except ValueError:
        return v


def as_csv_values(df):
    """Every value as text, empty -> None (as push_to_db reads the saved CSV)."""
    return df.astype(object).where(df.notna(), None).map(lambda v: _text(v if isinstance(v, str) else
                                                                          (None if v is None else str(v))))


def db_columns(cur, schema, table):
    cur.execute("""
        SELECT a.attname, format_type(a.atttypid, a.atttypmod), a.attnotnull, a.atthasdef,
               a.attgenerated = '' AND a.attidentity <> 'a'
        FROM pg_attribute a
        JOIN pg_class c ON c.oid = a.attrelid
        JOIN pg_namespace n ON n.oid = c.relnamespace
        WHERE n.nspname = %s AND c.relname = %s AND a.attnum > 0 AND NOT a.attisdropped
        ORDER BY a.attnum""", (schema, table))
    return {name: {"type": typ, "not_null": not_null, "has_default": has_default, "writable": writable}
            for name, typ, not_null, has_default, writable in cur.fetchall()}


def normalise(df, columns):
    df = df.copy()
    for col in df.columns:
        typ = columns[col]["type"]
        if typ in INT_TYPES:
            df[col] = df[col].map(_int_text)
        elif typ == "uuid":
            df[col] = df[col].map(_uuid_text)
    return df


def rows_of(df, cols):
    return [tuple(_text(x) for x in row) for row in df[cols].itertuples(index=False, name=None)]


def chunks(items, size=PAGE_SIZE):
    for i in range(0, len(items), size):
        yield items[i:i + size]


def values_template(cols, columns):
    return "(" + ", ".join(f"%s::{columns[c]['type']}" for c in cols) + ")"


# --- plan (read only) -----------------------------------------------------------------------------------------------

class PushError(Exception):
    """The rows cannot be pushed as they are (reason in the message); nothing was written."""


def _sql():
    from psycopg2 import sql
    return sql


def _ident_list(cols):
    sql = _sql()
    return sql.SQL(", ").join(sql.Identifier(c) for c in cols)


def _conditions(plan, t, v):
    sql = _sql()
    return sql.SQL(" AND ").join(
        sql.SQL("{t}.{c} IS NOT DISTINCT FROM {v}.{c}" if c in plan["null_safe"] else "{t}.{c} = {v}.{c}").format(
            t=t, v=v, c=sql.Identifier(c)) for c in VIEW_MATCH)


def plan_push(cur, view):
    """Plan for the rebuilt rows `view` (ris_view_data of every rebuilt survey): updates (rows whose values differ),
    changes (one line per changed cell), not_in_db (rows without a DB row), same (rows already equal)."""
    from psycopg2 import Error
    from psycopg2.extras import execute_values
    sql = _sql()
    schema = config.DB_SCHEMA
    columns = db_columns(cur, schema, TABLE)
    if not columns:
        raise PushError(f"Table {schema}.{TABLE} not found")
    absent = [c for c in INSERT_COLUMNS if c not in columns or not columns[c]["writable"]]
    if absent:
        raise PushError(f"Columns not in {schema}.{TABLE} (or not writable): {absent}")
    missing = [c for c in INSERT_COLUMNS if c not in view.columns]
    if missing:
        raise PushError(f"Columns missing from the rebuilt ris_view_data: {missing}")

    df = normalise(as_csv_values(view[INSERT_COLUMNS]), columns).reset_index(drop=True)
    dup = df.duplicated(VIEW_MATCH, keep=False)
    if dup.any():
        raise PushError(f"{int(dup.sum())} rebuilt rows share the same match columns:\n"
                        f"{df.loc[dup, VIEW_MATCH].head(10).to_string(index=False)}")
    plan = {"schema": schema, "columns": columns, "null_safe": [c for c in VIEW_MATCH if df[c].isna().any()],
            "touch": TOUCHED in columns and columns[TOUCHED]["writable"]}

    cols = ["_row"] + VIEW_MATCH + VIEW_VALUES
    work = df.assign(_row=[str(i) for i in range(len(df))])
    t, v = sql.Identifier("t"), sql.Identifier("v")
    key = sql.SQL("{t}.{k}::text").format(t=t, k=sql.Identifier(KEY)) if KEY in columns else sql.SQL("NULL")
    diffs = [sql.SQL("{t}.{c}::text, {v}.{c}::text, {t}.{c} IS DISTINCT FROM {v}.{c}").format(
        t=t, v=v, c=sql.Identifier(c)) for c in VIEW_VALUES]
    query = sql.SQL("SELECT {v}._row, {key}{diffs} FROM (VALUES %s) AS v({cols}) "
                    "JOIN {schema}.{table} AS t ON {cond}").format(
        v=v, key=key, diffs=sql.SQL("").join(sql.SQL(", ") + d for d in diffs), cols=_ident_list(cols),
        schema=sql.Identifier(schema), table=sql.Identifier(TABLE), cond=_conditions(plan, t, v)).as_string(cur)
    template = "(%s::integer, " + values_template(VIEW_MATCH + VIEW_VALUES, columns)[1:]
    found = []
    try:
        for part in chunks(rows_of(work, cols)):
            found += execute_values(cur, query, part, template=template, page_size=len(part), fetch=True)
    except Error as e:
        cur.connection.rollback()
        raise PushError(f"Values rejected by the DB (cast to the column types): {str(e).strip()}") from e

    hits = pd.Series([r[0] for r in found], dtype="int64").value_counts()
    several = hits[hits > 1].index
    if len(several):
        raise PushError(f"{len(several)} rebuilt rows match more than one DB row (duplicates already in the DB) - "
                        f"fix first:\n{df.loc[sorted(several), VIEW_MATCH].head(10).to_string(index=False)}")
    changes, changed = [], set()
    for row in found:
        for i, col in enumerate(VIEW_VALUES):
            db_value, new_value, differs = row[2 + 3 * i: 5 + 3 * i]
            if differs:
                changed.add(row[0])
                changes.append([row[1]] + df.loc[row[0], VIEW_MATCH].tolist() + [col, db_value, new_value])
    plan["df"] = df
    plan["updates"] = df.loc[sorted(changed)]
    plan["not_in_db"] = df.loc[~df.index.isin(hits.index), INSERT_COLUMNS]
    plan["same"] = int((hits == 1).sum()) - len(changed)
    plan["changes"] = pd.DataFrame(changes, columns=[KEY] + VIEW_MATCH + ["column", "db_value", "new_value"])
    log.info("ris_view_kpi plan: UPDATE %s rows (values differ), %s rows already the same, %s rows with no DB row "
             "(%s)", f"{len(plan['updates']):,}", f"{plan['same']:,}", f"{len(plan['not_in_db']):,}",
             "would be INSERTed: ALLOW_INSERT=True" if config.ALLOW_INSERT else "not written: ALLOW_INSERT=False")
    if changes:
        log.info("  changed cells per column: %s", plan["changes"]["column"].value_counts().to_dict())
    if config.ALLOW_INSERT and len(plan["not_in_db"]):
        _check_inserts(cur, plan)
    return plan


def _check_inserts(cur, plan):
    """NOT NULL columns, foreign keys and DB types of the rows to insert (SELECT only)."""
    from psycopg2 import Error
    from psycopg2.extras import execute_values
    sql = _sql()
    rows, columns = plan["not_in_db"], plan["columns"]
    for col in INSERT_COLUMNS:
        if columns[col]["not_null"] and rows[col].isna().any():
            raise PushError(f"{col} is NOT NULL in the DB but empty in {int(rows[col].isna().sum())} insert rows")
    required = [c for c in columns if c not in INSERT_COLUMNS and columns[c]["not_null"]
                and not columns[c]["has_default"]]
    if required:
        raise PushError(f"DB columns NOT NULL without a default and not inserted: {required}")
    cur.execute("""
        SELECT a.attname, rn.nspname, rc.relname, ra.attname
        FROM pg_constraint k
        JOIN pg_class c ON c.oid = k.conrelid JOIN pg_namespace n ON n.oid = c.relnamespace
        JOIN pg_class rc ON rc.oid = k.confrelid JOIN pg_namespace rn ON rn.oid = rc.relnamespace
        JOIN pg_attribute a ON a.attrelid = k.conrelid AND a.attnum = k.conkey[1]
        JOIN pg_attribute ra ON ra.attrelid = k.confrelid AND ra.attnum = k.confkey[1]
        WHERE k.contype = 'f' AND n.nspname = %s AND c.relname = %s AND cardinality(k.conkey) = 1""",
                (plan["schema"], TABLE))
    for col, ref_schema, ref_table, ref_col in cur.fetchall():
        values = sorted({v for v in rows.get(col, []) if isinstance(v, str)})
        if not values:
            continue
        cur.execute(sql.SQL("SELECT x FROM unnest(%s::text[]) AS x WHERE NOT EXISTS "
                            "(SELECT 1 FROM {}.{} r WHERE r.{}::text = x)").format(
            sql.Identifier(ref_schema), sql.Identifier(ref_table), sql.Identifier(ref_col)), (values,))
        bad = [r[0] for r in cur.fetchall()]
        if bad:
            raise PushError(f"{col}: {len(bad)} value(s) not in {ref_schema}.{ref_table}.{ref_col}: {bad[:10]}")
    query = sql.SQL("SELECT count(*) FROM (VALUES %s) AS v({})").format(_ident_list(INSERT_COLUMNS)).as_string(cur)
    try:
        for part in chunks(rows_of(rows, INSERT_COLUMNS)):
            execute_values(cur, query, part, template=values_template(INSERT_COLUMNS, columns), page_size=len(part))
    except Error as e:
        cur.connection.rollback()
        raise PushError(f"Insert values rejected by the DB: {str(e).strip()}") from e


# --- write ----------------------------------------------------------------------------------------------------------

def write(cur, plan):
    """UPDATE the changed rows (+ updated_at = now()), INSERT the rows without a DB row when ALLOW_INSERT.
    Returns (updated, inserted)."""
    from psycopg2.extras import execute_values
    sql = _sql()
    columns = plan["columns"]
    target = sql.SQL("{}.{}").format(sql.Identifier(plan["schema"]), sql.Identifier(TABLE))
    t, v = sql.Identifier("t"), sql.Identifier("v")
    updated = inserted = 0
    if not plan["updates"].empty:
        cols = VIEW_MATCH + VIEW_VALUES
        sets = [sql.SQL("{c} = {v}.{c}").format(c=sql.Identifier(c), v=v) for c in VIEW_VALUES]
        if plan["touch"]:
            sets.append(sql.SQL("{} = now()").format(sql.Identifier(TOUCHED)))
        differs = sql.SQL(" OR ").join(sql.SQL("{t}.{c} IS DISTINCT FROM {v}.{c}").format(t=t, v=v, c=sql.Identifier(c))
                                       for c in VIEW_VALUES)
        query = sql.SQL("UPDATE {target} AS t SET {sets} FROM (VALUES %s) AS v({cols}) WHERE {cond} AND ({differs})"
                        ).format(target=target, sets=sql.SQL(", ").join(sets), cols=_ident_list(cols),
                                 cond=_conditions(plan, t, v), differs=differs).as_string(cur)
        for part in chunks(rows_of(plan["updates"], cols)):
            execute_values(cur, query, part, template=values_template(cols, columns), page_size=len(part))
            updated += cur.rowcount
    if config.ALLOW_INSERT and not plan["not_in_db"].empty:
        query = sql.SQL("INSERT INTO {target} ({cols}) VALUES %s").format(target=target,
                                                                           cols=_ident_list(INSERT_COLUMNS)).as_string(cur)
        for part in chunks(rows_of(plan["not_in_db"], INSERT_COLUMNS)):
            execute_values(cur, query, part, template=values_template(INSERT_COLUMNS, columns), page_size=len(part))
            inserted += cur.rowcount
    return updated, inserted


def push(view, dry_run=True):
    """Plan (and, when not dry_run, write) the rebuilt rows. Returns the plan with 'updated' / 'inserted'."""
    conn = connect()
    try:
        with conn.cursor() as cur:
            plan = plan_push(cur, view)
            conn.rollback()                                   # the plan only read
            plan["updated"] = plan["inserted"] = 0
            if dry_run:
                log.info("DRY RUN: ris_view_kpi would get UPDATE %s rows%s - nothing written",
                         f"{len(plan['updates']):,}",
                         f", INSERT {len(plan['not_in_db']):,}" if config.ALLOW_INSERT else "")
                return plan
            plan["updated"], plan["inserted"] = write(cur, plan)
            if plan["updated"] != len(plan["updates"]):
                raise PushError(f"UPDATE changed {plan['updated']} rows, {len(plan['updates'])} planned - rolled back")
            conn.commit()
            log.info("COMMITTED: ris_view_kpi UPDATED %s rows, INSERTED %s rows", f"{plan['updated']:,}",
                     f"{plan['inserted']:,}")
            return plan
    except Exception:
        conn.rollback()
        log.error("DB push failed - rolled back, the DB is unchanged")
        raise
    finally:
        conn.close()
