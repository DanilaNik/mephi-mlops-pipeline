"""Общие фикстуры: небольшая стратифицированная выборка реального датасета."""

import pandas as pd
import pytest

from src import config
from src.data.make_dataset import clean_dataset
from src.models.pipeline import create_pipeline


@pytest.fixture(scope="session")
def raw_sample() -> pd.DataFrame:
    """Сырые данные в исходном формате (с ID и PAY_0)."""
    return pd.read_csv(config.SAMPLE_DATA_PATH)


@pytest.fixture(scope="session")
def clean_sample(raw_sample) -> pd.DataFrame:
    return clean_dataset(raw_sample)


@pytest.fixture(scope="session")
def features(clean_sample) -> pd.DataFrame:
    return clean_sample[config.RAW_FEATURES]


@pytest.fixture(scope="session")
def target(clean_sample) -> pd.Series:
    return clean_sample[config.TARGET]


@pytest.fixture(scope="session")
def fitted_pipeline(features, target):
    """Быстро обученный пайплайн (малое число деревьев) для тестов."""
    pipeline = create_pipeline(
        "gradient_boosting", {"n_estimators": 10, "max_depth": 2, "random_state": 0}
    )
    return pipeline.fit(features, target)


@pytest.fixture(scope="session")
def trained_model_dir(clean_sample, tmp_path_factory):
    """Каталог версии модели, обученной на маленькой выборке (несколько эпох)."""
    import yaml

    from scripts.model_training.onnx_conversion import convert
    from scripts.model_training.train_models import train
    from src.data.make_dataset import split_dataset

    root = tmp_path_factory.mktemp("model_artifacts")
    train_df, test_df = split_dataset(clean_sample, 0.25, 0)
    train_df.to_csv(root / "train.csv", index=False)
    test_df.to_csv(root / "test.csv", index=False)
    params = yaml.safe_load(config.PARAMS_PATH.read_text(encoding="utf-8"))
    params["train"].update({"max_epochs": 4, "patience": 2, "baseline": False})
    (root / "params.yaml").write_text(yaml.safe_dump(params), encoding="utf-8")

    out = root / "model"
    train(
        root / "train.csv",
        root / "test.csv",
        root / "params.yaml",
        out,
        use_mlflow=False,
    )
    convert(out)
    return out
