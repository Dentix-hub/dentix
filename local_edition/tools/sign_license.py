#!/usr/bin/env python3
"""Offline license signing CLI for DENTIX Local Edition (Eslam signer only).

Private keys must NEVER be committed to the repository.
"""

from __future__ import annotations

import argparse
import base64
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import sys
import uuid

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

PROJECT_ROOT = Path(__file__).resolve().parents[2]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from backend.local.licensing.activation_code import encode_activation_code  # noqa: E402
from backend.local.licensing.request_code import (  # noqa: E402
    decode_request_code,
    extract_request_code,
)
from backend.local.licensing.verifier import (  # noqa: E402
    TIER_SEATS,
    canonical_payload_bytes,
)


def cmd_gen_keypair(private_out: Path, public_out: Path) -> None:
    priv = Ed25519PrivateKey.generate()
    pub = priv.public_key()

    priv_pem = priv.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.PKCS8,
        encryption_algorithm=serialization.NoEncryption(),
    )
    pub_raw = pub.public_bytes(
        encoding=serialization.Encoding.Raw,
        format=serialization.PublicFormat.Raw,
    )
    pub_b64 = base64.b64encode(pub_raw).decode("ascii")

    private_out.parent.mkdir(parents=True, exist_ok=True)
    public_out.parent.mkdir(parents=True, exist_ok=True)
    private_out.write_bytes(priv_pem)
    try:
        os.chmod(private_out, 0o600)
    except OSError:
        pass
    public_out.write_text(pub_b64 + "\n", encoding="utf-8")
    print(f"Private key saved to: {private_out} (KEEP SECRET, NEVER COMMIT)")
    print(f"Public key (base64): {pub_b64}")


def _load_private_key(path_or_env: str | None) -> Ed25519PrivateKey:
    raw_path = path_or_env or os.getenv("DENTIX_SIGNING_PRIVATE_KEY_PATH", "").strip()
    if not raw_path:
        raise RuntimeError(
            "Provide --private-key or set DENTIX_SIGNING_PRIVATE_KEY_PATH"
        )
    data = Path(raw_path).expanduser().read_bytes()
    key = serialization.load_pem_private_key(data, password=None)
    if not isinstance(key, Ed25519PrivateKey):
        raise ValueError("Private key must be an Ed25519 key")
    return key


def sign_license_document(
    *,
    private_key: Ed25519PrivateKey,
    request_code: str,
    customer: str,
    tier: str,
    license_type: str,
    updates_until: str | None = None,
    trial_days: int = 14,
    now: datetime | None = None,
    license_id: str | None = None,
) -> dict:
    tier_norm = tier.strip().lower()
    if tier_norm not in TIER_SEATS:
        raise ValueError(f"Unsupported tier: {tier}")
    type_norm = license_type.strip().lower()
    if type_norm not in {"perpetual", "trial"}:
        raise ValueError(f"Unsupported license_type: {license_type}")

    decoded = decode_request_code(extract_request_code(request_code))
    issued = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)

    updates_iso: str | None = None
    if updates_until:
        dt = datetime.fromisoformat(updates_until.strip().replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        updates_iso = dt.astimezone(timezone.utc).isoformat()
    elif type_norm == "perpetual":
        updates_iso = (issued + timedelta(days=365)).isoformat()

    expires_iso: str | None = None
    if type_norm == "trial":
        expires_iso = (issued + timedelta(days=max(trial_days, 1))).isoformat()

    payload = {
        "license_id": license_id or f"DLIC-{uuid.uuid4().hex[:12].upper()}",
        "customer": customer.strip(),
        "tier": tier_norm,
        "seats": TIER_SEATS[tier_norm],
        "license_type": type_norm,
        "installation_id": decoded.installation_id,
        "issued_at": issued.isoformat(),
        "updates_until": updates_iso,
        "expires_at": expires_iso,
        "hw": decoded.hw_hashes,
    }
    signature = base64.b64encode(
        private_key.sign(canonical_payload_bytes(payload))
    ).decode("ascii")
    return {
        "version": 1,
        "payload": payload,
        "signature": signature,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="DENTIX Local Edition `.dlic` Ed25519 signer")
    sub = parser.add_subparsers(dest="command", required=True)

    p_gen = sub.add_parser("gen-keypair", help="Generate a new Ed25519 signing keypair")
    p_gen.add_argument("--private-out", type=Path, required=True)
    p_gen.add_argument("--public-out", type=Path, required=True)

    p_sign = sub.add_parser("sign", help="Sign a .dlic license file from a clinic Request Code")
    p_sign.add_argument("--private-key", help="Path to PEM private key (or DENTIX_SIGNING_PRIVATE_KEY_PATH)")
    p_sign.add_argument("--request-code", required=True)
    p_sign.add_argument("--customer", required=True)
    p_sign.add_argument("--tier", choices=["clinic", "center"], required=True)
    p_sign.add_argument("--type", dest="license_type", choices=["perpetual", "trial"], required=True)
    p_sign.add_argument("--updates-until", help="ISO date/datetime for perpetual updates support")
    p_sign.add_argument("--trial-days", type=int, default=14)
    p_sign.add_argument("--output", type=Path, required=False, default=None)

    args = parser.parse_args(argv)
    if args.command == "gen-keypair":
        cmd_gen_keypair(args.private_out, args.public_out)
        return 0

    priv = _load_private_key(args.private_key)
    doc = sign_license_document(
        private_key=priv,
        request_code=args.request_code,
        customer=args.customer,
        tier=args.tier,
        license_type=args.license_type,
        updates_until=args.updates_until,
        trial_days=args.trial_days,
    )
    activation_code = encode_activation_code(doc)
    if args.output is not None:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(json.dumps(doc, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        print(f"Signed license written to: {args.output}")
    print(f"Activation Code:\n{activation_code}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
