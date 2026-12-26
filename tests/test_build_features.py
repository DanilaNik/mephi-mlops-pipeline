import numpy as np
import pandas as pd
import pytest

from src import config
from src.features.build_features import add_features, bin_age


def _client(**overrides) -> pd.DataFrame:
    row = {
        "LIMIT_BAL": 100_000,
        "SEX": 1,
        "EDUCATION": 2,
        "MARRIAGE": 1,
        "AGE": 30,
        **{f"PAY_{i}": 0 for i in range(1, 7)},
        **{f"BILL_AMT{i}": 10_000 for i in range(1, 7)},
        **{f"PAY_AMT{i}": 1_000 for i in range(1, 7)},
    }
    row.update(overrides)
    return pd.DataFrame([row])


@pytest.mark.parametrize(
    "age, expected",
    [
        (18, "<=25"),
        (25, "<=25"),
        (26, "26-35"),
        (35, "26-35"),
        (36, "36-45"),
        (55, "46-55"),
        (60, "56-65"),
        (80, "65+"),
    ],
)
def test_bin_age(age, expected):
    assert bin_age(pd.Series([age])).iloc[0] == expected


def test_bin_age_keeps_missing_values():
    assert pd.isna(bin_age(pd.Series([np.nan])).iloc[0])


def test_add_features_creates_all_columns(features):
    result = add_features(features)
    created = config.ENGINEERED_NUMERIC + config.ENGINEERED_CATEGORICAL
    assert set(created) <= set(result.columns)
    assert len(result) == len(features)


def test_add_features_does_not_mutate_input(features):
    snapshot = features.copy()
    add_features(features)
    pd.testing.assert_frame_equal(features, snapshot)


def test_payment_history_aggregates():
    df = _client(PAY_1=2, PAY_2=3, PAY_3=-1, PAY_4=0, PAY_5=0, PAY_6=1)
    result = add_features(df).iloc[0]
    assert result["PAY_MAX"] == 3
    assert result["N_DELAYS"] == 3  # 2, 3 и 1 > 0
    assert result["PAY_MEAN"] == pytest.approx(5 / 6)


def test_amount_aggregates_and_utilization():
    df = _client(BILL_AMT1=50_000, BILL_AMT6=20_000)
    result = add_features(df).iloc[0]
    assert result["UTILIZATION_1"] == pytest.approx(0.5)
    assert result["BILL_TREND"] == 30_000
    assert result["PAY_AMT_SUM"] == 6_000
    assert result["PAY_AMT_MEAN"] == 1_000


def test_payment_ratio_uses_previous_bills():
    # платежи PAY_AMT1..5 = 5 * 1000, счета BILL_AMT2..6 = 5 * 10000
    result = add_features(_client()).iloc[0]
    assert result["PAYMENT_RATIO"] == pytest.approx(0.1)


def test_zero_denominators_give_nan_not_inf():
    df = _client(LIMIT_BAL=0, **{f"BILL_AMT{i}": 0 for i in range(2, 7)})
    result = add_features(df).iloc[0]
    assert np.isnan(result["UTILIZATION_1"])
    assert np.isnan(result["PAYMENT_RATIO"])


def test_no_infinite_values_on_real_sample(features):
    numeric = add_features(features)[config.NUMERIC_FEATURES]
    assert not np.isinf(numeric.to_numpy(dtype=float)).any()
