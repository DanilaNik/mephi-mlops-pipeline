"""Создание sklearn Pipeline: feature engineering -> предобработка -> модель."""

from typing import Any

from sklearn.compose import ColumnTransformer
from sklearn.ensemble import (
    GradientBoostingClassifier,
    HistGradientBoostingClassifier,
    RandomForestClassifier,
)
from sklearn.impute import SimpleImputer
from sklearn.linear_model import LogisticRegression
from sklearn.pipeline import Pipeline
from sklearn.preprocessing import FunctionTransformer, OneHotEncoder, StandardScaler

from src import config
from src.features.build_features import add_features

MODEL_REGISTRY = {
    "logistic_regression": LogisticRegression,
    "random_forest": RandomForestClassifier,
    "gradient_boosting": GradientBoostingClassifier,
    "hist_gradient_boosting": HistGradientBoostingClassifier,
}


def create_preprocessor(
    numeric_features: list[str] | None = None,
    categorical_features: list[str] | None = None,
) -> ColumnTransformer:
    """Импутация + масштабирование чисел и импутация + OneHot для категорий."""
    numeric_features = numeric_features or config.NUMERIC_FEATURES
    categorical_features = categorical_features or config.CATEGORICAL_FEATURES

    numeric_transformer = Pipeline(
        steps=[
            ("imputer", SimpleImputer(strategy="median")),
            ("scaler", StandardScaler()),
        ]
    )
    categorical_transformer = Pipeline(
        steps=[
            ("imputer", SimpleImputer(strategy="constant", fill_value="missing")),
            (
                "onehot",
                OneHotEncoder(handle_unknown="ignore", sparse_output=False),
            ),
        ]
    )
    return ColumnTransformer(
        transformers=[
            ("num", numeric_transformer, numeric_features),
            ("cat", categorical_transformer, categorical_features),
        ]
    )


def create_classifier(model_name: str, model_params: dict[str, Any] | None = None):
    if model_name not in MODEL_REGISTRY:
        raise ValueError(
            f"Неизвестная модель '{model_name}'. Доступны: {sorted(MODEL_REGISTRY)}"
        )
    return MODEL_REGISTRY[model_name](**(model_params or {}))


def create_pipeline(
    model_name: str = "gradient_boosting",
    model_params: dict[str, Any] | None = None,
    numeric_features: list[str] | None = None,
    categorical_features: list[str] | None = None,
) -> Pipeline:
    """Пайплайн: features -> preprocessor -> classifier (вход - сырые признаки)."""
    return Pipeline(
        steps=[
            ("features", FunctionTransformer(add_features, validate=False)),
            (
                "preprocessor",
                create_preprocessor(numeric_features, categorical_features),
            ),
            ("classifier", create_classifier(model_name, model_params)),
        ]
    )


def create_feature_pipeline() -> Pipeline:
    """Только подготовка признаков: add_features -> imputer/scaler/one-hot.

    Используется нейросетью: результат - float-матрица фиксированной ширины.
    """
    return Pipeline(
        steps=[
            ("features", FunctionTransformer(add_features, validate=False)),
            ("preprocessor", create_preprocessor()),
        ]
    )
