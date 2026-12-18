"""The daily DB pulls under DIC_ROOT, and the DB tables of Latest/.

    <DIC_ROOT>/year=2026/month=12/day=18/dlm_status_event.parquet    (or .csv; or part files in a
                                                                    dlm_status_event/ sub-folder of the day)
    <DIC_ROOT>/Latest/<table>.parquet|.csv

pick_days: "latest" = the newest day folder that has dlm_status_event, "previous" = the newest day folder before it
that has dlm_status_event: the previous pull AVAILABLE, however many days apart (pulls of 12 and 14 Dec -> 14 is
compared with 12; 30 Nov and 5 Dec -> 5 Dec with 30 Nov). A day folder without dlm_status_event is skipped (logged).
Both days can be given instead (--latest-date / --previous-date), e.g. to process a day again.

Reading: every column as text, empty cells as null. Only the columns asked for are read (a column the file does not
have is left out, then checked by the caller), so the big tables do not fill the memory.
"""
import logging
import re
from dataclasses import dataclass
from datetime import date

import pandas as pd

from wfm_status import config
from wfm_status.storage import join, list_dirs, list_files, local_file, suffix_of

log = logging.getLogger(__name__)

TABLE_SUFFIXES = (".parquet", ".csv")
_PART = re.compile(r"^(year|month|day)=(\d+)$")


def _value(folder, level):
    m = _PART.match(folder)
    return int(m.group(2)) if m and m.group(1) == level else None


def day_folders(root):
    """{date: folder} of every <root>/year=/month=/day= folder (zero padding optional)."""
    days = {}
    for y in list_dirs(root):
        year = _value(y, "year")
        if year is None:
            continue
        for m in list_dirs(join(root, y)):
            month = _value(m, "month")
            if month is None:
                continue
            for d in list_dirs(join(root, y, m)):
                day = _value(d, "day")
                if day is None:
                    continue
                try:
                    days[date(year, month, day)] = join(root, y, m, d)
                except ValueError:
                    log.warning("Not a date folder: %s", join(root, y, m, d))
    return days


def _rel(location, folder):
    return str(location).replace("\\", "/")[len(str(folder).replace("\\", "/")):].strip("/")


def table_files(folder, table, files=None):
    """[<folder>/<table>.parquet|.csv] (parquet first), else the part files of <folder>/<table>/ (one format);
    [] when the folder does not have the table."""
    files = list_files(folder) if files is None else files
    for suffix in TABLE_SUFFIXES:
        direct = [f for f in files if _rel(f, folder) == f"{table}{suffix}"]
        if direct:
            return direct
    parts = [f for f in files if _rel(f, folder).startswith(f"{table}/") and suffix_of(f) in TABLE_SUFFIXES]
    for suffix in TABLE_SUFFIXES:
        chosen = [f for f in parts if suffix_of(f) == suffix]
        if chosen:
            return chosen
    return []


def read_file(location, columns=None):
    """One .parquet / .csv file, every column as text, empty = null; columns: only these (those it has)."""
    suffix = suffix_of(location)
    with local_file(location) as path:
        if suffix == ".parquet":
            if columns is not None:
                import pyarrow.parquet as pq
                have = set(pq.read_schema(path).names)
                columns = [c for c in columns if c in have]
            df = pd.read_parquet(path, columns=columns)
            return df.astype("string").astype(object).where(df.notna(), None)
        if suffix == ".csv":
            usecols = None if columns is None else (lambda c, wanted=set(columns): c in wanted)
            df = pd.read_csv(path, dtype=str, encoding="utf-8-sig", low_memory=False, usecols=usecols)
            return df.astype(object).where(df.notna(), None)
    raise ValueError(f"Unsupported file type '{suffix}' for {location}")


def read_table(files, table, columns=None, required=()):
    """The files of one table stacked; required columns checked."""
    df = pd.concat([read_file(f, columns) for f in files], ignore_index=True)
    missing = [c for c in required if c not in df.columns]
    if missing:
        raise ValueError(f"{table} ({files[0]}) has no column(s) {', '.join(missing)}")
    log.info("Loaded %-22s %10s rows from %s%s", table, f"{len(df):,}", files[0],
             f" (+{len(files) - 1} part files)" if len(files) > 1 else "")
    return df


@dataclass
class Pull:
    day: date
    folder: object
    files: list          # every file of the day folder (listed once)

    def table(self, table, columns=None, required=()):
        """The table from this day's folder, or None when the day does not have it."""
        found = table_files(self.folder, table, self.files)
        return read_table(found, table, columns, required) if found else None


def _pull(day, folder):
    files = list_files(folder)
    return Pull(day, folder, files) if table_files(folder, config.EVENT_TABLE, files) else None


def pick_days(root, latest_day=None, previous_day=None):
    """(latest, previous) Pull: the newest day with dlm_status_event and the newest day before it with it (or the
    days given)."""
    days = day_folders(root)
    if not days:
        raise FileNotFoundError(f"No year=/month=/day= folder under {root}")
    log.info("Daily pulls under %s: %s day folder(s), newest %s", root, len(days), max(days))

    def given(day, label):
        if day not in days:
            raise FileNotFoundError(f"{label} {day}: no folder for that day under {root}")
        pull = _pull(day, days[day])
        if pull is None:
            raise FileNotFoundError(f"{label} {day}: {days[day]} has no {config.EVENT_TABLE}")
        return pull

    def newest(before=None):
        for day in sorted(days, reverse=True):
            if before is not None and day >= before:
                continue
            pull = _pull(day, days[day])
            if pull is not None:
                return pull
            log.warning("%s: no %s - day skipped", days[day], config.EVENT_TABLE)
        return None

    latest = given(latest_day, "--latest-date") if latest_day else newest()
    if latest is None:
        raise FileNotFoundError(f"No day folder under {root} has {config.EVENT_TABLE}")
    previous = given(previous_day, "--previous-date") if previous_day else newest(before=latest.day)
    if previous is None:
        raise FileNotFoundError(f"No day before {latest.day} under {root} has {config.EVENT_TABLE} - nothing to "
                                "compare with")
    if previous.day >= latest.day:
        raise ValueError(f"--previous-date {previous.day} must be before the latest date {latest.day}")
    log.info("Comparing the pull of %s (%s) with the previous pull, %s (%s)", latest.day, latest.folder,
             previous.day, previous.folder)
    return latest, previous


def latest_table(table, columns=None, required=()):
    """<DIC_ROOT>/Latest/<table>."""
    folder = join(config.DIC_ROOT, config.DIC_LATEST_FOLDER)
    found = table_files(folder, table)
    if not found:
        raise FileNotFoundError(f"No {table}.(parquet|csv) in {folder}")
    return read_table(found, table, columns, required)


def status_table(pull, table, columns=None, required=()):
    """udm_defect_reference / dlm_defect_case: from the latest day's folder (the same pull as the events), else from
    Latest/ (logged)."""
    df = pull.table(table, columns, required)
    if df is None:
        log.warning("%s: no %s in the day folder - read from %s/", pull.day, table, config.DIC_LATEST_FOLDER)
        df = latest_table(table, columns, required)
    return df

