import numpy as np
import pytest
import torch

from src import config
from src.nn import artifacts
from src.nn.export import (
    check_dynamic_batch,
    compare_models,
    export_onnx,
    make_session,
    onnx_predict,
    quantize_dynamic_int8,
    torch_predict,
)
from src.nn.model import CreditNet, count_parameters, fuse_batchnorm, prune_hidden_units


@pytest.fixture()
def net():
    torch.manual_seed(0)
    model = CreditNet(12, (16, 8), dropout=0.1)
    # прогрев статистик BatchNorm, чтобы eval-режим отличался от init
    model.train()
    for _ in range(5):
        model(torch.randn(64, 12))
    return model.eval()


def test_forward_returns_logit_column(net):
    assert net(torch.randn(5, 12)).shape == (5, 1)


def test_config_roundtrip(net):
    clone = CreditNet.from_config(net.config())
    assert clone.hidden_sizes == net.hidden_sizes
    assert count_parameters(clone) == count_parameters(net)


def test_fuse_batchnorm_is_equivalent(net):
    x = torch.randn(32, 12)
    with torch.no_grad():
        assert torch.allclose(net(x), fuse_batchnorm(net)(x), atol=1e-5)


def test_prune_zero_ratio_keeps_outputs(net):
    pruned = prune_hidden_units(net, 0.0)
    x = torch.randn(10, 12)
    with torch.no_grad():
        assert torch.allclose(net(x), pruned.eval()(x), atol=1e-6)


def test_prune_reduces_size(net):
    pruned = prune_hidden_units(net, 0.5)
    assert pruned.hidden_sizes == (8, 4)
    assert count_parameters(pruned) < count_parameters(net)
    assert pruned.eval()(torch.randn(3, 12)).shape == (3, 1)


def test_prune_validates_ratio(net):
    with pytest.raises(ValueError):
        prune_hidden_units(net, 1.0)


def test_onnx_matches_torch(net, tmp_path):
    path = export_onnx(net, tmp_path / "m.onnx")
    X = np.random.default_rng(1).normal(size=(200, 12)).astype(np.float32)
    report = compare_models(net, path, X)
    assert report.ok, report.details
    assert report.max_abs_diff < 1e-5
    assert check_dynamic_batch(path, 12) == []


def test_quantized_model_stays_close(net, tmp_path):
    fp32 = export_onnx(net, tmp_path / "m.onnx")
    int8 = quantize_dynamic_int8(fp32, tmp_path / "m8.onnx")
    X = np.random.default_rng(2).normal(size=(200, 12)).astype(np.float32)
    diff = np.abs(
        onnx_predict(make_session(fp32), X) - onnx_predict(make_session(int8), X)
    )
    assert diff.max() < 0.05


def test_trained_artifacts_are_consistent(trained_model_dir):
    meta = artifacts.load_meta(trained_model_dir)
    for name in (
        config.TORCH_WEIGHTS,
        config.ONNX_FP32,
        config.PREPROCESSING_JSON,
        config.PREPROCESSOR_PKL,
    ):
        assert (trained_model_dir / name).exists()
    assert 0 < meta["threshold"] < 1
    model = artifacts.load_torch_model(trained_model_dir)
    X = np.zeros((3, meta["n_features"]), dtype=np.float32)
    session = make_session(trained_model_dir / config.ONNX_FP32)
    assert np.allclose(torch_predict(model, X), onnx_predict(session, X), atol=1e-5)
