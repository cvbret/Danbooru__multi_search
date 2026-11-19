"""Offline tag metadata sampled from the official API. Ratings describe posts."""

from functools import cache
from importlib.resources import files
import json

from .tag_types import TagSuggestion


@cache
def _snapshot():
    path = files("danbooru_multi_search").joinpath("data", "official_tags.json")
    return json.loads(path.read_text(encoding="utf-8"))


@cache
def load_official_tags() -> tuple[TagSuggestion, ...]:
    """Return the official tag names, categories, site counts and wiki aliases."""
    return tuple(TagSuggestion(
        record["name"], post_count=record["post_count"], category=record["category"],
        other_names=tuple(record["other_names"]),
    ) for record in _snapshot()["tags"])


def official_tag_names_for_rating(scope: str) -> frozenset[str]:
    """Tags observed on general or explicit posts in the recorded sample."""
    return frozenset(_snapshot()["rating_groups"].get(scope, ()))
