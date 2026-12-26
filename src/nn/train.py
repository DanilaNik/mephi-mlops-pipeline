"""Обучение нейросети: подготовка матриц, цикл обучения с early stopping."""

from __future__ import annotations

import copy
import logging
from dataclasses import dataclass, field

import numpy as np
import pandas as pd
import torch
from sklearn.metrics import roc_auc_score
from sklearn.model_selection import train_test_split
from torch import nn

from src import config
from src.models.metrics import compute_metrics, find_best_threshold
from src.models.pipeline import create_feature_pipeline
from src.nn.model import CreditNet

logger = logging.getLogger(__name__)


@dataclass
class TrainConfig:
    hidden_sizes: tuple[int, ...] = (128, 64, 32)
    dropout: float = 0.2
    lr: float = 1e-3
    weight_decay: float = 1e-4
    batch_size: int = 256
    max_epochs: int = 60
    patience: int = 8
    val_size: float = 0.15
    random_state: int = 42

    @classmethod
    def from_dict(cls, d: dict) -> "TrainConfig":
        d = dict(d)
        if "hidden_sizes" in d:
            d["hidden_sizes"] = tuple(d["hidden_sizes"])
        known = {k: v for k, v in d.items() if k in cls.__dataclass_fields__}
        return cls(**known)


@dataclass
class TrainResult:
    model: CreditNet
    history: list[dict] = field(default_factory=list)
    best_epoch: int = 0
    best_val_auc: float = 0.0


def set_seed(seed: int) -> None:
    np.random.seed(seed)
    torch.manual_seed(seed)


def load_xy(path) -> tuple[pd.DataFrame, np.ndarray]:
    df = pd.read_csv(path)
    return df[config.RAW_FEATURES], df[config.TARGET].to_numpy(dtype=np.float32)


def fit_transform_features(X_train: pd.DataFrame, *others: pd.DataFrame):
    """Обучает пайплайн признаков на train и применяет его ко всем выборкам."""
    pipeline = create_feature_pipeline()
    train_matrix = pipeline.fit_transform(X_train).astype(np.float32)
    rest = [pipeline.transform(x).astype(np.float32) for x in others]
    return pipeline, train_matrix, *rest


def _loader(X: np.ndarray, y: np.ndarray, batch_size: int, shuffle: bool):
    dataset = torch.utils.data.TensorDataset(
        torch.from_numpy(X), torch.from_numpy(y).unsqueeze(1)
    )
    return torch.utils.data.DataLoader(dataset, batch_size=batch_size, shuffle=shuffle)


@torch.no_grad()
def predict_proba(model: nn.Module, X: np.ndarray, batch_size: int = 4096):
    """Вероятность дефолта (сигмоида от логита) для матрицы признаков."""
    model.eval()
    out = []
    for start in range(0, len(X), batch_size):
        chunk = torch.from_numpy(X[start : start + batch_size])
        out.append(torch.sigmoid(model(chunk)).squeeze(1).numpy())
    return np.concatenate(out) if out else np.empty(0, dtype=np.float32)


def fit(
    model: CreditNet,
    X_train: np.ndarray,
    y_train: np.ndarray,
    X_val: np.ndarray,
    y_val: np.ndarray,
    cfg: TrainConfig,
    max_epochs: int | None = None,
    lr: float | None = None,
) -> TrainResult:
    """Цикл обучения с взвешенной BCE и early stopping по ROC-AUC на валидации."""
    set_seed(cfg.random_state)
    max_epochs = max_epochs or cfg.max_epochs
    pos = float(y_train.sum())
    pos_weight = torch.tensor([(len(y_train) - pos) / max(pos, 1.0)])
    criterion = nn.BCEWithLogitsLoss(pos_weight=pos_weight)
    optimizer = torch.optim.AdamW(
        model.parameters(), lr=lr or cfg.lr, weight_decay=cfg.weight_decay
    )
    scheduler = torch.optim.lr_scheduler.ReduceLROnPlateau(
        optimizer, mode="max", factor=0.5, patience=3
    )
    loader = _loader(X_train, y_train, cfg.batch_size, shuffle=True)

    best_state, best_auc, best_epoch, stale = None, -1.0, 0, 0
    history: list[dict] = []
    for epoch in range(1, max_epochs + 1):
        model.train()
        total = 0.0
        for xb, yb in loader:
            optimizer.zero_grad()
            loss = criterion(model(xb), yb)
            loss.backward()
            optimizer.step()
            total += loss.item() * len(xb)
        val_auc = float(roc_auc_score(y_val, predict_proba(model, X_val)))
        scheduler.step(val_auc)
        history.append(
            {"epoch": epoch, "train_loss": total / len(X_train), "val_auc": val_auc}
        )
        if val_auc > best_auc + 1e-5:
            best_auc, best_epoch, stale = val_auc, epoch, 0
            best_state = copy.deepcopy(model.state_dict())
        else:
            stale += 1
            if stale >= cfg.patience:
                break
    if best_state is not None:
        model.load_state_dict(best_state)
    model.eval()
    logger.info("best epoch=%d val_auc=%.4f", best_epoch, best_auc)
    return TrainResult(model, history, best_epoch, best_auc)


def train_network(
    X_train: np.ndarray, y_train: np.ndarray, cfg: TrainConfig
) -> tuple[TrainResult, tuple[np.ndarray, np.ndarray]]:
    """Делит train на train/val, обучает сеть. Возвращает результат и val-выборку."""
    X_fit, X_val, y_fit, y_val = train_test_split(
        X_train,
        y_train,
        test_size=cfg.val_size,
        random_state=cfg.random_state,
        stratify=y_train,
    )
    set_seed(cfg.random_state)
    model = CreditNet(X_train.shape[1], cfg.hidden_sizes, cfg.dropout)
    result = fit(model, X_fit, y_fit, X_val, y_val, cfg)
    return result, (X_val, y_val)


def evaluate(proba: np.ndarray, y_true: np.ndarray, threshold: float) -> dict:
    return compute_metrics(y_true, proba, threshold)


def choose_threshold(model: nn.Module, X_val: np.ndarray, y_val: np.ndarray) -> float:
    """Порог, максимизирующий F1 на валидации (тест не используется)."""
    return find_best_threshold(y_val, predict_proba(model, X_val))
