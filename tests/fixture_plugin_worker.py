"""Local fixture for process lifecycle tests. It has no external effects."""
import json
import sys
import time


mode = sys.argv[1]
handshakes = 0
for line in sys.stdin:
    document = json.loads(line)
    if document["capability"] == "core.ping":
        handshakes += 1
        if mode == "lost_heartbeat" and handshakes > 1:
            time.sleep(30)
        payload = {"ready": True}
    elif mode == "exit":
        sys.exit(7)
    elif mode == "hang":
        time.sleep(30)
        continue
    elif mode == "invalid":
        print("{malformed", flush=True)
        continue
    else:
        payload = {"text": "fixture", "emotion": "平静"}
    response = {key: document[key] for key in ("plugin_id", "protocol_version", "request_id", "trace_id")}
    print(json.dumps({**response, "result": payload}), flush=True)
