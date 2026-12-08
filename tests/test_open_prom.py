import json

import pandas as pd
import pytest

from iam_preprocessor.adapters.open_prom import normalize_open_prom_energy_units
from iam_preprocessor.exceptions import DataValidationError
from iam_preprocessor.io import read_frame
from iam_preprocessor.prepare import prepare_scenarios


def test_open_prom_normalizes_annual_energy_only():
    cases = [
        ("Primary Energy|Gas", "Mtoe", "EJ/yr", 0.041868),
        ("Final Energy|Residential|Electricity", "Mtoe/yr", "EJ/yr", 0.041868),
        ("Secondary Energy|Electricity|Solar", "TWh", "EJ/yr", 0.0036),
        ("Secondary Energy|Heat", "TWh/yr", "EJ/yr", 0.0036),
        ("Other annual energy flow", "PJ/yr", "EJ/yr", 0.001),
        ("Final Energy w/o bunkers", "PJ", "EJ/yr", 0.001),
        ("Final Energy|Industry", "EJ", "EJ/yr", 1),
        ("Final Energy|Other", "EJ/yr", "EJ/yr", 1),
        ("Capacity|Electricity|Storage", "TWh", "TWh", 1),
        ("Capacity|Electricity", "GW", "GW", 1),
        ("Emissions|CO2", "Mt CO2/yr", "Mt CO2/yr", 1),
    ]
    frame = pd.DataFrame(
        [(variable, unit, 3, None) for variable, unit, _, _ in cases],
        columns=["Variable", "Unit", "2030", "2050"],
    )
    original = frame.copy()
    result, details = normalize_open_prom_energy_units(frame)

    assert result["2030"].tolist() == pytest.approx([3 * factor for _, _, _, factor in cases])
    assert result["Unit"].tolist() == [expected_unit for _, _, expected_unit, _ in cases]
    assert result["2050"].isna().all()
    assert details["annual_energy_unit_conversions"]["TWh"] == {
        "factor_to_ej_per_year": 0.0036,
        "rows": 1,
    }
    assert "EJ/yr" not in details["annual_energy_unit_conversions"]
    pd.testing.assert_frame_equal(frame, original)
    second_pass, details = normalize_open_prom_energy_units(result)
    pd.testing.assert_frame_equal(second_pass, result)
    assert details["annual_energy_unit_conversions"] == {}


def test_open_prom_prepare_converts_mif_and_records_conversion(tmp_path):
    source = tmp_path / "open-prom_reference.mif"
    source.write_text(
        "Model;Scenario;Region;Variable;Unit;2020;2050\n"
        "OPEN-PROM;reference;World;Final Energy|Gas;Mtoe;10;20\n"
        "OPEN-PROM;reference;World;Secondary Energy|Electricity;TWh;10;20\n",
        encoding="utf-8",
    )
    output = tmp_path / "out"
    (report,) = prepare_scenarios([source], output, adapter="open-prom")
    data = read_frame(report.output_path)
    assert data["Unit"].tolist() == ["EJ/yr", "EJ/yr"]
    assert data["2050"].tolist() == pytest.approx([0.83736, 0.072])
    payload = json.loads((output / "open-prom_reference_report.json").read_text())
    assert payload["assumptions"]["annual_energy_unit_conversions"]["Mtoe"]["rows"] == 1

    (generic,) = prepare_scenarios([source], tmp_path / "generic")
    assert read_frame(generic.output_path)["Unit"].tolist() == ["Mtoe", "TWh"]


def test_open_prom_rejects_non_numeric_annual_energy():
    frame = pd.DataFrame([{"Variable": "Final Energy|Gas", "Unit": "Mtoe", "2050": "not a number"}])
    with pytest.raises(DataValidationError, match="Invalid OPEN-PROM annual energy value"):
        normalize_open_prom_energy_units(frame)


def test_open_prom_prepare_drops_eu_total_but_preserves_cdr(tmp_path):
    source = tmp_path / "open-prom_reference.mif"
    source.write_text(
        "Model;Scenario;Region;Variable;Unit;2020;2050\n"
        "OPEN-PROM;reference;DEU;Secondary Energy|Electricity;TWh;10;20\n"
        "OPEN-PROM;reference;EU;Secondary Energy|Electricity;TWh;100;200\n"
        "OPEN-PROM;reference;World;Secondary Energy|Electricity;TWh;1000;2000\n"
        "OPEN-PROM;reference;DEU;Carbon Removal|Enhanced Weathering;Mt CO2/yr;1;2\n",
        encoding="utf-8",
    )

    (report,) = prepare_scenarios([source], tmp_path / "out", adapter="open-prom")
    data = read_frame(report.output_path)
    assert data["Region"].tolist() == ["DEU", "World", "DEU"]
    assert data["Unit"].tolist() == ["EJ/yr", "EJ/yr", "Mt CO2/yr"]
    assert data["2050"].tolist() == pytest.approx([0.072, 7.2, 2])
    assert report.assumptions["excluded_region_aggregates"] == {"EU": 1}
    assert report.assumptions["annual_energy_unit_conversions"]["TWh"]["rows"] == 2


def test_open_prom_prepare_rejects_eu_only(tmp_path):
    source = tmp_path / "open-prom_eu_only.mif"
    source.write_text(
        "Model;Scenario;Region;Variable;Unit;2020;2050\n"
        "OPEN-PROM;reference;EU;Secondary Energy|Electricity;TWh;100;200\n",
        encoding="utf-8",
    )

    with pytest.raises(DataValidationError, match="only the EU reporting aggregate"):
        prepare_scenarios([source], tmp_path / "out", adapter="open-prom")
