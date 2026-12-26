"""Реестр моделей в Object Storage: загрузка и выгрузка каталога с артефактами.

    model_store.py push models/candidate s3://bucket/registry/candidates/<id>/model
    model_store.py pull s3://bucket/registry/champion models/champion
    model_store.py exists s3://bucket/registry/champion      # код возврата 0 / 1
    model_store.py copy s3://b/registry/candidates/<id>/model s3://b/registry/champion

Структура реестра:
    registry/champion/                  текущая боевая модель (после успешного релиза)
    registry/candidates/<run>/model/    кандидаты переобучения
    registry/candidates/<run>/data/     тестовые выборки прогона (для quality gate)
    registry/history/<model_version>/   архив прежних champion (для model rollback)
Эндпоинт берётся из S3_ENDPOINT_URL, ключи - из AWS_ACCESS_KEY_ID/AWS_SECRET_ACCESS_KEY.
"""

from __future__ import annotations

import argparse
import logging
import os
import sys
from pathlib import Path

logger = logging.getLogger("model_store")


def _client():
    import boto3

    return boto3.client("s3", endpoint_url=os.getenv("S3_ENDPOINT_URL"))


def split_uri(uri: str) -> tuple[str, str]:
    if not uri.startswith("s3://"):
        raise ValueError(f"ожидается s3://bucket/prefix, получено {uri!r}")
    bucket, _, prefix = uri.removeprefix("s3://").partition("/")
    return bucket, prefix.strip("/")


def list_keys(uri: str, client=None) -> list[str]:
    client = client or _client()
    bucket, prefix = split_uri(uri)
    keys: list[str] = []
    for page in client.get_paginator("list_objects_v2").paginate(
        Bucket=bucket, Prefix=prefix + "/"
    ):
        keys += [o["Key"] for o in page.get("Contents", [])]
    return keys


def exists(uri: str, client=None) -> bool:
    return bool(list_keys(uri, client))


def push(local_dir: Path, uri: str, client=None) -> int:
    client = client or _client()
    bucket, prefix = split_uri(uri)
    count = 0
    for file in sorted(Path(local_dir).rglob("*")):
        if file.is_file():
            key = f"{prefix}/{file.relative_to(local_dir).as_posix()}"
            client.upload_file(str(file), bucket, key)
            count += 1
    logger.info("загружено %d файлов в %s", count, uri)
    return count


def pull(uri: str, local_dir: Path, client=None) -> int:
    client = client or _client()
    bucket, prefix = split_uri(uri)
    keys = list_keys(uri, client)
    if not keys:
        raise FileNotFoundError(f"в {uri} нет объектов")
    for key in keys:
        target = Path(local_dir) / key[len(prefix) :].lstrip("/")
        target.parent.mkdir(parents=True, exist_ok=True)
        client.download_file(bucket, key, str(target))
    logger.info("скачано %d файлов из %s в %s", len(keys), uri, local_dir)
    return len(keys)


def copy(src_uri: str, dst_uri: str, client=None) -> int:
    client = client or _client()
    src_bucket, src_prefix = split_uri(src_uri)
    dst_bucket, dst_prefix = split_uri(dst_uri)
    keys = list_keys(src_uri, client)
    if not keys:
        raise FileNotFoundError(f"в {src_uri} нет объектов")
    # champion заменяется целиком: сначала удаляем старые файлы, которых нет в новой версии
    for old in list_keys(dst_uri, client):
        client.delete_object(Bucket=dst_bucket, Key=old)
    for key in keys:
        target = f"{dst_prefix}/{key[len(src_prefix):].lstrip('/')}"
        client.copy_object(
            Bucket=dst_bucket,
            Key=target,
            CopySource={"Bucket": src_bucket, "Key": key},
        )
    logger.info("скопировано %d файлов: %s -> %s", len(keys), src_uri, dst_uri)
    return len(keys)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = parser.add_subparsers(dest="cmd", required=True)
    p_push = sub.add_parser("push")
    p_push.add_argument("local_dir")
    p_push.add_argument("uri")
    p_pull = sub.add_parser("pull")
    p_pull.add_argument("uri")
    p_pull.add_argument("local_dir")
    p_exists = sub.add_parser("exists")
    p_exists.add_argument("uri")
    p_copy = sub.add_parser("copy")
    p_copy.add_argument("src_uri")
    p_copy.add_argument("dst_uri")
    args = parser.parse_args(argv)

    logging.basicConfig(level=logging.INFO, format="%(levelname)s: %(message)s")
    if args.cmd == "push":
        push(Path(args.local_dir), args.uri)
    elif args.cmd == "pull":
        pull(args.uri, Path(args.local_dir))
    elif args.cmd == "copy":
        copy(args.src_uri, args.dst_uri)
    else:
        return 0 if exists(args.uri) else 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
