"""Конвертация обученной нейросети (PyTorch) в формат ONNX.

    python scripts/model_training/onnx_conversion.py

Вход:  models/trained/model.pt (+ model_meta.json)
Выход: models/trained/model.onnx

Модель принимает матрицу признаков ``float_input`` формы (N, n_features) после
препроцессинга и возвращает ``probability`` формы (N, 1). Размер батча динамический.
После экспорта файл сразу проверяется: ONNX checker, инференс на нескольких
размерах батча и сравнение с PyTorch (полная валидация: validate_onnx.py).
"""

from __future__ import annotations

import argparse
import logging
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import numpy as np  # noqa: E402

from src import config  # noqa: E402
from src.nn import artifacts  # noqa: E402
from src.nn.export import (  # noqa: E402
    check_dynamic_batch,
    compare_models,
    export_onnx,
    file_size_kb,
    make_session,
)

logger = logging.getLogger("onnx_conversion")


def convert(model_dir: Path = config.MODELS_DIR) -> Path:
    model_dir = Path(model_dir)
    model = artifacts.load_torch_model(model_dir)
    onnx_path = export_onnx(model, model_dir / config.ONNX_FP32)

    # Быстрая проверка в духе "Проверка инференса": вход/выход и форма
    session = make_session(onnx_path)
    input_name = session.get_inputs()[0].name
    label_name = session.get_outputs()[0].name
    logger.info(
        "ONNX: вход=%s %s, выход=%s",
        input_name,
        session.get_inputs()[0].shape,
        label_name,
    )

    problems = check_dynamic_batch(onnx_path, model.n_features)
    rng = np.random.default_rng(0)
    sample = rng.normal(size=(256, model.n_features)).astype(np.float32)
    report = compare_models(model, onnx_path, sample)
    if problems or not report.ok:
        raise RuntimeError(f"Конвертация некорректна: {problems} {report.details}")

    artifacts.update_meta(
        model_dir,
        onnx={
            "file": config.ONNX_FP32,
            "opset": 17,
            "size_kb": round(file_size_kb(onnx_path), 2),
            "max_abs_diff_vs_torch": report.max_abs_diff,
        },
    )
    logger.info(
        "Сохранено: %s (%.1f КБ), max|diff|=%.2e",
        onnx_path,
        file_size_kb(onnx_path),
        report.max_abs_diff,
    )
    return onnx_path


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--model-dir", default=config.MODELS_DIR)
    args = parser.parse_args()
    logging.basicConfig(
        level=logging.INFO, format="%(levelname)s %(name)s: %(message)s"
    )
    convert(Path(args.model_dir))


if __name__ == "__main__":
    main()
