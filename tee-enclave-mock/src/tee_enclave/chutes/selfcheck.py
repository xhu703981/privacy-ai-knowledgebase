"""Deterministic nonce-binding checks used by scripts/chutes-verify.test.mjs. Prints JSON."""

from __future__ import annotations

import json
import os
import sys

from tee_enclave.chutes.session import bind_verified_invocation, claim_verified_invocation, verify_chutes_channel
from tee_enclave.mode import is_chutes_provider, resolve_channel, resolve_inference_mode


def main() -> None:
    refused = verify_chutes_channel("zz", ["kept-id", 12, None])
    chute = "11111111-2222-4333-8444-555555555555"
    instance = "47fad95b-1111-4111-8111-111111111111"
    other = "00000000-0000-4000-8000-000000000099"
    now = 1_700_000_000_000
    bound = bind_verified_invocation(
        {"chuteId": chute, "instanceId": instance, "nonce": "nonce_token_ok", "expiresAtMs": now + 60_000},
        now,
    )
    other_chute = claim_verified_invocation("other-chute", instance, now + 1000)
    claimed = claim_verified_invocation(chute, instance, now + 1000)
    reclaim = claim_verified_invocation(chute, instance, now + 1000)
    rebound = bind_verified_invocation(
        {"chuteId": chute, "instanceId": instance, "nonce": "second_nonce_ok", "expiresAtMs": now + 60_000},
        now,
    )
    expired = claim_verified_invocation(chute, instance, now + 31_000)
    other_instance = claim_verified_invocation(chute, other, now)
    short_window = bind_verified_invocation(
        {"chuteId": chute, "instanceId": instance, "nonce": "short_nonce_ok", "expiresAtMs": now + 1000},
        now,
    )
    bad_nonce = bind_verified_invocation(
        {"chuteId": chute, "instanceId": instance, "nonce": "bad nonce", "expiresAtMs": now + 60_000},
        now,
    )
    json.dump(
        {
            "verifyHttp": refused["http"],
            "verifyVerified": refused["body"]["verified"],
            "chutes": is_chutes_provider(),
            "channel": resolve_channel()["channel"],
            "kind": resolve_inference_mode()["kind"],
            "bound": bound,
            "otherChute": other_chute.get("reason"),
            "claimed": claimed.get("ok") is True,
            "reclaim": reclaim.get("reason"),
            "rebound": rebound,
            "expired": expired.get("reason"),
            "otherInstance": other_instance.get("reason"),
            "shortWindow": short_window,
            "badNonce": bad_nonce,
            "mock": os.environ.get("MOCK_MODE"),
        },
        sys.stdout,
    )
    sys.stdout.write("\n")


if __name__ == "__main__":
    main()
