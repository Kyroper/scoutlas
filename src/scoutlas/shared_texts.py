"""Texts that repeat for thousands of players are stored once.

Two thirds of a stored player used to be the same words again: which table a value was read from and whether
it is verified. A save of 22,000 players has about 15 different status texts and some dozens of evidence
templates. They live in ``shared_texts`` under a key made from their own content; the player's row keeps the
key and what is really this player's own. Rows written before this (the full texts) are still read as they are.
"""
from __future__ import annotations

import hashlib
import json
import re
import sqlite3
from typing import Any, Iterable, Mapping

from .errors import ContainerError

_canonical = json.JSONEncoder(ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode
_CONSTANT_PARTS = ("provenance", "source", "status")
# Loan facts are searched in the stored text and read without the player's fields, so they stay complete.
_ALWAYS_COMPLETE = frozenset({"loan_status", "parent_club_id", "loan_end_date", "club_contract"})

_KEY = re.compile(r'"t":"([0-9a-f]{20})"')

# Keys are derived from the text, so one table serves every database this process opens.
_texts: dict[str, str] = {}
_parsed: dict[str, Any] = {}
_keys: dict[str, str] = {}

TABLE = "CREATE TABLE IF NOT EXISTS shared_texts (text_key TEXT PRIMARY KEY, text TEXT NOT NULL) WITHOUT ROWID"


def _share(text: str) -> str:
    key = _keys.get(text)
    if key is None:
        key = hashlib.sha256(text.encode("utf-8")).hexdigest()[:20]
        _texts[key] = text
        _keys[text] = key
    return key


def _shared(key: str) -> Any:
    value = _parsed.get(key)
    if value is None:
        if key not in _texts:
            raise ContainerError(f"The history database is incomplete: shared text {key} is missing.")
        value = _parsed[key] = json.loads(_texts[key])
    return value


def load(connection: sqlite3.Connection) -> None:
    """Make the texts of this database known. Call before reading player rows."""
    if connection.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='shared_texts'").fetchone() is None:
        return      # written by an earlier version: every row carries its full texts
    for key, text in connection.execute("SELECT text_key, text FROM shared_texts"):
        _texts.setdefault(key, text)


def save(connection: sqlite3.Connection, stored: Iterable[tuple[str, str]]) -> None:
    """Store the texts that these (status, evidence) pairs refer to, in the caller's transaction."""
    keys: set[str] = set()
    for status, evidence in stored:
        if status.startswith("@"):
            keys.add(status[1:])
        keys.update(_KEY.findall(evidence))
    connection.executemany("INSERT OR IGNORE INTO shared_texts(text_key, text) VALUES (?, ?)",
                           [(key, _texts[key]) for key in sorted(keys & _texts.keys())])


def pack_status(status_json: str) -> str:
    return "@" + _share(status_json)


def read_status(stored: str | None) -> dict[str, Any]:
    if not stored:
        return {}
    return dict(_shared(stored[1:])) if stored.startswith("@") else json.loads(stored)


def _pack(custom: Mapping[str, Mapping[str, Any]], provenance: str | None, fields: Mapping[str, Any]) -> str:
    template: dict[str, Any] = {}
    own: dict[str, Any] = {}
    for name, item in custom.items():
        constant = {part: item[part] for part in _CONSTANT_PARTS if part in item}
        same, rest = [], {}
        for part, value in item.items():
            if part in constant:
                continue
            field = name if part == "value" else part
            if name not in _ALWAYS_COMPLETE and field in fields and type(fields[field]) is type(value) and fields[field] == value:
                same.append(part)       # the player's own fields already hold it
            else:
                rest[part] = value
        template[name] = [constant, sorted(same)]
        if rest:
            own[name] = rest
    key = _share(_canonical({"keys": template, "prov": provenance}))
    return f'"own":{_canonical(own)},"t":"{key}"'


def pack_evidence(custom: Mapping[str, Mapping[str, Any]], save_only: Mapping[str, Mapping[str, Any]],
                  provenance: str | None, fields: Mapping[str, Any]) -> tuple[str, str]:
    """(text to store, the same without the evidence that belongs to one save)."""
    version = f'{{"_fmt":3,{_pack(custom, provenance, fields)}}}'
    if not save_only:
        return version, version
    return f'{version[:-1]},"x":{{{_pack(save_only, None, fields)}}}}}', version


def read_evidence(parsed: Mapping[str, Any], fields: Mapping[str, Any], only: frozenset[str] | set[str] | None = None,
                  ) -> tuple[dict[str, dict[str, Any]], str | None]:
    """The custom evidence and the shared provenance, exactly as they were packed."""
    if "x" in parsed:
        result, provenance = read_evidence({key: parsed[key] for key in ("own", "t")}, fields, only)
        result.update(read_evidence(parsed["x"], fields, only)[0])
        return result, provenance
    template = _shared(parsed["t"])
    own = parsed.get("own") or {}
    result: dict[str, dict[str, Any]] = {}
    for name, (constant, same) in template["keys"].items():
        if only is not None and name not in only:
            continue
        item = dict(constant)
        for part in same:
            field = name if part == "value" else part
            if field in fields:         # callers that read only loan facts pass no fields
                item[part] = fields[field]
        if name in own:
            item.update(own[name])
        result[name] = item
    return result, template["prov"]
