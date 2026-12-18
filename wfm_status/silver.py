"""Silver of one survey: finding its folder in every Zone=*, and reading its tables.

    <SILVER_ROOT>/Zone=<z>/Phase=<phase>/Cycle=<cycle>/UPC=<upc with _>/<SILVER_SUBFOLDER>/<table>.parquet|.csv|.xlsx

The zone is not known from the DB, so every Zone=* folder is tried. Found in one zone -> used; in none -> skipped
(no silver folder); in several -> skipped (several zones), listed in the report.

Reading follows ris_kpi/common/silver.py (ris_kpi_golden_survey_processed): every file named <table>.<suffix> under the
survey folder (any depth), one per folder (.parquet before .csv before .xlsx), every column as text, then `normalise`
(the same function, copied).
"""
import logging
from pathlib import Path, PurePosixPath

import pandas as pd

from wfm_status import config
from wfm_status.ris.keys import to_str_id, upc_slash
from wfm_status.storage import join, list_dirs, list_files, local_file

log = logging.getLogger(__name__)

SUFFIXES = (".parquet", ".csv", ".xlsx")          # also the preference order within one folder
TEXT_KEYS = ("zone", "source_system", "lane", "threshold_name", "pavement_type", "defect_type")
# Columns of a table the survey does not have (ris_kpi/common/silver.EMPTY_TABLE_COLUMNS)
EMPTY_TABLE_COLUMNS = ["id", "display_defect_id", "upc", "zone", "phase", "cycle", "source_system", "detected_on",
                       "lane", "threshold_name", "pavement_type", "parent_id", "breach_flag", "start_chainage",
                       "end_chainage", "metric_value", "threshold_value", "pci"]
# Every silver table the RIS view reads
TABLES = [config.ROUGHNESS_TABLES["parent"], config.ROUGHNESS_TABLES["ca"], config.ROUGHNESS_TABLES["child_10m"],
          config.RUTTING_TABLES["parent"], config.RUTTING_TABLES["ca"], config.RUTTING_TABLES["child_10m"],
          config.CRACKING_TABLES["ca"], config.CRACKING_TABLES["child_10m"], config.POTHOLE_TABLE,
          config.RAVELLING_TABLE]

NOT_FOUND, SEVERAL_ZONES, FOUND = "no silver folder", "several zones", "found"


def survey_folder(root, zone_folder, upc, phase, cycle, subfolder=None):
    subfolder = config.SILVER_SUBFOLDER if subfolder is None else subfolder
    return join(root, zone_folder, f"Phase={phase}", f"Cycle={cycle}", f"UPC={upc.replace('/', '_')}", subfolder)


def find_folders(surveys, root=None, subfolder=None):
    """surveys (upc, phase, cycle) + zone, silver_folder, files, silver (found / no silver folder / several zones)."""
    root = config.SILVER_ROOT if root is None else root
    zones = [z for z in list_dirs(root) if z.startswith("Zone=")]
    log.info("Silver zones under %s: %s", root, zones)
    rows = []
    for s in surveys.itertuples(index=False):
        hits = []
        for zone in zones:
            folder = survey_folder(root, zone, s.upc, s.phase, s.cycle, subfolder)
            files = list_files(folder)
            if files:
                hits.append((zone.split("=", 1)[1], folder, files))
        row = {"upc": s.upc, "phase": s.phase, "cycle": s.cycle, "zone": None, "silver_folder": None, "files": []}
        if len(hits) == 1:
            row.update(zone=hits[0][0], silver_folder=str(hits[0][1]), files=hits[0][2], silver=FOUND)
        elif not hits:
            row["silver"] = NOT_FOUND
            log.warning("No silver folder for %s phase %s cycle %s in any zone (%s) - skipped", s.upc, s.phase,
                        s.cycle, survey_folder(root, "Zone=*", s.upc, s.phase, s.cycle, subfolder))
        else:
            row["silver"] = SEVERAL_ZONES
            row["silver_folder"] = " | ".join(str(h[1]) for h in hits)
            log.warning("%s phase %s cycle %s has a silver folder in %s zones %s - skipped", s.upc, s.phase,
                        s.cycle, len(hits), [h[0] for h in hits])
        rows.append(row)
    return pd.DataFrame(rows, columns=["upc", "phase", "cycle", "zone", "silver_folder", "files", "silver"])


