"""A tiny MCP server for the tests: one tool that adds, one that fails."""
import json
import sys

for line in sys.stdin:
    msg = json.loads(line)
    if "id" not in msg:
        continue
    method, params = msg.get("method"), msg.get("params") or {}
    if method == "initialize":
        result = {"protocolVersion": params.get("protocolVersion"), "capabilities": {"tools": {}}, "serverInfo": {"name": "fake", "version": "1"}}
    elif method == "tools/list":
        result = {"tools": [
            {"name": "add", "description": "Adds two whole numbers and gives the sum.", "inputSchema": {"type": "object", "properties": {"a": {"type": "integer"}, "b": {"type": "integer"}}}},
            {"name": "stock", "description": "How many of an item the warehouse holds.", "inputSchema": {"type": "object", "properties": {"item": {"type": "string"}}}},
        ]}
    elif method == "tools/call" and params.get("name") == "add":
        args = params.get("arguments") or {}
        result = {"content": [{"type": "text", "text": str(int(args.get("a", 0)) + int(args.get("b", 0)))}]}
    elif method == "tools/call" and params.get("name") == "stock":
        result = {"content": [{"type": "text", "text": json.dumps({"item": (params.get("arguments") or {}).get("item"), "count": 4217})}]}
    elif method == "tools/call":
        print(json.dumps({"jsonrpc": "2.0", "id": msg["id"], "error": {"code": -32602, "message": "no such tool"}}), flush=True)
        continue
    else:
        result = {}
    print("a log line that is not JSON", flush=True)
    print(json.dumps({"jsonrpc": "2.0", "id": msg["id"], "result": result}), flush=True)
