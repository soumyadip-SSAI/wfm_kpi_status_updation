"""One run:

  1. pulls      latest day folder with dlm_status_event, and the previous day folder with it (pulls.pick_days)
  2. closes     new dlm_status_event rows with to_status CLOSED -> dlm_defect_case -> udm_defect_reference -> surveys
                (upc + phase + cycle; closes.py)
  3. silver     each survey's folder, every Zone=* tried (silver.find_folders)
  4. RIS view   ris_view_data of each survey rebuilt with the statuses of the latest pull (calculate.py); a survey
                that fails is reported and the others go on
  5. DB         ris_view_kpi: rows whose counts / lengths changed are UPDATEd (push.py); dry run unless
                dry_run=False
  6. reports    <OUTPUT_DIR>/run_<latest day>_vs_<previous day>_<HHMMSS UTC>/ (output.py)

After a live run that wrote everything, <OUTPUT_DIR>/done/<latest>_vs_<previous>.txt is written; a later live run of
the same two pulls (e.g. cron before the next pull arrived) stops there, unless force=True.
"""
import logging
from datetime import datetime, timezone

import pandas as pd

from wfm_status import closes, config, output, pulls, silver
from wfm_status.calculate import RIS_VIEW_NAME, calculate
from wfm_status.ris.project_master import load_project_master
from wfm_status.ris.status import case_status
from wfm_status.storage import exists, join

log = logging.getLogger(__name__)

# Columns needed from each Latest/ table (ris_kpi/common/db_tables.REQUIRED_COLUMNS)
ID_TABLE_COLUMNS = {
    "master_upc_project": ["id", "upc", "length_km", "lane_length_km"],
    "master_survey_system": ["id", "system_code"],
    "master_defect_type": ["id", "survey_system", "asset_type", "defect_name"],
    "wfm_survey_schedule": ["id", "upc", "survey_phase", "survey_cycle", "current_status"],
}


def done_marker(latest, previous):
    """(folder, name): <OUTPUT_DIR>/done/<latest>_vs_<previous>.csv, written after a live run that wrote everything."""
    return join(config.OUTPUT_DIR, "done"), f"{latest.day}_vs_{previous.day}"


def run(latest_day=None, previous_day=None, dry_run=True, use_db=True, force=False, run_time=None):
    """Returns a dict: run_dir, surveys (report), events (report), plan (or None), failed (list of surveys)."""
    run_time = run_time or datetime.now(timezone.utc)
    latest, previous = pulls.pick_days(config.DIC_ROOT, latest_day, previous_day)
    run_dir = join(config.OUTPUT_DIR, f"run_{latest.day}_vs_{previous.day}_{run_time:%H%M%S}")
    result = {"run_dir": run_dir, "latest": latest.day, "previous": previous.day, "plan": None, "failed": [],
              "skipped": False}
    marker_dir, marker_name = done_marker(latest, previous)
    marker = join(marker_dir, f"{marker_name}.csv")
    if use_db and not dry_run and not force and exists(marker):
        log.info("Already pushed: %s vs %s (%s) - nothing to do (--force to run again)", latest.day, previous.day,
                 marker)
        result["skipped"] = True
        return result
    log.info("Run folder: %s | mode: %s", run_dir,
             "no DB" if not use_db else ("DRY RUN (DB read only)" if dry_run else "LIVE (DB updated)"))
    log.info("RIS view: pothole %s, cracking %s (CONSIDER_POTHOLE / CONSIDER_CRACKING)",
             *("considered" if on else "LEFT OUT" for on in (config.CONSIDER_POTHOLE, config.CONSIDER_CRACKING)))

    # --- 2. new CLOSED events -> surveys ---
    events_latest = latest.table(config.EVENT_TABLE, closes.EVENT_COLUMNS, required=["id", "defect_case_id", "to_status"])
    events_previous = previous.table(config.EVENT_TABLE, ["id"], required=["id"])
    closed = closes.new_closed_events(events_latest, events_previous)
    del events_latest, events_previous
    surveys = pd.DataFrame(columns=closes.SURVEY + ["closed_events"])
    traced = closed.assign(result=pd.Series(dtype="object"))
    cases = references = None
    if len(closed):
        cases = pulls.status_table(latest, config.CASE_TABLE, closes.CASE_COLUMNS,
                                   required=["id", "defect_reference_id", "current_status"])
        references = pulls.status_table(latest, config.REFERENCE_TABLE, closes.REFERENCE_COLUMNS,
                                        required=["id", "defect_collection", "defect_id", "upc"])
        traced = closes.trace(closed, cases, references)
        surveys = closes.surveys_of(traced)

    # --- 3. silver folders, 4. RIS view per survey ---
    views, tables_by_survey = [], {}
    if len(surveys):
        found = silver.find_folders(surveys)
        surveys = surveys.merge(found, on=closes.SURVEY, how="left")
        todo = surveys[surveys["silver"] == silver.FOUND]
        surveys["result"] = surveys["silver"].where(surveys["silver"] != silver.FOUND, "")
        if len(todo):
            db_tables = {t: pulls.latest_table(t, cols, required=cols) for t, cols in ID_TABLE_COLUMNS.items()}
            project = load_project_master(db_tables["master_upc_project"])
            case_map = case_status(cases)
            for i, s in todo.iterrows():
                label = f"{s['upc']} phase {s['phase']} cycle {s['cycle']} zone {s['zone']}"
                log.info("==== %s (%s new CLOSED events)", label, s["closed_events"])
                try:
                    tables = calculate(s.to_dict(), s["files"], references, case_map, project, db_tables)
                except Exception as e:
                    log.exception("%s FAILED", label)
                    surveys.loc[i, "result"] = f"failed: {type(e).__name__}: {e}"
                    result["failed"].append(label)
                    continue
                view = tables[RIS_VIEW_NAME]
                views.append(view)
                tables_by_survey[i] = tables
                surveys.loc[i, "result"] = "rebuilt"
                surveys.loc[i, "ris_view_rows"] = len(view)
        surveys = surveys.drop(columns=["files"])
        if "ris_view_rows" in surveys.columns:
            surveys["ris_view_rows"] = surveys["ris_view_rows"].astype("Int64")
    view_all = pd.concat(views, ignore_index=True) if views else pd.DataFrame()

    # --- 5. DB ---
    if use_db and len(view_all):
        from wfm_status import push
        try:
            result["plan"] = push.push(view_all, dry_run=dry_run)
        except Exception as e:
            log.exception("DB push FAILED")
            result["failed"].append(f"DB push: {e}")
        surveys = output.add_push_counts(surveys, result["plan"])

    # --- 6. reports ---
    output.write_run(run_dir, traced, surveys, tables_by_survey, view_all, result["plan"])
    if use_db and not dry_run and not result["failed"] and (result["plan"] is not None or view_all.empty):
        output.write_marker(marker_dir, marker_name, run_dir)
    result["surveys"], result["events"] = surveys, traced
    log.info("Done: %s new CLOSED event(s), %s survey(s), %s rebuilt, %s failed", len(traced), len(surveys),
             int((surveys.get("result", pd.Series(dtype=str)) == "rebuilt").sum()), len(result["failed"]))
    return result
