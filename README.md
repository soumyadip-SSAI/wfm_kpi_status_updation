# WFM KPI status update (wfm_kpi_status_updation)

When defects are closed in the DB (`dlm_status_event` gets a CLOSED row, `dlm_defect_case` / `udm_defect_reference`
are set to CLOSED), the RIS view counts of their survey are out of date. This job runs daily (cron). It:
- finds those surveys by comparing the two newest daily DB pulls;
- rebuilds their `ris_view_data`;
- updates `ris_view_kpi` in the DB.

Only the RIS view is rebuilt: `ris_trends` has no status, so a close does not change it.

## Flow

1. **Two pulls** (`wfm_status/pulls.py`). Under `DIC_ROOT` (`s3://dhms-new-stgae/DHMS/DIC/PROD`):
   - **latest** = the newest `year=/month=/day=/` folder that has `dlm_status_event`;
   - **previous** = the newest folder **before** it that has `dlm_status_event`, i.e. the previous pull that is
     *available*. Pulls of 12 and 14 Dec: 14 is compared with 12. Pulls of 30 Nov and 5 Dec: 5 Dec with 30 Nov.

   A table is `<table>.parquet` or `.csv` in the day folder, or part files in a `<table>/` sub-folder. Only the
   needed columns are read.
2. **New closes → surveys** (`wfm_status/closes.py`).
   - **New rows:** `dlm_status_event` rows whose `id` is in the latest pull but not in the previous one, not
     `is_deleted`, with `to_status` = CLOSED.
   - **Case:** `defect_case_id` → `dlm_defect_case.id`, which gives `defect_reference_id`.
   - **Reference:** `defect_reference_id` → `udm_defect_reference.id`, which gives `defect_collection`, `upc` and
     `metadata`. Both tables come from the latest day folder, or from `Latest/` if the day has no copy.
   - **Phase / cycle:** from `metadata` (`'phase': '1', 'cycle': 2`), which every RIS reference has. When `metadata`
     has none, they're parsed from `defect_id` (`N_01002_01001_GJ_P1_C2_...` or `..._P1C2_...`). If the two
     disagree, `metadata` wins and the difference is logged.
   - **RIS collections only:** `roughness_parent`, `rutting_parent`, `cracking_child_ca`, `pothole_child_ca`,
     `ravelling_child_ca`, `ravelling_parent`. Closes of other collections (`point_dl`, `line_dl_parent`,
     `datalake_rmm_defect`) have no survey; they're counted in the report and skipped. While pothole or cracking
     is switched off (below), its closes are reported as `defect type not considered` and don't re-run a survey.
3. **Silver** (`wfm_status/silver.py`): for each upc + phase + cycle, every `Silver/Zone=*/` is tried
   (`Zone=<z>/Phase=<p>/Cycle=<c>/UPC=<N_xxxxx_xxxxx_xx>/dlm_kpi_new/`). A survey found in no zone, or in several,
   is reported and skipped.
4. **RIS view** (`wfm_status/calculate.py`): the survey's `ris_view_data` is rebuilt with the statuses of the latest
   pull and the master tables of `Latest/`. A survey that fails is reported; the others go on.
5. **DB** (`wfm_status/push.py`): matching rows in `ris_view_kpi` get their counts / lengths updated
   (details below). Dry run by default.
6. **Reports** go to the run folder (below). After a live run that wrote everything,
   `<OUTPUT_DIR>/done/<latest>_vs_<previous>.csv` is written. A later live run of the same two pulls (e.g. cron
   before the next pull arrives) stops there with exit code 0; `--force` runs it anyway.

## RIS logic: the same as ris_kpi_golden_survey_processed

The `ris_view_kpi` rows this job updates were written by `ris_kpi_golden_survey_processed` and its `db_push`. So:
- **Calculation:** `wfm_status/ris/` holds copies of that repository's calculation modules (commit `adf53f3`),
  changed only in their imports. `tests/test_ris_copy.py` fails while a copy differs from its source. When that
  code changes, copy the file again (see `wfm_status/ris/__init__.py`).
- **Status match:** silver `defect_id` (roughness / rutting parent) or `id` (cracking, pothole, ravelling) →
  `udm_defect_reference.defect_id` within the UPC → `dlm_defect_case.current_status`. CLOSED or CANCELLED gives
  close.
- **One pass:** `ris-kpi run` inserts a survey with every status Open and then updates the statuses. Here a single
  pass with the DB statuses gives the same result: the tables go through the same CSV round trips and survey
  filter in between.
- **Checked:** two real silver surveys (N/04003/12002/RJ P3C1, N/02004/20003/AP P1C2) were run through both tools
  with the same DB tables. The 16 columns pushed to `ris_view_kpi` came out identical.
- **Missing silver tables:** no `master_ravelling` file gives no Ravelling rows. No pothole or cracking file gives
  rows with 0 (when that defect type is considered), as `ris-kpi run` does for the surveys of its `no_pothole` /
  `no_cracking` lists.

## Pothole and cracking: CONSIDER_POTHOLE / CONSIDER_CRACKING

Two `.env` switches, both `False` by default:

