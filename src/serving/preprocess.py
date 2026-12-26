"""Лёгкий numpy-препроцессор для сервинга.

Повторяет преобразования sklearn-пайплайна (``create_feature_pipeline``):
feature engineering -> медианная импутация -> стандартизация + one-hot.
Параметры (медианы, средние, масштабы, категории) выгружаются из обученного
пайплайна в JSON, поэтому в образе API не нужны ни pandas, ни scikit-learn:
образ меньше, а задержка на один запрос ниже. Эквивалентность проверяется
тестом ``tests/test_preprocess.py``.
"""

from __future__ import annotations

import json
import warnings
from pathlib import Path

import numpy as np

from src import config

AGE_BINS = np.array([25.0, 35.0, 45.0, 55.0, 65.0])  # внутренние границы
AGE_LABELS = ["<=25", "26-35", "36-45", "46-55", "56-65", "65+"]
RATIO_CLIP = 10.0


def _safe_ratio(num: np.ndarray, den: np.ndarray) -> np.ndarray:
    den = np.where(den != 0, den, np.nan)
    with np.errstate(invalid="ignore", divide="ignore"):
        return np.clip(num / den, -RATIO_CLIP, RATIO_CLIP)


def _nan_reduce(func, arr: np.ndarray) -> np.ndarray:
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", category=RuntimeWarning)
        return func(arr, axis=1)


class Preprocessor:
    """Преобразует сырые признаки (N, 23) в матрицу признаков модели (N, F)."""

    def __init__(self, params: dict):
        self.params = params
        self.raw_features: list[str] = params["raw_features"]
        self.numeric_features: list[str] = params["numeric_features"]
        self.categorical_features: list[str] = params["categorical_features"]
        self.medians = np.asarray(params["medians"], dtype=np.float64)
        self.means = np.asarray(params["means"], dtype=np.float64)
        self.scales = np.asarray(params["scales"], dtype=np.float64)
        self.categories: dict[str, list] = params["categories"]
        self._idx = {name: i for i, name in enumerate(self.raw_features)}
        self.n_features: int = int(params["n_features"])

    # ---- выгрузка из sklearn ---------------------------------------------
    @staticmethod
    def export_params(pipeline) -> dict:
        """Достаёт параметры из обученного ``create_feature_pipeline()``."""
        ct = pipeline.named_steps["preprocessor"]
        num = ct.named_transformers_["num"]
        cat = ct.named_transformers_["cat"]
        encoder = cat.named_steps["onehot"]
        categories = {}
        for name, values in zip(config.CATEGORICAL_FEATURES, encoder.categories_):
            if name == "AGE_BIN":
                categories[name] = [str(v) for v in values]
            else:
                categories[name] = [float(v) for v in values]
        n_features = len(config.NUMERIC_FEATURES) + sum(
            len(v) for v in categories.values()
        )
        return {
            "raw_features": list(config.RAW_FEATURES),
            "numeric_features": list(config.NUMERIC_FEATURES),
            "categorical_features": list(config.CATEGORICAL_FEATURES),
            "medians": num.named_steps["imputer"].statistics_.tolist(),
            "means": num.named_steps["scaler"].mean_.tolist(),
            "scales": num.named_steps["scaler"].scale_.tolist(),
            "categories": categories,
            "n_features": n_features,
        }

    @classmethod
    def from_pipeline(cls, pipeline) -> "Preprocessor":
        return cls(cls.export_params(pipeline))

    def save(self, path: str | Path) -> None:
        Path(path).write_text(json.dumps(self.params, indent=2), encoding="utf-8")

    @classmethod
    def load(cls, path: str | Path) -> "Preprocessor":
        return cls(json.loads(Path(path).read_text(encoding="utf-8")))

    # ---- преобразование ----------------------------------------------------
    def rows_to_array(self, rows: list[dict]) -> np.ndarray:
        """Список словарей (поля запроса) -> массив (N, 23) в порядке RAW_FEATURES."""
        return np.array(
            [[row.get(name, np.nan) for name in self.raw_features] for row in rows],
            dtype=np.float64,
        )

    def _col(self, raw: np.ndarray, name: str) -> np.ndarray:
        return raw[:, self._idx[name]]

    def _engineer(self, raw: np.ndarray) -> dict[str, np.ndarray]:
        pay = raw[:, [self._idx[c] for c in config.PAY_COLUMNS]]
        bill = raw[:, [self._idx[c] for c in config.BILL_COLUMNS]]
        pay_amt = raw[:, [self._idx[c] for c in config.PAY_AMT_COLUMNS]]
        limit = self._col(raw, "LIMIT_BAL")

        bill_mean = _nan_reduce(np.nanmean, bill)
        pay_amt_sum = _nan_reduce(np.nansum, pay_amt)
        return {
            "PAY_MEAN": _nan_reduce(np.nanmean, pay),
            "PAY_MAX": _nan_reduce(np.nanmax, pay),
            "N_DELAYS": (pay > 0).sum(axis=1).astype(np.float64),
            "BILL_MEAN": bill_mean,
            "BILL_TREND": bill[:, 0] - bill[:, 5],
            "PAY_AMT_SUM": pay_amt_sum,
            "PAY_AMT_MEAN": _nan_reduce(np.nanmean, pay_amt),
            "UTILIZATION_1": _safe_ratio(bill[:, 0], limit),
            "UTILIZATION_MEAN": _safe_ratio(bill_mean, limit),
            "PAYMENT_RATIO": _safe_ratio(
                _nan_reduce(np.nansum, pay_amt[:, :5]),
                _nan_reduce(np.nansum, bill[:, 1:]),
            ),
        }

    @staticmethod
    def _clean_categories(education: np.ndarray, marriage: np.ndarray):
        education = np.where(np.isin(education, (0, 5, 6)), 4.0, education)
        marriage = np.where(marriage == 0, 3.0, marriage)
        return education, marriage

    def transform(self, raw: np.ndarray) -> np.ndarray:
        raw = np.array(raw, dtype=np.float64, copy=True)
        if raw.ndim != 2 or raw.shape[1] != len(self.raw_features):
            raise ValueError(
                f"Ожидается массив (N, {len(self.raw_features)}), получено {raw.shape}"
            )
        # очистка недокументированных категорий (как make_dataset.clean_categories)
        edu_i, mar_i = self._idx["EDUCATION"], self._idx["MARRIAGE"]
        raw[:, edu_i], raw[:, mar_i] = self._clean_categories(
            raw[:, edu_i], raw[:, mar_i]
        )

        engineered = self._engineer(raw)
        columns = []
        for name in self.numeric_features:
            columns.append(
                engineered[name] if name in engineered else self._col(raw, name)
            )
        numeric = np.column_stack(columns)
        numeric = np.where(np.isnan(numeric), self.medians, numeric)
        numeric = (numeric - self.means) / self.scales

        blocks = [numeric]
        age = self._col(raw, "AGE")
        for name in self.categorical_features:
            cats = self.categories[name]
            if name == "AGE_BIN":
                labels = np.array(AGE_LABELS, dtype=object)[
                    np.searchsorted(AGE_BINS, age, side="left")
                ]
                labels[~(age > 0)] = None  # NaN и возраст <= 0 -> нет категории
                onehot = labels[:, None] == np.array(cats, dtype=object)[None, :]
            else:
                onehot = self._col(raw, name)[:, None] == np.array(cats)[None, :]
            blocks.append(onehot.astype(np.float64))
        return np.hstack(blocks).astype(np.float32)

    def transform_rows(self, rows: list[dict]) -> np.ndarray:
        return self.transform(self.rows_to_array(rows))
