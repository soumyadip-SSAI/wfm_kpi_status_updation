"""All settings, in one place. Run settings come from .env in the repository root (not committed; copy .env.example).
An environment variable of the same name wins over the .env value; an empty or missing key = the default here.
A location can be an S3 URI, or a local folder (tests / runs without AWS).
"""
import os
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parents[1]
ENV_FILE = Path(os.getenv("WFM_STATUS_ENV") or ROOT_DIR / ".env")


def load_env(path=ENV_FILE):
    """KEY=VALUE lines of the .env file into os.environ (variables already set win; # comments, quotes allowed)."""
    path = Path(path)
    if not path.is_file():
        return False
    for line in path.read_text(encoding="utf-8-sig").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        value = value.split(" #", 1)[0].strip().strip('"').strip("'")
        os.environ.setdefault(key.strip(), value)
    return True


def setting(name, default):
    value = (os.getenv(name) or "").strip()
    return value or default


def location(name, default):
    """Location setting: an S3 URI stays as it is (no trailing '/'), a relative local path is under ROOT_DIR."""
    value = setting(name, default).rstrip("/")
    if value.startswith("s3://") or Path(value).is_absolute():
        return value
    return ROOT_DIR / value


def env_bool(name, default):
    value = (os.getenv(name) or "").strip().lower()
    if not value:
        return default
    if value in ("1", "true", "yes", "y"):
        return True
    if value in ("0", "false", "no", "n"):
        return False
    raise ValueError(f"{name} must be True or False (in {ENV_FILE} or the environment), not {value!r}")


ENV_FILE_FOUND = load_env()

# --- Locations ---
# DB export: one folder per daily pull <DIC_ROOT>/year=YYYY/month=MM/day=DD/ (dlm_status_event compared between the
# newest day and the newest day before it), and <DIC_ROOT>/Latest/ (master_upc_project, master_survey_system,
# master_defect_type, wfm_survey_schedule)
DIC_ROOT = location("DIC_ROOT", "s3://dhms-new-stgae/DHMS/DIC/PROD")
DIC_LATEST_FOLDER = setting("DIC_LATEST_FOLDER", "Latest")
# Silver: <SILVER_ROOT>/Zone=*/Phase=<p>/Cycle=<c>/UPC=<N_xxxxx_xxxxx_xx>/<SILVER_SUBFOLDER>/<table>.parquet|.csv
SILVER_ROOT = location("SILVER_ROOT", "s3://dhms-new-stgae/DHMS/NSV/Silver")
SILVER_SUBFOLDER = setting("SILVER_SUBFOLDER", "dlm_kpi_new")
# Output: one folder per run, <OUTPUT_DIR>/run_<latest day>_vs_<previous day>_<HHMMSS UTC>/ (reports, rebuilt tables, push plan, log)
OUTPUT_DIR = location("OUTPUT_DIR", "s3://dhms-new-stgae/DHMS/NSV/Gold/wfm_kpi_status_update")
# Local copy of every run log (the same file is also written into the run folder)
LOG_DIR = location("LOG_DIR", "logs")

# --- Which events count ---
EVENT_TABLE = "dlm_status_event"
CASE_TABLE = "dlm_defect_case"
REFERENCE_TABLE = "udm_defect_reference"
CLOSED = "CLOSED"                 # dlm_status_event.to_status of the new rows that trigger a re-run
# udm_defect_reference.defect_collection of the RIS defects; closes of any other collection (point_dl,
# line_dl_parent, datalake_rmm_defect, ...) have no NSV survey and are only counted in the report
RIS_COLLECTIONS = ["roughness_parent", "rutting_parent", "cracking_child_ca", "pothole_child_ca",
                   "ravelling_child_ca", "ravelling_parent"]

# --- RIS view (same as ris_kpi_golden_survey_processed config.py / .env) ---
# Rows with an empty DB id: True = kept (pushed as NULL), False = dropped (wfm_status/ris/id_rules.py)
KEEP_ROWS_WITHOUT_UPC_ID = env_bool("KEEP_ROWS_WITHOUT_UPC_ID", False)
KEEP_ROWS_WITHOUT_DEFECT_TYPE_ID = env_bool("KEEP_ROWS_WITHOUT_DEFECT_TYPE_ID", True)
KEEP_ROWS_WITHOUT_SURVEY_ID = env_bool("KEEP_ROWS_WITHOUT_SURVEY_ID", True)
KEEP_ROWS_WITHOUT_SURVEY_SOURCE_ID = env_bool("KEEP_ROWS_WITHOUT_SURVEY_SOURCE_ID", True)
FILTER_BY_PROJECT_MASTER = not KEEP_ROWS_WITHOUT_UPC_ID     # keep only UPCs in master_upc_project

