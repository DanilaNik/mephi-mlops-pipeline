"""Валидация данных с помощью Great Expectations.

    python -m src.data.validation data/raw/UCI_Credit_Card.csv
    python -m src.data.validation --save-suite   # сохранить suite в data/expectations

Код возврата 1, если хотя бы одна проверка не пройдена.
"""

import argparse
import json
import logging
import sys
from dataclasses import asdict, dataclass, field
from pathlib import Path

import great_expectations as gx
import great_expectations.expectations as gxe
import pandas as pd

from src import config
from src.data.make_dataset import load_raw, standardize_columns

logger = logging.getLogger(__name__)

SUITE_NAME = "credit_data_suite"
SUITE_PATH = config.EXPECTATIONS_DIR / f"{SUITE_NAME}.json"

NUMERIC_TYPES = ["int64", "int32", "float64"]

# Допустимые наборы значений категориальных/порядковых признаков.
# EDUCATION 0, 5, 6 и MARRIAGE 0 присутствуют в исходных данных
# (недокументированные категории) и устраняются на этапе очистки.
VALUE_SETS = {
    "SEX": [1, 2],
    "EDUCATION": [0, 1, 2, 3, 4, 5, 6],
    "MARRIAGE": [0, 1, 2, 3],
    **{col: list(range(-2, 9)) for col in config.PAY_COLUMNS},
    config.TARGET: [0, 1],
}

# Допустимые диапазоны числовых признаков (min, max).
VALUE_RANGES = {
    "LIMIT_BAL": (1, 2_000_000),
    "AGE": (18, 100),
    **{col: (-500_000, 2_000_000) for col in config.BILL_COLUMNS},
    **{col: (0, 2_000_000) for col in config.PAY_AMT_COLUMNS},
}

MIN_ROWS = 100
# Ожидаемая доля дефолтов (в исходном датасете ~22%).
DEFAULT_RATE_RANGE = (0.10, 0.50)


class DataValidationError(Exception):
    """Данные не прошли валидацию Great Expectations."""


@dataclass
class ValidationReport:
    success: bool
    n_checks: int
    n_failed: int
    n_rows: int
    failures: list[dict] = field(default_factory=list)

    def to_dict(self) -> dict:
        return asdict(self)

    def summary(self) -> str:
        if self.success:
            return f"OK: {self.n_checks} проверок пройдено ({self.n_rows} строк)"
        lines = [f"FAILED: {self.n_failed} из {self.n_checks} проверок не пройдено"]
        for f in self.failures:
            lines.append(
                f"  - {f['expectation']} [{f['column'] or 'table'}]: {f['details']}"
            )
        return "\n".join(lines)


def build_expectations() -> list:
    """Список ожиданий для датасета (схема, типы, пропуски, диапазоны)."""
    expectations = [gxe.ExpectTableRowCountToBeBetween(min_value=MIN_ROWS)]

    for column in [*config.RAW_FEATURES, config.TARGET]:
        # Наличие колонки, отсутствие пропусков и числовой тип.
        expectations += [
            gxe.ExpectColumnToExist(column=column),
            gxe.ExpectColumnValuesToNotBeNull(column=column),
            gxe.ExpectColumnValuesToBeInTypeList(
                column=column, type_list=NUMERIC_TYPES
            ),
        ]

    for column, (low, high) in VALUE_RANGES.items():
        expectations.append(
            gxe.ExpectColumnValuesToBeBetween(
                column=column, min_value=low, max_value=high
            )
        )
    for column, values in VALUE_SETS.items():
        expectations.append(
            gxe.ExpectColumnValuesToBeInSet(column=column, value_set=values)
        )

    expectations.append(
        gxe.ExpectColumnMeanToBeBetween(
            column=config.TARGET,
            min_value=DEFAULT_RATE_RANGE[0],
            max_value=DEFAULT_RATE_RANGE[1],
        )
    )
    return expectations


def _new_context():
    context = gx.get_context(mode="ephemeral")
    context.variables.progress_bars = {"globally": False, "metric_calculations": False}
    return context


def build_expectation_suite() -> gx.ExpectationSuite:
    """Создаёт ``ExpectationSuite`` (требует активного контекста GX)."""
    _new_context()
    suite = gx.ExpectationSuite(name=SUITE_NAME)
    for expectation in build_expectations():
        suite.add_expectation(expectation)
    return suite


def save_suite(path: str | Path = SUITE_PATH) -> Path:
    """Сохраняет suite в JSON, чтобы правила версионировались вместе с кодом."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(build_expectation_suite().to_json_dict(), f, indent=2)
        f.write("\n")
    return path


def _describe_failure(result) -> dict:
    cfg = result.expectation_config
    res = result.result or {}
    exc = result.exception_info or {}
    details = {}
    for key in ("observed_value", "unexpected_count", "partial_unexpected_list"):
        value = res.get(key)
        if value is None or (hasattr(value, "__len__") and len(value) == 0):
            continue
        details[key] = value
    if any(v.get("raised_exception") for v in exc.values() if isinstance(v, dict)):
        details["error"] = "ошибка при вычислении (колонка отсутствует?)"
    return {
        "expectation": cfg.type,
        "column": cfg.kwargs.get("column"),
        "details": json.dumps(details, default=str, ensure_ascii=False),
    }


def validate_dataframe(df: pd.DataFrame) -> ValidationReport:
    """Проверяет DataFrame по suite и возвращает отчёт (без исключений)."""
    df = standardize_columns(df)
    context = _new_context()
    suite = gx.ExpectationSuite(name=SUITE_NAME)
    for expectation in build_expectations():
        suite.add_expectation(expectation)

    source = context.data_sources.add_pandas("credit_pandas")
    asset = source.add_dataframe_asset("credit_df")
    batch_definition = asset.add_batch_definition_whole_dataframe("whole_df")
    batch = batch_definition.get_batch(batch_parameters={"dataframe": df})
    result = batch.validate(suite)

    failures = [_describe_failure(r) for r in result.results if not r.success]
    return ValidationReport(
        success=bool(result.success),
        n_checks=len(result.results),
        n_failed=len(failures),
        n_rows=len(df),
        failures=failures,
    )


def assert_valid(df: pd.DataFrame) -> ValidationReport:
    """Как ``validate_dataframe``, но бросает исключение при нарушениях."""
    report = validate_dataframe(df)
    if not report.success:
        raise DataValidationError(report.summary())
    return report


def validate_file(path: str | Path) -> ValidationReport:
    return validate_dataframe(load_raw(path))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("data_path", nargs="?", help="CSV-файл для проверки")
    parser.add_argument("--report", help="Куда сохранить JSON-отчёт")
    parser.add_argument(
        "--save-suite", action="store_true", help="Сохранить suite в data/expectations"
    )
    args = parser.parse_args(argv)

    logging.basicConfig(level=logging.INFO, format="%(message)s")
    if args.save_suite:
        logger.info("Suite сохранён: %s", save_suite())
    if not args.data_path:
        return 0

    report = validate_file(args.data_path)
    logger.info(report.summary())
    if args.report:
        Path(args.report).parent.mkdir(parents=True, exist_ok=True)
        with open(args.report, "w", encoding="utf-8") as f:
            json.dump(report.to_dict(), f, indent=2, ensure_ascii=False)
            f.write("\n")
    return 0 if report.success else 1


if __name__ == "__main__":
    sys.exit(main())
