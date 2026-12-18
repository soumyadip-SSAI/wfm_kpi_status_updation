import sys
from pathlib import Path

import pandas as pd
import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from wfm_status import config  # noqa: E402


@pytest.fixture
def local_config(tmp_path, monkeypatch):
    """Every location in tmp_path (no S3, no .env values)."""
    paths = {"DIC_ROOT": tmp_path / "dic", "SILVER_ROOT": tmp_path / "silver", "OUTPUT_DIR": tmp_path / "out",
             "LOG_DIR": tmp_path / "logs"}
    for name, path in paths.items():
        path.mkdir(parents=True, exist_ok=True)
        monkeypatch.setattr(config, name, path)
    monkeypatch.setattr(config, "SILVER_SUBFOLDER", "dlm_kpi_new")
    monkeypatch.setattr(config, "ALLOW_INSERT", False)
    return paths


def write_table(folder, name, rows, columns=None):
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    df = pd.DataFrame(rows, columns=columns)
    df.to_csv(folder / f"{name}.csv", index=False)
    return df
