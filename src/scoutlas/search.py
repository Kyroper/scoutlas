from __future__ import annotations

"""Canonical deterministic search scoring for the active player snapshot."""

import unicodedata
from collections.abc import Iterable, Mapping
from functools import lru_cache
from typing import Any


UNKNOWN_TOKEN = "unknown"


def normalize_search(value: Any) -> str:
    """Fold case, accents, Turkish I variants, punctuation, and whitespace."""

    if value is None:
        return ""
    return _normalize_text(str(value))


@lru_cache(maxsize=393_216)
def _normalize_text(text: str) -> str:
    # Names, clubs and leagues repeat on every keystroke; normalising each string once keeps typing instant.
    decomposed = unicodedata.normalize("NFKD", text).casefold().replace("ı", "i")
    characters = [
        character if character.isalnum() else " "
        for character in decomposed
        if unicodedata.category(character) != "Mn"
    ]
    return " ".join("".join(characters).split())


# EA spells some names differently from how people type them. Aliases are additive variants of the query:
# the words as typed are always searched as well.
_PHRASE_ALIASES = {
    "la liga": "spain primera division", "laliga": "spain primera division", "la liga 2": "spain segunda division", "laliga 2": "spain segunda division",
    "epl": "england premier league", "mls": "major league soccer", "trendyol super lig": "super lig", "trendyol": "super lig",
    "saudi league": "saudi pro league", "roshn": "saudi pro league", "psg": "paris saint germain", "ac milan": "milano",
    "south korea": "korea republic", "north korea": "korea dpr", "ivory coast": "cote d ivoire", "dr congo": "congo dr",
    "spurs": "tottenham hotspur", "wolves": "wolverhampton wanderers",
}
_TOKEN_ALIASES = {
    "turkiye": "turkey", "netherlands": "holland", "dutch": "holland", "usa": "united states", "america": "united states",
    "uae": "united arab emirates", "czechia": "czech republic", "drc": "congo dr", "man": "manchester", "utd": "united",
    "barca": "barcelona", "munich": "munchen", "atleti": "atletico", "bjk": "besiktas", "gs": "galatasaray", "fb": "fenerbahce",
    "ts": "trabzonspor",
}


def query_variants(normalized_query: str) -> list[str]:
    variants = [normalized_query]
    phrase = _PHRASE_ALIASES.get(normalized_query)
    if phrase and phrase not in variants:
        variants.append(phrase)
    swapped = " ".join(_TOKEN_ALIASES.get(token, token) for token in normalized_query.split())
    if swapped not in variants:
        variants.append(swapped)
    return variants


def _searchable(value: Any) -> tuple[str, str] | None:
    if value is None:
        return None
    original = str(value).strip()
    normalized = normalize_search(original)
    if not normalized or normalized == UNKNOWN_TOKEN:
        return None
    return original, normalized


def _token_prefix_match(query_tokens: tuple[str, ...], value: str) -> bool:
    value_tokens = value.split()
    return bool(query_tokens) and all(
        any(value_token.startswith(query_token) for value_token in value_tokens)
        for query_token in query_tokens
    )


def _token_exact_match(query_tokens: tuple[str, ...], value: str) -> bool:
    value_tokens = set(value.split())
    return bool(query_tokens) and all(query_token in value_tokens for query_token in query_tokens)


def _text_candidate(
    value: Any,
    query: str,
    query_tokens: tuple[str, ...],
    *,
    field: str,
    exact_score: int,
    prefix_score: int,
    token_score: int,
    substring_score: int | None = None,
) -> dict[str, Any] | None:
    searchable = _searchable(value)
    if searchable is None:
        return None
    original, normalized = searchable
    if normalized == query:
        kind = "EXACT"
        score = exact_score
    elif normalized.startswith(query):
        kind = "PREFIX"
        score = prefix_score
    elif _token_exact_match(query_tokens, normalized):
        kind = "TOKEN_EXACT"
        score = prefix_score
    elif _token_prefix_match(query_tokens, normalized):
        kind = "TOKEN_PREFIX"
        score = token_score
    elif substring_score is not None and query in normalized:
        kind = "SUBSTRING"
        score = substring_score
    else:
        return None
    return {
        "score": score,
        "matched_field": field,
        "match_reason": f"{field.upper()}_{kind}",
        "matched_value": original,
        "approximate": False,
    }


