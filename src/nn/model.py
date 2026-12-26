"""Нейронная сеть для скоринга: MLP на PyTorch и структурный pruning.

Архитектура: [Linear -> BatchNorm -> ReLU -> Dropout] x N -> Linear(1).
Модель возвращает логит; для сервинга в ONNX добавляется сигмоида
(см. ``ProbabilityWrapper``), чтобы на выходе была вероятность дефолта.
"""

from __future__ import annotations

from collections.abc import Sequence

import torch
from torch import nn

DEFAULT_HIDDEN = (128, 64, 32)


class CreditNet(nn.Module):
    """Полносвязная сеть для бинарной классификации табличных данных."""

    def __init__(
        self,
        n_features: int,
        hidden_sizes: Sequence[int] = DEFAULT_HIDDEN,
        dropout: float = 0.2,
    ):
        super().__init__()
        self.n_features = int(n_features)
        self.hidden_sizes = tuple(int(h) for h in hidden_sizes)
        self.dropout = float(dropout)

        layers: list[nn.Module] = []
        prev = self.n_features
        for size in self.hidden_sizes:
            layers += [
                nn.Linear(prev, size),
                nn.BatchNorm1d(size),
                nn.ReLU(),
                nn.Dropout(self.dropout),
            ]
            prev = size
        self.body = nn.Sequential(*layers)
        self.head = nn.Linear(prev, 1)

    def forward(self, x: torch.Tensor) -> torch.Tensor:
        return self.head(self.body(x))

    def config(self) -> dict:
        """Параметры, достаточные для воссоздания архитектуры."""
        return {
            "n_features": self.n_features,
            "hidden_sizes": list(self.hidden_sizes),
            "dropout": self.dropout,
        }

    @classmethod
    def from_config(cls, cfg: dict) -> "CreditNet":
        return cls(cfg["n_features"], cfg["hidden_sizes"], cfg.get("dropout", 0.2))


class ProbabilityWrapper(nn.Module):
    """Обёртка для экспорта: логит -> вероятность, форма (N, 1)."""

    def __init__(self, net: nn.Module):
        super().__init__()
        self.net = net

    def forward(self, x: torch.Tensor) -> torch.Tensor:
        return torch.sigmoid(self.net(x))


def count_parameters(model: nn.Module) -> int:
    return sum(p.numel() for p in model.parameters())


def _linear_bn_blocks(model: CreditNet) -> list[tuple[nn.Linear, nn.BatchNorm1d]]:
    layers = list(model.body)
    return [(layers[i], layers[i + 1]) for i in range(0, len(layers), 4)]


@torch.no_grad()
def prune_hidden_units(model: CreditNet, ratio: float) -> CreditNet:
    """Структурный pruning: удаляет наименее важные нейроны скрытых слоёв.

    Важность нейрона - L2-норма его входных весов. В отличие от unsparse-pruning
    (обнуление весов) здесь строится физически меньшая сеть, поэтому ускорение
    инференса реальное: меньше матричных умножений и меньше размер файла.
    Затем сеть нужно дообучить (fine-tuning), чтобы вернуть качество.
    """
    if not 0.0 <= ratio < 1.0:
        raise ValueError("ratio должен быть в диапазоне [0, 1)")

    blocks = _linear_bn_blocks(model)
    keep_indices: list[torch.Tensor] = []
    for linear, _ in blocks:
        n_keep = max(4, int(round(linear.out_features * (1.0 - ratio))))
        importance = linear.weight.norm(p=2, dim=1)
        keep = torch.topk(importance, n_keep).indices.sort().values
        keep_indices.append(keep)

    new_sizes = [len(k) for k in keep_indices]
    pruned = CreditNet(model.n_features, new_sizes, model.dropout)
    new_blocks = _linear_bn_blocks(pruned)

    prev_keep: torch.Tensor | None = None
    for (old_lin, old_bn), (new_lin, new_bn), keep in zip(
        blocks, new_blocks, keep_indices
    ):
        weight = old_lin.weight[keep]
        if prev_keep is not None:
            weight = weight[:, prev_keep]
        new_lin.weight.copy_(weight)
        new_lin.bias.copy_(old_lin.bias[keep])
        new_bn.weight.copy_(old_bn.weight[keep])
        new_bn.bias.copy_(old_bn.bias[keep])
        new_bn.running_mean.copy_(old_bn.running_mean[keep])
        new_bn.running_var.copy_(old_bn.running_var[keep])
        prev_keep = keep

    assert prev_keep is not None
    pruned.head.weight.copy_(model.head.weight[:, prev_keep])
    pruned.head.bias.copy_(model.head.bias)
    return pruned


def fuse_batchnorm(model: CreditNet) -> nn.Module:
    """Сливает BatchNorm в предыдущий Linear (эквивалентно в eval-режиме).

    Упрощает граф ONNX: остаются только Gemm + Relu, что лучше для квантизации.
    """
    from torch.nn.utils.fusion import fuse_linear_bn_eval

    model = model.eval()
    layers = list(model.body)
    fused: list[nn.Module] = []
    for i in range(0, len(layers), 4):
        linear, bn, relu = layers[i], layers[i + 1], layers[i + 2]
        fused += [fuse_linear_bn_eval(linear, bn), relu]
    return nn.Sequential(*fused, model.head).eval()
