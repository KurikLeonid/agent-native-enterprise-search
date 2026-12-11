import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import unquote, urlsplit

from .manifest import ROOT
from .store import APIError, encode


def handler_for(store):
    class Handler(BaseHTTPRequestHandler):
        def setup(self):
            self.request.settimeout(15)
            super().setup()

        def respond(self, status, body, content_type="application/json; charset=utf-8"):
            if not isinstance(body, bytes):
                body = encode(body).encode()
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Content-Security-Policy",
                             "default-src 'none'; script-src 'self'; style-src 'self'; connect-src 'self'; frame-ancestors 'none'")
            self.end_headers()
            self.wfile.write(body)

        def payload(self):
            length = int(self.headers.get("Content-Length", "0"))
            limit = 2 * 1024 * 1024 if urlsplit(self.path).path.endswith("/manifest") else 32768
            if not 0 <= length <= limit:
                raise APIError(413, "Request exceeds the size limit")
            if length and self.headers.get_content_type() != "application/json":
                raise APIError(415, "Expected application/json")
            data = json.loads(self.rfile.read(length)) if length else {}
            if not isinstance(data, dict):
                raise ValueError("Body must be a JSON object")
            return data

        def route(self):
            path = unquote(urlsplit(self.path).path)
            method = self.command
            static = {
                "/": ("search.html", "text/html"),
                "/search": ("search.html", "text/html"),
                "/publisher-consol": ("console.html", "text/html"),
                "/publish-consol": ("console.html", "text/html"),
                "/ui.js": ("ui.js", "text/javascript"),
                "/search.js": ("search.js", "text/javascript"),
                "/console.js": ("console.js", "text/javascript"),
                "/console.css": ("console.css", "text/css"),
            }
            if method == "GET" and path in static:
                name, mime_type = static[path]
                return self.respond(200, (ROOT / "enterprise_search" / name).read_bytes(), mime_type + "; charset=utf-8")
            if method == "GET" and path == "/health":
                return self.respond(200, {"status": "ok"})
            scheme, _, token = self.headers.get("Authorization", "").partition(" ")
            actor = store.authenticate(token if scheme.casefold() == "bearer" else None)
            if method == "GET" and path == "/api/me":
                return self.respond(200, {"name": actor.name, "role": actor.role, "groups": actor.groups})
            if method == "GET" and path == "/api/domains":
                return self.respond(200, store.domains(actor))
            if method == "GET" and path == "/api/audit":
                return self.respond(200, store.audit(actor))
            if method == "POST":
                data = self.payload()
                if path == "/api/search":
                    return self.respond(200, store.search(actor, data.get("query")))
                if path == "/api/resolve":
                    return self.respond(200, store.interact(actor, **data, kind="resource.resolved"))
                if path == "/api/interactions":
                    if data.get("kind") not in ("result.opened", "resource.used"):
                        raise ValueError("Expected result.opened or resource.used")
                    return self.respond(200, store.interact(actor, **data))
                if path == "/api/domains":
                    return self.respond(201, store.register(actor, data.get("name"), data.get("description", ""), managed=data.get("managed", True)))
            parts = path.strip("/").split("/")
            if len(parts) == 4 and parts[:2] == ["api", "domains"]:
                name, action = parts[2:]
                if action == "resources" and method == "GET":
                    return self.respond(200, store.published_resources(actor, name))
                if action == "resources" and method == "POST":
                    return self.respond(200, store.publish(actor, name, **data))
                if action == "manifest" and method == "GET":
                    return self.respond(200, store.publisher_manifest(actor, name))
                if action == "manifest" and method == "POST":
                    return self.respond(200, store.import_publisher_manifest(actor, name, data))
                if action == "query-report" and method == "GET":
                    return self.respond(200, store.query_report(actor, name))
                if action == "analytics" and method == "GET":
                    return self.respond(200, store.analytics(actor, name))
                if action == "queries" and method == "GET":
                    return self.respond(200, store.query_positions(actor, name))
                if action == "queries" and method == "POST":
                    return self.respond(200, store.track_query(actor, name, **data))
                if action in ("crawl", "verify") and method == "POST":
                    return self.respond(200, store.crawl(name, actor, verify=action == "verify"))
                if action == "policy" and method == "POST":
                    return self.respond(200, store.policy(actor, name, **data))
            raise APIError(404, "Route not found")

        def do_GET(self):
            try:
                self.route()
            except APIError as error:
                self.respond(error.status, {"error": str(error)})
            except (TypeError, json.JSONDecodeError, RecursionError):
                self.respond(400, {"error": "Invalid request"})
            except ValueError as error:
                self.respond(400, {"error": str(error)})
            except (BrokenPipeError, ConnectionResetError, TimeoutError):
                return

        do_POST = do_GET

    return Handler


def serve(store, port):
    with ThreadingHTTPServer(("127.0.0.1", port), handler_for(store)) as server:
        print(f"Publisher Console listening at http://127.0.0.1:{server.server_port}", flush=True)
        server.serve_forever()