def score_player(player: Mapping[str, Any], query: str) -> dict[str, Any] | None:
    """Return only the strongest evidence according to the product priority."""

    normalized_query = normalize_search(query)
    if not normalized_query or normalized_query == UNKNOWN_TOKEN:
        return None
    query_tokens = tuple(normalized_query.split())
    candidates: list[dict[str, Any]] = []

    def add(candidate: dict[str, Any] | None) -> None:
        if candidate is not None:
            candidates.append(candidate)

    add(_text_candidate(
        player.get("display_name"), normalized_query, query_tokens,
        field="display_name", exact_score=700, prefix_score=660, token_score=640,
    ))
    add(_text_candidate(
        player.get("first_name"), normalized_query, query_tokens,
        field="first_name", exact_score=600, prefix_score=580, token_score=560,
    ))
    add(_text_candidate(
        player.get("last_name"), normalized_query, query_tokens,
        field="last_name", exact_score=595, prefix_score=575, token_score=555,
    ))
    add(_text_candidate(
        player.get("common_name"), normalized_query, query_tokens,
        field="common_name", exact_score=500, prefix_score=480, token_score=460,
    ))
    for alias in player.get("search_aliases") or []:
        add(_text_candidate(
            alias, normalized_query, query_tokens,
            field="search_alias", exact_score=495, prefix_score=475, token_score=455,
        ))

    player_id = player.get("player_id")
    if isinstance(player_id, int) and normalized_query.isdigit():
        identifier = str(player_id)
        if identifier == normalized_query:
            candidates.append({
                "score": 400, "matched_field": "player_id",
                "match_reason": "PLAYER_ID_EXACT", "matched_value": identifier,
                "approximate": False,
            })
        elif identifier.startswith(normalized_query):
            candidates.append({
                "score": 380, "matched_field": "player_id",
                "match_reason": "PLAYER_ID_PREFIX", "matched_value": identifier,
                "approximate": False,
            })

    add(_text_candidate(
        player.get("team"), normalized_query, query_tokens,
        field="team", exact_score=300, prefix_score=280, token_score=260,
        substring_score=240,
    ))
    add(_text_candidate(
        player.get("nationality"), normalized_query, query_tokens,
        field="nationality", exact_score=250, prefix_score=235, token_score=225,
    ))
    add(_text_candidate(
        player.get("league"), normalized_query, query_tokens,
        field="league", exact_score=200, prefix_score=185, token_score=175,
        substring_score=165,
    ))
    add(_text_candidate(
        player.get("reference_team"), normalized_query, query_tokens,
        field="reference_team", exact_score=300, prefix_score=280, token_score=260,
        substring_score=240,
    ))
    add(_text_candidate(
        player.get("reference_league"), normalized_query, query_tokens,
        field="reference_league", exact_score=200, prefix_score=185, token_score=175,
        substring_score=165,
    ))
    add(_text_candidate(
        player.get("position"), normalized_query, query_tokens,
        field="position", exact_score=190, prefix_score=180, token_score=170,
    ))

    if not candidates:
        return None
    return max(candidates, key=lambda candidate: candidate["score"])


_HAYSTACK_FIELDS = (
    "display_name", "first_name", "last_name", "common_name", "team", "league",
    "reference_team", "reference_league", "position", "nationality", "player_id",
)
_haystack_cache: dict[str, Any] = {"key": None, "values": []}


def _haystacks(roster: list[Mapping[str, Any]]) -> list[str]:
    """One normalised text blob per player: a cheap necessary condition before the exact scorer runs."""

    key = (id(roster), len(roster), id(roster[0]) if roster else 0)
    if _haystack_cache["key"] != key:
        blobs = []
        for player in roster:
            parts = [normalize_search(player.get(field)) for field in _HAYSTACK_FIELDS]
            parts.extend(normalize_search(alias) for alias in player.get("search_aliases") or [])
            blobs.append(" ".join(part for part in parts if part))
        _haystack_cache["values"] = blobs
        _haystack_cache["key"] = key
    return _haystack_cache["values"]


def search_players(
    players: Iterable[Mapping[str, Any]],
    query: str,
    *,
    limit: int,
) -> dict[str, Any]:
    normalized_query = normalize_search(query)
    matches: list[tuple[dict[str, Any], Mapping[str, Any]]] = []
    if normalized_query and normalized_query != UNKNOWN_TOKEN:
        variants = query_variants(normalized_query)
        token_sets = [tuple(variant.split()) for variant in variants]
        roster = players if isinstance(players, (list, tuple)) else list(players)
        for player, haystack in zip(roster, _haystacks(roster) if isinstance(roster, list) else [""] * len(roster)):
            if haystack and not any(all(token in haystack for token in tokens) for tokens in token_sets):
                continue
            evidence = None
            for variant in variants:
                candidate = score_player(player, variant)
                if candidate is not None and (evidence is None or candidate["score"] > evidence["score"]):
                    evidence = candidate
            if evidence is not None:
                matches.append((evidence, player))

    matches.sort(key=lambda item: (
        -item[0]["score"],
        -(item[1].get("overall") if isinstance(item[1].get("overall"), (int, float)) else -1),
        normalize_search(item[1].get("display_name")),
        item[1].get("player_id") if isinstance(item[1].get("player_id"), int) else 2**63,
        str(item[1].get("occurrence_key") or ""),
    ))
    hits = [
        {
            "occurrence_key": player.get("occurrence_key"),
            "player_id": player.get("player_id"),
            **evidence,
        }
        for evidence, player in matches[:limit]
    ]
    return {
        "query": query,
        "normalized_query": normalized_query,
        "total_matches": len(matches),
        "limit": limit,
        "results": hits,
    }
