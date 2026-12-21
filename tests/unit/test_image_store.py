"""SeaweedFS 出問題時的行為，以及 scripts.images_seaweedfs 的搬移。"""
import io
import os
import zipfile

import boto3
import pytest
from botocore.exceptions import EndpointConnectionError, ParamValidationError
from botocore.stub import Stubber

from controller import image_store
from models.image import Image
from models.series import Item
from models.shared import db
from scripts import images_seaweedfs
from tests.conftest import stored_files
from tests.unit.test_api_smoke import png, png_data_url
from tests.unit.test_product import ALL, create, seed
from tests.unit.test_security_fixes import ctx, user, auth  # noqa: F401

DOWN = "http://127.0.0.1:1"  # 沒有人在聽的 port


@pytest.fixture
def product(ctx):  # noqa: F811
    """一筆有圖片的產品：(app, client, headers, series_id, field ids, item_id)"""
    app, c = ctx
    u = user("u", ALL + ["image.create"])
    sid, fid = seed(u)
    h = auth(u)
    res = create(c, h, sid, fid, 供應商料號="S-1", pic=png_data_url())
    assert res.status_code == 201
    return app, c, h, sid, fid, res.get_json()["data"][0]["id"]


def edit_picture(c, h, fid, item_id, value):
    body = [{"itemId": item_id, "attributes": [{"fieldId": fid["pic"], "value": value}]}]
    return c.patch("/product/edit", json=body, headers=h)


def test_outage_is_an_error_not_a_missing_image(product):
    app, c, h, sid, fid, item_id = product
    image_id = Image.query.one().id
    url = app.config["S3_ENDPOINT_URL"]
    app.config["S3_ENDPOINT_URL"] = DOWN

    for res in (
        c.get(f"/image/{image_id}", headers=h),
        c.post("/product/export", json={"seriesId": sid}, headers=h),
        create(c, h, sid, fid, 供應商料號="S-2", pic=png_data_url()),
        edit_picture(c, h, fid, item_id, png_data_url("blue")),
        c.post("/product/copy", json={"itemIds": [item_id]}, headers=h),
    ):
        assert res.status_code == 500 and "127.0.0.1" not in res.get_data(as_text=True)

    # 失敗的寫入不留資料列，恢復後原本的圖片還在
    app.config["S3_ENDPOINT_URL"] = url
    assert Item.query.count() == 1 and Image.query.count() == 1
    assert c.get(f"/image/{image_id}", headers=h).data == png()


@pytest.mark.parametrize("status, code", [
    (503, "ServiceUnavailable"), (404, "NoSuchBucket"), (403, "SignatureDoesNotMatch"),
])
def test_storage_error_is_not_a_missing_file(product, monkeypatch, status, code):
    # 重啟中的 SeaweedFS 或設錯 bucket、金鑰；當成「不存在」的話，複製產品會默默掉圖
    _, c, h, _, _, item_id = product
    client = boto3.client("s3", region_name="us-east-1", aws_access_key_id="x", aws_secret_access_key="x")
    monkeypatch.setattr(image_store, "_client", lambda *args: client)
    with Stubber(client) as stub:
        stub.add_client_error("get_object", code, http_status_code=status)
        stub.add_client_error("get_object", code, http_status_code=status)
        assert c.get(f"/image/{Image.query.one().id}", headers=h).status_code == 500
        assert c.post("/product/copy", json={"itemIds": [item_id]}, headers=h).status_code == 500
        stub.assert_no_pending_responses()
    assert Item.query.count() == 1


def test_failed_file_delete_does_not_fail_the_edit(product, monkeypatch):
    app, c, h, _, fid, item_id = product

    def broken(**kwargs):
        raise EndpointConnectionError(endpoint_url="down")
    client, _ = image_store._object("x")
    with monkeypatch.context() as patch:
        patch.setattr(client, "delete_object", broken)
        assert edit_picture(c, h, fid, item_id, png_data_url("blue")).status_code == 200
    assert c.get(f"/image/{Image.query.one().id}", headers=h).data == png("blue")
    assert len(stored_files(app)) == 2  # 舊檔案刪不掉，只是多一個孤兒


def test_missing_file_is_404_and_marked_in_export(product):
    app, c, h, sid, _, _ = product
    image = Image.query.one()
    client, key = image_store._object(image.path)
    client.delete_object(**key)
    assert c.get(f"/image/{image.id}", headers=h).status_code == 404
    export = c.post("/product/export", json={"seriesId": sid}, headers=h)
    assert "圖片不存在" in zipfile.ZipFile(io.BytesIO(export.data)).read("xl/sharedStrings.xml").decode()


def test_export_embeds_image_and_browser_can_revalidate(product):
    _, c, h, sid, _, _ = product
    export = c.post("/product/export", json={"seriesId": sid}, headers=h)
    book = zipfile.ZipFile(io.BytesIO(export.data))
    [media] = [name for name in book.namelist() if name.startswith("xl/media/")]
    assert book.read(media) == png()

    image_id = Image.query.one().id
    etag = c.get(f"/image/{image_id}", headers=h).headers["ETag"]
    assert c.get(f"/image/{image_id}", headers={**h, "If-None-Match": etag}).status_code == 304


