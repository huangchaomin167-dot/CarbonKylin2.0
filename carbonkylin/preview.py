"""A single-user, loopback-only preview of the offline teaching workflow.

This adapter is separate from the authenticated RhinoAI routes. It deliberately
has no ability to choose an account, thread, executable, scheduler, or image.
Use it only on a trusted local machine. It provides no OS-user authentication.
"""
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
from pathlib import Path
import re

from .audit import audited_summary
from .bridge import capability_catalog
from .ledger import RUN_ID, Workspace, encode
from .mission import Mission
from .workflow import create_run


HOST = "127.0.0.1"
DEFAULT_PORT = 8765
MAX_BYTES = 8192
ASSETS = {
    "/": ("index.html", "text/html"),
    "/index.html": ("index.html", "text/html"),
    "/workbench.css": ("workbench.css", "text/css"),
    "/snapshot.js": ("snapshot.js", "text/javascript"),
    "/charts.js": ("charts.js", "text/javascript"),
    "/app.js": ("app.js", "text/javascript"),
}
WEB_ROOT = Path(__file__).resolve().parent.parent / "web"
DETAIL = re.compile(r"/api/runs/(" + RUN_ID.pattern + r")(/audit)?")


def local_workspace(directory):
    return Workspace(Path(directory), "local-preview", "offline")


class RequestError(Exception):
    def __init__(self, code, message):
        super().__init__(message)
        self.code = code


@dataclass(frozen=True)
class Response:
    status: int
    content_type: str
    body: bytes

    @classmethod
    def json(cls, status, data):
        return cls(status, "application/json", encode(data).encode("utf-8"))


def one_header(headers, name):
    """HTTPMessage preserves duplicates; tests may supply a plain dictionary."""
    values = [value for key, value in headers.items() if key.lower() == name.lower()]
    if len(values) > 1:
        raise RequestError(400, "请求头重复")
    return values[0] if values else None


def check_request(method, path, headers, port):
    """Reject unwanted requests before reading or deserializing their bodies."""
    authority = f"{HOST}:{port}" if port != 80 else HOST
    if one_header(headers, "Host") != authority:
        raise RequestError(403, "仅允许本机预览地址")
    origin = one_header(headers, "Origin")
    if origin is not None and origin != "http://" + authority:
        raise RequestError(403, "不接受跨站请求")
    if one_header(headers, "Sec-Fetch-Site") not in (None, "none", "same-origin"):
        raise RequestError(403, "仅支持同源页面")
    if one_header(headers, "Transfer-Encoding") is not None:
        raise RequestError(400, "不支持分块请求")
    length = one_header(headers, "Content-Length")
    if method == "GET":
        if length not in (None, "0"):
            raise RequestError(400, "查询请求不能携带正文")
        return 0
    if method != "POST" or path != "/api/runs":
        raise RequestError(405, "不支持此操作")
    if origin is None:
        raise RequestError(403, "创建模拟需要同源页面")
    mime = one_header(headers, "Content-Type") or ""
    if mime.split(";", 1)[0].strip().lower() != "application/json":
        raise RequestError(415, "仅支持 JSON")
    if not length or not re.fullmatch(r"[0-9]{1,10}", length):
        raise RequestError(400, "请求长度无效")
    size = int(length)
    if not 0 < size <= MAX_BYTES:
        raise RequestError(413, "模拟参数为空或超长")
    return size


def unique_fields(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate JSON key")
        result[key] = value
    return result


def parse_mission(body):
    try:
        payload = json.loads(body.decode("utf-8"), object_pairs_hook=unique_fields)
        # Require an unambiguous Unicode representation before any disk write.
        encode(payload).encode("utf-8")
    except (ValueError, RecursionError) as error:
        raise RequestError(400, "请提供有效的 UTF-8 JSON") from error
    try:
        return Mission.parse(payload)
    except (ValueError, TypeError, OverflowError) as error:
        raise RequestError(422, "模拟参数不符合约束") from error


def route(workspace, method, path, body=b""):
    """Application routing after transport checks. No file path comes from a client."""
    if method == "POST" and path == "/api/runs":
        mission = parse_mission(body)
        return Response.json(201, create_run(workspace, mission))
    if method != "GET":
        raise RequestError(405, "不支持此操作")
    if path in ASSETS:
        name, mime = ASSETS[path]
        asset = WEB_ROOT / name
        if asset.is_symlink() or not asset.is_file():
            raise RequestError(404, "缺少展示文件")
        return Response(200, mime, asset.read_bytes())
    if path == "/api/capabilities":
        return Response.json(200, {
            "mode": "local_simulation", "production_enabled": False,
            "design_catalog": capability_catalog(),
        })
    if path == "/api/runs":
        return Response.json(200, {"items": workspace.listing()})
    match = DETAIL.fullmatch(path)
    if not match:
        raise RequestError(404, "没有此资源")
    run_id, audit = match.groups()
    try:
        workspace.path(run_id)
    except FileNotFoundError as error:
        raise RequestError(404, "找不到本地运行记录") from error
    try:
        data = audited_summary(workspace, run_id) if audit else workspace.load(run_id)
        return Response.json(200, data)
    except (ValueError, TypeError, RuntimeError, KeyError, IndexError, OSError) as error:
        raise RequestError(409, "运行尚未完成或证据不一致") from error


def handle_request(workspace, method, path, headers, stream, port):
    try:
        count = check_request(method, path, headers, port)
        body = stream.read(count) if count else b""
        if len(body) != count:
            raise RequestError(400, "请求正文不完整")
        return route(workspace, method, path, body)
    except RequestError as error:
        return Response.json(error.code, {"detail": str(error)})
    except Exception:
        # The client must not receive local paths or a traceback. A failed
        # create_run has already saved its failure in the scoped workspace.
        return Response.json(500, {"detail": "无法处理请求，请检查本地运行记录"})


def handler_for(workspace):
    class Handler(BaseHTTPRequestHandler):
        server_version = "CarbonKylinPreview/2.0"
        sys_version = ""
        timeout = 10

        def log_message(self, *args):
            # The preview does not retain URL parameters or user-provided text.
            pass

        def respond(self):
            result = handle_request(workspace, self.command, self.path,
                                    self.headers, self.rfile, self.server.server_port)
            self.send_response(result.status)
            self.send_header("Content-Type", result.content_type + "; charset=utf-8")
            self.send_header("Content-Length", str(len(result.body)))
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Cross-Origin-Resource-Policy", "same-origin")
            self.send_header("Content-Security-Policy",
                             "default-src 'self'; object-src 'none'; base-uri 'none'; "
                             "frame-ancestors 'none'; form-action 'self'")
            self.send_header("Connection", "close")
            self.end_headers()
            self.wfile.write(result.body)
            self.close_connection = True

        do_GET = respond
        do_POST = respond

    return Handler


def serve(workspace, port=DEFAULT_PORT):
    if type(port) is not int or not 1 <= port <= 65535:
        raise ValueError("端口必须在 1 至 65535 之间")
    with HTTPServer((HOST, port), handler_for(workspace)) as server:
        print(f"CarbonKylin2.0 本地模拟  http://{HOST}:{port}/  ·  Ctrl+C 退出", flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass
