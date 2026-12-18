"""RIS view calculation, copied from ris_kpi_golden_survey_processed (src/ris_kpi, commit adf53f3): the code that
wrote the ris_view_kpi rows this job updates. Only the imports are changed (IMPORT_CHANGES), so the counts / lengths /
ids come out exactly as in that repository. tests/test_ris_copy.py fails while a copy differs from its source
(RIS_KPI_SRC: the source folder, default ../ris_kpi_golden_survey_processed/src/ris_kpi).

When that code changes, copy the file again and apply IMPORT_CHANGES.

    copy here              source (src/ris_kpi/...)
    keys.py                common/keys.py
    status.py              ris_view/status.py
    intermediate_10m.py    ris_view/intermediate_10m.py
    view_table.py          ris_view/view_table.py
    project_master.py      ris_view/project_master.py
    db_ids.py              common/db_ids.py
    view_db_ids.py         ris_view/db_ids.py
    id_rules.py            common/id_rules.py
    frames.py              SURVEY / num of ris_view/loaders.py (not compared)
"""

COPIES = {
    "keys.py": "common/keys.py",
    "status.py": "ris_view/status.py",
    "intermediate_10m.py": "ris_view/intermediate_10m.py",
    "view_table.py": "ris_view/view_table.py",
    "project_master.py": "ris_view/project_master.py",
    "db_ids.py": "common/db_ids.py",
    "view_db_ids.py": "ris_view/db_ids.py",
    "id_rules.py": "common/id_rules.py",
}

# (source line, copy line): the only differences allowed
IMPORT_CHANGES = [
    ("from ris_kpi.ris_view.loaders import SURVEY, num", "from wfm_status.ris.frames import SURVEY, num"),
    ("from ris_kpi.common.keys import", "from wfm_status.ris.keys import"),
    ("from ris_kpi.common.db_ids import", "from wfm_status.ris.db_ids import"),
    ("from ris_kpi.common import id_rules", "from wfm_status.ris import id_rules"),
    ("from ris_kpi import config", "from wfm_status import config"),
]
