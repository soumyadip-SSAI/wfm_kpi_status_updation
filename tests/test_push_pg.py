"""push.py against a throwaway Postgres (pip install pgserver; skipped without it)."""
import os
import tempfile

import pandas as pd
import pytest

pgserver = pytest.importorskip("pgserver")
psycopg2 = pytest.importorskip("psycopg2")

from wfm_status import config, push  # noqa: E402

DDL = """
CREATE TABLE IF NOT EXISTS public.ris_view_kpi (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    survey_source_id uuid, upc text, upc_id uuid, phase integer, cycle integer, defect_detected_on date,
    survey_id uuid, defect_type text, defect_type_id uuid, pavement_type text, status text,
    upc_length_km numeric, upc_lane_length_km numeric, total_defects_ca integer,
    affected_length_ca_m numeric, affected_length_ca_km numeric,
    created_at timestamptz NOT NULL DEFAULT now(), updated_at timestamptz NOT NULL DEFAULT now())"""
SRC, UPC = "11111111-1111-1111-1111-111111111111", "22222222-2222-2222-2222-222222222222"
DT = "33333333-3333-3333-3333-333333333333"


@pytest.fixture(scope="module")
def server():
    srv = pgserver.get_server(tempfile.mkdtemp(prefix="wfm_pg_"), cleanup_mode="stop")
    yield srv
    srv.cleanup()


@pytest.fixture
def db(server, monkeypatch):
    uri = server.get_uri()                       # postgresql://postgres:@127.0.0.1:<port>/postgres
    host, port = uri.split("@", 1)[1].split("/", 1)[0].split(":")
    for k, v in {"DB_HOST": host, "DB_PORT": port, "DB_NAME": "postgres", "DB_USER": "postgres",
                 "DB_PASSWORD": "unused"}.items():
        monkeypatch.setenv(k, v)
    monkeypatch.setattr(config, "DB_SCHEMA", "public")
    monkeypatch.setattr(config, "ALLOW_INSERT", False)
    conn = psycopg2.connect(host=host, port=port, dbname="postgres", user="postgres")
    with conn.cursor() as cur:
        cur.execute(DDL)
        cur.execute("TRUNCATE public.ris_view_kpi")
    conn.commit()
    yield conn
    conn.close()


def rows(n_close_rough="3"):
    """Rebuilt ris_view_data as text (as calculate returns it)."""
    base = dict(survey_source_id=SRC, upc="N/04003/12002/RJ", upc_id=UPC, phase="3", cycle="1",
                defect_detected_on="2026-07-14", survey_id=None, upc_length_km="40.5", upc_lane_length_km="162.0")
    data = [
        dict(base, defect_type="Roughness", defect_type_id=DT, pavement_type=None, status="open",
             total_defects_ca="5", affected_length_ca_m="5000.0", affected_length_ca_km="5.0"),
        dict(base, defect_type="Roughness", defect_type_id=DT, pavement_type=None, status="close",
             total_defects_ca=n_close_rough, affected_length_ca_m="3000.0", affected_length_ca_km="3.0"),
        dict(base, defect_type="Total", defect_type_id=None, pavement_type=None, status="close",
             total_defects_ca=n_close_rough, affected_length_ca_m="3000.0", affected_length_ca_km="3.0"),
    ]
    return pd.DataFrame(data)


def seed(conn, df):
    with conn.cursor() as cur:
        for r in df.to_dict("records"):
            cols = [c for c in push.INSERT_COLUMNS]
            cur.execute(f"INSERT INTO public.ris_view_kpi ({', '.join(cols)}, updated_at) VALUES "
                        f"({', '.join(['%s'] * len(cols))}, now() - interval '1 day')", [r[c] for c in cols])
    conn.commit()


def db_rows(conn):
    with conn.cursor() as cur:
        cur.execute("SELECT defect_type, status, total_defects_ca, affected_length_ca_m::float AS m, "
                    "updated_at > now() - interval '1 hour' AS touched FROM public.ris_view_kpi "
                    "ORDER BY defect_type, status")
        return pd.DataFrame(cur.fetchall(), columns=[d[0] for d in cur.description])


def test_dry_run_then_live_then_nothing_left(db):
    before = rows(n_close_rough="0").assign(affected_length_ca_m="0.0", affected_length_ca_km="0.0")
    before.loc[0, ["total_defects_ca", "affected_length_ca_m", "affected_length_ca_km"]] = ["8", "8000.0", "8.0"]
    seed(db, before)
    view = rows()

    plan = push.push(view, dry_run=True)
    assert (len(plan["updates"]), plan["same"], len(plan["not_in_db"])) == (3, 0, 0)
    assert set(plan["changes"]["column"]) == {"total_defects_ca", "affected_length_ca_m", "affected_length_ca_km"}
    assert db_rows(db)["total_defects_ca"].tolist() == [0, 8, 0]            # nothing written

    plan = push.push(view, dry_run=False)
    assert plan["updated"] == 3
    after = db_rows(db)
    assert after["total_defects_ca"].tolist() == [3, 5, 3] and after["touched"].all()

    plan = push.push(view, dry_run=True)
    assert (len(plan["updates"]), plan["same"]) == (0, 3)


def test_rows_not_in_db_inserted_only_when_allowed(db, monkeypatch):
    seed(db, rows().iloc[[0]])                                  # only the Roughness open row is in the DB
    plan = push.push(rows(), dry_run=False)
    assert (plan["updated"], plan["inserted"], len(plan["not_in_db"])) == (0, 0, 2)
    assert len(db_rows(db)) == 1
    monkeypatch.setattr(config, "ALLOW_INSERT", True)
    plan = push.push(rows(), dry_run=False)
    assert plan["inserted"] == 2 and len(db_rows(db)) == 3


def test_null_survey_id_matches_null(db):
    seed(db, rows())                                            # survey_id NULL in the DB and in the rows
    plan = push.push(rows(n_close_rough="4"), dry_run=True)
    assert (len(plan["updates"]), plan["same"], len(plan["not_in_db"])) == (2, 1, 0)


def test_duplicates_in_db_stop_the_push(db):
    seed(db, rows().iloc[[0]])
    seed(db, rows().iloc[[0]])
    with pytest.raises(push.PushError, match="more than one DB row"):
        push.push(rows(), dry_run=False)
    assert len(db_rows(db)) == 2
