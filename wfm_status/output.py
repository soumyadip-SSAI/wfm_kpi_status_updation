"""The files of one run, in <OUTPUT_DIR>/run_<latest day>_vs_<previous day>_<HHMMSS UTC>/:

    closed_events.csv                every new CLOSED dlm_status_event row: case, reference, collection, defect_id,
                                     upc / phase / cycle and result (ok, no case, no reference, not a RIS
                                     collection, no upc / phase / cycle)
    surveys.csv                      one row per survey: closed events (per collection), zone, silver folder, result
                                     (rebuilt / no silver folder / several zones / failed: ...), ris_view rows,
                                     rows updated (or to update) in ris_view_kpi
    ris_view_data.csv                the rebuilt ris_view_data of every survey
    ris_view_kpi_update_changes.csv  one line per changed cell: DB id, match columns, column, db_value, new_value
    ris_view_kpi_not_in_db.csv       rebuilt rows with no DB row (inserted only with ALLOW_INSERT)
    surveys/Zone=<z>/Phase=<p>/Cycle=<c>/UPC=<upc>/   the 5 silver status tables, intermediate_10m_data,
                                     ris_view_data of that survey
    run.log                          the log of the run
"""
import logging
from datetime import datetime, timezone

import pandas as pd

from wfm_status.push import VIEW_MATCH
from wfm_status.storage import join, write_csv

log = logging.getLogger(__name__)


def survey_dir(run_dir, s):
    return join(run_dir, "surveys", f"Zone={s['zone']}", f"Phase={s['phase']}", f"Cycle={s['cycle']}",
                f"UPC={s['upc'].replace('/', '_')}")


def add_push_counts(surveys, plan):
    """surveys + db_rows_to_update / db_rows_same / db_rows_not_in_db per upc + phase + cycle."""
    if plan is None or surveys.empty:
        return surveys
    keys = ["upc", "phase", "cycle"]

    def per_survey(df, name):
        if df is None or df.empty:
            return pd.DataFrame(columns=keys + [name])
        return df.groupby(keys).size().rename(name).reset_index()

    out = surveys
    matched = plan["df"].drop(index=plan["not_in_db"].index)        # not_in_db keeps the row index of plan["df"]
    for df, name in ((matched, "db_rows_matched"), (plan["updates"], "db_rows_to_update"),
                     (plan["not_in_db"], "db_rows_not_in_db")):
        out = out.merge(per_survey(df, name), on=keys, how="left")
        out[name] = out[name].fillna(0).astype(int)
    return out


def write_run(run_dir, events, surveys, tables_by_survey, view_all, plan):
    write_csv(events, run_dir, "closed_events")
    write_csv(surveys, run_dir, "surveys")
    if len(view_all):
        write_csv(view_all, run_dir, "ris_view_data")
    for i, tables in tables_by_survey.items():
        folder = survey_dir(run_dir, surveys.loc[i])
        for name, df in tables.items():
            write_csv(df, folder, name)
    if plan is not None:
        write_csv(plan["changes"], run_dir, "ris_view_kpi_update_changes")
        write_csv(plan["not_in_db"], run_dir, "ris_view_kpi_not_in_db")


def write_marker(folder, name, run_dir):
    """<folder>/<name>.csv: the pulls of this live run are in the DB (pipeline.done_marker)."""
    write_csv(pd.DataFrame({"run_dir": [str(run_dir)],
                            "written_at_utc": [f"{datetime.now(timezone.utc):%Y-%m-%d %H:%M:%S}"]}), folder, name)
