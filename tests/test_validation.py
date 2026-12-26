"""Тесты валидации данных (Great Expectations).

Позитивные тесты падают, если реальные данные содержат аномалии;
негативные проверяют, что правила действительно ловят испорченные данные.
"""

import json

import pandas as pd
import pytest

from src import config
from src.data import validation
from src.data.validation import DataValidationError, assert_valid, validate_dataframe


def test_sample_data_passes_validation(raw_sample):
    """Падает, если в данных появились аномалии."""
    report = validate_dataframe(raw_sample)
    assert report.success, report.summary()


@pytest.mark.skipif(
    not config.RAW_DATA_PATH.exists(), reason="Полный датасет не загружен (dvc pull)"
)
def test_full_raw_dataset_passes_validation():
    report = validation.validate_file(config.RAW_DATA_PATH)
    assert report.success, report.summary()


def test_cleaned_data_passes_validation(clean_sample):
    assert validate_dataframe(clean_sample).success


def _failed(report) -> set[tuple[str, str | None]]:
    return {(f["expectation"], f["column"]) for f in report.failures}


def test_detects_null_values(raw_sample):
    bad = raw_sample.copy()
    bad.loc[0, "LIMIT_BAL"] = None
    report = validate_dataframe(bad)
    assert not report.success
    assert ("expect_column_values_to_not_be_null", "LIMIT_BAL") in _failed(report)


def test_detects_age_out_of_range(raw_sample):
    bad = raw_sample.copy()
    bad.loc[0, "AGE"] = 5
    bad.loc[1, "AGE"] = 150
    report = validate_dataframe(bad)
    assert ("expect_column_values_to_be_between", "AGE") in _failed(report)


def test_detects_invalid_target(raw_sample):
    bad = raw_sample.copy()
    bad.loc[0, config.TARGET] = 2
    report = validate_dataframe(bad)
    assert ("expect_column_values_to_be_in_set", config.TARGET) in _failed(report)


def test_detects_invalid_category(raw_sample):
    bad = raw_sample.copy()
    bad.loc[0, "SEX"] = 3
    bad.loc[1, "PAY_2"] = 15
    failed = _failed(validate_dataframe(bad))
    assert ("expect_column_values_to_be_in_set", "SEX") in failed
    assert ("expect_column_values_to_be_in_set", "PAY_2") in failed


def test_detects_negative_payment_amount(raw_sample):
    bad = raw_sample.copy()
    bad.loc[0, "PAY_AMT1"] = -100
    failed = _failed(validate_dataframe(bad))
    assert ("expect_column_values_to_be_between", "PAY_AMT1") in failed


def test_detects_wrong_dtype(raw_sample):
    bad = raw_sample.copy()
    bad["LIMIT_BAL"] = bad["LIMIT_BAL"].astype(str)
    failed = _failed(validate_dataframe(bad))
    assert ("expect_column_values_to_be_in_type_list", "LIMIT_BAL") in failed


def test_detects_missing_column(raw_sample):
    bad = raw_sample.drop(columns=["BILL_AMT3"])
    failed = _failed(validate_dataframe(bad))
    assert ("expect_column_to_exist", "BILL_AMT3") in failed


def test_detects_target_distribution_shift(raw_sample):
    bad = raw_sample.copy()
    bad[config.TARGET] = 1
    failed = _failed(validate_dataframe(bad))
    assert ("expect_column_mean_to_be_between", config.TARGET) in failed


def test_detects_too_few_rows(raw_sample):
    report = validate_dataframe(raw_sample.head(10))
    assert ("expect_table_row_count_to_be_between", None) in _failed(report)


def test_assert_valid_raises_on_anomalies(raw_sample):
    bad = raw_sample.copy()
    bad.loc[0, "AGE"] = -1
    with pytest.raises(DataValidationError, match="AGE"):
        assert_valid(bad)


def test_cli_exit_codes(tmp_path, raw_sample):
    good_path = tmp_path / "good.csv"
    raw_sample.to_csv(good_path, index=False)
    bad = raw_sample.copy()
    bad.loc[0, "AGE"] = 5
    bad_path = tmp_path / "bad.csv"
    bad.to_csv(bad_path, index=False)

    report_path = tmp_path / "report.json"
    assert validation.main([str(good_path), "--report", str(report_path)]) == 0
    assert json.loads(report_path.read_text())["success"] is True
    assert validation.main([str(bad_path)]) == 1


def test_suite_json_is_in_sync_with_code(tmp_path):
    path = validation.save_suite(tmp_path / "suite.json")
    generated = json.loads(path.read_text())
    assert generated["name"] == validation.SUITE_NAME
    assert len(generated["expectations"]) == len(validation.build_expectations())
    if validation.SUITE_PATH.exists():
        committed = json.loads(validation.SUITE_PATH.read_text())
        assert len(committed["expectations"]) == len(generated["expectations"])


def test_empty_dataframe_does_not_crash():
    empty = pd.DataFrame(columns=[*config.RAW_FEATURES, config.TARGET])
    assert not validate_dataframe(empty).success
