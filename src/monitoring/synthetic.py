"""Генерация синтетического дрифта для демонстрации и тестов мониторинга."""

from __future__ import annotations

import numpy as np
import pandas as pd


def simulate_covariate_drift(df: pd.DataFrame, strength: float = 1.0) -> pd.DataFrame:
    """Сдвиг входов: больше просрочек, ниже лимиты, клиенты старше.

    Это data drift: P(X) изменилось, а связь признаков с таргетом - нет.
    """
    out = df.copy()
    out["PAY_1"] = (out["PAY_1"] + round(2 * strength)).clip(upper=8)
    out["PAY_2"] = (out["PAY_2"] + round(1 * strength)).clip(upper=8)
    out["LIMIT_BAL"] = (out["LIMIT_BAL"] * (1 - 0.4 * strength)).round().clip(lower=1)
    out["AGE"] = (out["AGE"] + round(8 * strength)).clip(upper=100)
    out["BILL_AMT1"] = out["BILL_AMT1"] * (1 + 0.5 * strength)
    return out


def simulate_concept_drift(
    labels: pd.Series, features: pd.DataFrame, flip_share: float = 0.3, seed: int = 0
) -> pd.Series:
    """Меняет связь признаков с таргетом (concept drift): P(y|X) становится другим.

    У "благонадёжных" клиентов (нет просрочек) часть меток превращается в дефолты, а у
    части проблемных - в возвраты. Распределение входов при этом не меняется.
    """
    rng = np.random.default_rng(seed)
    y = labels.copy().astype(int)
    safe = features["PAY_1"] <= 0
    flip_to_default = safe & (y == 0) & (rng.random(len(y)) < flip_share)
    risky = ~safe
    flip_to_ok = risky & (y == 1) & (rng.random(len(y)) < flip_share)
    y[flip_to_default] = 1
    y[flip_to_ok] = 0
    return y
