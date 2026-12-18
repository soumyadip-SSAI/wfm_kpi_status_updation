"""SURVEY / num of ris_kpi/ris_view/loaders.py (ris_kpi_golden_survey_processed): the survey key every RIS table is
joined / grouped on, and the number parser. Copied as they are (the loaders themselves are not needed here)."""
import pandas as pd

# One survey; every table is joined / grouped within it (date column 'detected_on' in memory)
SURVEY = ["upc", "zone", "phase", "cycle", "source_system", "detected_on"]


def num(series):
    """Numbers as float64 (NaN for empty / invalid), whatever the source dtype (text / string / object)."""
    return pd.to_numeric(series, errors="coerce").astype("float64")
