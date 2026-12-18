"""ris_view_data of one survey, built fresh, as `ris-kpi run` of ris_kpi_golden_survey_processed builds it:

  1. silver status   the 5 status tables + defect_reference_id / current_status / final_status
                     (udm_defect_reference / dlm_defect_case of the latest pull; wfm_status/ris/status.py)
  2. intermediate    intermediate_10m_data: 10m rows with the roughness / rutting / cracking flags and statuses
  3. view            ris_view_data: counts / affected lengths per defect type, pavement group and status, UPC lengths,
                     DB ids (master tables of Latest/)

That run inserts a new survey with every status Open and then updates the statuses; the counts and lengths it ends
with are the ones of a single pass with the DB statuses, which is what is done here. Between the steps the tables go
through the same CSV round trip (as_text) and survey filter (keep_scope) as there, so the values are the same.

Pothole / cracking (config.CONSIDER_POTHOLE / CONSIDER_CRACKING): with both True the result is that of ris_kpi. A
defect type switched off is left out of every step, around the unchanged ris_kpi code:
  - its silver tables are not read (silver.load_survey) and get no status table
  - cracking off: intermediate_10m_data is built with no cracking rows (cracking_final_flag 0 everywhere, so
    final_flag / total_status come from roughness and rutting only), and its cracking_* columns are dropped
  - no rows of it in ris_view_data, and the Total rows (total_defects_ca, affected_length_ca_m / _km) leave it out
"""
import logging

from wfm_status import config
from wfm_status.ris.frames import num
from wfm_status.ris.intermediate_10m import build_intermediate_10m, ca_only, cracking_10m, line_defect_10m
from wfm_status.ris.project_master import filter_project_upcs
from wfm_status.ris.status import add_status
from wfm_status.ris.view_db_ids import add_db_ids, drop_rows_without_ids, finalize, refresh_defect_type_ids
from wfm_status.ris.view_table import build_view
from wfm_status.silver import keep_scope, load_survey, normalise
from wfm_status.storage import as_text

log = logging.getLogger(__name__)

INTERMEDIATE_NAME = "intermediate_10m_data"
RIS_VIEW_NAME = "ris_view_data"
# defect_type -> silver status table whose breached rows are counted (ris_kpi/ris_view/view.py COUNT_TABLES)
COUNT_TABLES = {
    "Roughness": config.ROUGHNESS_TABLES["parent"],
    "Rutting": config.RUTTING_TABLES["parent"],
    "Cracking": config.CRACKING_TABLES["ca"],
    "Pothole": config.POTHOLE_TABLE,
    "Ravelling": config.RAVELLING_TABLE,
}


def _intermediate_as_loaded(saved):
    """intermediate_10m_data as ris_kpi/ris_view/loaders.load_intermediate reads it back (after keep_scope)."""
    df = saved.rename(columns={"defect_detected_on": "detected_on"})
    for col in ("start_chainage", "end_chainage", "length_m"):
        df[col] = num(df[col])
    for col in [c for c in df.columns if c.endswith("_flag")]:
        df[col] = num(df[col]).fillna(0).astype(int)
    return df


def calculate(survey, files, references, cases, project, db_tables):
    """{table name: DataFrame} for one survey: the 5 silver status tables, intermediate_10m_data, ris_view_data.

    survey:     dict upc, phase, cycle, zone (the silver folder found)
    files:      the files of its silver folder
    references: udm_defect_reference (latest pull), cases: dlm_defect_case defect_reference_id -> current_status
    project:    load_project_master(master_upc_project), db_tables: the ID_DB_TABLES of Latest/
    """
    scope = dict(upc=survey["upc"], phase=survey["phase"], cycle=survey["cycle"], zone=survey["zone"])
    silver, missing = load_survey(files)

    # --- 1. silver status (only the references of the survey's UPCs: the match is within the UPC anyway) ---
    upcs = set()
    status_tables = config.status_tables()
    for table in status_tables:
        if "upc" in silver[table].columns:
            upcs |= set(silver[table]["upc"].dropna())
    ref_upc = references["upc"].astype("string").str.strip().str.replace("_", "/", regex=False).str.upper()
    refs = references[ref_upc.isin({u.upper() for u in upcs}).fillna(False).to_numpy()]
    status = {}
    for table, collection in status_tables.items():
        fresh = add_status(silver[table], collection, refs, cases, silver_key=config.STATUS_KEY[table])
        status[table] = keep_scope(normalise(as_text(fresh)), **scope)     # saved, then read back for steps 2-3

    # --- 2. intermediate_10m_data ---
    rough, rut, crack = config.ROUGHNESS_TABLES, config.RUTTING_TABLES, config.CRACKING_TABLES
    use_crack = config.CONSIDER_CRACKING
    tables = {name: status[name] for name in (rough["parent"], rut["parent"])}
    for name in (rough["ca"], rough["child_10m"], rut["ca"], rut["child_10m"]):
        tables[name] = silver[name]
    if use_crack:
        tables[crack["ca"]] = status[crack["ca"]]
        tables[crack["child_10m"]] = silver[crack["child_10m"]]
    tables = filter_project_upcs(tables, project, config.FILTER_BY_PROJECT_MASTER)
    child = lambda name: ca_only(tables[name], config.IRC_ONLY_THRESHOLD, name)
    rough_10m = line_defect_10m(tables[rough["parent"]], tables[rough["ca"]], child(rough["child_10m"]), "roughness")
    rut_10m = line_defect_10m(tables[rut["parent"]], tables[rut["ca"]], child(rut["child_10m"]), "rutting")
    if use_crack:
        crack_10m = cracking_10m(tables[crack["ca"]], child(crack["child_10m"]))
    else:   # no cracking rows: the 10m columns of roughness, no rows
        crack_10m = rough_10m.iloc[0:0]
    intermediate = as_text(build_intermediate_10m(rough_10m, rut_10m, crack_10m)
                           .rename(columns={"detected_on": "defect_detected_on"}))

    # --- 3. ris_view_data ---
    left_out = config.left_out_defects()
    counts = {defect: status[name] for defect, name in COUNT_TABLES.items() if defect not in left_out}
    loaded = _intermediate_as_loaded(keep_scope(intermediate, **scope))
    counts = filter_project_upcs(counts, project, config.FILTER_BY_PROJECT_MASTER)
    loaded = filter_project_upcs({INTERMEDIATE_NAME: loaded}, project,
                                 config.FILTER_BY_PROJECT_MASTER)[INTERMEDIATE_NAME]
    zero = [defect for name, defect in config.ZERO_WHEN_MISSING.items()
            if defect not in left_out and name in missing and counts[defect].empty]
    zero = list(dict.fromkeys(zero))
    rows = build_view(counts, loaded, project, zero_defects=zero)
    rows = drop_rows_without_ids(add_db_ids(rows, db_tables))
    view = refresh_defect_type_ids(as_text(finalize(rows)), db_tables)
    log.info("ris_view_data: %s rows%s", f"{len(view):,}",
             f" ({' / '.join(left_out)} left out)" if left_out else "")
    if not use_crack:   # the saved intermediate_10m_data has no cracking columns
        intermediate = intermediate.drop(columns=[c for c in intermediate.columns if c.startswith("cracking_")])

    out = dict(status)
    out[INTERMEDIATE_NAME] = intermediate
    out[RIS_VIEW_NAME] = view
    return out
