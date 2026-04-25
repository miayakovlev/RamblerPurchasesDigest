#!/usr/bin/env python3
"""Проверка IMAP: читает .env, не печатает пароль. Запуск: python imap_test.py"""

from __future__ import annotations

import imaplib
import os
import sys
from pathlib import Path

from dotenv import load_dotenv


def main() -> int:
    env_path = Path(__file__).resolve().parent / ".env"
    if not env_path.is_file():
        print("ERROR: .env not found next to this script", file=sys.stderr)
        return 1
    load_dotenv(env_path, override=True)

    email = os.getenv("RAMBLER_EMAIL", "").strip()
    pw_file = os.getenv("RAMBLER_PASSWORD_FILE", "").strip()
    if pw_file:
        password = Path(pw_file).expanduser().read_text(encoding="utf-8").strip()
    else:
        password = os.getenv("RAMBLER_PASSWORD", "").strip()
    if password.startswith("\ufeff"):
        password = password.lstrip("\ufeff")

    host = os.getenv("RAMBLER_IMAP_HOST", "imap.rambler.ru")
    port = int(os.getenv("RAMBLER_IMAP_PORT", "993"))

    if not email or not password:
        print("ERROR: set RAMBLER_EMAIL and RAMBLER_PASSWORD or RAMBLER_PASSWORD_FILE in .env", file=sys.stderr)
        return 1

    # Only safe preview
    at = email.rfind("@")
    redacted = (email[:2] + "***" + email[at:]) if at > 0 else "***"
    print(f"Trying IMAP: {host}:{port}, user={redacted}, password_len={len(password)}")

    try:
        imap = imaplib.IMAP4_SSL(host, port)
        imap.login(email, password)
        imap.logout()
    except imaplib.IMAP4.error as e:
        print("RESULT: FAIL (IMAP error)", e)
        return 2
    except OSError as e:
        print("RESULT: FAIL (network/TLS)", e)
        return 3

    print("RESULT: OK — логин и пароль для IMAP приняты")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
