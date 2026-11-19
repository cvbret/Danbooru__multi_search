import json
from contextlib import closing
from importlib.resources import files
import sqlite3
from urllib.parse import parse_qs, urlsplit

from danbooru_multi_search.danbooru.official_tags import load_official_tags, official_tag_names_for_rating
from danbooru_multi_search.danbooru.official_catalog import OfficialTagCatalog
from danbooru_multi_search.danbooru.tag_translation import TagTranslationStore


def test_official_snapshot_has_unique_translated_tags_and_text_only_rating_samples():
    resource = files("danbooru_multi_search").joinpath("data", "official_tags.json")
    snapshot = json.loads(resource.read_text(encoding="utf-8"))
    urls = {key: urlsplit(url) for key, url in snapshot["requests"].items()}
    assert all(url.scheme == "https" and url.hostname == "danbooru.donmai.us" for url in urls.values())
    tags = load_official_tags()
    records = {item.name: item for item in tags}
    assert len(records) == len(tags) == len({row["id"] for row in snapshot["tags"]})
    assert {item.category for item in tags} == {0, 1, 3, 4}
    assert tuple(sorted(records["dairi"].other_names, key=str.isascii)) == records["dairi"].other_names
    assert "ダイリ" in records["dairi"].other_names
    store = TagTranslationStore()
    assert not [name for name in records if not store.chinese_names(name)]
    for scope, rating in (("general", "g"), ("adult", "e")):
        sample_url = urls[f"sample_{rating}"]
        assert sample_url.path == "/posts.json"
        query = parse_qs(sample_url.query)
        assert query["tags"] == [f"rating:{rating}"]
        assert query["only"] == ["id,rating,tag_string_general"]
        names = official_tag_names_for_rating(scope)
        assert names and all(records[name].category == 0 for name in names)


def test_packaged_directory_serves_rated_tags_and_searches_in_original_and_translated_names():
    catalog = OfficialTagCatalog()
    assert catalog.available
    with closing(sqlite3.connect(catalog.path.as_uri() + "?mode=ro&immutable=1", uri=True)) as db:
        origin = dict(db.execute("SELECT key,value FROM source"))
        assert origin["directory_url"] == "https://danbooru.donmai.us/tags.json"
        assert origin["samples_url"] == "https://danbooru.donmai.us/posts.json"
        for scope, rating in (("general", "g"), ("adult", "e")):
            assert int(origin["sample_posts_" + rating]) >= 100
            rows = catalog.page(None, scope, "", 64, 24)
            assert len(rows) == 24
    assert all(catalog.page(category, "all", "", 467, 1) for category in (0, 1, 3, 4))
    assert "long_hair" in catalog.similar_names("长发", 12)
    assert "hatsune_miku" in catalog.similar_names("hatsune_miku", 12)
