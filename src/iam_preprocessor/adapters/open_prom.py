"""Normalize annual energy flows in raw OPEN-PROM postprom exports."""

import pandas as pd

from ..exceptions import DataValidationError
from ..io import year_columns
from ..prepare import _prepare_scenario_files

_EJ_PER_UNIT = {"Mtoe": 0.041868, "TWh": 0.0036, "PJ": 0.001, "EJ": 1.0}
_ANNUAL_ENERGY_VARIABLE = r"^(?:Primary Energy|Secondary Energy|Final Energy)(?:\||$| w/o bunkers)"


def normalize_open_prom_energy_units(data):
    """Convert annual energy rows to EJ/yr and return the conversion details."""
    frame = data.copy()
    units = frame["Unit"].astype("string").str.strip()
    annual_energy = frame["Variable"].astype("string").str.match(_ANNUAL_ENERGY_VARIABLE, na=False)
    conversions = {}
    years = year_columns(frame)

    for unit, factor in _EJ_PER_UNIT.items():
        # An explicit /yr is sufficient. Bare units need an annual flow variable
        # so that, for example, energy storage capacity in TWh is not converted.
        bare_rows = units.eq(unit) & annual_energy
        rows = bare_rows if unit == "EJ" else bare_rows | units.eq(f"{unit}/yr")
        rows = rows.fillna(False)
        if not rows.any():
            continue
        try:
            values = frame.loc[rows, years].apply(pd.to_numeric, errors="raise").mul(factor)
        except (TypeError, ValueError) as exc:
            raise DataValidationError(
                f"Invalid OPEN-PROM annual energy value in {unit}: {exc}"
            ) from exc
        for year in years:
            frame[year] = frame[year].mask(rows, values[year])
        for label, count in units.loc[rows].value_counts().items():
            conversions[str(label)] = {"factor_to_ej_per_year": factor, "rows": int(count)}
        frame.loc[rows, "Unit"] = "EJ/yr"

    return frame, {"annual_energy_unit_conversions": conversions}


def _prepare_open_prom_frame(data):
    """Drop the overlapping EU reporting total and normalize annual energy."""
    is_eu_aggregate = data["Region"].eq("EU")
    if is_eu_aggregate.all():
        raise DataValidationError(
            "OPEN-PROM input contains only the EU reporting aggregate. "
            "Export the underlying country and regional series for premise."
        )
    frame, details = normalize_open_prom_energy_units(data.loc[~is_eu_aggregate])
    if is_eu_aggregate.any():
        details["excluded_region_aggregates"] = {"EU": int(is_eu_aggregate.sum())}
    return frame, details


def prepare_open_prom(inputs, output_dir, **options):
    """Prepare raw OPEN-PROM exports for premise."""
    return _prepare_scenario_files(
        inputs, output_dir, transform=_prepare_open_prom_frame, **options
    )
