# Runbook: реагирование на инциденты

Для каждого алерта из `monitoring/prometheus/rules.yaml` и `monitoring/loki/rules.yaml`: что значит, как проверить и что делать. Заголовки совпадают с именами алертов (на них ссылается `runbook_url`).

Переменные для примеров: `NS=credit-scoring-production` (или `-staging`), логи - Grafana -> дашборд «Credit Scoring: Logs».

## Быстрая диагностика (первые 5 минут)

```bash
kubectl -n $NS get pods,hpa,ingress
kubectl -n $NS describe deploy credit-scoring-api | tail -30
kubectl -n $NS logs deploy/credit-scoring-api --tail=100
kubectl -n $NS get events --sort-by=.lastTimestamp | tail -20
kubectl -n $NS rollout history deploy/credit-scoring-api
```

**Если проблема началась сразу после выкладки - сначала откат, потом разбирательство:**

```bash
NAMESPACE=$NS scripts/deploy/rollback.sh          # к предыдущей ревизии (убирает и canary)
# либо GitHub Actions -> Rollback (окружение, ревизия или образ)
```

Приоритеты: **critical** - реагировать сразу (дежурный), **warning** - в рабочее время / ML-команда, **info** - на ближайшем разборе.

## CreditScoringApiDown

Prometheus не видит ни одного пода API 2 минуты.

