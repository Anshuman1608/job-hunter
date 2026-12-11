"""Store the mailbox password in the operating system's credential store.

Run this yourself in a normal terminal window (not through Claude), so the password is
typed at a hidden prompt and never appears in a chat, a file or the shell history:

    uv run python scripts/secrets_setup.py set
    uv run python scripts/secrets_setup.py check     # tries a read-only login
    uv run python scripts/secrets_setup.py delete

Use an app password, not your main one, wherever the provider offers them (Gmail, Outlook,
Yahoo, iCloud, Fastmail and Zoho do). It is kept in Windows Credential Manager, the macOS
Keychain, or the Secret Service keyring on Linux. The mailbox is only ever opened read-only.
"""
from __future__ import annotations

import argparse
import getpass
import imaplib
import json
import sys

import keyring

import config
import db

SERVICE = "job-hunter-gmail"       # the name it has always been stored under, whatever the provider
DEFAULT_HOST = "imap.gmail.com"


def mail_settings() -> dict:
    return config.load_optional().prefs.get("mail") or {}


def mail_address() -> str:
    address = mail_settings().get("address")
    if not address:
        sys.exit("Set mail.address in config/preferences.json first.")
    return address


def imap_host() -> str:
    return mail_settings().get("host") or DEFAULT_HOST


def get_password(address: str) -> str | None:
    return keyring.get_password(SERVICE, address)


def password_help(address: str) -> str:
    provider, _ = config.mail_provider(address, imap_host())
    return config.MAIL_PROVIDERS.get(provider, {}).get(
        "password", "the password your provider gives for mail apps (an app password if it offers one)")


def main() -> int:
    ap = argparse.ArgumentParser(description="Manage the stored mailbox password")
    ap.add_argument("action", choices=["set", "check", "delete"])
    action = ap.parse_args().action
    address = mail_address()

    if action == "set":
        if not sys.stdin.isatty():
            sys.exit("Run this in an interactive terminal so the password can be typed at a hidden prompt.")
        print(f"Use {password_help(address)}.")
        secret = getpass.getpass(f"Password for {address} on {imap_host()} (input hidden): ").strip()
        if imap_host() == DEFAULT_HOST:
            secret = secret.replace(" ", "")
            if len(secret) != 16:
                sys.exit("A Google app password is 16 letters. Nothing was saved.")
        if not secret:
            sys.exit("Nothing was typed. Nothing was saved.")
        keyring.set_password(SERVICE, address, secret)
        print("Saved to the system credential store. Checking login...")
        action = "check"

    if action == "check":
        secret = get_password(address)
        if not secret:
            print("No password stored. Run: uv run python scripts/secrets_setup.py set")
            return 1
        try:
            imap = imaplib.IMAP4_SSL(imap_host(), 993, timeout=30)
            imap.login(address, secret)
            status, _ = imap.select("INBOX", readonly=True)
            imap.logout()
        except (imaplib.IMAP4.error, OSError) as e:
            print(f"Login to {imap_host()} failed: {e}. Check that IMAP is enabled for the mailbox, that "
                  "mail.host in preferences is right, and that the password is current.")
            return 1
        print(f"Login OK, inbox opened read-only ({status}).")
        return 0

    if action == "delete":
        try:
            keyring.delete_password(SERVICE, address)
            print("Stored password removed.")
        except keyring.errors.PasswordDeleteError:
            print("No stored password to remove.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
