"""Normalize annual energy flows in raw OPEN-PROM postprom exports."""

import numpy as np
import pandas as pd

from ..exceptions import DataValidationError
from ..io import year_columns
from ..prepare import _prepare_scenario_files

_EJ_PER_UNIT = {"Mtoe": 0.041868, "TWh": 0.0036, "PJ": 0.001, "EJ": 1.0}
_ANNUAL_ENERGY_VARIABLE = (
    r"^(?:Primary Energy|Secondary Energy|Final Energy)(?:\||$| w/o bunkers)"
)


# postprom reports transport delivered by each technology as Capacity,
# in billions of service-km for these modes (not numbers of vehicles).
_TRANSPORT_SERVICE = {
    "Goods Transport - Rail": (
        "GT",
        "GTKM",
        "ton kilometer/yr",
        {
            "Pure Electirc Engine": "Electricity",
            "Internal Combustion Engine fueled by Diesel Oil": "Diesel",
            "Fuel Cells: Hydrogen": "Hydrogen",
        },
    ),
    "Passenger Transport - Rail": (
        "PT",
        "GPKM",
        "person kilometer/yr",
        {
            "Pure Electirc Engine": "Electricity",
            "Internal Combustion Engine fueled by Diesel Oil": "Diesel",
        },
    ),
    "Passenger Transport - Busses": (
        "PB",
        "billion pKm/yr",
        "person kilometer/yr",
        {
            "Pure Electirc Engine": "Electricity",
            "Internal Combustion Engine fueled by Diesel Oil": "Diesel",
            "Internal Combustion Engine fueled by Gasoline": "Gasoline",
            "Internal Combustion Engine fueled by Natural Gas": "Natural Gas",
            "Internal Combustion Engine fueled by Liquified Petroleum Gas": "Liquefied Petroleum Gas",
            "Fuel Cells: Hydrogen": "Hydrogen",
        },
    ),
    "Goods Transport - Trucks": (
        "GU",
        "GTKM",
        "ton kilometer/yr",
        {
            "Pure Electirc Engine": "Electricity",
            "Internal Combustion Engine fueled by Diesel Oil": "Diesel",
            "conventional Hybrid engine - diesel": "Diesel Hybrid",
            "Internal Combustion Engine fueled by Gasoline": "Gasoline",
            "Internal Combustion Engine fueled by Natural Gas": "Natural Gas",
            "Internal Combustion Engine fueled by Liquified Petroleum Gas": "Liquefied Petroleum Gas",
            "Fuel Cells: Hydrogen": "Hydrogen",
        },
    ),
}
# Powertrains with a passenger-car inventory binding. Keep source-name
# validation here, so inventory builders consume only explicitly mapped inputs.
_PASSENGER_CAR_STOCK_TECHNOLOGIES = {
    "Conventional Hybrid Diesel",
    "Conventional Hybrid Gasoline",
    "EVs",
    "Fuel Cells - Hydrogen",
    "ICE Diesel",
    "ICE Gasoline",
    "ICE LPG",
    "ICE Natural Gas",
    "Plug-in Hybrid Diesel",
    "Plug-in Hybrid Gasoline",
}

_SERVICE_KEY = ["Model", "Scenario", "Region"]
_TRANSPORT_REPORTING_TOL = 0.001  # In billions of service-km, for rounded source rows.


def _append_open_prom_rows(frame, rows):
    if not rows:
        return frame
    derived = pd.concat(rows, ignore_index=True)
    identity = _SERVICE_KEY + ["Variable"]
    existing = pd.MultiIndex.from_frame(frame[identity])
    if pd.MultiIndex.from_frame(derived[identity]).isin(existing).any():
        raise DataValidationError(
            "OPEN-PROM input already contains a derived variable."
        )
    return pd.concat([frame, derived], ignore_index=True)


