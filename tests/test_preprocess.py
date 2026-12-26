"""numpy-препроцессор должен давать то же, что sklearn-пайплайн обучения."""

import numpy as np
import pytest

from src import config
from src.models.pipeline import create_feature_pipeline
from src.serving.preprocess import Preprocessor


@pytest.fixture(scope="module")
def fitted(features):
    pipeline = create_feature_pipeline().fit(features)
    return pipeline, Preprocessor.from_pipeline(pipeline)


def test_matches_sklearn_on_sample(fitted, features):
    pipeline, pre = fitted
    expected = pipeline.transform(features).astype(np.float32)
    actual = pre.transform(features[config.RAW_FEATURES].to_numpy(float))
    assert actual.shape == expected.shape == (len(features), pre.n_features)
    np.testing.assert_allclose(actual, expected, atol=1e-5)


def test_matches_sklearn_with_edge_cases(fitted, features):
    pipeline, pre = fitted
    edge = features.head(20).copy()
    edge.loc[edge.index[0], "LIMIT_BAL"] = 1  # большая утилизация -> clip
    edge.loc[
        edge.index[1], ["BILL_AMT2", "BILL_AMT3", "BILL_AMT4", "BILL_AMT5", "BILL_AMT6"]
    ] = 0
    edge.loc[edge.index[2], "AGE"] = 25  # граница биннинга
    edge.loc[edge.index[3], "AGE"] = 66
    edge.loc[edge.index[4], "PAY_1"] = 8
    np.testing.assert_allclose(
        pre.transform(edge.to_numpy(float)),
        pipeline.transform(edge).astype(np.float32),
        atol=1e-5,
    )


def test_cleans_undocumented_categories(fitted, features):
    pipeline, pre = fitted
    dirty = features.head(5).copy()
    dirty["EDUCATION"] = [0, 5, 6, 1, 2]
    dirty["MARRIAGE"] = [0, 1, 2, 3, 0]
    cleaned = dirty.copy()
    cleaned["EDUCATION"] = cleaned["EDUCATION"].replace({0: 4, 5: 4, 6: 4})
    cleaned["MARRIAGE"] = cleaned["MARRIAGE"].replace({0: 3})
    np.testing.assert_allclose(
        pre.transform(dirty.to_numpy(float)),
        pipeline.transform(cleaned).astype(np.float32),
        atol=1e-5,
    )


def test_nan_values_are_imputed(fitted, features):
    _, pre = fitted
    row = features.head(1).to_numpy(float).copy()
    row[0, 0] = np.nan
    out = pre.transform(row)
    assert np.isfinite(out).all()


def test_rejects_wrong_shape(fitted):
    _, pre = fitted
    with pytest.raises(ValueError):
        pre.transform(np.zeros((2, 5)))


def test_json_roundtrip(fitted, features, tmp_path):
    _, pre = fitted
    pre.save(tmp_path / "p.json")
    again = Preprocessor.load(tmp_path / "p.json")
    X = features.head(10).to_numpy(float)
    np.testing.assert_array_equal(pre.transform(X), again.transform(X))