1. `kubectl -n $NS get pods`: есть ли поды и в каком статусе (`CrashLoopBackOff`, `ImagePullBackOff`, `Pending`).
2. `ImagePullBackOff` - тег образа не существует или у нод нет доступа к реестру (роль `container-registry.images.puller`).
3. `CrashLoopBackOff` - `kubectl logs --previous`. Частые причины: модель не найдена (см. [ModelLoadFailure](#modelloadfailure)), неверный `ONNX_FILE`.
4. `Pending` - нет ресурсов на нодах: `kubectl describe pod`, при необходимости увеличить `cpu_max_nodes` или освободить квоту.
5. Нет проблем в подах, но алерт горит - проверить ServiceMonitor и NetworkPolicy (Prometheus -> API:8000) и сам Prometheus (`up`).
6. Если причина - свежий релиз: откат.

## CreditScoringNotReady

Готово меньше реплик, чем требуется, 10+ минут. `kubectl -n $NS describe pod` -> события readiness-пробы; `/ready` отвечает 503, пока не загружена модель. Проверить нехватку ресурсов (`Pending`) и недавнюю выкладку (`rollout status`).

## CreditScoringPodRestarting

Больше 2 перезапусков за 15 минут. `kubectl describe pod` -> `Last State` (`OOMKilled` -> см. [CreditScoringHighMemory](#creditscoringhighmemory); `Error` -> логи `--previous`). Если перезапуски начались после релиза - откат.

## CreditScoringHighErrorRate

Доля 5xx на `/predict` > 2% 5 минут (critical).

1. Grafana «API»: какие статусы (503 - модель не загружена, 500 - исключение, 422 - не 5xx, это ошибки клиента).
2. Логи уровня ERROR (дашборд Logs или `{app_kubernetes_io_name="credit-scoring-api"} | level="ERROR"`).
3. Совпадает ли начало с выкладкой (аннотации/`rollout history`)? Тогда откат.
4. Если ошибка в одном поде - `kubectl delete pod` (будет пересоздан) и разобраться по логам.

## CreditScoringHighLatency

p95 > 250 мс 10 минут. В норме p50 < 1 мс, p95 в единицах мс. Проверить: CPU throttling подов (дашборд Infrastructure), HPA на максимуме ([HpaMaxedOut](#hpamaxedout)), нагрузку (RPS), недавний релиз, `ONNX_FILE`/`ORT_THREADS` (многопоточность на 1 vCPU замедляет). Лечение: поднять `maxReplicas`/CPU limit, откат релиза.

## CreditScoringNoTraffic

30 минут нет запросов `/predict` в production. Проверить: Ingress (`kubectl get ingress`, сертификат cert-manager), DNS, LoadBalancer (`kubectl -n ingress-nginx get svc`), NetworkPolicy, уведомить владельцев клиентов - возможна проблема на их стороне. Ночью может быть нормой - порог можно скорректировать.

## CanaryWorseThanStable

Canary даёт больше ошибок, чем stable (+1 п.п.). `canary_rollout.sh` сам откатит релиз; убедитесь: `kubectl -n $NS get deploy | grep canary` (должен исчезнуть), `kubectl -n $NS get virtualservice credit-scoring-api -o yaml` (веса 100/0). Если не откатился - `scripts/deploy/rollback.sh`. Разбор: логи canary-подов (`version=canary`), сравнение образов.

## CreditScoringHighCpu

Под использует > 90% CPU limit 15 минут. Проверить RPS и HPA; если HPA на максимуме - [HpaMaxedOut](#hpamaxedout). Если RPS низкий, а CPU высокий - регрессия (профилирование, откат). Ориентир: один под (1 vCPU) выдерживает ~2.5 тыс. RPS на ноутбуке (`docs/benchmarks.md`).

## CreditScoringHighMemory

Память пода > 85% лимита (также срабатывает правило по логам об OOM). Типичная причина - слишком большие `/predict/batch` или утечка. Временно: увеличить `limits.memory` в `deployment-api.yaml`; постоянно: ограничить размер батча, проверить версию модели.

## HpaMaxedOut

HPA на максимуме реплик 20 минут. Увеличить `maxReplicas` в overlay (production 12) и убедиться, что node group может масштабироваться (`cpu_max_nodes`), либо сократить нагрузку/включить кеш Redis.

## NodeNotReady

Нода `NotReady` 5 минут (critical). `kubectl describe node`; в консоли Yandex Cloud - статус node group. Поды переедут автоматически (PDB и topology spread сохраняют доступность). Если нода не восстанавливается - `kubectl drain` и пересоздание ноды в консоли/через Terraform.

## NodeDiskPressure

Диск ноды > 85%. Чистка неиспользуемых образов (kubelet делает это сам при достижении порога), проверка логов контейнеров, увеличение `cpu_disk_size` в node group.

## DataDriftDetected

Доля дрейфующих признаков > 20% (PSI > 0.2) 30 минут.

1. Grafana «Model and Drift»: топ-10 признаков по PSI; HTML-отчёт `drift_report.html` в `s3://<monitoring>/monitoring/drift/`.
2. Определить причину: изменился канал привлечения клиентов, ошибка в источнике данных (например, поменялись единицы измерения, `PAY_*`), сезонность.
3. Если это ошибка источника - чинить источник, а не модель. Если реальный сдвиг - убедиться по [ModelPerformanceDecay](#modelperformancedecay), что качество падает, и запускать переобучение (см. [RetrainRecommended](#retrainrecommended)).

## PredictionDriftDetected

Распределение предсказанных вероятностей сместилось (PSI > 0.2). Обычно следствие data drift; если дрифта признаков нет - проверить, не изменилась ли версия модели/порог (`model_info`), не включился ли A/B (долю challenger).

## ConceptDriftDetected

Входы стабильны, но связь признаков с дефолтом изменилась (на размеченных данных). Нужны свежие метки: проверить, что `/feedback` приходит (`feedback_total`). Решение - переобучение на свежих данных; если метки аномальны (например, массово нули) - сначала проверить процесс разметки.

## ModelPerformanceDecay

ROC-AUC упал более чем на 0.03 относительно эталона (critical для ML-команды). Варианты: (а) запустить DAG `credit_scoring_retraining` с `force_retrain=true`; (б) если деградация началась после выкладки модели - откатить образ на предыдущий тег (`registry/history/<версия>` хранит прежний champion); (в) временно усилить ручную проверку решений.

## RetrainRecommended

Мониторинг рекомендует переобучение. Airflow: DAG `credit_scoring_retraining` -> Trigger (по расписанию сработает в понедельник). Следить: quality gate (`registry/candidates/<run>/gate/candidate_gate.json`), затем `model-release.yml` -> canary. Если gate не пройден: смотрите причины в отчёте - модель не лучше текущей; данные для обучения могут быть недостаточными или метки шумными.

## DriftMonitorStale

Расчёт дрифта не обновлялся 3 часа или падает. `kubectl -n $NS logs deploy/drift-exporter`: типичные причины - нет доступа к бакету мониторинга (ключи, [AuthOrS3AccessErrors](#authors3accesserrors)), пустой журнал предсказаний (нет трафика), нехватка памяти (Evidently; в манифесте запрошено 512 Мб).

## ShadowModelDisagreement

Shadow-модель расходится с основной в > 20% решений. Информационный алерт: если модель - кандидат на замену, изучить расхождения (журнал предсказаний содержит `shadow_probability`) и решить, продвигать ли. Если shadow не используется, отключить `SHADOW_MODE`.

## PredictionCacheLowHitRate

Hit rate Redis-кеша < 5% час. На разнородном трафике кеш не нужен: отключить компонент `redis` в overlay (или оставить для повторяющихся запросов). Проверить также, что `REDIS_URL` корректен (в логах «Redis get failed»).

## ApiErrorLogsBurst

Всплеск ERROR-логов API (> 20 за 5 минут). Открыть дашборд Logs, сгруппировать по сообщению. Часто предшествует [CreditScoringHighErrorRate](#creditscoringhigherrorrate).

## ModelLoadFailure

API не смог загрузить модель (в логах «model files not found»). Проверить: образ собран с моделью (`MODEL_SOURCE`), `MODEL_DIR` и `ONNX_FILE` в ConfigMap указывают на существующие файлы (`kubectl exec ... ls /app/models/trained`). Откат на предыдущий образ.

## AuthOrS3AccessErrors

`AccessDenied`/`InvalidAccessKeyId` в логах. Проверить Secret `credit-scoring-secrets` (`kubectl -n $NS get secret ... -o jsonpath` - не выводить в публичные каналы), срок действия и роли статического ключа сервисного аккаунта в Yandex Cloud; при ротации ключей - обновить секреты в GitHub и выполнить `scripts/deploy/create_secrets.sh`, затем `kubectl rollout restart`.

## После инцидента

1. Записать хронологию, причину и действия (шаблон: что случилось, влияние, время обнаружения/устранения, причина, что делаем, чтобы не повторилось).
2. Если алерт был шумным или пришёл поздно - поправить порог в `monitoring/prometheus/rules.yaml`.
3. Если причина - релиз без достаточных проверок - добавить тест или шаг в CI.
