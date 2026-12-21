import io
import pytest
from PIL import Image as PILImage
from .client import app
from controller import image_store
from controller.image import create, read
from models.image import Image
from models.shared import db
from tests.conftest import stored_files


def test_create_saves_file_and_path(app, seaweedfs):
    app.config.update(IMG_PATH="./img", SEAWEEDFS_URL=seaweedfs)
    png = io.BytesIO()
    PILImage.new("RGB", (4, 4), "red").save(png, "PNG")

    with app.test_request_context(
        method="POST", data={"image_data": (io.BytesIO(png.getvalue()), "a.png")}
    ):
        response = create()
        image = db.session.get(Image, response.get_json()["image_id"])
        assert image_store.read(image.id) == png.getvalue()

    assert response.status_code == 201

    # 舊版程式直接拿 path 開檔，回退時要用，格式不能變
    assert image.path == f"./img/{image.name}.png"


def test_create_rejects_non_image(app, seaweedfs):
    app.config.update(IMG_PATH="./img", SEAWEEDFS_URL=seaweedfs)

    with app.test_request_context(
        method="POST", data={"image_data": (io.BytesIO(b"not an image"), "a.png")}
    ):
        response = create()
        assert db.session.query(Image).count() == 0

    assert response.status_code == 400
    assert stored_files(app) == []


@pytest.mark.parametrize(
    "image_format, mimetype, extension",
    [("PNG", "image/png", "png"), ("JPEG", "image/jpeg", "jpg")],
)
def test_read_detects_real_format(app, seaweedfs, image_format, mimetype, extension):
    # Files are always named .png regardless of the uploaded format
    app.config["SEAWEEDFS_URL"] = seaweedfs
    data = io.BytesIO()
    PILImage.new("RGB", (4, 4), "red").save(data, image_format)

    with app.test_request_context():
        image_store.put_file("img/image_1_1.png", data.getvalue())
        db.session.add(Image(id=1, name="test", path="img/image_1_1.png"))
        db.session.commit()

        response = read(1)

    assert response.status_code == 200
    assert response.mimetype == mimetype
    assert f'filename=1.{extension}' in response.headers["Content-Disposition"]
    response.close()


def test_read_unknown_format_falls_back_to_octet_stream(app, seaweedfs):
    app.config["SEAWEEDFS_URL"] = seaweedfs

    with app.test_request_context():
        image_store.put_file("img/image_1_1.png", b"not an image")
        db.session.add(Image(id=1, name="test", path="img/image_1_1.png"))
        db.session.commit()

        response = read(1)

    assert response.status_code == 200
    assert response.mimetype == "application/octet-stream"
    response.close()
