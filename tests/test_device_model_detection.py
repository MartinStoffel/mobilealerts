"""Tests for device model detection with real-world measurement data."""

import pytest

from custom_components.mobile_alerts.device import (
    DEVICE_MODELS,
    MODEL_SENSOR_TYPES,
    find_all_matching_models,
    find_models_for_device,
    find_models_for_sensor_type,
)


def find_model_by_id(
    result: list[tuple[str, dict]], expected_model_id: str
) -> tuple[str, dict]:
    """Helper to find a specific model in results.

    Args:
        result: List of (model_id, model_info) tuples from find_all_matching_models
        expected_model_id: The model ID to search for

    Returns:
        The (model_id, model_info) tuple for the expected model

    Raises:
        AssertionError: If expected model is not found
    """
    model = next((m for m in result if m[0] == expected_model_id), None)
    assert model is not None, (
        f"Expected model {expected_model_id} not found. "
        f"Found models: {[m[0] for m in result]}"
    )
    return model


class TestDeviceModelDetection:
    """Test device model detection from measurement data."""

    def test_ma10100_thermometer(self):
        """Test detection of MA10100 - Wireless Thermometer."""
        expected_model_id = "MA10100"
        measurement = {
            "t1": 22.5,
            "ts": 1704067200,
            "idx": "0E7EA4A71203",
            "c": 0,
            "lb": False,
        }
        result = find_all_matching_models(measurement)
        assert len(result) > 0, "Should find at least one matching model"
        # Could match MA10100, MA10120 (both have only t1)
        model_ids = [model_id for model_id, _ in result]
        assert expected_model_id in model_ids or "MA10120" in model_ids
        _model_id, model_info = find_model_by_id(result, expected_model_id)
        assert model_info["measurement_keys"] == {"t1"}

    def test_ma10101_thermometer_with_cable(self):
        """Test detection of MA10101 - Thermometer with cable sensor."""
        expected_model_id = "MA10101"
        measurement = {
            "t1": 22.5,
            "t2": 18.3,
            "ts": 1704067200,
            "idx": "0E7EA4A71203",
            "c": 0,
            "lb": False,
        }
        result = find_all_matching_models(measurement)
        assert len(result) > 0
        # MA10101 and MA10870 both have {t1, t2} - ambiguous
        model_ids = [model_id for model_id, _ in result]
        assert "MA10101" in model_ids
        assert "MA10870" in model_ids
        _model_id, model_info = find_model_by_id(result, expected_model_id)
        assert model_info["measurement_keys"] == {"t1", "t2"}

    def test_ma10200_thermo_hygro(self):
        """Test detection of MA10200 - Thermo-Hygrometer."""
        expected_model_id = "MA10200"
        measurement = {
            "t1": 22.5,
            "h": 65.0,
            "ts": 1704067200,
            "idx": "09265A8A3503",
            "c": 0,
            "lb": False,
        }
        result = find_all_matching_models(measurement)
        assert len(result) > 0
        _model_id, model_info = find_model_by_id(result, expected_model_id)
        assert model_info["measurement_keys"] == {"t1", "h"}

    def test_ma10238_air_pressure_monitor(self):
        """Test detection of MA10238 - Air pressure monitor."""
        expected_model_id = "MA10238"
        measurement = {
            "t1": 22.5,
            "h": 65.0,
            "ap": 1013.25,
            "ts": 1704067200,
            "idx": "0E7EA4A71203",
            "c": 0,
            "lb": False,
        }
        result = find_all_matching_models(measurement)
        assert len(result) > 0
        _model_id, model_info = find_model_by_id(result, expected_model_id)
        assert model_info["measurement_keys"] == {"t1", "h", "ap"}

    def test_ma10230_room_climate_station_with_h_key(self):
        """Test detection of MA10230 - Room Climate Station with 'h' key.

        Real-world case where device sends t1 and h (not h1).
        Device has many additional keys (h3havg, h24havg, h7davg, h30davg)
        which are averages and should be ignored.

        Should match MA10230 (t1, h, averages), NOT MA10100 (t1 only).
        This tests the scoring system that prefers models with more matches.
        """
        measurement = {
            "idx": 239621,
            "ts": 1742682553,
            "c": 1742682558,
            "lb": True,
            "t1": 19.7,
            "h": 36.0,
            "h3havg": 36.0,
            "h24havg": 37.0,
            "h7davg": 35.0,
            "h30davg": 40.0,
        }
        result = find_all_matching_models(measurement)
        expected_model_id = "MA10230"
        measurement = {
            "t1": 22.5,
            "h": 65.0,
            "h3havg": 64.5,
            "h24havg": 63.8,
            "h7davg": 64.2,
            "h30davg": 64.0,
            "ts": 1704067200,
            "idx": "0E7EA4A71203",
            "c": 0,
            "lb": False,
        }
        result = find_all_matching_models(measurement)
        assert len(result) > 0
        _model_id, model_info = find_model_by_id(result, expected_model_id)
        assert model_info["measurement_keys"] == {
            "t1",
            "h",
            "h3havg",
            "h24havg",
            "h7davg",
            "h30davg",
        }

    def test_ma10300_thermo_hygro_with_cable(self):
        """Test detection of MA10300/MA10320 - Thermo-Hygrometer with cable.

        Note: MA10300 and MA10350 both have identical measurement keys {t1, t2, h}.
        The difference is that MA10300's t2 is cable temperature while MA10350's t2 is water level.
        When both match, the function returns both in a list.
        """
        measurement = {
            "t1": 22.5,
            "t2": 18.3,
            "h": 65.0,
            "ts": 1704067200,
            "idx": "0E7EA4A71203",
            "c": 0,
            "lb": False,
        }
        result = find_all_matching_models(measurement)
        assert len(result) >= 2, "Should find both MA10300 and MA10350"
        # Ambiguous - both MA10300 and MA10350 match
        model_ids = [model_id for model_id, _ in result]
        assert "MA10300" in model_ids
        assert "MA10350" in model_ids

    def test_ma10350_thermo_hygro_water(self):
        """Test detection of MA10350 - Thermo-Hygrometer with water detector."""
        expected_model_id = "MA10350"
        measurement = {
            "t1": 22.5,
            "h": 65.0,
            "t2": 1,  # Water detection flag
            "ts": 1704067200,
            "idx": "0E7EA4A71203",
            "c": 0,
            "lb": False,
        }
        result = find_all_matching_models(measurement)
        assert len(result) > 0
        _model_id, model_info = find_model_by_id(result, expected_model_id)
        assert model_info["measurement_keys"] == {"t1", "t2", "h"}

    def test_ma10700_pool_kit(self):
        """MA10700: thermo-hygro sensor plus floating pool sensor (t2).

        Same keys as MA10300 and MA10350 (cloud API, sensor type 06), so the
        user chooses the model.
        """
        measurement = {"t1": 24.1, "h": 61.0, "t2": 26.5, "ts": 1704067200}

        model_ids = [model_id for model_id, _ in find_all_matching_models(measurement)]

        assert sorted(model_ids) == ["MA10300", "MA10350", "MA10700"]

    def test_ma10450_temperature_station(self):
        """MA10450: indoor and outdoor temperature (cloud API, sensor type 0F).

        Same keys as MA10101 and MA10870, so the user chooses the model.
        """
        measurement = {"t1": 21.3, "t2": 4.8, "ts": 1704067200}

        model_ids = [model_id for model_id, _ in find_all_matching_models(measurement)]

        assert sorted(model_ids) == ["MA10101", "MA10450", "MA10870"]

    def test_ma10650_rain_gauge(self):
        """Test detection of MA10650 - Rain gauge."""
        expected_model_id = "MA10650"
        measurement = {
            "t1": 22.5,
            "r": 12.5,
            "rf": 0.5,
            "ts": 1704067200,
            "idx": "0E7EA4A71203",
            "c": 0,
            "lb": False,
        }
        result = find_all_matching_models(measurement)
        assert len(result) > 0
        _model_id, model_info = find_model_by_id(result, expected_model_id)
        assert model_info["measurement_keys"] == {"t1", "r", "rf"}

    def test_ma10660_anemometer(self):
        """Test detection of MA10660 - Anemometer."""
        expected_model_id = "MA10660"
        measurement = {
            "ws": 5.2,
            "wg": 8.5,
            "wd": 180,
            "ts": 1704067200,
            "idx": "0E7EA4A71203",
            "c": 0,
            "lb": False,
        }
        result = find_all_matching_models(measurement)
        assert len(result) > 0
        _model_id, model_info = find_model_by_id(result, expected_model_id)
        assert model_info["measurement_keys"] == {"ws", "wg", "wd"}

    def test_ma10800_contact_sensor(self):
        """Test detection of MA10800 - Contact sensor."""
        expected_model_id = "MA10800"
        measurement = {
            "w": 0,
            "ts": 1704067200,
            "idx": "0E7EA4A71203",
            "c": 0,
            "lb": False,
        }
        result = find_all_matching_models(measurement)
        assert len(result) > 0
        _model_id, model_info = find_model_by_id(result, expected_model_id)
        assert model_info["measurement_keys"] == {"w"}

    def test_ma10402_co2_monitor(self):
        """Test detection of MA10402 - CO2 Monitor."""
        expected_model_id = "MA10402"
        measurement = {
            "ts": 1704067200,
            "idx": "0E7EA4A71203",
            "c": 0,
            "t1": 22.0,
            "t2": 5.5,
            "h": 51.0,
            "ppm": 450,
            "lb": False,
        }
        result = find_all_matching_models(measurement)
        assert len(result) > 0
        _model_id, model_info = find_model_by_id(result, expected_model_id)
        assert model_info["measurement_keys"] == {"t1", "t2", "h", "ppm"}

    def test_ma10870_voltage_monitor(self):
        """Test detection of MA10870 - Wireless Voltage Monitor.

        MA10870 and MA10101 both have {t1, t2}, so they are ambiguous.
        The user must select the model in the config flow.
        """
        measurement = {
            "t1": 15.9,
            "t2": 0.0,  # t2=0 means AC is ON
            "ts": 1772004382,
            "idx": 5072504,
            "c": 0,
            "lb": False,
        }
        result = find_all_matching_models(measurement)
        assert len(result) >= 2, "Should find both MA10101 and MA10870 (ambiguous)"
        model_ids = [model_id for model_id, _ in result]
        assert "MA10101" in model_ids
        assert "MA10870" in model_ids

    def test_ma10870_ac_off(self):
        """Test detection of MA10870 with AC power off (t2=1)."""
        measurement = {
            "t1": 65295,
            "t2": 1,  # t2=1 means AC is OFF
            "ts": 1772225691,
            "idx": 5080487,
        }
        result = find_all_matching_models(measurement)
        assert len(result) >= 2, "Should find both MA10101 and MA10870 (ambiguous)"
        model_ids = [model_id for model_id, _ in result]
        assert "MA10870" in model_ids

    def test_ma10880_switch(self):
        """Test detection of MA10880 - Wireless Switch."""
        expected_model_id = "MA10880"
        measurement = {
            "kp1t": 1,
            "kp1c": 5,
            "kp2t": 0,
            "kp2c": 3,
            "kp3t": 0,
            "kp3c": 2,
            "kp4t": 0,
            "kp4c": 1,
            "ts": 1704067200,
            "idx": "0E7EA4A71203",
            "c": 0,
            "lb": False,
        }
        result = find_all_matching_models(measurement)
        assert len(result) > 0
        _model_id, model_info = find_model_by_id(result, expected_model_id)
        assert model_info["measurement_keys"] == {
            "kp1t",
            "kp1c",
            "kp2t",
            "kp2c",
            "kp3t",
            "kp3c",
            "kp4t",
            "kp4c",
        }

    def test_tfa_30_3060_01_klima_home(self):
        """Test detection of TFA KLIMA@HOME 30.3060.01 - Thermo-Hygrometer with 3 sensors."""
        expected_model_id = "TFA_30.3060.01:IT"
        measurement = {
            "ts": 1704067200,
            "idx": "123ABC456",
            "c": 0,
            "lb": False,
            "t1": 21.5,
            "t2": 18.3,
            "t3": 22.1,
            "t4": 19.8,
            "h1": 55.0,
            "h2": 48.5,
            "h3": 52.3,
            "h4": 60.1,
        }
        result = find_all_matching_models(measurement)
        assert len(result) > 0
        _model_id, model_info = find_model_by_id(result, expected_model_id)
        assert model_info["measurement_keys"] == {
            "t1",
            "t2",
            "t3",
            "t4",
            "h1",
            "h2",
            "h3",
            "h4",
        }
        assert (
            model_info["display_name"]
            == "TFA Dostmann KLIMA@HOME Thermo-Hygrometer with 3 sensors"
        )

    def test_tfa_30_3303_02(self):
        """Test detection of TFA 30.3303.02 - Thermo-Hygrometer Transmitter for WEATHERHUB."""
        expected_model_id = "TFA_30.3303.02"
        measurement = {
            "ts": 1704067200,
            "idx": "123ABC556",
            "c": 0,
            "lb": False,
            "t1": 21.5,
            "h": 55.0,
        }
        result = find_all_matching_models(measurement)
        assert len(result) > 0
        # Multiple models may have the same keys (t1, h): MA10200 and TFA_30.3303.02
        # We specifically look for the TFA model
        _model_id, model_info = find_model_by_id(result, expected_model_id)
        assert model_info["measurement_keys"] == {
            "t1",
            "h",
        }
        assert (
            model_info["display_name"]
            == "TFA Dostmann Thermo-Hygrometer Transmitter for WEATHERHUB"
        )

    def test_empty_measurement(self):
        """Test that empty measurement returns empty list."""
        result = find_all_matching_models({})
        assert result == []

    def test_none_measurement(self):
        """Test that None measurement returns empty list."""
        result = find_all_matching_models(None)
        assert result == []

    def test_metadata_only_measurement(self):
        """Test that measurement with only metadata returns empty list."""
        measurement = {
            "ts": 1704067200,
            "idx": "0E7EA4A71203",
            "c": 0,
            "lb": False,
        }
        result = find_all_matching_models(measurement)
        assert result == []

    def test_unknown_measurement_keys(self):
        """Test that measurement keys not in any device return empty list."""
        measurement = {
            "xyz": 123,  # Unknown measurement key
            "ts": 1704067200,
            "idx": "0E7EA4A71203",
            "c": 0,
            "lb": False,
        }
        result = find_all_matching_models(measurement)
        assert result == []

    def test_device_models_structure(self):
        """Test that all device models have required keys."""
        required_keys = {
            "name",
            "display_name",
            "measurement_keys",
            "description",
            "manufacturer",
        }

        for model_id, model_info in DEVICE_MODELS.items():
            assert isinstance(model_id, str), (
                f"Model ID should be string for {model_id}"
            )
            assert isinstance(model_info, dict), (
                f"Model info should be dict for {model_id}"
            )

            info_keys = set(model_info.keys())
            assert required_keys.issubset(info_keys), (
                f"Model {model_id} missing keys: {required_keys - info_keys}"
            )

            assert isinstance(model_info["name"], str)
            assert isinstance(model_info["display_name"], str)
            assert isinstance(model_info["measurement_keys"], set)
            assert isinstance(model_info["description"], str)
            assert isinstance(model_info["manufacturer"], str)


