from __future__ import annotations

import argparse
import imaplib
import logging
import re
from dataclasses import dataclass
from datetime import datetime, timedelta
from email import message_from_bytes
from email.message import Message
from email.utils import parsedate_to_datetime
from pathlib import Path
from typing import Iterable

from apscheduler.schedulers.blocking import BlockingScheduler
from bs4 import BeautifulSoup
from dotenv import load_dotenv
from imap_tools.imap_utf7 import utf7_decode, utf7_encode
from zoneinfo import ZoneInfo
import os


LOGGER = logging.getLogger("rambler-purchases-digest")

def _add_mailbox_name(seen: set[str], out: list[str], name: str) -> None:
    t = name.strip()
    if not t or t in ("/", ".", "NIL"):
        return
    if t not in seen:
        seen.add(t)
        out.append(t)


def _skip_paren_group(s: bytes, start: int) -> int | None:
    """Return index after a balanced (...) group; start must be '(' index."""
    if start >= len(s) or s[start] != ord("("):
        return None
    depth = 0
    i = start
    while i < len(s):
        c = s[i]
        if c == ord("("):
            depth += 1
        elif c == ord(")"):
            depth -= 1
            if depth == 0:
                return i + 1
        i += 1
    return None


def _read_quoted_string(s: bytes, start: int) -> tuple[bytes, int] | None:
    if start >= len(s) or s[start] != ord('"'):
        return None
    i = start + 1
    out = bytearray()
    while i < len(s):
        c = s[i]
        if c == ord("\\") and i + 1 < len(s):
            out.append(s[i + 1])
            i += 2
        elif c == ord('"'):
            return bytes(out), i + 1
        else:
            out.append(c)
            i += 1
    return None


def _mailbox_name_from_mutf7_bytes(raw: bytes) -> str:
    try:
        return utf7_decode(raw)
    except (UnicodeError, ValueError):
        return raw.decode("ascii", errors="replace")


def _list_body_mailbox_name(s: bytes) -> str | None:
    """Parse mailbox from list response body: (flags) delimiter mailbox.

    imaplib untagged `data` is only this part, without ``* LIST ``.
    """
    s = s.rstrip()
    if not s.startswith(b"("):
        return None
    end_flags = _skip_paren_group(s, 0)
    if end_flags is None:
        return None
    rest = s[end_flags:].lstrip()
    if not rest:
        return None
    if rest[:3].upper() == b"NIL":
        r2 = rest[3:].lstrip()
    else:
        if rest[0:1] != b'"':
            return None
        _q = _read_quoted_string(rest, 0)
        if not _q:
            return None
        r2 = rest[_q[1] :].lstrip()
    if not r2:
        return None
    if r2[0:1] == b'"':
        q2 = _read_quoted_string(r2, 0)
        if not q2:
            return None
        return _mailbox_name_from_mutf7_bytes(q2[0])
    if r2[0:1] == b"{":
        return None
    token = r2.split()[0:1]
    if not token:
        return None
    return _mailbox_name_from_mutf7_bytes(token[0])


def _list_line_or_body_mailbox_name(line: bytes) -> str | None:
    """Parse mailbox: full ``* LIST`` line or imaplib body ``(flags) del mbox``."""
    s = line.rstrip()
    if s.startswith(b"* "):
        m = re.match(br"^\*\s+(?:LIST|LSUB)\s+", s, re.IGNORECASE)
        if not m:
            return None
        i = m.end()
        if i >= len(s) or s[i] != ord("("):
            return None
        s = s[i:]
    return _list_body_mailbox_name(s)


def _flatten_imap_list_item(item: object) -> list[bytes]:
    """Expand imaplib LIST/LSUB entries: bytes or (prefix, literal) tuple."""
    if item is None:
        return []
    if isinstance(item, (bytes, bytearray)):
        return [bytes(item)]
    if isinstance(item, tuple) and len(item) == 2:
        a, b = item
        if not isinstance(a, (bytes, bytearray)):
            return []
        a, b = bytes(a), (bytes(b) if b else b"")
        m = re.search(br"\{(\d+)\}\s*$", a)
        if m and b and int(m.group(1)) == len(b):
            a2 = a[: m.start()].rstrip() + b" " + b
            return [a2]
        return [a, b] if b else [a]
    return []


def _mailboxes_from_list_data(
    data: list[object] | None,
) -> list[str]:
    """Decode folder names from LIST/LSUB lines (quoted, atom INBOX, mUTF-7)."""
    names: list[str] = []
    seen: set[str] = set()
    if not data:
        return names
    for line in data:
        for b in _flatten_imap_list_item(line):
            mname = _list_line_or_body_mailbox_name(b)
            if mname:
                _add_mailbox_name(seen, names, mname)
    return names


