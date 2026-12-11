import http.client
import ipaddress
import json
import re
import socket
import time
from datetime import datetime
from pathlib import Path
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parents[1]
SCHEMA = json.loads((ROOT / "protocol/knowledge.schema.json").read_text())
DOMAIN_PATTERN = SCHEMA["properties"]["domain"]["pattern"]
MAX_BYTES = 2 * 1024 * 1024


def validate(value, schema=SCHEMA, path="$"):
    """Evaluate the JSON Schema keywords used by the bundled protocol."""
    kind = schema.get("type")
    types = {"object": dict, "array": list, "string": str, "boolean": bool}
    if kind and not isinstance(value, types[kind]):
        raise ValueError(f"{path} must be {kind}")
    if ("const" in schema and value != schema["const"]) or (
        "enum" in schema and value not in schema["enum"]
    ):
        raise ValueError(f"{path} has an unsupported value")
    if kind == "object":
        properties = schema["properties"]
        missing = set(schema.get("required", ())) - value.keys()
        extra = value.keys() - properties.keys()
        if missing or (extra and schema.get("additionalProperties") is False):
            raise ValueError(f"{path} has missing or unknown fields: {sorted(missing | extra)}")
        for key in value.keys() & properties.keys():
            validate(value[key], properties[key], f"{path}.{key}")
    if kind == "string":
        if not schema.get("minLength", 0) <= len(value) <= schema.get("maxLength", len(value)):
            raise ValueError(f"{path} has invalid length")
        if "pattern" in schema and not re.search(schema["pattern"], value):
            raise ValueError(f"{path} has an invalid format")
    if kind == "array":
        if len(value) > schema["maxItems"]:
            raise ValueError(f"{path} exceeds its item limit")
        for idx, item in enumerate(value):
            validate(item, schema["items"], f"{path}[{idx}]")


def https_url(url):
    if not isinstance(url, str) or not url.isascii() or any(
        c.isspace() or ord(c) < 32 or ord(c) == 127 or c == "\\" for c in url
    ):
        raise ValueError("Invalid HTTPS URL")
    parsed = urlsplit(url)
    if (parsed.scheme != "https" or not parsed.hostname or parsed.username is not None
            or parsed.password is not None or parsed.fragment or parsed.port not in (None, 443)):
        raise ValueError("Expected HTTPS on port 443 without credentials or fragment")
    return parsed


class ManifestFetcher:
    def __init__(self, approved_urls=(), demo=False):
        self.approved_urls = frozenset(approved_urls)
        self.demo = demo

    def check(self, url):
        if self.demo and url in {"demo:research", "demo:finance", "demo:engineering"}:
            return
        https_url(url)
        if url not in self.approved_urls:
            raise ValueError("Manifest endpoint needs an explicit allowlist entry")

    def get(self, url):
        self.check(url)
        if url.startswith("demo:"):
            filename = url.removeprefix("demo:") + ".json"
            return (ROOT / "demo" / filename).read_bytes()
        status, _, body = fetch_https(url, "application/json")
        if status != 200:
            raise ValueError(f"Manifest endpoint returned HTTP {status}")
        return body


def fetch_https(url, accept):
    parsed = https_url(url)
    addresses = socket.getaddrinfo(parsed.hostname, 443, type=socket.SOCK_STREAM)
    ips = [ipaddress.ip_address(record[4][0]) for record in addresses]
    if not ips or any(not ip.is_global or ip.is_multicast or ip.is_reserved for ip in ips):
        raise ValueError("Manifest endpoint must resolve to allowed public addresses")
    connection = http.client.HTTPSConnection(parsed.hostname, 443, timeout=5)

    def connect_pinned(_address, timeout, source_address):
        return socket.create_connection((str(ips[0]), 443), timeout, source_address)

    connection._create_connection = connect_pinned
    deadline = time.monotonic() + 10
    try:
        path = parsed.path or "/"
        if parsed.query:
            path += "?" + parsed.query
        connection.request("GET", path, headers={"Accept": accept, "User-Agent": "EnterpriseSearchBot/0.2"})
        with connection.getresponse() as response:
            if response.status != 200:
                return response.status, response.headers, b""
            result = bytearray()
            while len(result) <= MAX_BYTES and time.monotonic() < deadline:
                chunk = response.read1(min(65536, MAX_BYTES + 1 - len(result)))
                if not chunk:
                    return response.status, response.headers, bytes(result)
                result.extend(chunk)
            raise ValueError("Download exceeded its time or size limit")
    finally:
        connection.close()


def snapshot(fetcher, domain, require_proof=False):
    url = domain["endpoint"]
    origin = urlsplit(url).netloc.casefold()
    seen = set()
    resources = {}
    paths = set()
    total_bytes = 0
    while url:
        if url in seen or len(seen) >= 16 or urlsplit(url).netloc.casefold() != origin:
            raise ValueError("Manifest page cycle, page limit, or origin mismatch")
        seen.add(url)
        raw = fetcher.get(url)
        total_bytes += len(raw)
        if len(raw) > MAX_BYTES or total_bytes > 8 * MAX_BYTES:
            raise ValueError("Manifest exceeds the total byte limit")
        manifest = json.loads(raw)
        validate(manifest)
        if manifest["domain"] != domain["name"]:
            raise ValueError("Manifest domain does not match the registry")
        if require_proof and len(seen) == 1 and manifest.get("verification_token") != domain["challenge"]:
            raise ValueError("Publish the ownership challenge in the root manifest")
        for resource in manifest["resources"]:
            https_url(resource["canonical_url"])
            if "updated_at" in resource:
                datetime.fromisoformat(resource["updated_at"])
            if resource["access"]["visibility"] == "restricted" and not resource["access"].get("groups"):
                raise ValueError("Restricted resources must declare at least one group")
            if resource["id"] in resources or resource["path"] in paths:
                raise ValueError("Duplicate resource ID or path across manifest pages")
            resources[resource["id"]] = {
                **resource, "manifest_version": manifest["protocol_version"]
            }
            paths.add(resource["path"])
        url = manifest.get("next")
    return {key: value for key, value in resources.items() if value.get("index", True)}
