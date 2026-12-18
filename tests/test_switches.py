"""CONSIDER_POTHOLE / CONSIDER_CRACKING: which silver / status tables are used."""
import pandas as pd
import pytest

from wfm_status import config, silver


@pytest.mark.parametrize("pothole, cracking", [(False, False), (True, True), (True, False), (False, True)])
def test_status_tables_and_silver_reads(tmp_path, monkeypatch, pothole, cracking):
    monkeypatch.setattr(config, "CONSIDER_POTHOLE", pothole)
    monkeypatch.setattr(config, "CONSIDER_CRACKING", cracking)
    crack = [config.CRACKING_TABLES["ca"], config.CRACKING_TABLES["child_10m"]]
    status = config.status_tables()
    assert (config.POTHOLE_TABLE in status) == pothole
    assert (config.CRACKING_TABLES["ca"] in status) == cracking
    assert config.ROUGHNESS_TABLES["parent"] in status and config.RAVELLING_TABLE in status

    # a survey folder with every table except pothole / cracking: reads fine; with a switch on they are 0-row tables
    files = []
    for name in silver.TABLES:
        if name == config.POTHOLE_TABLE or name in crack:
            continue
        path = tmp_path / f"{name}.csv"
        pd.DataFrame({"id": ["1"], "upc": ["N_01001_01001_GJ"]}).to_csv(path, index=False)
        files.append(path)
    tables, missing = silver.load_survey(files)
    assert (config.POTHOLE_TABLE in tables) == pothole and (config.POTHOLE_TABLE in missing) == pothole
    for name in crack:
        assert (name in tables) == cracking and (name in missing) == cracking
        if cracking:
            assert tables[name].empty
    assert tables[config.ROUGHNESS_TABLES["parent"]]["upc"].tolist() == ["N/01001/01001/GJ"]