@pytest.mark.parametrize(
    ("sensor_type", "measurement", "models"),
    [
        # Type 09: not the MA10350 (04) or MA10700 (06) with the same values
        (0x09, {"t1": 20.0, "t2": 15.0, "h": 50.0}, ["MA10300"]),
        # Type 02: not the MA10120 (01)
        (0x02, {"t1": 20.0}, ["MA10100"]),
        # Models whose type isn't known stay
        (0x03, {"t1": 20.0, "h": 50.0}, ["MA10200", "MA10241", "TFA_30.3303.02"]),
        # The values match no model of the type: the type's models
        (0x15, {"kp1t": 1, "kp2t": 0, "kp3t": 0, "kp4t": 0}, ["MA10880"]),
        # No model of this type, none of unknown type matches
        (0x05, {"t1": 20.0}, []),
    ],
)
def test_models_for_sensor_type(
    sensor_type: int, measurement: dict, models: list[str]
) -> None:
    """The sensor type narrows the models matching a gateway message's values."""
    found = find_models_for_sensor_type(sensor_type, {"ts": 1, **measurement})

    assert [model_id for model_id, _ in found] == models
    assert all(info is DEVICE_MODELS[model_id] for model_id, info in found)


@pytest.mark.parametrize(
    ("device_id", "measurement", "models"),
    [
        # 09...: not the MA10350 (04) or MA10700 (06) with the same values
        ("090005AC99E2", {"t1": 20.0, "t2": 15.0, "h": 50.0}, ["MA10300"]),
        # 02...: not the MA10120 (01)
        ("020005AC99E2", {"t1": 20.0}, ["MA10100"]),
        # Models whose type isn't known stay
        (
            "030005AC99E2",
            {"t1": 20.0, "h": 50.0},
            ["MA10200", "MA10241", "TFA_30.3303.02"],
        ),
        # No matching model is of the ID's type (18: MA10238): the values decide
        ("180005AC99E7", {"t1": 4.0, "t2": 1}, ["MA10101", "MA10450", "MA10870"]),
        # Not a sensor type: the values decide
        (
            "ZZ0005AC99E2",
            {"t1": 20.0, "h": 50.0},
            ["MA10200", "MA10241", "TFA_30.3303.02"],
        ),
        ("090005AC99E2", None, []),
    ],
)
def test_models_for_device(
    device_id: str, measurement: dict | None, models: list[str]
) -> None:
    """The device ID's sensor type narrows the models matching cloud values."""
    found = find_models_for_device(device_id, measurement)

    assert [model_id for model_id, _ in found] == models
    assert all(info is DEVICE_MODELS[model_id] for model_id, info in found)


def test_model_sensor_types_known_models() -> None:
    """Every model in the type table exists."""
    assert set(MODEL_SENSOR_TYPES) <= set(DEVICE_MODELS)


def test_sensor_type_without_warning(caplog: pytest.LogCaptureFixture) -> None:
    """Gateway messages matching no model aren't logged (neighbours' sensors)."""
    assert find_models_for_sensor_type(0x05, {"x9": 1}) == []
    assert "Could not detect" not in caplog.text

    assert find_all_matching_models({"x9": 1}) == []
    assert "Could not detect" in caplog.text
