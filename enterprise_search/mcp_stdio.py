import json
import sys

from .store import APIError, encode

QUERY = {"type": "string", "minLength": 1, "maxLength": 500}
INTERACTION = {"search_id": {"type": "string"}, "resource_id": {"type": "string"}}


def tool(name, description, properties, required):
    return {"name": name, "description": description,
            "inputSchema": {"type": "object", "properties": properties, "required": required,
                            "additionalProperties": False}}


TOOLS = [
    tool("search", "Find published internal resources available to your identity.",
         {"query": QUERY}, ["query"]),
    tool("resolve", "Resolve an authorized resource returned by one of your searches.",
         INTERACTION, list(INTERACTION)),
    tool("report_interaction", "Report an observed open or use of a search result.",
         {**INTERACTION, "kind": {"enum": ["result.opened", "resource.used"]}}, [*INTERACTION, "kind"]),
]


def call(store, actor, name, args):
    if not isinstance(args, dict):
        raise ValueError("Invalid tool arguments")
    if name == "search":
        return store.search(actor, args.get("query"))
    if name == "resolve":
        return store.interact(actor, args.get("resource_id"), args.get("search_id"), "resource.resolved")
    if name == "report_interaction" and args.get("kind") in ("result.opened", "resource.used"):
        return store.interact(actor, args.get("resource_id"), args.get("search_id"), args["kind"])
    raise ValueError("Unknown tool or invalid interaction kind")


def serve_stdio(store, actor):
    initialized = False
    while line := sys.stdin.buffer.readline(65537):
        if len(line) > 65536:
            return
        response = {"jsonrpc": "2.0", "id": None}
        try:
            request = json.loads(line)
            if not isinstance(request, dict) or request.get("jsonrpc") != "2.0":
                raise ValueError
            response["id"] = request.get("id")
            method = request.get("method")
            params = request.get("params", {})
            if "id" not in request:
                if method == "notifications/initialized":
                    initialized = True
                continue
            if not isinstance(params, dict):
                raise ValueError
            if method == "initialize":
                supported = {"2025-11-25", "2025-06-18", "2025-03-26", "2024-11-05"}
                requested = params.get("protocolVersion")
                version = requested if requested in supported else "2025-11-25"
                result = {"protocolVersion": version, "capabilities": {"tools": {}},
                          "serverInfo": {"name": "enterprise-search", "version": "0.1.0"}}
            elif method == "ping":
                result = {}
            elif not initialized:
                response["error"] = {"code": -32002, "message": "Initialize the MCP session first"}
            elif method == "tools/list":
                result = {"tools": TOOLS}
            elif method == "tools/call":
                try:
                    output = call(store, actor, params.get("name"), params.get("arguments", {}))
                    result = {"content": [{"type": "text", "text": encode(output)}]}
                except (APIError, ValueError) as error:
                    result = {"content": [{"type": "text", "text": str(error)}], "isError": True}
            else:
                response["error"] = {"code": -32601, "message": "Method not found"}
            if "error" not in response:
                response["result"] = result
        except json.JSONDecodeError:
            response["error"] = {"code": -32700, "message": "Parse error"}
        except (ValueError, TypeError, RecursionError):
            response["error"] = {"code": -32600, "message": "Invalid request"}
        print(encode(response), flush=True)