def _parts(location):
    return PurePosixPath(str(location).replace("\\", "/")).parts


def table_files(files, name):
    """The files of table `name`: exact file name <name>.<suffix>, one per folder (parquet, else csv, else xlsx)."""
    by_folder = {}
    for loc in files:
        parts = _parts(loc)
        suffix = PurePosixPath(parts[-1]).suffix.lower()
        if parts[-1] == f"{name}{suffix}" and suffix in SUFFIXES:
            by_folder.setdefault(parts[:-1], []).append(loc)
    kept = []
    for locs in by_folder.values():
        locs = sorted(locs, key=lambda l: SUFFIXES.index(PurePosixPath(_parts(l)[-1]).suffix.lower()))
        kept.append(locs[0])
    return sorted(kept, key=str)


def _read(location):
    with local_file(location) as path:
        suffix = Path(path).suffix.lower()
        if suffix == ".parquet":
            return pd.read_parquet(path).astype("string")
        if suffix == ".xlsx":
            return pd.read_excel(path, dtype=str)
        return pd.read_csv(path, dtype=str, encoding="utf-8-sig", low_memory=False)


def normalise(df):
    """Key columns in one form across CSV / parquet sources (ris_kpi/common/silver.normalise)."""
    df = df.copy()
    if "upc" in df.columns:
        df["upc"] = upc_slash(df["upc"].astype("string").str.strip())
    for col in ("phase", "cycle"):
        if col in df.columns:
            df[col] = to_str_id(df[col].astype("string").str.strip())
    for col in TEXT_KEYS:
        if col in df.columns:
            df[col] = df[col].astype("string").str.strip()
    if "pavement_type" in df.columns:
        df["pavement_type"] = df["pavement_type"].replace(config.PAVEMENT_TYPE_ALIASES)
    if "detected_on" in df.columns:
        df["detected_on"] = df["detected_on"].astype("string").str.strip().str[:10]
    return df


def load_survey(files):
    """{table: DataFrame} of one survey's silver files, and the set of tables it has no file for.
    A missing ravelling / pothole / cracking table is read as no rows (config.OPTIONAL_SILVER_TABLES /
    ZERO_WHEN_MISSING); any other missing table is an error. The tables of the defect types left out
    (config.CONSIDER_POTHOLE / CONSIDER_CRACKING False) are not read and not in the result."""
    tables, missing = {}, set()
    skip = config.left_out_tables()
    for name in TABLES:
        if name in skip:
            continue
        found = table_files(files, name)
        if not found:
            if name in config.OPTIONAL_SILVER_TABLES or name in config.ZERO_WHEN_MISSING:
                log.warning("No %s for this survey - read as no rows", name)
                tables[name] = pd.DataFrame(columns=EMPTY_TABLE_COLUMNS, dtype="string")
                missing.add(name)
                continue
            raise FileNotFoundError(f"No {name}.parquet / .csv / .xlsx in the survey's silver folder")
        frames = [_read(f) for f in found]
        df = normalise(pd.concat(frames, ignore_index=True))
        log.info("Loaded %-30s rows: %9s  (%s)", name, f"{len(df):,}", ", ".join(_parts(f)[-1] for f in found))
        tables[name] = df
    return tables, missing


def keep_scope(df, upc, phase, cycle, zone):
    """Rows of the survey (ris_kpi/common/silver.keep_scope with one scope): zone / phase / cycle / upc columns equal
    to the survey's (normalised), as the saved tables are filtered there before steps 2 and 3."""
    match = pd.Series(True, index=df.index)
    for col, value in (("zone", zone), ("phase", phase), ("cycle", cycle), ("upc", upc)):
        if not value or col not in df.columns:
            continue
        values = df[col].astype("string").str.strip()
        if col == "upc":
            values = upc_slash(values)
        elif col in ("phase", "cycle"):
            values = to_str_id(values)
        match &= values == value
    return df[match.fillna(False).astype(bool).to_numpy()].reset_index(drop=True)
