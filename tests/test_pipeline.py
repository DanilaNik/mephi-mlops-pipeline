import numpy as np
import pytest
from sklearn.compose import ColumnTransformer

from src.models.pipeline import MODEL_REGISTRY, create_pipeline, create_preprocessor


def test_preprocessor_is_column_transformer_with_expected_blocks():
    preprocessor = create_preprocessor()
    assert isinstance(preprocessor, ColumnTransformer)
    assert [name for name, *_ in preprocessor.transformers] == ["num", "cat"]


def test_pipeline_steps():
    pipeline = create_pipeline("logistic_regression")
    assert list(pipeline.named_steps) == ["features", "preprocessor", "classifier"]


@pytest.mark.parametrize("model_name", sorted(MODEL_REGISTRY))
def test_every_model_fits_and_predicts(model_name, features, target):
    params = {
        "logistic_regression": {"max_iter": 200},
        "random_forest": {"n_estimators": 5, "max_depth": 3},
        "gradient_boosting": {"n_estimators": 5},
        "hist_gradient_boosting": {"max_iter": 5},
    }[model_name]
    pipeline = create_pipeline(model_name, params).fit(features, target)
    proba = pipeline.predict_proba(features)
    assert proba.shape == (len(features), 2)
    assert np.allclose(proba.sum(axis=1), 1.0)


def test_unknown_model_raises():
    with pytest.raises(ValueError, match="Неизвестная модель"):
        create_pipeline("svm")


def test_pipeline_imputes_missing_values(fitted_pipeline, features):
    broken = features.head(20).copy()
    broken["LIMIT_BAL"] = np.nan
    broken["PAY_AMT1"] = np.nan
    broken.loc[broken.index[0], "AGE"] = np.nan
    proba = fitted_pipeline.predict_proba(broken)
    assert not np.isnan(proba).any()


def test_pipeline_ignores_unseen_categories(fitted_pipeline, features):
    unseen = features.head(5).copy()
    unseen["EDUCATION"] = 99
    assert fitted_pipeline.predict_proba(unseen).shape == (5, 2)


def test_pipeline_beats_random_guess(fitted_pipeline, features, target):
    from sklearn.metrics import roc_auc_score

    auc = roc_auc_score(target, fitted_pipeline.predict_proba(features)[:, 1])
    assert auc > 0.6
