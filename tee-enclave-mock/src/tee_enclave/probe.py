"""One-shot adapter checks for the browser drive. Prints JSON. Does not print a model key."""

from __future__ import annotations

import json
import sys

from .inference import complete
from .remote_attestation import fetch_remote_attestation


def main() -> None:
    command = sys.argv[1] if len(sys.argv) > 1 else ""
    if command == "complete":
        payload = json.load(sys.stdin)
        result = complete(payload.get("messages") or [], payload.get("model"))
        json.dump(
            {
                "content": result["content"],
                "model": result["model"],
                "provider": result["provider"],
                "stub": result["stub"],
                "calledUpstream": result["calledUpstream"],
                "inferenceMode": result["inferenceMode"],
                "attempted": result["attempted"],
            },
            sys.stdout,
        )
        return
    if command == "remote":
        json.dump(fetch_remote_attestation(), sys.stdout)
        return
    print("usage: python -m tee_enclave.probe complete|remote", file=sys.stderr)
    raise SystemExit(2)


if __name__ == "__main__":
    main()
