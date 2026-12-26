import numpy as np
import pytest

from src.models.metrics import (
    compute_metrics,
    find_best_threshold,
    plot_confusion_matrix,
    plot_feature_importance,
    plot_roc_curve,
)

Y_TRUE = np.array([0, 0, 0, 0, 1, 1, 1, 1])
Y_PROBA = np.array([0.1, 0.2, 0.3, 0.6, 0.4, 0.7, 0.8, 0.9])


def test_compute_metrics_known_values():
    metrics = compute_metrics(Y_TRUE, Y_PROBA, threshold=0.5)
    # предсказания: 0 0 0 1 | 0 1 1 1 -> TP=3, FP=1, FN=1, TN=3
    assert metrics["precision"] == pytest.approx(0.75)
    assert metrics["recall"] == pytest.approx(0.75)
    assert metrics["f1"] == pytest.approx(0.75)
    assert metrics["accuracy"] == pytest.approx(0.75)
    assert metrics["roc_auc"] == pytest.approx(0.9375)  # 15 из 16 пар упорядочены верно
    assert metrics["threshold"] == 0.5


def test_perfect_and_inverted_classifier():
    perfect = compute_metrics([0, 0, 1, 1], [0.1, 0.2, 0.8, 0.9])
    assert perfect["roc_auc"] == 1.0 and perfect["f1"] == 1.0
    inverted = compute_metrics([0, 0, 1, 1], [0.9, 0.8, 0.2, 0.1])
    assert inverted["roc_auc"] == 0.0


def test_no_positive_predictions_does_not_raise():
    metrics = compute_metrics(Y_TRUE, Y_PROBA, threshold=0.99)
    assert metrics["precision"] == 0.0
    assert metrics["recall"] == 0.0
    assert metrics["f1"] == 0.0


def test_threshold_changes_precision_recall_tradeoff():
    low = compute_metrics(Y_TRUE, Y_PROBA, threshold=0.15)
    high = compute_metrics(Y_TRUE, Y_PROBA, threshold=0.85)
    assert low["recall"] > high["recall"]
    assert high["precision"] >= low["precision"]


def test_find_best_threshold_maximizes_f1():
    best = find_best_threshold(Y_TRUE, Y_PROBA)
    best_f1 = compute_metrics(Y_TRUE, Y_PROBA, best)["f1"]
    for threshold in np.linspace(0.05, 0.95, 19):
        assert best_f1 >= compute_metrics(Y_TRUE, Y_PROBA, threshold)["f1"] - 1e-9


def test_plots_are_saved(tmp_path, fitted_pipeline):
    roc_path = tmp_path / "roc.png"
    _, _, auc = plot_roc_curve(Y_TRUE, Y_PROBA, roc_path)
    assert roc_path.stat().st_size > 0
    assert auc == pytest.approx(0.9375)  # 15 из 16 пар упорядочены верно

    cm_path = tmp_path / "cm.png"
    plot_confusion_matrix(Y_TRUE, Y_PROBA, cm_path, 0.5)
    assert cm_path.stat().st_size > 0

    fi_path = tmp_path / "fi.png"
    assert plot_feature_importance(fitted_pipeline, fi_path, top_n=5)
    assert fi_path.stat().st_size > 0