def _transport_service_rows(frame):
    """Convert technology service to absolute annual km and verify reported totals."""
    years = year_columns(frame)
    derived = []
    audit = {}
    for mode, (
        code,
        input_unit,
        output_unit,
        technologies,
    ) in _TRANSPORT_SERVICE.items():
        prefix = f"Capacity|{mode}|"
        components = frame.loc[
            frame["Variable"].str.startswith(prefix, na=False)
        ].copy()
        if components.empty:
            continue
        if not components["Unit"].eq(input_unit).all():
            raise DataValidationError(
                f"Expected {input_unit} on OPEN-PROM {mode} capacity rows."
            )
        values = components[years].apply(pd.to_numeric, errors="coerce")
        if not np.isfinite(values.to_numpy()).all() or values.lt(0).any().any():
            raise DataValidationError(f"Invalid OPEN-PROM {mode} technology activity.")
        source_labels = components["Variable"].str.removeprefix(prefix)
        target_labels = source_labels.map(technologies)
        unknown_positive = target_labels.isna() & values.gt(0).any(axis=1)
        if unknown_positive.any():
            unknown = ", ".join(sorted(source_labels.loc[unknown_positive].unique()))
            raise DataValidationError(
                f"Unmapped nonzero OPEN-PROM {mode} activity: {unknown}."
            )

        kept = components.loc[target_labels.notna()].copy()
        kept[years] = values.loc[kept.index].astype(float)
        sums = values.groupby([components[column] for column in _SERVICE_KEY]).sum()
        maximum_difference = {}
        for reference in (f"Activity|{code}", f"Capacity|{mode}"):
            total = frame.loc[frame["Variable"].eq(reference)]
            if total.empty:
                continue
            if not total["Unit"].eq(input_unit).all():
                raise DataValidationError(
                    f"Expected {input_unit} on OPEN-PROM {reference}."
                )
            reported = total.set_index(_SERVICE_KEY)[years].apply(
                pd.to_numeric, errors="coerce"
            )
            left, right = sums.align(reported, join="outer", axis=0)
            comparable = np.isclose(
                left.to_numpy(), right.to_numpy(), atol=_TRANSPORT_REPORTING_TOL, rtol=0
            )
            if not comparable.all():
                row, column = np.argwhere(~comparable)[0]
                raise DataValidationError(
                    f"OPEN-PROM {mode} technology service does not sum to {reference} "
                    f"for {left.index[row][-1]} in {years[column]}."
                )
            maximum_difference[reference] = float((left - right).abs().max().max())

        output_prefix = f"Energy Service|Transportation|{mode}|"
        kept["Variable"] = output_prefix + target_labels.loc[kept.index]
        kept["Unit"] = output_unit
        kept[years] = kept[years] * 1e9
        derived.append(kept)
        audit[mode] = {
            "source_unit": input_unit,
            "output_unit": output_unit,
            "factor": 1e9,
            "rows": len(kept),
            "technology_labels": {
                prefix + source: output_prefix + target
                for source, target in technologies.items()
                if source in set(source_labels)
            },
            "max_total_difference_in_source_units": maximum_difference,
        }

    return _append_open_prom_rows(frame, derived), audit


def _car_turnover_rows(frame):
    """Publish observed stocks and new registrations without estimating mileage."""
    years = year_columns(frame)
    derived = []
    audit = {}
    for role, source_prefix, output_prefix, unit in [
        (
            "stock",
            "Capacity|Passenger Cars|",
            "Cap|Transportation|Passenger Cars|",
            "vehicle",
        ),
        (
            "registrations",
            "Capacity Additions|Passenger Cars|",
            "Sales|Transportation|Passenger Cars|",
            "vehicle/yr",
        ),
    ]:
        rows = frame.loc[
            frame["Variable"].str.startswith(source_prefix, na=False)
        ].copy()
        if rows.empty:
            continue
        if not rows["Unit"].eq("million vehicles").all():
            raise DataValidationError(
                f"Expected million vehicles on OPEN-PROM car {role} rows."
            )
        values = rows[years].apply(pd.to_numeric, errors="coerce")
        if not np.isfinite(values.to_numpy()).all() or values.lt(0).any().any():
            raise DataValidationError(f"Invalid OPEN-PROM car {role}.")
        source_labels = rows["Variable"].str.removeprefix(source_prefix)
        if role == "stock":
            unknown = ~source_labels.isin(
                _PASSENGER_CAR_STOCK_TECHNOLOGIES
            ) & values.gt(0).any(axis=1)
            if unknown.any():
                unmapped = ", ".join(sorted(source_labels[unknown].unique()))
                raise DataValidationError(
                    f"Unmapped positive passenger car stocks: {unmapped}."
                )
        reported_activity = values.gt(0).any(axis=0)
        first_positive = next(iter(reported_activity[reported_activity].index), None)
        rows["Variable"] = output_prefix + rows["Variable"].str.removeprefix(
            source_prefix
        )
        rows["Unit"] = unit
        rows[years] = values * 1e6
        derived.append(rows)
        audit[role] = {
            "source_prefix": source_prefix,
            "output_prefix": output_prefix,
            "source_unit": "million vehicles",
            "output_unit": unit,
            "factor": 1e6,
            "rows": len(rows),
            "first_positive_report_year": (
                int(first_positive) if first_positive else None
            ),
            "all_zero_report_years": [
                int(year) for year in reported_activity.index[~reported_activity]
            ],
        }
    return _append_open_prom_rows(frame, derived), audit


def normalize_open_prom_energy_units(data):
    """Convert annual energy rows to EJ/yr and return the conversion details."""
    frame = data.copy()
    units = frame["Unit"].astype("string").str.strip()
    annual_energy = (
        frame["Variable"].astype("string").str.match(_ANNUAL_ENERGY_VARIABLE, na=False)
    )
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
            values = (
                frame.loc[rows, years].apply(pd.to_numeric, errors="raise").mul(factor)
            )
        except (TypeError, ValueError) as exc:
            raise DataValidationError(
                f"Invalid OPEN-PROM annual energy value in {unit}: {exc}"
            ) from exc
        for year in years:
            frame[year] = frame[year].mask(rows, values[year])
        for label, count in units.loc[rows].value_counts().items():
            conversions[str(label)] = {
                "factor_to_ej_per_year": factor,
                "rows": int(count),
            }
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
    frame, services = _transport_service_rows(frame)
    if services:
        details["transport_service"] = services
    frame, turnover = _car_turnover_rows(frame)
    if turnover:
        details["car_turnover"] = turnover
    return frame, details


def prepare_open_prom(inputs, output_dir, **options):
    """Prepare raw OPEN-PROM exports for premise."""
    return _prepare_scenario_files(
        inputs, output_dir, transform=_prepare_open_prom_frame, **options
    )
