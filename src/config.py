"""Общие константы проекта: пути и описание признаков."""

from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]

RAW_DATA_PATH = PROJECT_ROOT / "data" / "raw" / "UCI_Credit_Card.csv"
PROCESSED_DIR = PROJECT_ROOT / "data" / "processed"
SAMPLE_DATA_PATH = PROJECT_ROOT / "data" / "sample" / "UCI_Credit_Card_sample.csv"
EXPECTATIONS_DIR = PROJECT_ROOT / "data" / "expectations"
PARAMS_PATH = PROJECT_ROOT / "params.yaml"
REPORTS_DIR = PROJECT_ROOT / "reports"

# Артефакты модели (версионируются DVC). Каждая "версия" модели - это каталог
# с одинаковым набором файлов, поэтому champion/challenger - просто два каталога.
MODELS_DIR = PROJECT_ROOT / "models" / "trained"
PREPROCESSOR_PKL = "preprocessor.joblib"  # sklearn-пайплайн признаков (для обучения)
PREPROCESSING_JSON = "preprocessing.json"  # те же преобразования для numpy-сервинга
TORCH_WEIGHTS = "model.pt"  # PyTorch (исходная модель)
ONNX_FP32 = "model.onnx"
ONNX_INT8 = "model_int8.onnx"
ONNX_PRUNED = "model_pruned.onnx"
ONNX_PRUNED_INT8 = "model_pruned_int8.onnx"
MODEL_META = "model_meta.json"

# Имена тензоров ONNX-модели
ONNX_INPUT_NAME = "float_input"
ONNX_OUTPUT_NAME = "probability"

TARGET = "default.payment.next.month"
ID_COLUMN = "ID"

# В исходном датасете колонка называется PAY_0, хотя соответствует PAY_1.
LEGACY_PAY_COLUMN = "PAY_0"

PAY_COLUMNS = [f"PAY_{i}" for i in range(1, 7)]
BILL_COLUMNS = [f"BILL_AMT{i}" for i in range(1, 7)]
PAY_AMT_COLUMNS = [f"PAY_AMT{i}" for i in range(1, 7)]

CATEGORICAL_RAW = ["SEX", "EDUCATION", "MARRIAGE"]

# Все признаки, которые должен передать клиент (после стандартизации колонок).
RAW_FEATURES = [
    "LIMIT_BAL",
    "SEX",
    "EDUCATION",
    "MARRIAGE",
    "AGE",
    *PAY_COLUMNS,
    *BILL_COLUMNS,
    *PAY_AMT_COLUMNS,
]

# Признаки, создаваемые в src/features/build_features.py
ENGINEERED_NUMERIC = [
    "PAY_MEAN",
    "PAY_MAX",
    "N_DELAYS",
    "BILL_MEAN",
    "BILL_TREND",
    "PAY_AMT_SUM",
    "PAY_AMT_MEAN",
    "UTILIZATION_1",
    "UTILIZATION_MEAN",
    "PAYMENT_RATIO",
]
ENGINEERED_CATEGORICAL = ["AGE_BIN"]

CATEGORICAL_FEATURES = CATEGORICAL_RAW + ENGINEERED_CATEGORICAL
NUMERIC_FEATURES = [
    c for c in RAW_FEATURES if c not in CATEGORICAL_RAW
] + ENGINEERED_NUMERIC

# Ключевые признаки для мониторинга дрифта
DRIFT_FEATURES = [
    "LIMIT_BAL",
    "AGE",
    "PAY_1",
    "BILL_AMT1",
    "PAY_AMT1",
    "UTILIZATION_1",
]
