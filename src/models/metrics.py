"""Метрики качества бинарной классификации и графики (ROC, confusion matrix)."""

from pathlib import Path

import matplotlib

matplotlib.use("Agg")

import matplotlib.pyplot as plt  # noqa: E402
import numpy as np  # noqa: E402
from sklearn.metrics import (  # noqa: E402
    ConfusionMatrixDisplay,
    accuracy_score,
    f1_score,
    precision_recall_curve,
    precision_score,
    recall_score,
    roc_auc_score,
    roc_curve,
)


def compute_metrics(y_true, y_proba, threshold: float = 0.5) -> dict[str, float]:
    """ROC-AUC (по вероятностям) и Precision/Recall/F1/Accuracy при пороге."""
    y_true = np.asarray(y_true)
    y_proba = np.asarray(y_proba)
    y_pred = (y_proba >= threshold).astype(int)
    return {
        "roc_auc": float(roc_auc_score(y_true, y_proba)),
        "precision": float(precision_score(y_true, y_pred, zero_division=0)),
        "recall": float(recall_score(y_true, y_pred, zero_division=0)),
        "f1": float(f1_score(y_true, y_pred, zero_division=0)),
        "accuracy": float(accuracy_score(y_true, y_pred)),
        "threshold": float(threshold),
    }


def find_best_threshold(y_true, y_proba) -> float:
    """Порог, максимизирующий F1 (важно при дисбалансе классов ~22% дефолтов)."""
    precision, recall, thresholds = precision_recall_curve(y_true, y_proba)
    # У последней точки кривой (precision=1, recall=0) нет порога.
    precision, recall = precision[:-1], recall[:-1]
    denominator = precision + recall
    f1 = np.divide(
        2 * precision * recall,
        denominator,
        out=np.zeros_like(denominator),
        where=denominator > 0,
    )
    if len(thresholds) == 0:
        return 0.5
    return float(thresholds[int(np.argmax(f1))])


def plot_roc_curve(y_true, y_proba, path: str | Path, title: str = "ROC curve"):
    """Строит и сохраняет ROC-кривую. Возвращает (fpr, tpr, auc)."""
    fpr, tpr, _ = roc_curve(y_true, y_proba)
    auc = roc_auc_score(y_true, y_proba)

    fig, ax = plt.subplots(figsize=(6, 5))
    ax.plot(fpr, tpr, lw=2, label=f"ROC (AUC = {auc:.3f})")
    ax.plot([0, 1], [0, 1], "k--", lw=1, label="Random")
    ax.set_xlabel("False Positive Rate")
    ax.set_ylabel("True Positive Rate")
    ax.set_title(title)
    ax.legend(loc="lower right")
    ax.grid(alpha=0.3)
    _save(fig, path)
    return fpr, tpr, float(auc)


def plot_confusion_matrix(
    y_true, y_proba, path: str | Path, threshold: float = 0.5
) -> None:
    y_pred = (np.asarray(y_proba) >= threshold).astype(int)
    fig, ax = plt.subplots(figsize=(5, 4))
    ConfusionMatrixDisplay.from_predictions(y_true, y_pred, ax=ax, cmap="Blues")
    ax.set_title(f"Confusion matrix (threshold={threshold:.2f})")
    _save(fig, path)


def plot_feature_importance(pipeline, path: str | Path, top_n: int = 20) -> bool:
    """График важности признаков. Возвращает False, если модель не поддерживает."""
    classifier = pipeline.named_steps["classifier"]
    if hasattr(classifier, "feature_importances_"):
        importances = np.asarray(classifier.feature_importances_)
        label = "Feature importance"
    elif hasattr(classifier, "coef_"):
        importances = np.abs(np.asarray(classifier.coef_)).ravel()
        label = "|coefficient|"
    else:
        return False

    names = pipeline.named_steps["preprocessor"].get_feature_names_out()
    order = np.argsort(importances)[-top_n:]
    fig, ax = plt.subplots(figsize=(7, 6))
    ax.barh([names[i] for i in order], importances[order], color="steelblue")
    ax.set_xlabel(label)
    ax.set_title(f"Top-{top_n} features")
    _save(fig, path)
    return True


def _save(fig, path: str | Path) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fig.tight_layout()
    fig.savefig(path, dpi=120)
    plt.close(fig)
