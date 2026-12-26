"""Чтение и запись артефактов модели (каталог версии модели)."""

from __future__ import annotations

import hashlib
import json
from datetime import datetime, timezone
from pathlib import Path

import torch

from src import config
from src.nn.model import CreditNet


def save_torch_model(model: CreditNet, model_dir: str | Path) -> Path:
    path = Path(model_dir) / config.TORCH_WEIGHTS
    path.parent.mkdir(parents=True, exist_ok=True)
    torch.save({"config": model.config(), "state_dict": model.state_dict()}, path)
    return path


def load_torch_model(model_dir: str | Path, name: str | None = None) -> CreditNet:
    path = Path(model_dir) / (name or config.TORCH_WEIGHTS)
    checkpoint = torch.load(path, map_location="cpu", weights_only=True)
    model = CreditNet.from_config(checkpoint["config"])
    model.load_state_dict(checkpoint["state_dict"])
    return model.eval()


def load_meta(model_dir: str | Path) -> dict:
    return json.loads((Path(model_dir) / config.MODEL_META).read_text("utf-8"))


def update_meta(model_dir: str | Path, **fields) -> dict:
    meta = load_meta(model_dir)
    meta.update(fields)
    (Path(model_dir) / config.MODEL_META).write_text(
        json.dumps(meta, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
    )
    return meta


def make_version(weights_path: str | Path) -> str:
    """Версия модели: дата обучения + короткий хэш весов."""
    digest = hashlib.sha256(Path(weights_path).read_bytes()).hexdigest()[:8]
    return f"{datetime.now(timezone.utc):%Y%m%d}-{digest}"
