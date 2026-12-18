"""Surveys to re-run: the new CLOSED rows of dlm_status_event between two pulls, traced to their survey.

  1. new rows      dlm_status_event ids in the latest pull that are not in the previous pull (is_deleted rows left
                   out), with to_status CLOSED (trimmed, any case)
  2. case          defect_case_id = dlm_defect_case.id                -> defect_reference_id
  3. reference     defect_reference_id = udm_defect_reference.id      -> defect_collection, defect_id, upc, metadata
  4. survey        upc (udm_defect_reference.upc, '/' form), phase / cycle from metadata ('phase': '1', 'cycle': 2);
                   when metadata has none, from defect_id (N_01002_01001_GJ_P1_C2_... or ..._P1C2_...)
Only the RIS collections (config.RIS_COLLECTIONS) of the defect types considered lead to a survey. Every new CLOSED
event is kept in the report with its result: ok, no case, no reference, not a RIS collection (point_dl, line_dl_parent,
...), defect type not considered (pothole_child_ca / cracking_child_ca while CONSIDER_POTHOLE / CONSIDER_CRACKING is
False: nothing of the RIS view changes), no upc / phase / cycle.
"""
import logging
import re

import pandas as pd

from wfm_status import config
from wfm_status.ris.keys import upc_slash

log = logging.getLogger(__name__)

EVENT_COLUMNS = ["id", "defect_case_id", "from_status", "to_status", "action_at", "is_deleted"]
CASE_COLUMNS = ["id", "defect_reference_id", "upc", "current_status"]
REFERENCE_COLUMNS = ["id", "defect_collection", "defect_id", "upc", "metadata"]
SURVEY = ["upc", "phase", "cycle"]

OK = "ok"
NOT_CONSIDERED = "defect type not considered"
META_PHASE = re.compile(r"""['"]phase['"]\s*:\s*['"]?(\d+)""")
META_CYCLE = re.compile(r"""['"]cycle['"]\s*:\s*['"]?(\d+)""")
ID_PHASE_CYCLE = re.compile(r"^[A-Za-z]_\d+_\d+_[A-Za-z]+_P(\d+)_?C(\d+)_")


def text(series):
    """Trimmed text, empty -> null."""
    return series.astype("string").str.strip().replace("", pd.NA)


def _true(series):
    return text(series).str.lower().isin(["true", "t", "1", "yes"]).fillna(False).astype(bool)


def new_closed_events(latest, previous):
    """The rows of latest whose id is not in previous, not deleted, with to_status CLOSED."""
    latest = latest.assign(id=text(latest["id"]))
    old_ids = set(text(previous["id"]).dropna())
    new = latest[latest["id"].notna() & ~latest["id"].isin(old_ids)]
    removed = len(old_ids - set(latest["id"].dropna()))
    log.info("dlm_status_event: %s rows in the latest pull, %s in the previous one -> %s new row(s)%s",
             f"{len(latest):,}", f"{len(previous):,}", f"{len(new):,}",
             f" ({removed:,} ids of the previous pull are no longer there)" if removed else "")
    if "is_deleted" in new.columns:
        deleted = _true(new["is_deleted"])
        if deleted.any():
            log.info("  %s new row(s) with is_deleted = true left out", int(deleted.sum()))
        new = new[~deleted.to_numpy()]
    to_status = text(new["to_status"]).str.upper()
    if len(new):
        log.info("  new rows per to_status: %s", to_status.fillna("(empty)").value_counts().to_dict())
    closed = new[(to_status == config.CLOSED).fillna(False).to_numpy()]
    log.info("  new rows with to_status %s: %s", config.CLOSED, f"{len(closed):,}")
    cols = [c for c in EVENT_COLUMNS if c in closed.columns and c != "is_deleted"]
    return closed[cols].rename(columns={"id": "event_id"}).reset_index(drop=True)


def _by_id(table, label):
    """table indexed by its trimmed id (last row kept when an id repeats, logged)."""
    t = table.assign(id=text(table["id"])).dropna(subset=["id"])
    dups = t["id"].duplicated(keep="last")
    if dups.any():
        log.warning("%s: %s rows share an id - the last one kept", label, int(dups.sum()))
    return t[~dups.to_numpy()].set_index("id")


