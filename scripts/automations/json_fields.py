"""Project a JSON object to a fixed set of fields (no external side effects)."""
import json
import sys

request = json.load(sys.stdin)
config = request["input"]
source = request.get("previous")
if source is None:
    source = config.get("data", {})
if not isinstance(source, dict):
    raise ValueError("JSON object required")
fields = config.get("fields", [])
if not isinstance(fields, list) or not all(isinstance(key, str) for key in fields):
    raise ValueError("fields must be a list of strings")
print(json.dumps({key: source[key] for key in fields if key in source}, ensure_ascii=False))
