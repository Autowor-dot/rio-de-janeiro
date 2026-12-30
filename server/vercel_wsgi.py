"""WSGI adapter for deploying the existing Rio HTTP handler on Vercel."""

from email.message import Message
from http import HTTPStatus
from io import BytesIO
from types import SimpleNamespace

from server import db
from server.app import RioHandler
from server.config import load_config
from server.service import Service


# Initialize shared application services once per serverless instance.
cfg = load_config()
db.init_database(cfg)

service = Service(cfg)
service.bootstrap_admin()

runtime = SimpleNamespace(cfg=cfg, service=service)


class VercelRequest(RioHandler):
    def address_string(self):
        return self.client_address[0]
    """Adapt a WSGI request to the existing RioHTTPRequestHandler."""

    def __init__(self, environ):
        self.server = runtime
        self.command = environ.get("REQUEST_METHOD", "GET").upper()

        path = environ.get("PATH_INFO", "/") or "/"
        query = environ.get("QUERY_STRING", "")
        self.path = path + (("?" + query) if query else "")

        self.headers = Message()

        for key, value in environ.items():
            if key.startswith("HTTP_"):
                name = key[5:].replace("_", "-").title()
                self.headers[name] = str(value)

        if environ.get("CONTENT_TYPE"):
            self.headers["Content-Type"] = environ["CONTENT_TYPE"]

        if environ.get("CONTENT_LENGTH"):
            self.headers["Content-Length"] = environ["CONTENT_LENGTH"]

        try:
            length = int(environ.get("CONTENT_LENGTH") or "0")
        except ValueError:
            length = 0

        self.rfile = BytesIO(
            environ["wsgi.input"].read(length) if length > 0 else b""
        )
        self.wfile = BytesIO()

        self.client_address = (
            environ.get("REMOTE_ADDR", "unknown"),
            0,
        )

        self._response_status = 200
        self._response_headers = []

    def send_response(self, code, message=None):
        self._response_status = code

    def send_header(self, keyword, value):
        self._response_headers.append((keyword, str(value)))

    def end_headers(self):
        pass


def app(environ, start_response):
    """Vercel WSGI entry point."""

    request = VercelRequest(environ)
    request._handle(request.command)

    status = request._response_status

    try:
        phrase = HTTPStatus(status).phrase
    except ValueError:
        phrase = "Unknown"

    body = request.wfile.getvalue()

    start_response(
        f"{status} {phrase}",
        request._response_headers,
    )

    return [body]


