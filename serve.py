"""VeriFlow v3 entry point: WebSocket server on $PORT (protocol v1).

All logic lives in harness.py; taskbridge.py implements the evaluator
protocol (task message in, harness-initiated exec/read_file/write_file/
http requests out, done/error to finish).
"""
import taskbridge
from harness import solve

if __name__ == "__main__":
    taskbridge.run(solve)
