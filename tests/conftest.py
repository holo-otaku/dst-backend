import json
import os
import threading
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
import requests


class FakeFiler(BaseHTTPRequestHandler):
    """SeaweedFS filer 用到的行為（對照 4.58 實測）：PUT 201、GET 200/404、DELETE 一律 204、目錄回 JSON 列表。"""
    protocol_version = "HTTP/1.1"
    stored = {}

    def _reply(self, status, body=b""):
        self.send_response(status)
        if status != 204:
            self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_PUT(self):
        self.stored[self.path.split("?")[0]] = self.rfile.read(int(self.headers["Content-Length"]))
        self._reply(201, b"{}")

    def do_GET(self):
        if self.path.endswith("/"):
            entries = [{"FullPath": key} for key in self.stored if key.startswith(self.path)]
            return self._reply(200, json.dumps({"Entries": entries}).encode())
        data = self.stored.get(self.path)
        self._reply(404) if data is None else self._reply(200, data)

    def do_DELETE(self):
        self.stored.pop(self.path, None)
        self._reply(204)

    def log_message(self, *args):
        pass


@pytest.fixture(scope="session")
def _filer():
    # 設 TEST_SEAWEEDFS_URL 可改跑真的 SeaweedFS
    if os.environ.get("TEST_SEAWEEDFS_URL"):
        yield os.environ["TEST_SEAWEEDFS_URL"].rstrip("/")
        return
    server = ThreadingHTTPServer(("127.0.0.1", 0), FakeFiler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_port}"
    server.shutdown()


@pytest.fixture
def seaweedfs(_filer):
    """每個測試用自己的目錄，回傳要放進 SEAWEEDFS_URL 的網址。"""
    return f"{_filer}/test/{uuid.uuid4().hex}"


def stored_files(app):
    """SeaweedFS 上這個測試目錄裡的檔名。"""
    response = requests.get(app.config["SEAWEEDFS_URL"] + "/", headers={"Accept": "application/json"}, timeout=5)
    if response.status_code == 404:
        return []
    return sorted(os.path.basename(entry["FullPath"]) for entry in response.json()["Entries"] or [])
