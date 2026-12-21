"""圖片檔案與 Image 資料列一起管理：檔案放在 SeaweedFS（filer HTTP API），資料列只存路徑。

檔案的 key 是 Image.path 的檔名，接在 Config.SEAWEEDFS_URL 後面。path 仍寫成 IMG_PATH/<檔名>，
和檔案放本機磁碟時相同，所以用 scripts.images_seaweedfs pull 把檔案抓回來就能換回舊版程式。

檔案跟著 DB 交易走：新寫的檔案在交易沒 commit（rollback、close）時刪掉，
要刪的檔案等 commit 成功才真的刪，不會出現資料列還在、檔案卻不見的情況。

只有 404 算「檔案不存在」；連線失敗等其他錯誤一律丟 requests.RequestException。
"""
import logging
import os
import uuid
from urllib.parse import quote

import requests
from flask import current_app
from sqlalchemy import event
from sqlalchemy.orm import Session

from models.image import Image
from models.shared import db

TIMEOUT = (3, 20)  # 連線、讀取（秒），要小於 gunicorn 的 30 秒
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
        _pending(db.session)["gone"].append(_url(image.path))


def read(image_id):
    """圖片檔案的 bytes；資料列或檔案不存在時回傳 None。"""
    image = db.session.get(Image, image_id) if image_id else None
    return get_file(image.path) if image else None


def put_file(path, data):
    # fsync：回應成功時檔案已經落地，DB 才 commit
    requests.put(_url(path), data=data, params={"fsync": "true"}, timeout=TIMEOUT).raise_for_status()


def get_file(path):
    response = requests.get(_url(path), timeout=TIMEOUT)
    if response.status_code == 404:
        return None
    response.raise_for_status()
    return response.content


def _url(path):
    name = os.path.basename(path)
    if not name:
        # 沒有檔名的網址是整個目錄，GET 會拿到列表、DELETE 會刪目錄
        raise ValueError(f"Image path has no file name: {path!r}")
    return f"{current_app.config['SEAWEEDFS_URL'].rstrip('/')}/{quote(name)}"


def _new_image():
    name = uuid.uuid4().hex
    image = Image(name=name, path=os.path.join(current_app.config["IMG_PATH"], f"{name}.png"))
    db.session.add(image)
    db.session.flush()
    # 上傳前就登記：逾時的 PUT 可能其實有寫進去
    _pending(db.session)["new"].append(_url(image.path))
    return image


def _pending(session):
    return session.info.setdefault("image_store", {"new": [], "gone": []})


def _remove(urls):
    for url in urls:
        try:
            requests.delete(url, timeout=TIMEOUT).raise_for_status()
        except requests.RequestException as e:
            # 交易已經結束，刪不掉只會多一個沒人用的檔案，不能讓請求失敗
            logger.error("Failed to delete image file %s: %s", url, e)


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
