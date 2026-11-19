"""Browse verified Danbooru tag categories and the user's saved tags."""

from __future__ import annotations

from collections.abc import Callable, Iterator, Mapping

from danbooru_multi_search.danbooru.models import DanbooruPost
from danbooru_multi_search.danbooru.query_language import AndNode, NotNode, OrNode, TagNode, parse_query_expression
from danbooru_multi_search.danbooru.tag_syntax import normalize_tag_name
from danbooru_multi_search.danbooru.tag_types import TagSuggestion


CATEGORY_CODES = {"general": 0, "artist": 1, "character": 4, "copyright": 3}
CATEGORY_NAMES = {code: name for name, code in CATEGORY_CODES.items()}



def gallery_tags(posts: tuple[DanbooruPost, ...]) -> dict[str, TagSuggestion]:
    tags = {}
    for post in posts:
        for category, code in CATEGORY_CODES.items():
            for name in getattr(post, category + "_tags"):
                if name not in tags:
                    try:
                        normalized = normalize_tag_name(name)
                    except ValueError:
                        continue
                    tags[normalized] = TagSuggestion(normalized, category=code)
    return tags


def browse_tags(
    category: str, term: str, favorite: Mapping[str, TagSuggestion], official: Mapping[str, TagSuggestion],
    translations: Callable[[str], tuple[str, ...]],
    *, examples: frozenset[str] | None = None,
) -> Iterator[TagSuggestion]:
    """Yield distinct tags in the chosen category, enriching entries by canonical name."""
    term = term.strip().casefold()
    if term.isascii():
        term = term.replace(" ", "_")
    candidates = favorite.values() if category == "favorites" else official.values()
    for entry in candidates:
        name = entry.name
        if examples is not None and name not in examples:
            continue
        remote = official.get(name)
        code = entry.category
        if code not in CATEGORY_NAMES or (category != "favorites" and code != CATEGORY_CODES[category]):
            continue
        aliases = remote.other_names if remote is not None else ()
        if term.isascii() and not name.startswith(term) and not any(term in alias.casefold() for alias in aliases):
            continue
        names = translations(name)
        if term and not name.startswith(term) and not any(term in alias.casefold() for alias in (*names, *aliases)):
            continue
        count = remote.post_count if remote is not None else entry.post_count
        yield TagSuggestion(name, names, count, code, aliases)


def selection_expression(groups: Mapping[str, str]) -> str:
    """Turn the three visible groups into one expression for the existing query editor."""
    terms = [name for name, group in groups.items() if group == "all"]
    alternatives = [name for name, group in groups.items() if group == "any"]
    exclusions = ["NOT " + name for name, group in groups.items() if group == "exclude"]
    if alternatives:
        clause = " OR ".join(alternatives)
        terms.append(f"({clause})" if len(alternatives) > 1 and (terms or exclusions) else clause)
    return " AND ".join(terms + exclusions)


def selection_groups(expression: str) -> dict[str, str] | None:
    """Read exactly the AST shapes the three picker groups can express."""
    if not expression.strip():
        return {}
    root = parse_query_expression(expression).root
    result: dict[str, str] = {}
    has_alternatives = False
    for clause in root.operands if isinstance(root, AndNode) else (root,):
        if isinstance(clause, TagNode):
            tags, group = (clause,), "all"
        elif isinstance(clause, NotNode) and isinstance(clause.operand, TagNode):
            tags, group = (clause.operand,), "exclude"
        elif isinstance(clause, OrNode) and not has_alternatives and all(isinstance(node, TagNode) for node in clause.operands):
            tags, group = clause.operands, "any"
            has_alternatives = True
        else:
            return None
        for tag in tags:
            if tag.name in result:
                return None
            result[tag.name] = group
    return result