def test_path_without_file_name_is_refused(product):
    app, *_ = product
    for call in (image_store.get_file, lambda path: image_store.put_file(path, b"x")):
        with pytest.raises(ParamValidationError):
            call("img/")
    assert len(stored_files(app)) == 1


# ---- 搬移 ----

@pytest.fixture
def legacy(ctx, tmp_path, monkeypatch):  # noqa: F811
    """舊系統的樣子：資料列有 img/ 和 ./img/ 兩種路徑，檔案在工作目錄的 img/ 底下。"""
    app, _ = ctx
    monkeypatch.chdir(tmp_path)
    (tmp_path / "img").mkdir()
    app.config["IMG_PATH"] = "./img"
    files = {"image_1_4.png": png("red"), "0a1b.png": png("blue"), "空 白#?%.png": png("green"), "empty.png": b""}
    for number, (name, data) in enumerate(files.items()):
        (tmp_path / "img" / name).write_bytes(data)
        db.session.add(Image(name=name, path=("img/" if number % 2 else "./img/") + name))
    db.session.commit()
    return app, tmp_path / "img", files


def contents(app):
    return {image.path.split("/")[-1]: image_store.read(image.id) for image in Image.query}


def test_push_copies_everything_and_can_be_rerun(legacy, capsys):
    app, folder, files = legacy
    rows = [(i.id, i.path) for i in Image.query.order_by(Image.id)]
    assert images_seaweedfs.push()
    assert contents(app) == files
    assert "上傳 4、已存在 0" in capsys.readouterr().out
    assert images_seaweedfs.push()
    assert "上傳 0、已存在 4" in capsys.readouterr().out
    # 本機檔案和資料庫都沒動
    assert {p.name: p.read_bytes() for p in folder.iterdir()} == files
    assert [(i.id, i.path) for i in Image.query.order_by(Image.id)] == rows


def test_push_resumes_after_interruption_and_repairs_bad_copies(legacy, monkeypatch):
    app, _, files = legacy
    real_put, calls = image_store.put_file, []

    def flaky(path, data):
        calls.append(path)
        if len(calls) == 3:
            raise ConnectionError("down")
        real_put(path, data)
    monkeypatch.setattr(image_store, "put_file", flaky)
    with pytest.raises(ConnectionError):
        images_seaweedfs.push()

    monkeypatch.setattr(image_store, "put_file", real_put)
    real_put("img/image_1_4.png", b"half a fi")  # 上次只寫了一半
    assert images_seaweedfs.push()
    assert contents(app) == files


def test_push_reports_missing_files(legacy, capsys):
    app, folder, files = legacy
    os.remove(folder / "0a1b.png")
    assert not images_seaweedfs.push()
    assert "遺失 1" in capsys.readouterr().out
    assert images_seaweedfs.push(allow_missing=True)
    assert contents(app) == {**files, "0a1b.png": None}
    assert not images_seaweedfs.pull(app.config["IMG_PATH"])
    assert images_seaweedfs.pull(app.config["IMG_PATH"], allow_missing=True)
    assert sorted(os.listdir(folder)) == sorted(set(files) - {"0a1b.png"})


def test_push_fails_when_stored_content_differs(legacy, monkeypatch, capsys):
    real_put = image_store.put_file
    monkeypatch.setattr(image_store, "put_file", lambda path, data: real_put(path, data[:-1]))
    assert not images_seaweedfs.push(allow_missing=True)
    assert "比對不符 3" in capsys.readouterr().out  # 空檔案少一個 byte 還是空的


@pytest.mark.parametrize("path", ["other/0a1b.png", "img/"])
def test_push_refuses_ambiguous_names(legacy, path):
    app, *_ = legacy
    db.session.add(Image(name="x", path=path))
    db.session.commit()
    assert not images_seaweedfs.push(allow_missing=True)
    assert stored_files(app) == []


def test_pull_restores_files_the_old_code_can_open(legacy, capsys):
    app, folder, files = legacy
    assert images_seaweedfs.push()
    new_id = image_store.save(b"uploaded after cutover")
    db.session.commit()
    for path in folder.iterdir():
        path.unlink()

    assert images_seaweedfs.pull(app.config["IMG_PATH"])
    # 舊版程式就是這樣開檔
    for image in Image.query:
        with open(image.path, "rb") as file:
            assert file.read() == image_store.read(image.id)
    with open(db.session.get(Image, new_id).path, "rb") as file:
        assert file.read() == b"uploaded after cutover"
    capsys.readouterr()
    assert images_seaweedfs.pull(app.config["IMG_PATH"])
    assert "下載 0、已存在 5" in capsys.readouterr().out
    # 切換後才上傳、只在 SeaweedFS 的圖片，不會讓重跑 push 失敗
    os.remove(db.session.get(Image, new_id).path)
    assert images_seaweedfs.push()
