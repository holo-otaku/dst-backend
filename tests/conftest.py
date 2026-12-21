import os
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import unquote, urlsplit
from xml.sax.saxutils import escape

import pytest

from controller import image_store


class FakeS3(BaseHTTPRequestHandler):
    """用到的 S3 行為（對照 SeaweedFS 4.58 實測）：不存在的 key 是 NoSuchKey、bucket 是 NoSuchBucket、DELETE 一律 204。"""
    protocol_version = "HTTP/1.1"
    buckets = {}

    def _reply(self, status, body=b""):
        self.send_response(status)
        if status != 204:
            self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _handle(self):
        bucket, _, key = unquote(urlsplit(self.path).path).lstrip("/").partition("/")
        body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
        if self.command == "PUT" and not key:
            self.buckets.setdefault(bucket, {})
            return self._reply(200)
        if bucket not in self.buckets:
            return self._reply(404, b"<Error><Code>NoSuchBucket</Code></Error>")
        files = self.buckets[bucket]
        if self.command == "PUT":
            files[key] = body
            self._reply(200)
        elif self.command == "DELETE":
            files.pop(key, None)
            self._reply(204)
        elif not key:
            keys = "".join(f"<Contents><Key>{escape(name)}</Key></Contents>" for name in sorted(files))
            self._reply(200, f"<ListBucketResult>{keys}</ListBucketResult>".encode())
        elif key in files:
            self._reply(200, files[key])
        else:
            self._reply(404, b"<Error><Code>NoSuchKey</Code></Error>")

    do_PUT = do_GET = do_DELETE = _handle

    def log_message(self, *args):
        pass


@pytest.fixture(scope="session")
def _s3_config():
    config = {"S3_BUCKET": "dst-test", "S3_ACCESS_KEY": "admin", "S3_SECRET_KEY": "admin"}
    # 設 TEST_S3_ENDPOINT_URL 可改跑真的 SeaweedFS（金鑰 admin/admin，用 dst-test bucket）
    server = None
    url = os.environ.get("TEST_S3_ENDPOINT_URL")
    if not url:
        server = ThreadingHTTPServer(("127.0.0.1", 0), FakeS3)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        url = f"http://127.0.0.1:{server.server_port}"
    config["S3_ENDPOINT_URL"] = url
    client = _client(config)
    try:
        client.create_bucket(Bucket=config["S3_BUCKET"])
    except client.exceptions.BucketAlreadyOwnedByYou:
        pass
    yield config
    if server:
        server.shutdown()


@pytest.fixture
def s3(_s3_config):
    """要放進 app.config 的 S3 設定；測試結束會清空測試用的 bucket。"""
    yield dict(_s3_config)
    for key in _keys(_s3_config):
        _client(_s3_config).delete_object(Bucket=_s3_config["S3_BUCKET"], Key=key)


def _client(config):
    return image_store._client(config["S3_ENDPOINT_URL"], config["S3_ACCESS_KEY"], config["S3_SECRET_KEY"])


def _keys(config):
    listing = _client(config).list_objects_v2(Bucket=config["S3_BUCKET"])
    return [entry["Key"] for entry in listing.get("Contents", [])]


def stored_files(app):
    """測試 bucket 裡的檔名。"""
    return sorted(_keys(app.config))
