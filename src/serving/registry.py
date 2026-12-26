"""Загрузка версий модели и маршрутизация запросов (A/B, shadow).

Версия модели - каталог с ``model.onnx`` (или другим вариантом), ``preprocessing.json``
и ``model_meta.json``. Сервис держит "champion" (основная модель) и, опционально,
"challenger" (кандидат). Кандидат может получать долю трафика (A/B-тест) или
работать в теневом режиме: считается на каждом запросе, но ответ клиенту не влияет.
"""

from __future__ import annotations

import hashlib
import json
import logging
import random
from dataclasses import dataclass
from pathlib import Path

import numpy as np
import onnxruntime as ort

from src import config
from src.serving.preprocess import Preprocessor

logger = logging.getLogger(__name__)


@dataclass
class ModelBundle:
    variant: str  # "champion" | "challenger"
    version: str
    threshold: float
    preprocessor: Preprocessor
    session: ort.InferenceSession
    onnx_file: str

    @classmethod
    def load(
        cls,
        model_dir: str | Path,
        variant: str = "champion",
        onnx_file: str = config.ONNX_FP32,
        threads: int | None = None,
    ) -> "ModelBundle":
        model_dir = Path(model_dir)
        meta = json.loads((model_dir / config.MODEL_META).read_text("utf-8"))
        opts = ort.SessionOptions()
        if threads:
            opts.intra_op_num_threads = threads
            opts.inter_op_num_threads = 1
        session = ort.InferenceSession(
            str(model_dir / onnx_file),
            sess_options=opts,
            providers=["CPUExecutionProvider"],
        )
        return cls(
            variant=variant,
            version=str(meta["model_version"]),
            threshold=float(meta["threshold"]),
            preprocessor=Preprocessor.load(model_dir / config.PREPROCESSING_JSON),
            session=session,
            onnx_file=onnx_file,
        )

    def predict_proba(self, rows: list[dict]) -> np.ndarray:
        features = self.preprocessor.transform_rows(rows)
        out = self.session.run(
            [config.ONNX_OUTPUT_NAME], {config.ONNX_INPUT_NAME: features}
        )[0]
        return out.reshape(-1)

    def decide(self, probability: float) -> int:
        return int(probability >= self.threshold)


class ModelRouter:
    """Выбирает модель для запроса: champion / challenger (A/B) + shadow."""

    def __init__(
        self,
        champion: ModelBundle,
        challenger: ModelBundle | None = None,
        challenger_share: float = 0.0,
        shadow: bool = False,
    ):
        if not 0.0 <= challenger_share <= 1.0:
            raise ValueError("challenger_share должен быть в [0, 1]")
        self.champion = champion
        self.challenger = challenger
        self.challenger_share = challenger_share if challenger else 0.0
        self.shadow = bool(shadow and challenger)

    def route(self, key: str | None = None) -> ModelBundle:
        """Для одного и того же ``key`` (client_id) всегда возвращает одну модель."""
        if self.challenger is None or self.challenger_share <= 0.0:
            return self.champion
        if key:
            bucket = int(hashlib.sha256(key.encode()).hexdigest()[:8], 16) / 0xFFFFFFFF
        else:
            bucket = random.random()
        return self.challenger if bucket < self.challenger_share else self.champion

    def shadow_model(self, served: ModelBundle) -> ModelBundle | None:
        """Теневая модель считается, только если ответ дала не она сама."""
        if self.shadow and served is self.champion:
            return self.challenger
        return None

    def info(self) -> dict:
        def describe(b: ModelBundle | None):
            if b is None:
                return None
            return {
                "version": b.version,
                "threshold": b.threshold,
                "onnx_file": b.onnx_file,
            }

        return {
            "champion": describe(self.champion),
            "challenger": describe(self.challenger),
            "challenger_share": self.challenger_share,
            "shadow": self.shadow,
        }
