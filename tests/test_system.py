import io
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from enterprise_search.__main__ import DEMO_TOKENS, configure
from enterprise_search.benchmark import evaluate, load_cases
from enterprise_search.http_api import handler_for
from enterprise_search.manifest import ManifestFetcher, ROOT
from enterprise_search.pages import WebsiteCrawler
from enterprise_search.store import APIError, SearchStore

GENERAL = DEMO_TOKENS["demo-agent"]
FINANCE = DEMO_TOKENS["demo-finance"]
PUBLISHER = DEMO_TOKENS["demo-publisher"]
ADMIN = DEMO_TOKENS["demo-admin"]
DOMAIN = "research.company"
RESOURCE = DOMAIN + "/competitor-analysis"
QUERY = "competitive intelligence"


class MemoryFetcher(ManifestFetcher):
    def __init__(self, urls):
        super().__init__(urls)
        self.pages = {}

    def get(self, url):
        self.check(url)
        return json.dumps(self.pages[url]).encode()


class SystemTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.db = str(Path(directory.name) / "search.sqlite3")
        self.store = configure(SimpleNamespace(demo=True, config=None, db=self.db))

    def test_publisher_changes_rank_and_snapshot_history(self):
        cases = load_cases(ROOT / "demo/queries.json")
        before = evaluate(self.store, GENERAL, cases, "bm25", 3)
        old = self.store.search(GENERAL, QUERY)
        self.assertEqual(old["results"], [])
        original = self.store.fetcher.get
        edited = json.loads(original("demo:research"))
        edited["resources"][0]["capabilities"].append("Competitive intelligence")
        with patch.object(self.store.fetcher, "get", return_value=json.dumps(edited).encode()):
            self.assertEqual(self.store.crawl(DOMAIN, PUBLISHER),
                             {"indexed": 0, "updated": 1, "removed": 0})
            self.assertEqual(self.store.crawl(DOMAIN, PUBLISHER)["updated"], 0)
        new = self.store.search(GENERAL, QUERY)
        self.assertEqual(new["results"][0]["resource_id"], RESOURCE)
        after = evaluate(self.store, GENERAL, cases, "bm25", 3)
        self.assertGreater(after["recall"], before["recall"])
        search_events = {row["search_id"]: row for row in self.store.audit(ADMIN)
                         if row["kind"] == "search.executed"}
        self.assertEqual(search_events[old["search_id"]]["results"], [])
        self.assertGreater(search_events[new["search_id"]]["index_version"],
                           search_events[old["search_id"]]["index_version"])
        self.assertEqual(self.store.analytics(PUBLISHER, DOMAIN)["totals"]["result.impression"], 1)

    def test_visibility_ownership_and_explicit_interaction(self):
        self.assertEqual(self.store.search(GENERAL, "quarterly revenue")["results"], [])
        result = self.store.search(FINANCE, "quarterly revenue")
        resource_id = result["results"][0]["resource_id"]
        with self.assertRaises(APIError):
            self.store.interact(GENERAL, resource_id, result["search_id"], "resource.resolved")
        self.store.interact(FINANCE, resource_id, result["search_id"], "resource.resolved")
        totals = self.store.analytics(ADMIN, "finance.company")["totals"]
        self.assertNotIn("resource.used", totals)
        for _ in range(2):
            self.store.interact(FINANCE, resource_id, result["search_id"], "resource.used")
        self.assertEqual(self.store.analytics(ADMIN, "finance.company")["totals"]["resource.used"], 1)
        self.store.policy(ADMIN, "finance.company", False, [], [])
        with self.assertRaises(APIError):
            self.store.interact(FINANCE, resource_id, result["search_id"], "resource.resolved")

    def test_ownership_pagination_atomic_failure_and_removal(self):
        root_url = "https://publisher.example.com/knowledge.json"
        page_url = "https://publisher.example.com/page-2.json"
        fetcher = MemoryFetcher([root_url, page_url])
        store = SearchStore(self.db, fetcher, DEMO_TOKENS)
        registered = store.register(PUBLISHER, "tools.company", "Tools", root_url)
        manifest = json.loads((ROOT / "demo/research.json").read_text())
        manifest.update(domain="tools.company", next=page_url)
        first, second = manifest["resources"]
        manifest["resources"] = [first]
        fetcher.pages[root_url] = manifest
        fetcher.pages[page_url] = {
            "domain": "tools.company", "protocol_version": "0.1",
            "title": "Tools", "description": "", "resources": [second],
        }
        with self.assertRaises(APIError):
            store.crawl("tools.company", PUBLISHER, verify=True)
        with self.assertRaises(APIError):
            store.crawl("tools.company", ADMIN, verify=True)
        manifest["verification_token"] = registered["verification_token"]
        self.assertEqual(store.crawl("tools.company", ADMIN, verify=True)["indexed"], 2)
        fetcher.pages[page_url]["resources"] = [first]
        with self.assertRaises(APIError):
            store.crawl("tools.company", PUBLISHER)
        self.assertTrue(any(row["domain"] == "tools.company" for row in
                            store.search(GENERAL, "customer interviews")["results"]))
        del manifest["next"]
        self.assertEqual(store.crawl("tools.company", PUBLISHER)["removed"], 1)
        self.assertFalse(any(row["resource_id"] == "tools.company/customer-insights" for row in
                             store.search(GENERAL, "customer interviews")["results"]))

    def test_website_crawl_and_tracked_positions(self):
        host = "design.company"
        origin = "https://" + host
        requested = []
        pages = {
            "/robots.txt": (200, {"Content-Type": "text/plain"},
                            b"User-agent: *\nDisallow: /private/*\nSitemap: /sitemap.xml"),
            "/": (200, {"Content-Type": "text/html"},
                  b'<title>Design Docs</title><a href="/icons">Icons</a>'
                  b'<a href="/private/confidential">Private</a>'
                  b'<a href="https://other.example.com/outside">Outside</a>'),
            "/sitemap.xml": (200, {"Content-Type": "text/xml"},
                              f"<urlset><url><loc>{origin}/components</loc></url></urlset>".encode()),
            "/components": (200, {"Content-Type": "text/html"},
                            b'<title>Component library</title><meta name="description" '
                            b'content="Production design system components">'),
            "/icons": (200, {"Content-Type": "text/html", "X-Robots-Tag": "noindex"},
                       b"<title>Icon Library</title>"),
        }

        def fetch(url, _accept):
            self.assertTrue(url.startswith(origin + "/"))
            path = url.removeprefix(origin)
            requested.append(path)
            return pages.get(path, (404, {}, b""))

        store = SearchStore(self.db, self.store.fetcher, DEMO_TOKENS,
                            website_crawler=WebsiteCrawler([host], fetch))
        registered = store.register(PUBLISHER, host)
        store.track_query(PUBLISHER, host, " component   library ")
        store.track_query(PUBLISHER, host, "Component library")
        self.assertEqual(len(store.query_positions(PUBLISHER, host)), 1)
        self.assertIsNone(store.query_positions(PUBLISHER, host)[0]["position"])
        with self.assertRaises(APIError):
            store.crawl(host, PUBLISHER, verify=True)
        pages["/.well-known/enterprise-search-verification.txt"] = (
            200, {}, registered["verification_token"].encode()
        )
        self.assertEqual(store.crawl(host, PUBLISHER, verify=True)["indexed"], 2)
        self.assertNotIn("/private/confidential", requested)
        self.assertEqual(store.query_positions(PUBLISHER, host)[0]["position"], 1)
        search = store.search(PUBLISHER, "component library")
        self.assertEqual(search["results"][0]["url"], origin + "/components")
        icons = store.search(PUBLISHER, "icon library", record=False)["results"]
        self.assertFalse(any(page["url"] == origin + "/icons" for page in icons))
        self.assertEqual(store.analytics(PUBLISHER, host)["totals"]["result.impression"], 1)
        with self.assertRaises(APIError):
            store.track_query(GENERAL, host, "query")
        store.track_query(PUBLISHER, host, "component library", track=False)
        self.assertEqual(store.query_positions(PUBLISHER, host), [])

    def test_published_resources_survive_reindex_and_enforce_access(self):
        domain = "oracle.company"
        self.store.register(PUBLISHER, domain, managed=True)
        self.store.publish(PUBLISHER, domain, "create_invoice", "Create supplier invoice",
                           "Register a supplier invoice", "oracle-mcp#create_invoice", ["finance"])
        self.assertNotIn(domain, self.store.indexable_domains())
        self.assertEqual(self.store.search(GENERAL, "supplier invoice")["results"], [])
        response = self.store.search(FINANCE, "supplier invoice")
        resource = response["results"][0]
        self.assertEqual(resource["resource_id"], domain + "/create_invoice")
        self.assertEqual(resource["reference"], "oracle-mcp#create_invoice")
        self.assertIsNone(resource["url"])
        resolved = self.store.interact(FINANCE, resource["resource_id"], response["search_id"],
                                       "resource.resolved")
        self.assertEqual(resolved["reference"], "oracle-mcp#create_invoice")
        with self.assertRaises(APIError):
            self.store.publish(GENERAL, domain, "x", "Title", "Description", "reference")
        self.store.publish(PUBLISHER, DOMAIN, "strategy", "Strategy notes", "Quarterly strategy",
                           "https://research.example.com/notes#goals")
        self.store.crawl(DOMAIN, PUBLISHER)
        published = self.store.published_resources(PUBLISHER, DOMAIN)
        self.assertEqual(published[0]["id"], "strategy")
        self.assertTrue(any(row["resource_id"] == DOMAIN + "/strategy" for row in
                            self.store.search(GENERAL, "quarterly strategy")["results"]))

    def test_publisher_manifest_keywords_and_query_report(self):
        domain = "hr.company"
        self.store.register(PUBLISHER, domain, managed=True)
        path = "Spain/Benefits/Reimbursement"
        entry = {
            "slug": path, "title": "Expense reimbursement", "description": "Internal guide",
            "reference": "hr-mcp#submit_expense", "instructions": "Open the employee form.",
            "keywords": ["taxi allowance"], "negative_keywords": ["contractor only"],
        }
        manifest = {"version": "publisher/1", "domain": domain, "resources": [entry]}
        self.assertEqual(self.store.import_publisher_manifest(PUBLISHER, domain, manifest)["changed"], 1)
        exported = self.store.publisher_manifest(PUBLISHER, domain)
        self.assertEqual(self.store.import_publisher_manifest(PUBLISHER, domain, exported)["changed"], 0)
        self.assertEqual(exported["resources"][0]["instructions"], entry["instructions"])
        result = self.store.search(GENERAL, "taxi allowance")
        self.assertEqual(result["results"][0]["resource_id"], domain + "/" + path)
        self.assertEqual(result["results"][0]["instructions"], entry["instructions"])
        blocked = self.store.search(GENERAL, "taxi allowance contractor only")
        self.assertFalse(any(row["domain"] == domain for row in blocked["results"]))
        self.store.search(GENERAL, "TAXI  ALLOWANCE")
        self.store.search(FINANCE, "group search phrase")
        report = self.store.query_report(PUBLISHER, domain)
        self.assertEqual(report["queries"][0]["searches"], 2)
        self.assertEqual(report["queries"][0]["appearances"], 2)
        self.assertEqual(report["queries"][0]["average_position"], 1)
        self.assertEqual(report["queries"][1]["appearances"], 0)
        self.assertEqual(len(report["queries"]), 2)
        self.assertEqual(report["resources"][0]["impressions"], 2)
        with self.assertRaises(APIError):
            self.store.query_report(GENERAL, domain)

    def test_optional_rankers_with_normalized_fixture_vectors(self):
        def embed(text):
            return (1, 0) if "competitor" in text.casefold() else (0, 1)
        self.store.embedder = embed
        for mode in ("semantic", "hybrid"):
            result = self.store.search(GENERAL, "competitor pricing", 1, mode)
            self.assertEqual(result["results"][0]["resource_id"], RESOURCE)

    def test_rest_routes_and_console_assets(self):
        handler = handler_for(self.store)

        def send(method, path, body=b"", token=None):
            auth = f"Authorization: Bearer {token}\r\n" if token else ""
            request = (
                f"{method} {path} HTTP/1.1\r\nHost: localhost\r\n{auth}"
                f"Content-Type: application/json\r\nContent-Length: {len(body)}\r\n\r\n"
            ).encode() + body

            class MemoryConnection:
                def makefile(self, _mode, _buffer_size):
                    return io.BytesIO(request)

                def settimeout(self, _seconds):
                    pass

                def sendall(self, data):
                    output.write(data)

            output = io.BytesIO()
            instance = handler(MemoryConnection(), ("127.0.0.1", 0), None)
            self.assertTrue(instance.close_connection)
            headers, payload = output.getvalue().split(b"\r\n\r\n", 1)
            return int(headers.split()[1]), payload

        for path, phrase in [("/", b"Search your company"), ("/search", b"Search your company"),
                             ("/publisher-consol", b"Published resources"),
                             ("/publish-consol", b"Published resources"),
                             ("/search.js", b"/api/search"), ("/ui.js", b"ACCESS_KEY"),
                             ("/console.js", b"refreshVersion"), ("/console.css", b"grid-template-columns")]:
            status, body = send("GET", path)
            self.assertEqual(status, 200)
            self.assertIn(phrase, body)
        body = json.dumps({"query": "competitor pricing", "limit": 1}).encode()
        self.assertEqual(send("POST", "/api/search", body)[0], 401)
        status, payload = send("POST", "/api/search", body, "demo-agent")
        self.assertEqual(status, 200)
        result = json.loads(payload)
        self.assertEqual(result["results"][0]["resource_id"], RESOURCE)
        status, payload = send("GET", "/api/domains/research.company/analytics", token="demo-publisher")
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(payload)["visibility"][0]["impressions"], 1)
        path = "/api/domains/research.company/queries"
        self.assertEqual(send("POST", path, body, "demo-agent")[0], 400)
        query = b'{"query":"competitor pricing"}'
        self.assertEqual(send("POST", path, query, "demo-agent")[0], 403)
        self.assertEqual(send("POST", path, query, "demo-publisher")[0], 200)
        status, payload = send("GET", path, token="demo-publisher")
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(payload)[0]["position"], 1)

        body = b'{"name":"oracle.company"}'
        self.assertEqual(send("POST", "/api/domains", body, "demo-publisher")[0], 201)
        path = "/api/domains/oracle.company/resources"
        body = json.dumps({
            "slug": "lookup_record", "title": "Look up procurement record",
            "description": "Search the supplier registry", "reference": "procurement#lookup_record",
        }).encode()
        self.assertEqual(send("POST", path, body, "demo-publisher")[0], 200)
        status, payload = send("GET", path, token="demo-publisher")
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(payload)[0]["id"], "lookup_record")
        status, payload = send("POST", "/api/search", b'{"query":"look up procurement record"}', "demo-agent")
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(payload)["results"][0]["resource_id"], "oracle.company/lookup_record")
        status, payload = send("GET", "/api/domains/oracle.company/query-report", token="demo-publisher")
        self.assertEqual(status, 200)
        report = json.loads(payload)
        self.assertTrue(any(row["query"] == "look up procurement record" and row["appearances"] == 1
                            for row in report["queries"]))
        manifest = "/api/domains/oracle.company/manifest"
        status, payload = send("GET", manifest, token="demo-publisher")
        self.assertEqual(status, 200)
        self.assertEqual(send("POST", manifest, payload, "demo-publisher")[0], 200)

    def test_mcp_stdio_roundtrip(self):
        def request(method, params=None, number=None):
            data = {"jsonrpc": "2.0", "method": method, "params": params or {}}
            if number is not None:
                data["id"] = number
            return json.dumps(data)
        messages = [
            request("initialize", {"protocolVersion": "2025-11-25"}, 1),
            request("notifications/initialized"),
            request("tools/list", number=2),
            request("tools/call", {"name": "search", "arguments": {"query": "competitor pricing"}}, 3),
        ]
        run = subprocess.run(
            [sys.executable, "-m", "enterprise_search", "--demo", "--db", self.db, "mcp"],
            cwd=ROOT, input="\n".join(messages) + "\n", text=True, capture_output=True, timeout=15,
            check=True,
        )
        initialized, tools, called = map(json.loads, run.stdout.splitlines())
        self.assertEqual(initialized["result"]["protocolVersion"], "2025-11-25")
        search_tool = tools["result"]["tools"][0]
        self.assertEqual(search_tool["name"], "search")
        self.assertEqual(set(search_tool["inputSchema"]["properties"]), {"query"})
        result = json.loads(called["result"]["content"][0]["text"])
        self.assertEqual(result["results"][0]["resource_id"], RESOURCE)
