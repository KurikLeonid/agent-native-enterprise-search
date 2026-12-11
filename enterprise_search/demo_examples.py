"""Sample catalog entries and reproducible search traffic for a demo database."""
import json

from .manifest import ROOT
from .store import APIError, Principal


def seed_examples(store, publisher, admin):
    fixture = json.loads((ROOT / "demo/examples.json").read_text())
    domains = {row["name"]: row for row in store.domains(admin)}
    added = 0
    for sample in fixture["domains"]:
        name = sample["name"]
        if name not in domains:
            try:
                store.register(publisher, name, sample["description"], managed=True)
            except APIError as error:
                if error.status != 409:
                    raise
                continue
        elif domains[name]["owner"] != publisher.name:
            continue
        resources = [store.publication(**entry) for entry in sample["resources"]]
        added += store.save_publications(publisher, name, resources, only_new=True)
        for query in sample["tracked"]:
            store.track_query(publisher, name, query)

    with store.db() as db:
        completed = {row["actor"] for row in db.execute(
            "SELECT DISTINCT actor FROM search WHERE actor LIKE 'demo-example-v1-%'"
        )}
    recorded = 0
    for scope, groups, searches in (
        ("org", (), fixture["searches"]),
        ("finance", ("finance",), fixture["finance_searches"]),
    ):
        for query_index, (query, count) in enumerate(searches, 1):
            for example in range(count):
                actor_name = f"demo-example-v1-{scope}-{query_index}-{example}"
                if actor_name in completed:
                    continue
                store.search(Principal(actor_name, groups), query, mode="bm25")
                recorded += 1
    return added, recorded
