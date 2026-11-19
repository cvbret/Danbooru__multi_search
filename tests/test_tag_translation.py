from __future__ import annotations

from contextlib import closing
import sqlite3
import pytest

from danbooru_multi_search.danbooru.official_tags import load_official_tags
from danbooru_multi_search.danbooru.tag_index import TagIndexSnapshot, load_tag_csv
from danbooru_multi_search.danbooru.tag_search_index import build_suggestion_index
from danbooru_multi_search.danbooru.tag_translation import TagTranslationStore
from danbooru_multi_search.danbooru.tag_types import chinese_translation
from danbooru_multi_search.danbooru.tags import TagSuggestion


def _snapshot(*records: TagSuggestion) -> TagIndexSnapshot:
    return TagIndexSnapshot.build(tuple(records))


def test_translation_store_exposes_one_immutable_snapshot_and_all_aliases():
    snapshot = _snapshot(
        TagSuggestion("fictional_tag", ("虚构标签", "示例标签"), 3, 0)
    )
    store = TagTranslationStore(snapshot)

    assert store.snapshot is snapshot
    assert store.chinese_names("FICTIONAL_TAG") == ("虚构标签", "示例标签")
    assert store.chinese_names("missing_tag") == ()
    assert store.chinese_names("中文") == ()


def test_translation_store_emits_once_after_each_atomic_replacement():
    initial = _snapshot(TagSuggestion("first", ("第一",), 1, 0))
    replacement = _snapshot(TagSuggestion("second", ("第二",), 2, 0))
    store = TagTranslationStore(initial)
    observed = []
    store.snapshotChanged.connect(lambda: observed.append(store.snapshot))

    store.replace_snapshot(replacement)

    assert observed == [replacement]
    assert store.snapshot is replacement


def test_translation_store_rejects_mutable_or_unknown_replacements():
    store = TagTranslationStore()
    observed = []
    store.snapshotChanged.connect(lambda: observed.append(True))

    with pytest.raises(TypeError):
        store.replace_snapshot({})

    assert observed == []


def test_bundled_dictionary_covers_general_adult_and_named_entities():
    store = TagTranslationStore()
    for name, translation in (
        ("sky", "天空"), ("nude", "裸体"), ("sex", "性爱"),
        ("hatsune_miku", "初音未来"), ("genshin_impact", "原神"),
        ("haruyama_kazunori", "春山和则"),
    ):
        assert store.chinese_names(name) == (translation,)


def test_similar_tags_rank_indexed_spellings_and_keep_cold_official_names(tmp_path, monkeypatch):
    path = tmp_path / "official.sqlite3"
    monkeypatch.setattr("danbooru_multi_search.danbooru.official_catalog.CATALOG_PATH", path)
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("CREATE TABLE tags(name TEXT PRIMARY KEY,category INT,post_count INT)")
        db.executemany("INSERT INTO tags VALUES(?,?,?)",
                       [("cat",0,1), ("cat_ears",0,20), ("black_cat",0,99), ("dairi",1,93), ("sky",0,120)])
        build_suggestion_index(db)
        db.execute("INSERT INTO tags VALUES('cold_untranslated',1,1)")
    store = TagTranslationStore()
    aliases = {row.name: row for row in load_official_tags()}
    def names(term):
        return [row.name for row in store.similar_tags(term, aliases)]
    assert names("Cat") == ["cat", "cat_ears", "black_cat"]
    assert names("イリ") == ["dairi"]
    assert "sky" in names("天空")
    assert names("cold_untran") == ["cold_untranslated"]
    assert not names("确实没有这个名字") and not names("")
    store.replace_snapshot(_snapshot(TagSuggestion("cat", ("我的小猫",)), TagSuggestion("invented", ("我的小猫",))))
    assert names("小猫") == ["cat"]


def test_offline_catalog_has_chinese_labels_and_searchable_artist_readings():
    store = TagTranslationStore()
    assert not [tag.name for tag in load_official_tags() if not store.chinese_names(tag.name)]
    artist = store.search_translations("戴里", category=1)
    assert any(row.name == "dairi" and "参考音译" in row.chinese_name for row in artist)
    assert store.chinese_names("tony_taka") == ("田中贵之",)


@pytest.mark.parametrize(
    ("name", "label", "expected"),
    [
        ("unknown_artist", "unknown_artist（画师）", ""),
        ("unknown_artist", "紅雨ヒヨヨ", ""),
        ("kyoumachi_seika", "京町精华（京町セイカ）", "京町精华"),
        ("tapu_lele", "卡璞・蝶蝶（宝可梦）", "卡璞・蝶蝶（宝可梦）"),
    ],
)
def test_only_chinese_labels_are_used_as_translations(name, label, expected):
    assert chinese_translation(name, label) == expected


def test_reverse_lookup_is_ranked_paged_and_uses_the_users_translation(tmp_path):
    path = tmp_path / "labels.csv"
    path.write_text(
        "name,cn_name,post_count,category\n"
        "cat,小猫,1,0\ncat_ears,猫咪耳朵,2,0\n"
        "sky,そら,1,0\nhatsune_miku,hatsune_miku,3,4\n",
        encoding="utf8",
    )
    store = TagTranslationStore(load_tag_csv(path).snapshot)
    assert store.chinese_names("cat") == ("小猫",)
    assert store.chinese_names("sky") == ("天空",)
    assert store.chinese_names("hatsune_miku") == ("初音未来",)

    first = store.search_translations("猫", category=0, limit=4)
    second = store.search_translations("猫", category=0, offset=4, limit=4)
    assert first + second == store.search_translations("猫", category=0, limit=8)
    assert len({item.name for item in first + second}) == 8
    assert all(item.category == 0 for item in first + second)
    assert {item.name for item in first[:2]} == {"cat", "cat_ears"}
    assert [item.chinese_name for item in first if item.name == "cat"] == ["小猫"]
    assert all(item.post_count is None for item in second)
    assert not store.search_translations("猫咪耳朵", category=4)