def _collect_all_mailbox_names(imap: imaplib.IMAP4) -> list[str]:
    out: list[str] = []
    seen: set[str] = set()
    for cmd in (lambda: imap.list(), lambda: imap.lsub('""', '*')):
        st, data = cmd()
        if st != "OK" or not data:
            continue
        for name in _mailboxes_from_list_data(data):
            if name not in seen:
                seen.add(name)
                out.append(name)
    return out


def _leaf_mailbox_segment(path: str) -> str:
    """Last segment of a hierarchical IMAP name (e.g. ``INBOX/Покупки`` → ``Покупки``)."""
    s = path.strip()
    for sep in ("/", "\\"):
        if sep in s:
            s = s.rsplit(sep, 1)[-1]
    return s


def imap_select_folder(imap: imaplib.IMAP4, wanted: str) -> str:
    """Select mailbox; try UTF-7 name, IMAP-quoted form, and match LIST()."""
    wanted_n = wanted.strip()
    enc = utf7_encode(wanted_n).decode("ascii")

    for mbox in (f'"{enc}"', enc):
        st, _ = imap.select(mbox)
        if st == "OK":
            return wanted_n

    all_names = _collect_all_mailbox_names(imap)
    wanted_l = wanted_n.lower()
    for decoded in all_names:
        d = decoded.rstrip()
        if d.lower() == wanted_l or _leaf_mailbox_segment(d).lower() == wanted_l:
            enc2 = utf7_encode(d).decode("ascii")
            for mbox2 in (f'"{enc2}"', enc2):
                st2, _ = imap.select(mbox2)
                if st2 == "OK":
                    LOGGER.info("Selected folder from LIST/LSUB: %r", decoded)
                    return d

    known = all_names
    raise RuntimeError(
        f"Cannot open folder: {wanted!r}. Tried mUTF-7 name. "
        f"Folders on server (sample): {known[:20]!r}{'...' if len(known) > 20 else ''}. "
        f"Set RAMBLER_FOLDER to the exact name from web mail or list above."
    )


@dataclass
class AppConfig:
    imap_host: str
    imap_port: int
    email_address: str
    email_password: str
    folder_name: str
    output_dir: Path
    timezone_name: str
    schedule_hour: int
    schedule_minute: int


def load_config() -> AppConfig:
    env_path = Path(__file__).resolve().parent / ".env"
    load_dotenv(env_path, override=True)
    email_address = os.getenv("RAMBLER_EMAIL", "").strip()
    password_file = os.getenv("RAMBLER_PASSWORD_FILE", "").strip()
    if password_file:
        p = Path(password_file).expanduser()
        email_password = p.read_text(encoding="utf-8").strip()
    else:
        email_password = os.getenv("RAMBLER_PASSWORD", "").strip()
    if email_password.startswith("\ufeff"):
        email_password = email_password.lstrip("\ufeff")
    if not email_address or not email_password:
        raise RuntimeError(
            "Set RAMBLER_EMAIL and RAMBLER_PASSWORD (or RAMBLER_PASSWORD_FILE) in .env"
        )

    output_dir = Path(os.getenv("OUTPUT_DIR", "output")).expanduser().resolve()
    return AppConfig(
        imap_host=os.getenv("RAMBLER_IMAP_HOST", "imap.rambler.ru"),
        imap_port=int(os.getenv("RAMBLER_IMAP_PORT", "993")),
        email_address=email_address,
        email_password=email_password,
        folder_name=os.getenv("RAMBLER_FOLDER", "Покупки"),
        output_dir=output_dir,
        timezone_name=os.getenv("APP_TIMEZONE", "Europe/Moscow"),
        schedule_hour=int(os.getenv("SCHEDULE_HOUR", "23")),
        schedule_minute=int(os.getenv("SCHEDULE_MINUTE", "0")),
    )


def decode_bytes(value: bytes) -> str:
    for enc in ("utf-8", "cp1251", "latin-1"):
        try:
            return value.decode(enc)
        except UnicodeDecodeError:
            continue
    return value.decode("utf-8", errors="replace")


def normalize_text(text: str) -> str:
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()


def extract_body_text(msg: Message) -> str:
    parts: list[str] = []

    if msg.is_multipart():
        for part in msg.walk():
            content_type = part.get_content_type()
            disposition = (part.get("Content-Disposition") or "").lower()
            if "attachment" in disposition:
                continue
            payload = part.get_payload(decode=True)
            if not payload:
                continue
            if content_type == "text/plain":
                parts.append(decode_bytes(payload))
            elif content_type == "text/html":
                html = decode_bytes(payload)
                parts.append(BeautifulSoup(html, "html.parser").get_text("\n"))
    else:
        payload = msg.get_payload(decode=True)
        if payload:
            content_type = msg.get_content_type()
            if content_type == "text/html":
                html = decode_bytes(payload)
                parts.append(BeautifulSoup(html, "html.parser").get_text("\n"))
            else:
                parts.append(decode_bytes(payload))

    combined = "\n\n".join(p for p in parts if p.strip())
    return normalize_text(combined) or "(empty message body)"