ROUGHNESS_TABLES = {"parent": "master_roughness_parent", "ca": "master_roughness_as_per_ca",
                    "child_10m": "master_roughness_child_10m"}
RUTTING_TABLES = {"parent": "master_rutting_parent", "ca": "master_rutting_as_per_ca",
                  "child_10m": "master_rutting_child_10m"}
CRACKING_TABLES = {"ca": "master_cracking_as_per_ca", "child_10m": "master_cracking_10m"}
POTHOLE_TABLE = "master_pothole"
RAVELLING_TABLE = "master_ravelling"
# Silver status tables: udm_defect_reference.defect_collection, and the silver column matched to its defect_id
STATUS_TABLES = {
    ROUGHNESS_TABLES["parent"]: "roughness_parent",
    RUTTING_TABLES["parent"]: "rutting_parent",
    RAVELLING_TABLE: "ravelling_parent",
    POTHOLE_TABLE: "pothole_child_ca",
    CRACKING_TABLES["ca"]: "cracking_child_ca",
}
STATUS_KEY = {
    ROUGHNESS_TABLES["parent"]: "defect_id",
    RUTTING_TABLES["parent"]: "defect_id",
    RAVELLING_TABLE: "id",
    POTHOLE_TABLE: "id",
    CRACKING_TABLES["ca"]: "id",
}
# Silver tables a survey may lack: ravelling (new-format surveys have none) -> empty. Pothole / cracking -> no rows,
# and their ris_view_data rows are written with 0 (as ris_kpi does for the surveys of no_pothole / no_cracking lists)
OPTIONAL_SILVER_TABLES = [RAVELLING_TABLE]
ZERO_WHEN_MISSING = {POTHOLE_TABLE: "Pothole", CRACKING_TABLES["ca"]: "Cracking",
                     CRACKING_TABLES["child_10m"]: "Cracking"}

# --- Pothole / cracking in the RIS view ---
# False (default): left out everywhere - their silver tables are not read and get no status, no cracking columns in
# intermediate_10m_data, no Pothole / Cracking rows in ris_view_data, not in the Total rows (total_defects_ca,
# affected_length_ca_m / _km), and a new CLOSED event on them does not re-run the survey (report: "defect type not
# considered"). The ris_view_kpi rows of them already in the DB are not touched.
# True: calculated and shown as in ris_kpi; a survey without the silver table gets its rows with 0 (ZERO_WHEN_MISSING).
CONSIDER_POTHOLE = env_bool("CONSIDER_POTHOLE", False)
CONSIDER_CRACKING = env_bool("CONSIDER_CRACKING", False)
# defect_type -> its silver tables / udm_defect_reference.defect_collection
SWITCHED_TABLES = {"Pothole": [POTHOLE_TABLE], "Cracking": [CRACKING_TABLES["ca"], CRACKING_TABLES["child_10m"]]}
SWITCHED_COLLECTIONS = {"Pothole": ["pothole_child_ca"], "Cracking": ["cracking_child_ca"]}


def left_out_defects():
    """The defect types switched off (CONSIDER_POTHOLE / CONSIDER_CRACKING False), read at call time."""
    return [d for d, on in (("Cracking", CONSIDER_CRACKING), ("Pothole", CONSIDER_POTHOLE)) if not on]


def left_out_tables():
    return {t for d in left_out_defects() for t in SWITCHED_TABLES[d]}


def left_out_collections():
    return {c for d in left_out_defects() for c in SWITCHED_COLLECTIONS[d]}


def status_tables():
    """STATUS_TABLES without the tables of the defect types left out."""
    return {t: c for t, c in STATUS_TABLES.items() if t not in left_out_tables()}


IRC_ONLY_THRESHOLD = "As per IRC"
PAVEMENT_TYPE_ALIASES = {"Cement concrete": "Cement Concrete", "Ashpalt": "Asphalt"}
# DB tables read from <DIC_ROOT>/Latest/ for the ids and UPC lengths
ID_DB_TABLES = ["master_upc_project", "master_survey_system", "wfm_survey_schedule", "master_defect_type"]

# --- DB update of ris_view_kpi (wfm_status/push.py) ---
# True: rows of a rebuilt survey with no matching DB row are INSERTed; False (default): only matched rows are
# UPDATEd, the others are listed in the report (a status update should only change counts of rows already there)
ALLOW_INSERT = env_bool("ALLOW_INSERT", False)
DB_SCHEMA = setting("DB_SCHEMA", "public")
