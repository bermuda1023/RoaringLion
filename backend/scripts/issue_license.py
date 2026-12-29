#!/usr/bin/env python3
"""Vendor-only offline CLI to generate Ed25519 signing keypairs and issue customer KRL1 licenses.

IMPORTANT:
- Keep your 32-byte private seed strictly offline (password manager / hardware HSM).
- NEVER commit a production private seed to git or include it in customer Docker images.
- Embed ONLY the 32-byte public key hex in ``DEFAULT_VENDOR_PUBLIC_KEY_HEX`` (or pass
  ``KRAKEN_LICENSE_PUBLIC_KEY`` at appliance build time).

Examples:
  # 1. Generate a fresh Ed25519 vendor signing keypair:
  python backend/scripts/issue_license.py --generate-keypair

  # 2. Mint a 1-year On-Prem + Enterprise Cloud license for a 500-programme / 40-seat client:
  python backend/scripts/issue_license.py --sign \\
      --private-key <64-char-private-seed-hex> \\
      --customer "Bermuda Property Re Ltd." \\
      --license-id "lic-bermuda-2027-001" \\
      --expires "2028-01-31T23:59:59Z" \\
      --max-programmes 500 \\
      --max-seats 40 \\
      --modes onprem,enterprise_cloud

  # 3. Verify an issued token offline against a public key:
  python backend/scripts/issue_license.py --verify \\
      --public-key <64-char-public-key-hex> \\
      --token "KRL1...."
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import secrets
import sys

_BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(_BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(_BACKEND_DIR))

from app.services.licensing import (  # noqa: E402
    DEFAULT_VENDOR_PUBLIC_KEY_HEX,
    LICENSE_KEY_ENV,
    LICENSE_PUBLIC_KEY_ENV,
    REQUIRE_LICENSE_ENV,
    ed25519_public_key_from_seed,
    issue_license_token,
    verify_license,
)


def main() -> int:
    parser = argparse.ArgumentParser(description="Kraken Enterprise Ed25519 License Issuer (Vendor Only)")
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--generate-keypair", action="store_true", help="Generate a new 32-byte Ed25519 keypair")
    mode.add_argument("--sign", action="store_true", help="Sign and output a customer KRL1 license token")
    mode.add_argument("--verify", action="store_true", help="Verify a KRL1 license token offline")

    parser.add_argument("--private-key", help="64-char hex Ed25519 private signing seed (keep secret!)")
    parser.add_argument("--public-key", default=DEFAULT_VENDOR_PUBLIC_KEY_HEX, help="64-char hex Ed25519 public key")
    parser.add_argument("--customer", help="Licensed customer legal entity name")
    parser.add_argument("--license-id", help="Unique license identifier (e.g. lic-2027-001)")
    parser.add_argument("--expires", help="ISO-8601 UTC expiration timestamp (e.g. 2028-01-31T23:59:59Z)")
    parser.add_argument("--grace-days", type=int, default=14, help="Post-expiry renewal grace period in days")
    parser.add_argument("--max-programmes", type=int, default=500, help="Max programmes permitted (0 = unlimited)")
    parser.add_argument("--max-seats", type=int, default=40, help="Licensed named/concurrent seats (0 = unlimited)")
    parser.add_argument(
        "--modes",
        default="onprem,enterprise_cloud",
        help="Comma-separated permitted profiles (onprem,enterprise_cloud,starter_cloud)",
    )
    parser.add_argument("--features", default="all", help="Comma-separated enabled feature flags")
    parser.add_argument("--token", help="KRL1 license token to verify")

    args = parser.parse_args()

    if args.generate_keypair:
        seed = secrets.token_bytes(32)
        pub = ed25519_public_key_from_seed(seed)
        print(
            json.dumps(
                {
                    "privateSeedHex_KEEP_OFFLINE_SECRET": seed.hex(),
                    "publicKeyHex_EMBED_IN_APPLIANCE": pub.hex(),
                },
                indent=2,
            )
        )
        return 0

    if args.sign:
        if not (args.private_key and args.customer and args.license_id and args.expires):
            parser.error("--sign requires --private-key, --customer, --license-id, and --expires")
        token = issue_license_token(
            private_seed_hex=args.private_key,
            customer=args.customer,
            license_id=args.license_id,
            expires_at=args.expires,
            grace_days=args.grace_days,
            max_programmes=None if args.max_programmes <= 0 else args.max_programmes,
            max_seats=None if args.max_seats <= 0 else args.max_seats,
            deployment_modes=[m.strip() for m in args.modes.split(",") if m.strip()],
            features=[f.strip() for f in args.features.split(",") if f.strip()],
        )
        pub_hex = ed25519_public_key_from_seed(bytes.fromhex(args.private_key.strip())).hex()
        ev = verify_license(
            {
                REQUIRE_LICENSE_ENV: "1",
                LICENSE_PUBLIC_KEY_ENV: pub_hex,
                LICENSE_KEY_ENV: token,
            }
        )
        print(
            json.dumps(
                {
                    "licenseToken": token,
                    "publicKeyHex": pub_hex,
                    "verification": ev.to_public_dict(),
                },
                indent=2,
            )
        )
        return 0

    if not args.token:
        parser.error("--verify requires --token")
    ev = verify_license(
        {
            REQUIRE_LICENSE_ENV: "1",
            LICENSE_PUBLIC_KEY_ENV: args.public_key,
            LICENSE_KEY_ENV: args.token,
        }
    )
    print(json.dumps(ev.to_public_dict(), indent=2))
    return 0 if ev.permitted else 1


if __name__ == "__main__":
    raise SystemExit(main())