def fetch_recent_messages(config: AppConfig, now_msk: datetime) -> Iterable[tuple[datetime, str]]:
    start_date = now_msk - timedelta(days=7)
    # IMAP SINCE is inclusive and date-only; we additionally filter in Python.
    since_value = start_date.strftime("%d-%b-%Y")

    imap = imaplib.IMAP4_SSL(config.imap_host, config.imap_port)
    try:
        try:
            imap.login(config.email_address, config.email_password)
        except imaplib.IMAP4.error as exc:
            raise RuntimeError(
                "IMAP login failed (Invalid login or password). "
                "1) In Rambler web mail, enable 'Access via mail clients' (see "
                "https://help.rambler.ru/mail/mail-nastrojki-pochtovogo-yashika/2129/). "
                "2) If 2FA is on, use the special 'mail client' password from your profile, not the web password. "
                "3) Check RAMBLER_EMAIL and RAMBLER_PASSWORD in .env"
            ) from exc

        imap_select_folder(imap, config.folder_name)

        status, data = imap.search(None, "SINCE", since_value)
        if status != "OK":
            raise RuntimeError("IMAP search failed")

        message_ids = data[0].split()
        for message_id in message_ids:
            status, payload = imap.fetch(message_id, "(RFC822)")
            if status != "OK" or not payload or not payload[0]:
                continue

            raw = payload[0][1]
            msg = message_from_bytes(raw)
            dt_header = msg.get("Date")
            if not dt_header:
                continue

            msg_datetime = parsedate_to_datetime(dt_header)
            if msg_datetime.tzinfo is None:
                msg_datetime = msg_datetime.replace(tzinfo=ZoneInfo(config.timezone_name))
            msg_datetime = msg_datetime.astimezone(ZoneInfo(config.timezone_name))

            if msg_datetime < start_date:
                continue

            body = extract_body_text(msg)
            yield msg_datetime, body
    finally:
        try:
            imap.logout()
        except Exception:  # noqa: BLE001
            pass


def markdown_escape_cell(value: str) -> str:
    value = value.replace("|", "\\|")
    value = value.replace("\n", "<br>")
    return value


def write_markdown_report(config: AppConfig, rows: list[tuple[datetime, str]], now_msk: datetime) -> Path:
    config.output_dir.mkdir(parents=True, exist_ok=True)
    report_path = config.output_dir / "RECIEPTSTORE.md"

    lines = [
        f"# Отчет по письмам из папки «{config.folder_name}»",
        "",
        f"- Дата формирования: {now_msk.strftime('%Y-%m-%d %H:%M:%S %Z')}",
        f"- Период выборки: последние 7 дней",
        "",
        "| Дата получения | Текст сообщения |",
        "|---|---|",
    ]

    if not rows:
        lines.append("| - | Писем за период не найдено |")
    else:
        for dt_value, text in sorted(rows, key=lambda x: x[0], reverse=True):
            dt_str = dt_value.strftime("%Y-%m-%d %H:%M:%S %Z")
            lines.append(f"| {markdown_escape_cell(dt_str)} | {markdown_escape_cell(text)} |")

    report_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return report_path


def run_job(config: AppConfig) -> None:
    tz = ZoneInfo(config.timezone_name)
    now_msk = datetime.now(tz=tz)
    LOGGER.info("Starting mailbox scan at %s", now_msk.isoformat())
    rows = list(fetch_recent_messages(config, now_msk))
    report_path = write_markdown_report(config, rows, now_msk)
    LOGGER.info("Saved report to %s (%d rows)", report_path, len(rows))


def build_scheduler(config: AppConfig) -> BlockingScheduler:
    scheduler = BlockingScheduler(timezone=ZoneInfo(config.timezone_name))
    scheduler.add_job(
        run_job,
        trigger="cron",
        hour=config.schedule_hour,
        minute=config.schedule_minute,
        args=[config],
        id="daily-rambler-purchases-report",
        replace_existing=True,
    )
    return scheduler


def main() -> None:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(message)s",
    )
    parser = argparse.ArgumentParser(description="Rambler Purchases mailbox digest")
    parser.add_argument("--once", action="store_true", help="Run one collection cycle immediately")
    args = parser.parse_args()

    config = load_config()
    if args.once:
        run_job(config)
        return

    scheduler = build_scheduler(config)
    LOGGER.info(
        "Scheduler started: daily at %02d:%02d (%s)",
        config.schedule_hour,
        config.schedule_minute,
        config.timezone_name,
    )
    scheduler.start()


if __name__ == "__main__":
    main()
