from datetime import date

import pytest

from conftest import write_table
from wfm_status import pulls


def day(root, y, m, d):
    return root / f"year={y}" / f"month={m:02d}" / f"day={d:02d}"


def test_previous_is_the_previous_available_pull(local_config):
    root = local_config["DIC_ROOT"]
    for d in (30,):
        write_table(day(root, 2026, 11, d), "dlm_status_event", [{"id": "a"}])
    write_table(day(root, 2026, 12, 5), "dlm_status_event", [{"id": "a"}, {"id": "b"}])
    write_table(day(root, 2026, 12, 6), "udm_defect_reference", [{"id": "x"}])        # no events: skipped
    latest, previous = pulls.pick_days(root)
    assert (latest.day, previous.day) == (date(2026, 12, 5), date(2026, 11, 30))


def test_part_files_and_given_days(local_config):
    root = local_config["DIC_ROOT"]
    write_table(day(root, 2026, 12, 12), "dlm_status_event", [{"id": "a"}])
    write_table(day(root, 2026, 12, 14) / "dlm_status_event", "part-0", [{"id": "a"}])
    write_table(day(root, 2026, 12, 14) / "dlm_status_event", "part-1", [{"id": "b"}])
    write_table(day(root, 2026, 12, 18), "dlm_status_event", [{"id": "c"}])
    latest, previous = pulls.pick_days(root, date(2026, 12, 14))
    assert (latest.day, previous.day) == (date(2026, 12, 14), date(2026, 12, 12))
    assert sorted(latest.table("dlm_status_event")["id"]) == ["a", "b"]
    with pytest.raises(ValueError):
        pulls.pick_days(root, date(2026, 12, 12), date(2026, 12, 14))


def test_only_wanted_columns_are_read(local_config):
    folder = day(local_config["DIC_ROOT"], 2026, 12, 18)
    write_table(folder, "dlm_status_event", [{"id": "a", "to_status": "CLOSED", "comment": "big"}])
    df = pulls.read_file(folder / "dlm_status_event.csv", ["id", "to_status", "not_there"])
    assert list(df.columns) == ["id", "to_status"]
