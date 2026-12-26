"""Валидация корректности конвертации PyTorch -> ONNX.

    python scripts/model_training/validate_onnx.py

Проверки для каждого ONNX-файла каталога модели:
  * структура графа проходит ``onnx.checker``;
  * вход/выход: имена, dtype, динамический батч, выход в [0, 1] формы (N, 1);
  * на реальной тестовой выборке: max|diff| вероятностей, совпадение классов
    при рабочем пороге, разница ROC-AUC.
Для FP32 допуски строгие (atol=1e-5), для квантизованных/pruned-моделей
допускается небольшая потеря качества (см. ``optimize.max_auc_drop``).
Код возврата 1, если хотя бы одна проверка не пройдена: скрипт используется в CI.
"""

from __future__ import annotations

import argparse
import json
import logging
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import joblib  # noqa: E402
import numpy as np  # noqa: E402
import onnx  # noqa: E402
import pandas as pd  # noqa: E402
import yaml  # noqa: E402

from src import config  # noqa: E402
from src.nn import artifacts  # noqa: E402
from src.nn.export import (  # noqa: E402
    check_dynamic_batch,
    compare_models,
    make_session,
    onnx_predict,
)
from src.nn.train import load_xy, predict_proba  # noqa: E402

logger = logging.getLogger("validate_onnx")


def validate(
    model_dir: Path,
    test_path: Path,
    max_auc_drop: float = 0.005,
    max_rows: int | None = None,
) -> dict:
    meta = artifacts.load_meta(model_dir)
    threshold = float(meta["threshold"])
    pipeline = joblib.load(model_dir / config.PREPROCESSOR_PKL)
    X_df, y = load_xy(test_path)
    if max_rows:
        X_df, y = X_df.iloc[:max_rows], y[:max_rows]
    X = pipeline.transform(X_df).astype(np.float32)
    torch_model = artifacts.load_torch_model(model_dir)
    n_features = int(meta["n_features"])

    results: dict[str, dict] = {}
    # (файл, строгие допуски?, модель-эталон)
    candidates = [
        (config.ONNX_FP32, True, torch_model),
        (config.ONNX_INT8, False, torch_model),
        (config.ONNX_PRUNED, False, None),
        (config.ONNX_PRUNED_INT8, False, None),
    ]
    for filename, strict, reference in candidates:
        path = model_dir / filename
        if not path.exists():
            continue
        problems: list[str] = []
        onnx.checker.check_model(onnx.load(str(path)))
        session = make_session(path)
        inp, out = session.get_inputs()[0], session.get_outputs()[0]
        if inp.name != config.ONNX_INPUT_NAME or out.name != config.ONNX_OUTPUT_NAME:
            problems.append(f"неожиданные имена тензоров: {inp.name}/{out.name}")
        if "float" not in inp.type:
            problems.append(f"входной dtype {inp.type}, ожидался float")
        if inp.shape[1] != n_features:
            problems.append(f"ширина входа {inp.shape[1]} != {n_features}")
        problems += check_dynamic_batch(path, n_features)

        if reference is not None:
            report = compare_models(
                reference,
                path,
                X,
                y,
                threshold=threshold,
                atol=1e-5 if strict else 0.05,
                min_agreement=1.0 if strict else 0.97,
                max_auc_drop=1e-4 if strict else max_auc_drop,
            )
            problems += report.details or []
            entry = report.as_dict()
        else:
            # pruned-модель - другая сеть, эталон: качество исходной torch-модели
            from sklearn.metrics import roc_auc_score

            auc_ref = float(roc_auc_score(y, predict_proba(torch_model, X)))
            auc = float(roc_auc_score(y, onnx_predict(session, X)))
            if auc_ref - auc > max_auc_drop:
                problems.append(
                    f"ROC-AUC {auc_ref:.4f} -> {auc:.4f} (> {max_auc_drop})"
                )
            entry = {"auc_torch": auc_ref, "auc_onnx": auc}
        entry["ok"] = not problems
        entry["details"] = problems
        results[filename] = entry
        logger.info(
            "%-26s %s %s", filename, "OK " if not problems else "FAIL", problems
        )

    if config.ONNX_FP32 not in results:
        raise FileNotFoundError(f"{model_dir / config.ONNX_FP32} не найден")
    return {
        "ok": all(r["ok"] for r in results.values()),
        "model_version": meta["model_version"],
        "n_test_rows": int(len(y)),
        "results": results,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--model-dir", default=config.MODELS_DIR)
    parser.add_argument("--test", default=config.PROCESSED_DIR / "test.csv")
    parser.add_argument("--params", default=config.PARAMS_PATH)
    parser.add_argument("--max-rows", type=int, default=None)
    parser.add_argument("--report", default=config.REPORTS_DIR / "onnx_validation.json")
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(levelname)s: %(message)s")

    max_drop = yaml.safe_load(Path(args.params).read_text("utf-8"))["optimize"][
        "max_auc_drop"
    ]
    report = validate(Path(args.model_dir), Path(args.test), max_drop, args.max_rows)
    Path(args.report).parent.mkdir(parents=True, exist_ok=True)
    Path(args.report).write_text(json.dumps(report, indent=2), encoding="utf-8")
    pd.set_option("display.width", 160)
    print(json.dumps({k: v for k, v in report.items() if k != "results"}, indent=2))
    sys.exit(0 if report["ok"] else 1)


if __name__ == "__main__":
    main()
