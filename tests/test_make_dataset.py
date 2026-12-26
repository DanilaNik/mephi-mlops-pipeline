import pandas as pd
import pytest

from src import config
from src.data import make_dataset as md


def test_standardize_columns_renames_pay0_and_drops_id(raw_sample):
    result = md.standardize_columns(raw_sample)
    assert "PAY_1" in result.columns
    assert "PAY_0" not in result.columns
    assert "ID" not in result.columns
    # исходный DataFrame не изменяется
    assert "PAY_0" in raw_sample.columns


def test_standardize_columns_is_idempotent(raw_sample):
    once = md.standardize_columns(raw_sample)
    twice = md.standardize_columns(once)
    pd.testing.assert_frame_equal(once, twice)


def test_clean_categories_merges_undocumented_values():
    df = pd.DataFrame({"EDUCATION": [0, 1, 4, 5, 6], "MARRIAGE": [0, 1, 2, 3, 0]})
    result = md.clean_categories(df)
    assert result["EDUCATION"].tolist() == [4, 1, 4, 4, 4]
    assert result["MARRIAGE"].tolist() == [3, 1, 2, 3, 3]


def test_clean_dataset_has_expected_schema(clean_sample):
    expected = set(config.RAW_FEATURES) | {config.TARGET}
    assert set(clean_sample.columns) == expected
    assert set(clean_sample["EDUCATION"].unique()) <= {1, 2, 3, 4}
    assert set(clean_sample["MARRIAGE"].unique()) <= {1, 2, 3}
    assert clean_sample[config.TARGET].isin([0, 1]).all()


def test_clean_dataset_drops_rows_without_target(raw_sample):
    broken = raw_sample.copy()
    broken.loc[:4, config.TARGET] = None
    result = md.clean_dataset(broken)
    assert len(result) == len(raw_sample) - 5


def test_split_is_stratified_and_disjoint(clean_sample):
    train, test = md.split_dataset(clean_sample, test_size=0.2, random_state=42)
    assert len(train) + len(test) == len(clean_sample)
    assert len(test) == pytest.approx(0.2 * len(clean_sample), abs=1)
    assert train[config.TARGET].mean() == pytest.approx(
        test[config.TARGET].mean(), abs=0.02
    )


def test_split_is_reproducible(clean_sample):
    a_train, _ = md.split_dataset(clean_sample, 0.2, 7)
    b_train, _ = md.split_dataset(clean_sample, 0.2, 7)
    pd.testing.assert_frame_equal(a_train, b_train)


def test_prepare_writes_files(tmp_path):
    train_path, test_path = md.prepare(config.SAMPLE_DATA_PATH, tmp_path)
    assert train_path.exists() and test_path.exists()
    assert "PAY_1" in pd.read_csv(train_path).columns


def test_load_raw_missing_file_gives_hint(tmp_path):
    with pytest.raises(FileNotFoundError, match="dvc pull"):
        md.load_raw(tmp_path / "missing.csv")


def test_uci_to_csv_format_renames_target_column(raw_sample):
    uci_like = raw_sample.rename(columns={config.TARGET: md.UCI_TARGET_NAME})
    result = md.uci_to_csv_format(uci_like)
    assert config.TARGET in result.columns
    assert md.UCI_TARGET_NAME not in result.columns


def test_download_dataset_saves_csv_in_kaggle_format(tmp_path, raw_sample, monkeypatch):
    uci_like = raw_sample.rename(columns={config.TARGET: md.UCI_TARGET_NAME})
    monkeypatch.setattr(md, "fetch_archive", lambda url: b"fake-zip")
    monkeypatch.setattr(md, "parse_uci_archive", lambda content: uci_like)

    path = md.download_dataset(tmp_path / "nested" / "raw.csv")

    pd.testing.assert_frame_equal(pd.read_csv(path), raw_sample)


@pytest.mark.parametrize("file_exists, expected_calls", [(False, 1), (True, 0)])
def test_cli_downloads_only_when_file_is_missing(
    tmp_path, raw_sample, monkeypatch, file_exists, expected_calls
):
    raw_path = tmp_path / "raw.csv"
    if file_exists:
        raw_sample.to_csv(raw_path, index=False)
    calls = []

    def fake_download(dest):
        calls.append(dest)
        raw_sample.to_csv(dest, index=False)

    monkeypatch.setattr(md, "download_dataset", fake_download)
    monkeypatch.setattr(
        "sys.argv",
        ["make_dataset", str(raw_path), str(tmp_path / "out"), "--download"],
    )

    md.main()

    assert len(calls) == expected_calls
    assert (tmp_path / "out" / "train.csv").exists()