def phase_cycle(metadata, defect_id):
    """(phase, cycle) per row: metadata first, else defect_id; a disagreement is logged (metadata kept)."""
    meta = metadata.astype("string")
    m_phase = meta.str.extract(META_PHASE, expand=False)
    m_cycle = meta.str.extract(META_CYCLE, expand=False)
    from_id = defect_id.astype("string").str.extract(ID_PHASE_CYCLE)
    differs = m_phase.notna() & from_id[0].notna() & ((m_phase != from_id[0]) | (m_cycle != from_id[1]))
    if differs.any():
        log.warning("%s reference(s): phase / cycle of metadata and defect_id differ - metadata used:\n%s",
                    int(differs.sum()), pd.DataFrame({"defect_id": defect_id[differs], "metadata_phase": m_phase[differs],
                                                      "metadata_cycle": m_cycle[differs]}).head(20).to_string(index=False))
    use_meta = m_phase.notna() & m_cycle.notna()
    phase = m_phase.where(use_meta, from_id[0])
    cycle = m_cycle.where(use_meta, from_id[1])
    source = pd.Series("metadata", index=metadata.index).where(use_meta, "defect_id").where(phase.notna(), pd.NA)
    return phase, cycle, source


def trace(events, cases, references):
    """events + defect_reference_id, defect_collection, defect_id, upc, phase, cycle, phase_cycle_from, result."""
    out = events.copy()
    case = _by_id(cases, config.CASE_TABLE)
    out["defect_case_id"] = text(out["defect_case_id"])
    out["defect_reference_id"] = out["defect_case_id"].map(text(case["defect_reference_id"]))
    out["case_upc"] = out["defect_case_id"].map(text(case["upc"])) if "upc" in case.columns else pd.NA

    ref = _by_id(references, config.REFERENCE_TABLE)
    for col in ("defect_collection", "defect_id", "upc", "metadata"):
        out[col] = out["defect_reference_id"].map(text(ref[col])) if col in ref.columns else pd.NA
    out["upc"] = upc_slash(out["upc"].fillna(out["case_upc"]).astype("string")).str.upper()
    out["phase"], out["cycle"], out["phase_cycle_from"] = phase_cycle(out["metadata"], out["defect_id"])

    has_case = out["defect_case_id"].isin(case.index)
    has_ref = out["defect_reference_id"].isin(ref.index)
    ris = out["defect_collection"].isin(config.RIS_COLLECTIONS)
    result = pd.Series(OK, index=out.index, dtype="object")
    result[~(ris & out["phase"].notna() & out["cycle"].notna() & out["upc"].notna())] = "no upc / phase / cycle"
    result[ris & out["defect_collection"].isin(config.left_out_collections())] = NOT_CONSIDERED
    result[~ris] = "not a RIS collection"
    result[~has_ref] = "no reference"
    result[~has_case] = "no case"
    out["result"] = result
    log.info("New CLOSED events traced: %s", out["result"].value_counts().to_dict())
    for label in ("not a RIS collection", NOT_CONSIDERED):
        other = out[out["result"] == label]
        if len(other):
            log.info("  %s (no survey to re-run): %s", label,
                     other["defect_collection"].fillna("(empty)").value_counts().to_dict())
    return out.drop(columns=["metadata", "case_upc"])


def surveys_of(traced):
    """One row per upc + phase + cycle of the traced events (result ok): closed_events + one count per collection."""
    ok = traced[traced["result"] == OK]
    if ok.empty:
        return pd.DataFrame(columns=SURVEY + ["closed_events"])
    counts = ok.groupby(SURVEY + ["defect_collection"]).size().unstack(fill_value=0)
    counts.columns = [f"closed_{c}" for c in counts.columns]
    counts.insert(0, "closed_events", counts.sum(axis=1))
    out = counts.reset_index().sort_values(SURVEY).reset_index(drop=True)
    log.info("Surveys with new CLOSED events: %s\n%s", len(out), out.to_string(index=False))
    return out
