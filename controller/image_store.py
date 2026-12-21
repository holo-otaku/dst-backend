"""圖片檔案與 Image 資料列一起管理：檔案放在 SeaweedFS（S3 API），資料列只存路徑。

檔案的 key 是 Image.path 的檔名，bucket 是 Config.S3_BUCKET。path 仍寫成 IMG_PATH/<檔名>，
和檔案放本機磁碟時相同，所以用 scripts.images_seaweedfs pull 把檔案抓回來就能換回舊版程式。

檔案跟著 DB 交易走：新寫的檔案在交易沒 commit（rollback、close）時刪掉，
要刪的檔案等 commit 成功才真的刪，不會出現資料列還在、檔案卻不見的情況。

只有 NoSuchKey 算「檔案不存在」；連線失敗、bucket 或金鑰設錯等其他錯誤一律丟 ERRORS。
"""
import logging
import os
import uuid
from functools import lru_cache

import boto3
from botocore.config import Config as BotoConfig
from botocore.exceptions import BotoCoreError, ClientError
from flask import current_app
from sqlalchemy import event
from sqlalchemy.orm import Session

from models.image import Image
from models.shared import db

ERRORS = (BotoCoreError, ClientError)  # boto3 的錯誤沒有共同的父類別
logger = logging.getLogger(__name__)


def save(data):
    """把圖片 bytes 存成新檔案與 Image 資料列，回傳 image id。"""
    image = _new_image()
    put_file(image.path, data)
    return image.id


def copy(image_id):
    """複製一張圖片成新的檔案與資料列；來源不存在時回傳 None。"""
    data = read(image_id)
    if data is None:
        current_app.logger.warning(f"Image to copy not found: {image_id}")
        return None
    return save(data)


def delete(image_id):
    """刪除 Image 資料列，檔案在 commit 後才刪；資料列不存在時不做事。"""
    image = db.session.get(Image, image_id)
    if image:
        db.session.delete(image)
        _pending(db.session)["gone"].append(_object(image.path))


def read(image_id):
    """圖片檔案的 bytes；資料列或檔案不存在時回傳 None。"""
    image = db.session.get(Image, image_id) if image_id else None
    return get_file(image.path) if image else None


def put_file(path, data):
    client, key = _object(path)
    client.put_object(**key, Body=data)


def get_file(path):
    client, key = _object(path)
    try:
        return client.get_object(**key)["Body"].read()
    except client.exceptions.NoSuchKey:
        return None


def _object(path):
    """(client, Bucket 與 Key)。path 沒有檔名時 Key 是空的，boto3 會拒絕，不會動到整個 bucket。"""
    config = current_app.config
    client = _client(config["S3_ENDPOINT_URL"], config["S3_ACCESS_KEY"], config["S3_SECRET_KEY"])
    return client, {"Bucket": config["S3_BUCKET"], "Key": os.path.basename(path)}


@lru_cache  # 建立 client 很慢；client 可以跨執行緒共用
def _client(endpoint_url, access_key, secret_key):
    return boto3.client(
        "s3", endpoint_url=endpoint_url, aws_access_key_id=access_key, aws_secret_access_key=secret_key,
        region_name="us-east-1",  # 簽章一定要有 region，SeaweedFS 接受任何值
        # 重試一次，兩次加起來要小於 gunicorn 的 30 秒
        config=BotoConfig(connect_timeout=3, read_timeout=10, retries={"total_max_attempts": 2},
                          s3={"addressing_style": "path"}))


def _new_image():
    name = uuid.uuid4().hex
    image = Image(name=name, path=os.path.join(current_app.config["IMG_PATH"], f"{name}.png"))
    db.session.add(image)
    db.session.flush()
    # 上傳前就登記：逾時的 PUT 可能其實有寫進去
    _pending(db.session)["new"].append(_object(image.path))
    return image


def _pending(session):
    return session.info.setdefault("image_store", {"new": [], "gone": []})


def _remove(objects):
    for client, key in objects:
        try:
            client.delete_object(**key)
        except ERRORS as e:
            # 交易已經結束，刪不掉只會多一個沒人用的檔案，不能讓請求失敗
            logger.error("Failed to delete image file %s: %s", key, e)


@event.listens_for(Session, "after_commit")
def _after_commit(session):
    pending = session.info.pop("image_store", None)
    if pending:
        _remove(pending["gone"])


@event.listens_for(Session, "after_transaction_end")
def _after_transaction_end(session, transaction):
    # commit 時 after_commit 已經清掉；還留著表示交易沒有 commit
    if transaction.parent is None:
        pending = session.info.pop("image_store", None)
        if pending:
            _remove(pending["new"])
