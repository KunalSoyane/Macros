"""
macros/utils/hash_password.py — Utility to generate Argon2id password hash for DASHBOARD_PASSWORD_HASH.

Usage:
    python -m utils.hash_password             (from inside macros/ directory)
    python -m macros.utils.hash_password      (from repo root)
    python -m utils.hash_password --password "your_secret_password"
"""

from __future__ import annotations

import argparse
import getpass
import sys
from argon2 import PasswordHasher


def generate_hash(password: str) -> str:
    hasher = PasswordHasher(
        time_cost=3,
        memory_cost=65536,
        parallelism=4,
        hash_len=32,
        salt_len=16,
    )
    return hasher.hash(password)


def main() -> None:
    parser = argparse.ArgumentParser(description="Generate an Argon2id password hash for Macros dashboard.")
    parser.add_argument(
        "--password",
        type=str,
        default=None,
        help="Optional plaintext password (if omitted, you will be prompted securely).",
    )
    args = parser.parse_args()

    password = args.password
    if not password:
        password = getpass.getpass("Enter dashboard owner password: ")
        if not password:
            print("Error: Password cannot be empty.", file=sys.stderr)
            sys.exit(1)
        confirm = getpass.getpass("Confirm password: ")
        if password != confirm:
            print("Error: Passwords do not match.", file=sys.stderr)
            sys.exit(1)

    pwd_hash = generate_hash(password)

    # Verify that the hash works with PasswordHasher
    hasher = PasswordHasher()
    assert hasher.verify(pwd_hash, password), "Self-check verification failed!"

    print("\n" + "=" * 60)
    print("Argon2id Hash Generated Successfully!")
    print("=" * 60)
    print("\nCopy the following line into your macros/.env file:\n")
    print(f"DASHBOARD_PASSWORD_HASH={pwd_hash}")
    print("\n" + "=" * 60 + "\n")


if __name__ == "__main__":
    main()
