"""Экспорт PyTorch-модели в ONNX, квантизация и проверка эквивалентности."""

from __future__ import annotations

import logging
from dataclasses import dataclass
from pathlib import Path

import numpy as np
import onnx
import onnxruntime as ort
import torch
from torch import nn

from src import config
from src.nn.model import CreditNet, ProbabilityWrapper, fuse_batchnorm

logger = logging.getLogger(__name__)

OPSET = 17


def export_onnx(model: CreditNet, path: str | Path, opset: int = OPSET) -> Path:
    """Экспортирует сеть в ONNX: BatchNorm сливается в Linear, на выходе сигмоида.

    Ось батча динамическая: один и тот же файл работает и для 1 запроса,
    и для батча из тысяч строк.
    """
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fused = fuse_batchnorm(model)
    wrapper = ProbabilityWrapper(fused).eval()
    dummy = torch.zeros(2, model.n_features, dtype=torch.float32)

    torch.onnx.export(
        wrapper,
        (dummy,),
        str(path),
        input_names=[config.ONNX_INPUT_NAME],
        output_names=[config.ONNX_OUTPUT_NAME],
        dynamic_axes={
            config.ONNX_INPUT_NAME: {0: "batch"},
            config.ONNX_OUTPUT_NAME: {0: "batch"},
        },
        opset_version=opset,
        dynamo=False,
    )
    onnx.checker.check_model(onnx.load(str(path)))
    return path


def quantize_dynamic_int8(src: str | Path, dst: str | Path) -> Path:
    """Динамическая квантизация весов в INT8 (активации квантуются на лету)."""
    from onnxruntime.quantization import QuantType, quantize_dynamic

    dst = Path(dst)
    quantize_dynamic(
        model_input=str(src),
        model_output=str(dst),
        weight_type=QuantType.QInt8,
    )
    return dst


def quantize_static_int8(
    src: str | Path, dst: str | Path, calibration: np.ndarray, n_samples: int = 512
) -> Path:
    """Статическая квантизация (QDQ) с калибровкой на выборке из обучающих данных."""
    from onnxruntime.quantization import (
        CalibrationDataReader,
        QuantFormat,
        QuantType,
        quantize_static,
    )

    data = calibration[:n_samples].astype(np.float32)

    class Reader(CalibrationDataReader):
        def __init__(self):
            self._iter = iter(
                [{config.ONNX_INPUT_NAME: data[i : i + 1]} for i in range(len(data))]
            )

        def get_next(self):
            return next(self._iter, None)

    dst = Path(dst)
    quantize_static(
        str(src),
        str(dst),
        Reader(),
        quant_format=QuantFormat.QDQ,
        activation_type=QuantType.QInt8,
        weight_type=QuantType.QInt8,
    )
    return dst


def make_session(
    path: str | Path,
    threads: int | None = None,
    providers: list[str] | None = None,
) -> ort.InferenceSession:
    opts = ort.SessionOptions()
    if threads:
        opts.intra_op_num_threads = int(threads)
        opts.inter_op_num_threads = 1
    opts.graph_optimization_level = ort.GraphOptimizationLevel.ORT_ENABLE_ALL
    return ort.InferenceSession(
        str(path), sess_options=opts, providers=providers or ["CPUExecutionProvider"]
    )


def onnx_predict(session: ort.InferenceSession, X: np.ndarray) -> np.ndarray:
    out = session.run(
        [config.ONNX_OUTPUT_NAME], {config.ONNX_INPUT_NAME: X.astype(np.float32)}
    )[0]
    return out.reshape(-1)


@dataclass
class ConversionReport:
    ok: bool
    max_abs_diff: float
    mean_abs_diff: float
    label_agreement: float
    auc_torch: float | None = None
    auc_onnx: float | None = None
    details: list[str] | None = None

    def as_dict(self) -> dict:
        return self.__dict__.copy()


@torch.no_grad()
def torch_predict(model: nn.Module, X: np.ndarray) -> np.ndarray:
    model.eval()
    return (
        torch.sigmoid(model(torch.from_numpy(X.astype(np.float32)))).squeeze(1).numpy()
    )


def compare_models(
    torch_model: nn.Module,
    onnx_path: str | Path,
    X: np.ndarray,
    y: np.ndarray | None = None,
    threshold: float = 0.5,
    atol: float = 1e-5,
    min_agreement: float = 1.0,
    max_auc_drop: float = 1e-4,
) -> ConversionReport:
    """Сравнивает PyTorch и ONNX: расхождение вероятностей, классы, ROC-AUC."""
    from sklearn.metrics import roc_auc_score

    session = make_session(onnx_path)
    p_torch = torch_predict(torch_model, X)
    p_onnx = onnx_predict(session, X)

    diff = np.abs(p_torch - p_onnx)
    agreement = float(np.mean((p_torch >= threshold) == (p_onnx >= threshold)))
    problems: list[str] = []
    if float(diff.max()) > atol:
        problems.append(f"max |diff| = {diff.max():.2e} > atol={atol:.0e}")
    if agreement < min_agreement:
        problems.append(f"согласие классов {agreement:.4%} < {min_agreement:.2%}")

    auc_t = auc_o = None
    if y is not None and len(np.unique(y)) == 2:
        auc_t = float(roc_auc_score(y, p_torch))
        auc_o = float(roc_auc_score(y, p_onnx))
        if auc_t - auc_o > max_auc_drop:
            problems.append(f"ROC-AUC упал: {auc_t:.5f} -> {auc_o:.5f}")

    return ConversionReport(
        ok=not problems,
        max_abs_diff=float(diff.max()),
        mean_abs_diff=float(diff.mean()),
        label_agreement=agreement,
        auc_torch=auc_t,
        auc_onnx=auc_o,
        details=problems,
    )


def check_dynamic_batch(onnx_path: str | Path, n_features: int) -> list[str]:
    """Проверяет, что модель принимает разные размеры батча и форму (N, 1)."""
    session = make_session(onnx_path)
    problems = []
    for n in (1, 3, 64, 1000):
        out = session.run(
            [config.ONNX_OUTPUT_NAME],
            {config.ONNX_INPUT_NAME: np.zeros((n, n_features), dtype=np.float32)},
        )[0]
        if out.shape != (n, 1):
            problems.append(f"batch={n}: форма выхода {out.shape}, ожидалось ({n}, 1)")
        if not np.all((out >= 0) & (out <= 1)):
            problems.append(f"batch={n}: вероятности вне [0, 1]")
    return problems


def file_size_kb(path: str | Path) -> float:
    return Path(path).stat().st_size / 1024
