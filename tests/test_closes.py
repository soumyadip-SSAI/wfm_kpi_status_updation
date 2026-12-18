import pandas as pd
import pytest

from wfm_status import closes, config

EV = ["id", "defect_case_id", "from_status", "to_status", "action_at", "is_deleted"]


def events(rows):
    return pd.DataFrame(rows, columns=EV)


def test_new_closed_events_only_new_ids_closed_not_deleted():
    previous = events([["e1", "c1", None, "CLOSED", "t", "False"], ["e2", "c2", None, "DEFECT_ASSIGNED", "t", "False"]])
    latest = events([
        ["e1", "c1", None, "CLOSED", "t", "False"],                 # old row: not new
        ["e2", "c2", None, "DEFECT_ASSIGNED", "t", "False"],
        ["e3", "c3", "DEFECT_ASSIGNED", "CLOSED", "t", "False"],    # new, closed
        ["e4", "c4", "DEFECT_ASSIGNED", " closed ", "t", "False"],  # new, closed (trimmed, any case)
        ["e5", "c5", "DEFECT_ASSIGNED", "CLOSED", "t", "True"],     # new but deleted
        ["e6", "c6", None, "DEFECT_ASSIGNED", "t", "False"],        # new, not closed
    ])
    out = closes.new_closed_events(latest, previous)
    assert out["event_id"].tolist() == ["e3", "e4"]
    assert "is_deleted" not in out.columns


def _sample():
    closed = pd.DataFrame({"event_id": ["e1", "e2", "e3", "e4", "e5", "e6", "e7"],
                           "defect_case_id": ["c1", "c2", "c3", "c4", "c5", "c6", "c-missing"],
                           "to_status": "CLOSED"})
    cases = pd.DataFrame({"id": ["c1", "c2", "c3", "c4", "c5", "c6"],
                          "defect_reference_id": ["r1", "r2", "r3", "r4", "r-missing", "r6"],
                          "upc": "N/01002/01001/GJ", "current_status": "CLOSED"})
    refs = pd.DataFrame({
        "id": ["r1", "r2", "r3", "r4", "r6"],
        "defect_collection": ["pothole_child_ca", "roughness_parent", "cracking_child_ca", "point_dl",
                              "rutting_parent"],
        "defect_id": ["N_01002_01001_GJ_P1_C2_master_pothole_000001",   # _P1_C2_
                      "N_01002_01001_GJ_P1C2_LHS_2000_3000",              # _P1C2_
                      "N_01001_06001_GJ_master_cracking_as_per_ca_000001",  # none: metadata only
                      "b6af8c18-121b-5f65-9e32-ec308b92677c",
                      "N_04001_17001_CG_P2C1_LHS_1000_2000"],
        "upc": ["N/01002/01001/GJ", "N/01002/01001/GJ", "N/01001/06001/GJ", "N/01002/01001/GJ", "N_04001_17001_CG"],
        "metadata": ["{'base': 'pothole', 'cycle': 2, 'phase': '1'}", None,
                     "{'base': 'cracking', 'cycle': 1, 'phase': '1', 'record_id': 'x'}", None,
                     '{"phase": "2", "cycle": 1}'],
    })
    return closed, cases, refs


@pytest.fixture
def consider_both(monkeypatch):
    monkeypatch.setattr(config, "CONSIDER_POTHOLE", True)
    monkeypatch.setattr(config, "CONSIDER_CRACKING", True)


def test_trace_and_surveys(consider_both):
    traced = closes.trace(*_sample()).set_index("event_id")
    assert traced.loc["e1", ["upc", "phase", "cycle", "phase_cycle_from", "result"]].tolist() == \
        ["N/01002/01001/GJ", "1", "2", "metadata", "ok"]
    assert traced.loc["e2", ["phase", "cycle", "phase_cycle_from", "result"]].tolist() == ["1", "2", "defect_id", "ok"]
    assert traced.loc["e3", ["upc", "phase", "cycle", "result"]].tolist() == ["N/01001/06001/GJ", "1", "1", "ok"]
    assert traced.loc["e4", "result"] == "not a RIS collection"
    assert traced.loc["e5", "result"] == "no reference"
    assert traced.loc["e6", ["upc", "phase", "cycle", "result"]].tolist() == ["N/04001/17001/CG", "2", "1", "ok"]
    assert traced.loc["e7", "result"] == "no case"

    surveys = closes.surveys_of(traced.reset_index())
    assert surveys[["upc", "phase", "cycle", "closed_events"]].values.tolist() == [
        ["N/01001/06001/GJ", "1", "1", 1], ["N/01002/01001/GJ", "1", "2", 2], ["N/04001/17001/CG", "2", "1", 1]]
    assert surveys.loc[1, "closed_pothole_child_ca"] == 1 and surveys.loc[1, "closed_roughness_parent"] == 1


def test_metadata_wins_when_defect_id_disagrees():
    phase, cycle, source = closes.phase_cycle(pd.Series(["{'cycle': 3, 'phase': '1'}"]),
                                              pd.Series(["N_01002_01001_GJ_P1_C2_x"]))
    assert (phase[0], cycle[0], source[0]) == ("1", "3", "metadata")


@pytest.mark.parametrize("pothole, cracking", [(False, False), (True, False), (False, True)])
def test_closes_of_switched_off_defects_do_not_rerun(monkeypatch, pothole, cracking):
    monkeypatch.setattr(config, "CONSIDER_POTHOLE", pothole)
    monkeypatch.setattr(config, "CONSIDER_CRACKING", cracking)
    traced = closes.trace(*_sample()).set_index("event_id")
    off = closes.NOT_CONSIDERED
    assert traced.loc["e1", "result"] == ("ok" if pothole else off)      # pothole_child_ca
    assert traced.loc["e3", "result"] == ("ok" if cracking else off)     # cracking_child_ca
    assert traced.loc["e2", "result"] == "ok" and traced.loc["e4", "result"] == "not a RIS collection"
    surveys = closes.surveys_of(traced.reset_index())
    expected = {("N/01002/01001/GJ", "1", "2"), ("N/04001/17001/CG", "2", "1")} | (
        {("N/01001/06001/GJ", "1", "1")} if cracking else set())
    assert set(map(tuple, surveys[["upc", "phase", "cycle"]].values.tolist())) == expected
    assert ("closed_pothole_child_ca" in surveys.columns) == pothole
