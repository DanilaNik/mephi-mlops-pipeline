"""Feature Engineering: агрегаты по истории платежей, коэффициенты, биннинг возраста."""

import numpy as np
import pandas as pd

from src import config

AGE_BINS = [0, 25, 35, 45, 55, 65, np.inf]
AGE_LABELS = ["<=25", "26-35", "36-45", "46-55", "56-65", "65+"]

# Верхняя граница для коэффициентов: защищает от выбросов при малых знаменателях.
RATIO_CLIP = 10.0


def _safe_ratio(numerator: pd.Series, denominator: pd.Series) -> pd.Series:
    """Деление с заменой нулевого знаменателя на NaN и ограничением выбросов."""
    denominator = denominator.where(denominator != 0)
    return (numerator / denominator).clip(-RATIO_CLIP, RATIO_CLIP)


def bin_age(age: pd.Series) -> pd.Series:
    """Биннинг возраста в возрастные группы (категориальный признак)."""
    return pd.cut(age, bins=AGE_BINS, labels=AGE_LABELS, right=True).astype(object)


def add_features(df: pd.DataFrame) -> pd.DataFrame:
    """Добавляет инженерные признаки (исходный DataFrame не меняется).

    Это первый шаг sklearn-пайплайна, поэтому модель принимает сырые признаки.
    """
    out = df.copy()

    pay = out[config.PAY_COLUMNS]
    bill = out[config.BILL_COLUMNS]
    pay_amt = out[config.PAY_AMT_COLUMNS]

    out["AGE_BIN"] = bin_age(out["AGE"])

    out["PAY_MEAN"] = pay.mean(axis=1)
    out["PAY_MAX"] = pay.max(axis=1)
    out["N_DELAYS"] = (pay > 0).sum(axis=1)

    out["BILL_MEAN"] = bill.mean(axis=1)
    out["BILL_TREND"] = out["BILL_AMT1"] - out["BILL_AMT6"]

    out["PAY_AMT_SUM"] = pay_amt.sum(axis=1)
    out["PAY_AMT_MEAN"] = pay_amt.mean(axis=1)

    out["UTILIZATION_1"] = _safe_ratio(out["BILL_AMT1"], out["LIMIT_BAL"])
    out["UTILIZATION_MEAN"] = _safe_ratio(out["BILL_MEAN"], out["LIMIT_BAL"])

    # PAY_AMT{k} гасит счёт BILL_AMT{k+1}, поэтому сравниваем с BILL_AMT2..6.
    previous_bills = bill[config.BILL_COLUMNS[1:]].sum(axis=1)
    out["PAYMENT_RATIO"] = _safe_ratio(
        pay_amt[config.PAY_AMT_COLUMNS[:-1]].sum(axis=1), previous_bills
    )
    return out
