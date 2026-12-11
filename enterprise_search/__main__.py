import argparse
import json
import math
import os
import sys
import threading
from pathlib import Path

from .benchmark import evaluate, load_cases
from .demo_examples import seed_examples
from .http_api import serve
from .manifest import ROOT, ManifestFetcher
from .mcp_stdio import serve_stdio
from .pages import WebsiteCrawler
from .ranking import WEIGHTS, OllamaEmbedder
from .store import APIError, Principal, SearchStore

DEMO_TOKENS = {
    "demo-admin": Principal("admin", ("finance",), "admin"),
    "demo-publisher": Principal("research-editor", (), "publisher"),
    "demo-agent": Principal("general-agent"),
    "demo-finance": Principal("finance-agent", ("finance",)),
}


def demo_seed(store):
    existing = {row["name"] for row in store.domains(DEMO_TOKENS["demo-admin"])}
    for name in ("research", "finance", "engineering"):
        domain = name + ".company"
        if domain in existing:
            continue
        actor = DEMO_TOKENS["demo-publisher" if name == "research" else "demo-admin"]
        store.register(actor, domain, name.title() + " demo resources", f"demo:{name}")
        # The local demo fixtures are provisioned by this bootstrap, so there is no remote owner.
        with store.db(write=True) as db:
            db.execute("UPDATE domain SET verified=1 WHERE name=?", (domain,))
        store.crawl(domain)


def scheduler(store, interval, stop):
    while not stop.wait(interval):
        for domain in store.indexable_domains():
            if stop.is_set():
                return
            try:
                store.crawl(domain)
            except APIError as error:
                print(f"{domain}: {error}", file=sys.stderr)


def configure(args):
    config = json.loads(Path(args.config).read_text()) if args.config else {}
    credentials = DEMO_TOKENS if args.demo else {
        token: Principal(item["name"], tuple(item.get("groups", [])), item.get("role", "agent"))
        for token, item in config.get("tokens", {}).items()
    }
    names = {principal.name for principal in credentials.values()}
    if not args.demo and (not credentials or len(names) != len(credentials) or any(
        len(token) < 24 for token in credentials
    ) or not any(principal.role == "admin" for principal in credentials.values())):
        raise ValueError("Configure distinct identities, one administrator, and tokens of at least 24 characters")
    model = config.get("ollama_embedding_model")
    embedder = OllamaEmbedder(model, config.get("ollama_port", 11434)) if model else None
    overrides = config.get("field_weights", {})
    if any(field not in WEIGHTS or type(weight) not in (int, float) or not math.isfinite(weight) or weight < 0
           for field, weight in overrides.items()):
        raise ValueError("Ranking overrides must be non-negative finite weights for known fields")
    rrf_constant = config.get("rrf_constant", 60)
    if type(rrf_constant) is not int or rrf_constant < 1:
        raise ValueError("rrf_constant must be a positive integer")
    fetcher = ManifestFetcher(config.get("manifest_allowlist", []), args.demo)
    db_path = args.db or ("demo-search.sqlite3" if args.demo else "enterprise-search.sqlite3")
    search_mode = config.get("search_mode", "bm25")
    if search_mode not in ("bm25", "semantic", "hybrid") or (search_mode != "bm25" and embedder is None):
        raise ValueError("Configure a valid search mode and an embedding model for semantic or hybrid search")
    crawler = WebsiteCrawler(config.get("website_allowlist", []))
    store = SearchStore(db_path, fetcher, credentials, embedder, {**WEIGHTS, **overrides}, rrf_constant,
                        website_crawler=crawler, search_mode=search_mode)
    if args.demo:
        demo_seed(store)
    return store


def main():
    parser = argparse.ArgumentParser(description="Agent-native enterprise search")
    parser.add_argument("--db", help="SQLite database path")
    parser.add_argument("--config", help="JSON configuration path")
    parser.add_argument("--demo", action="store_true", help="Provision local demo domains and identities")
    commands = parser.add_subparsers(dest="command", required=True)
    web = commands.add_parser("serve")
    web.add_argument("--port", type=int, default=8765)
    web.add_argument("--crawl-interval", type=int, default=300, help="Seconds, or 0 to disable")
    commands.add_parser("mcp")
    commands.add_parser("seed-examples", help="Add sample catalogs and synthetic searches to a demo database")
    benchmark = commands.add_parser("benchmark")
    benchmark.add_argument("--cases")
    benchmark.add_argument("--limit", type=int, default=10)
    benchmark.add_argument("--modes", nargs="+", choices=["bm25", "semantic", "hybrid"], default=["bm25"])
    args = parser.parse_args()
    try:
        if args.command == "seed-examples" and not args.demo:
            raise ValueError("seed-examples requires --demo")
        store = configure(args)
        if args.command == "seed-examples":
            resources, searches = seed_examples(store, DEMO_TOKENS["demo-publisher"], DEMO_TOKENS["demo-admin"])
            print(f"Added {resources} demo resources and {searches} simulated searches.")
            return
        token = os.environ.get("ENTERPRISE_SEARCH_TOKEN", "demo-agent" if args.demo else None)
        if args.command == "mcp":
            serve_stdio(store, store.authenticate(token))
            return
        if args.command == "benchmark":
            cases_path = args.cases or (ROOT / "demo/queries.json" if args.demo else None)
            cases = load_cases(cases_path) if cases_path else []
            if not cases:
                raise ValueError("Benchmark requires --cases")
            actor = store.authenticate(token)
            report = [evaluate(store, actor, cases, mode, args.limit) for mode in args.modes]
            print(json.dumps(report, indent=2))
            return
        if args.crawl_interval < 0:
            raise ValueError("Crawl interval must be zero or positive")
        stop = threading.Event()
        if args.crawl_interval:
            threading.Thread(target=scheduler, args=(store, args.crawl_interval, stop), daemon=True).start()
        try:
            serve(store, args.port)
        finally:
            stop.set()
    except (APIError, ValueError, OSError, KeyError) as error:
        parser.exit(1, f"{error}\n")
    except KeyboardInterrupt:
        return


if __name__ == "__main__":
    main()
