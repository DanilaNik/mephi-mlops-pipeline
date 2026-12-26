"""Загрузка, очистка и разбиение датасета на train/test.

    python -m src.data.make_dataset data/raw/UCI_Credit_Card.csv data/processed

Флаг --download скачивает датасет с UCI, если файла ещё нет.
"""

import argparse
import io
import logging
import urllib.request
import zipfile
from pathlib import Path

import pandas as pd
import yaml
from sklearn.model_selection import train_test_split

from src import config

logger = logging.getLogger(__name__)

KAGGLE_URL = (
    "https://www.kaggle.com/datasets/uciml/default-of-credit-card-clients-dataset"
)
UCI_ZIP_URL = (
    "https://archive.ics.uci.edu/static/public/350/"
    "default+of+credit+card+clients.zip"
)
# В архиве UCI целевая колонка называется иначе, чем в версии на Kaggle.
UCI_TARGET_NAME = "default payment next month"


def fetch_archive(url: str = UCI_ZIP_URL, timeout: int = 60) -> bytes:
    """Скачивает zip-архив датасета."""
    with urllib.request.urlopen(url, timeout=timeout) as response:  # noqa: S310
        return response.read()


def parse_uci_archive(content: bytes) -> pd.DataFrame:
    """Читает xls из архива UCI (первая строка - служебные подписи X1..X23)."""
    with zipfile.ZipFile(io.BytesIO(content)) as archive:
        name = next(n for n in archive.namelist() if n.lower().endswith(".xls"))
        data = archive.read(name)
    return pd.read_excel(io.BytesIO(data), header=1, engine="xlrd")


def uci_to_csv_format(df: pd.DataFrame) -> pd.DataFrame:
    """Приводит имена колонок UCI к формату Kaggle-версии датасета."""
    return df.rename(columns={UCI_TARGET_NAME: config.TARGET})


def download_dataset(dest: str | Path, url: str = UCI_ZIP_URL) -> Path:
    """Скачивает датасет с UCI и сохраняет его в CSV по пути ``dest``."""
    dest = Path(dest)
    logger.info("Скачивание датасета: %s", url)
    df = uci_to_csv_format(parse_uci_archive(fetch_archive(url)))
    dest.parent.mkdir(parents=True, exist_ok=True)
    df.to_csv(dest, index=False)
    logger.info("Сохранено: %s (%d строк)", dest, len(df))
    return dest


def load_raw(path: str | Path) -> pd.DataFrame:
    """Читает сырой CSV. Если файла нет, подсказывает, где его взять."""
    path = Path(path)
    if not path.exists():
        raise FileNotFoundError(
            f"Файл {path} не найден. Выполните `dvc pull` или скачайте датасет "
            f"с Kaggle ({KAGGLE_URL}) и положите его в {path}."
        )
    return pd.read_csv(path)


def standardize_columns(df: pd.DataFrame) -> pd.DataFrame:
    """Переименовывает PAY_0 в PAY_1 (в датасете нет PAY_1) и удаляет ID."""
    df = df.copy()
    if config.LEGACY_PAY_COLUMN in df.columns and "PAY_1" not in df.columns:
        df = df.rename(columns={config.LEGACY_PAY_COLUMN: "PAY_1"})
    return df.drop(columns=[config.ID_COLUMN], errors="ignore")


def clean_categories(df: pd.DataFrame) -> pd.DataFrame:
    """Недокументированные категории: EDUCATION 0, 5, 6 -> 4; MARRIAGE 0 -> 3."""
    df = df.copy()
    if "EDUCATION" in df.columns:
        df["EDUCATION"] = df["EDUCATION"].replace({0: 4, 5: 4, 6: 4})
    if "MARRIAGE" in df.columns:
        df["MARRIAGE"] = df["MARRIAGE"].replace({0: 3})
    return df


def clean_dataset(df: pd.DataFrame) -> pd.DataFrame:
    """Полная первичная очистка: колонки, категории, пропуски в таргете."""
    df = standardize_columns(df)
    df = clean_categories(df)
    before = len(df)
    df = df.dropna(subset=[config.TARGET]).reset_index(drop=True)
    if len(df) != before:
        logger.warning("Удалено %d строк без таргета", before - len(df))
    df[config.TARGET] = df[config.TARGET].astype(int)
    return df


def split_dataset(
    df: pd.DataFrame, test_size: float, random_state: int
) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Стратифицированное разбиение на train/test по целевой переменной."""
    train, test = train_test_split(
        df,
        test_size=test_size,
        random_state=random_state,
        stratify=df[config.TARGET],
    )
    return train.reset_index(drop=True), test.reset_index(drop=True)


def prepare(
    raw_path: str | Path,
    output_dir: str | Path,
    test_size: float = 0.2,
    random_state: int = 42,
) -> tuple[Path, Path]:
    """Читает сырые данные, чистит, делит и сохраняет train.csv / test.csv."""
    df = clean_dataset(load_raw(raw_path))
    train, test = split_dataset(df, test_size, random_state)

    output_dir = Path(output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)
    train_path = output_dir / "train.csv"
    test_path = output_dir / "test.csv"
    train.to_csv(train_path, index=False)
    test.to_csv(test_path, index=False)
    logger.info(
        "train: %s (default rate %.3f), test: %s (default rate %.3f)",
        train.shape,
        train[config.TARGET].mean(),
        test.shape,
        test[config.TARGET].mean(),
    )
    return train_path, test_path


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("raw_path", help="Путь к сырому CSV")
    parser.add_argument("output_dir", help="Куда сохранить train.csv и test.csv")
    parser.add_argument("--params", default=str(config.PARAMS_PATH))
    parser.add_argument(
        "--download",
        action="store_true",
        help="Скачать датасет с UCI, если raw_path ещё не существует",
    )
    args = parser.parse_args()

    logging.basicConfig(level=logging.INFO, format="%(levelname)s: %(message)s")
    if args.download and not Path(args.raw_path).exists():
        download_dataset(args.raw_path)
    with open(args.params, encoding="utf-8") as f:
        params = yaml.safe_load(f)["prepare"]
    prepare(args.raw_path, args.output_dir, **params)


if __name__ == "__main__":
    main()