| | `True` | `False` (default) |
|---|---|---|
| Silver tables | read, status added | not read (`master_pothole`; `master_cracking_as_per_ca`, `master_cracking_10m`) |
| `intermediate_10m_data` | cracking columns and flags as in ris_kpi | no cracking columns; `final_flag` / `total_status` from roughness and rutting |
| `ris_view_data` | Pothole / Cracking rows (0 when the survey has no silver file) | no Pothole / Cracking rows |
| Total rows | include them | `total_defects_ca`, `affected_length_ca_m`, `affected_length_ca_km` leave them out |
| New CLOSED event on them | re-runs the survey | reported as `defect type not considered`, no re-run |

With a switch `False`, the Pothole / Cracking rows already in `ris_view_kpi` are not touched (only rows of the
rebuilt view are updated). With both `True` the result is exactly that of `ris_kpi_golden_survey_processed`; the
copied RIS code is the same in both cases, the switches only change what goes in and what is kept.

## DB update of ris_view_kpi

These are the rules of `db_push/push_to_db.py`:
- **Match:** a rebuilt row is the same DB row when all of these are equal, cast to the DB types, with empty =
  NULL: `survey_source_id, upc, upc_id, phase, cycle, defect_detected_on, survey_id, defect_type, defect_type_id,
  status, upc_length_km, upc_lane_length_km`.
- **Update:** a matched row gets `total_defects_ca`, `affected_length_ca_m`, `affected_length_ca_km` and
  `updated_at = now()`, only when one of them differs.
- **No DB row:** with `ALLOW_INSERT=False` (default) the row is not written, only listed in
  `ris_view_kpi_not_in_db.csv`. A status update should only change rows that are already there; a row that
  doesn't match usually means something else changed (e.g. `master_upc_project` lengths or `master_defect_type`
  ids). With `ALLOW_INSERT=True` it is inserted.
- **Stops the push:** a rebuilt row that matches several DB rows (duplicates already in the DB), or a value the DB
  rejects.
- **Dry run:** the DB is only read. **Live (`--dry-run false`):** one transaction, committed only when everything
  succeeds.

## Output

One folder per run: `<OUTPUT_DIR>/run_<latest>_vs_<previous>_<HHMMSS UTC>/`.

| File | Contents |
|---|---|
| `closed_events.csv` | every new CLOSED event: case, reference, collection, defect_id, upc / phase / cycle, where phase / cycle came from, result |
| `surveys.csv` | one row per survey: closed events (total and per collection), zone, silver folder, result (rebuilt / no silver folder / several zones / failed: ...), ris_view rows, DB rows matched / to update / not in DB |
| `ris_view_data.csv` | the rebuilt rows of every survey |
| `ris_view_kpi_update_changes.csv` | one line per changed cell: DB id, match columns, column, db_value, new_value |
| `ris_view_kpi_not_in_db.csv` | rebuilt rows with no DB row |
| `surveys/Zone=/Phase=/Cycle=/UPC=/` | per survey: the 5 silver status tables, `intermediate_10m_data`, `ris_view_data` |
| `run.log` | the run's log (also in `logs/` locally) |

## Setup (EC2)

```bash
cd ~
git clone <repo-url> wfm_kpi_status_updation
cd ~/wfm_kpi_status_updation
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
cp .env.example .env && nano .env        # DB_ values here only (never committed)
```

S3 access comes from the EC2 instance role:
- `s3:ListBucket` + `s3:GetObject` on `DHMS/DIC/PROD/` and `DHMS/NSV/Silver/`;
- `s3:PutObject` + `s3:GetObject` on `OUTPUT_DIR`.

## Run

```bash
.venv/bin/python run.py                     # newest pull vs the previous one; DB dry run (read only)
.venv/bin/python run.py --dry-run false     # ... and UPDATE ris_view_kpi
.venv/bin/python run.py --no-db             # detect + rebuild + reports, no DB connection
.venv/bin/python run.py --latest-date 2026-12-18 --previous-date 2026-12-17   # these two pulls
.venv/bin/python -m pytest -q tests         # tests (no AWS; the DB tests need `pip install pgserver`)
```

Exit codes:
- `0`: done, including when nothing changed or the pulls were already pushed;
- `1`: a survey, the DB push or the run failed (see the log).

Cron, daily at 09:00 IST (03:30 UTC; EC2 runs on UTC), after the day's pull has landed:

```
30 3 * * * cd /root/wfm_kpi_status_updation && .venv/bin/python run.py --dry-run false >> logs/cron.out 2>&1
```

## Notes

- **A day without a pull is covered:** every run compares the newest pull with the previous available one, so its
  closes are picked up by the next run.
- **A failed or skipped run is not:** if the pulls of 12, 13 and 14 Dec exist and the run of 13 failed, the run of
  14 compares 14 with 13, so the closes between 12 and 13 are missed. Re-run that pair:
  `--latest-date 2026-12-13 --previous-date 2026-12-12`.
- **Re-runs are safe:** a survey is always rebuilt from scratch, and rows already equal are never touched.
- **Cron schedule:** the time above is a placeholder; set it after the daily pull is known to have landed. Whether
  cron runs live or as a dry run is still to be decided.
