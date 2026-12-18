"""The RIS modules in wfm_status/ris are copies of ris_kpi_golden_survey_processed/src/ris_kpi: only the import lines
of IMPORT_CHANGES may differ. RIS_KPI_SRC = the source folder (default: the sibling repository)."""
import os
from pathlib import Path

import pytest

from wfm_status.ris import COPIES, IMPORT_CHANGES

HERE = Path(__file__).resolve().parents[1] / "wfm_status" / "ris"
SOURCE = Path(os.getenv("RIS_KPI_SRC") or HERE.parents[2] / "ris_kpi_golden_survey_processed" / "src" / "ris_kpi")


@pytest.mark.skipif(not SOURCE.is_dir(), reason=f"source repository not found: {SOURCE}")
@pytest.mark.parametrize("copy, source", sorted(COPIES.items()))
def test_copy_matches_source(copy, source):
    text = (SOURCE / source).read_text(encoding="utf-8")
    for old, new in IMPORT_CHANGES:
        text = text.replace(old, new)
    assert (HERE / copy).read_text(encoding="utf-8") == text, (
        f"wfm_status/ris/{copy} differs from {SOURCE / source}: copy it again (see wfm_status/ris/__init__.py)")
