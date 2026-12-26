# Основные команды проекта. Нужен активированный venv (или PATH с .venv/bin).
PYTHON ?= python
.PHONY: install model test lint fmt serve load-test benchmark drift-demo up down dashboards k8s-validate tf-validate

install:                ## зависимости для разработки
	$(PYTHON) -m pip install --extra-index-url https://download.pytorch.org/whl/cpu -r requirements.txt

model:                  ## данные -> обучение -> ONNX -> оптимизация -> валидация (DVC)
	dvc repro

test:
	pytest --cov=src --cov=scripts --cov-report=term-missing

lint:
	black --check .
	flake8 .

fmt:
	black .

serve:                  ## API локально на :8000
	uvicorn src.api.app:app --reload --port 8000

load-test:              ## нагрузочный тест с автозапуском uvicorn (1/2/4 воркера)
	$(PYTHON) scripts/benchmark/load_test.py --spawn --workers 1 2 4 --concurrency 1 16 64

benchmark:              ## бенчмарк torch / ONNX / INT8 / pruned
	$(PYTHON) scripts/benchmark/benchmark_inference.py

drift-demo:             ## офлайн-демо мониторинга дрифта на синтетическом трафике
	$(PYTHON) scripts/simulate_traffic.py --offline --log-dir logs --scenario both -n 3000
	$(PYTHON) -m src.monitoring.drift_monitor --predictions logs --once

up:                     ## локальный стенд: API + frontend + Redis + Prometheus + Grafana + Loki
	docker compose up --build -d

down:
	docker compose down -v

dashboards:             ## перегенерировать Grafana-дашборды
	$(PYTHON) monitoring/grafana/generate_dashboards.py

k8s-validate:           ## kustomize build всех overlay
	kubectl kustomize deployment/kubernetes/overlays/staging >/dev/null
	kubectl kustomize deployment/kubernetes/overlays/production >/dev/null
	kubectl kustomize deployment/istio >/dev/null
	kubectl kustomize monitoring >/dev/null

tf-validate:
	terraform fmt -check -recursive infrastructure
	for d in infrastructure/bootstrap infrastructure/environments/*; do \
	  terraform -chdir=$$d init -backend=false -input=false >/dev/null && terraform -chdir=$$d validate; \
	done
