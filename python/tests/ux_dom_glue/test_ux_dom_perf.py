"""UxDom glue performance helpers."""

from __future__ import annotations

import json

import pytest

from ux_channel_ux_dom import CompileCache, batch_inject, inject_uids, inject_uids_cached, structure_hash


def _tree(n=5):
    return {
        "tag": "div",
        "children": [{"tag": "span", "key": str(i), "children": []} for i in range(n)],
    }


def test_structure_hash_stable():
    a = structure_hash(_tree())
    b = structure_hash(_tree())
    assert a == b


def test_compile_cache_hits():
    cache = CompileCache(maxsize=32)
    t = _tree()
    cache.inject(t, prefix="p")
    cache.inject(t, prefix="p")
    assert cache.hits >= 1
    assert cache.misses >= 1


def test_inject_uids_cached():
    ann1, sm1 = inject_uids_cached(_tree(), prefix="z")
    ann2, sm2 = inject_uids_cached(_tree(), prefix="z")
    assert set(sm1.uids) == set(sm2.uids)
    assert ann1["attrs"]["data-channel-id"]


def test_batch_inject():
    out = batch_inject([_tree(2), _tree(3)], prefix="b")
    assert len(out) == 2
    assert out[0][1].uids


def _page(name):
    return {
        "tag": "div",
        "children": [
            {"tag": "p", "attrs": {"title": f"title of {name}"}, "text": f"text of {name}"},
            {"tag": "p", "attrs": {"data-channel-id": f"id-of-{name}"}, "text": "own uid"},
            {"tag": "button", "control": {"for": f"control of {name}"}, "envelope": {"for": f"envelope of {name}"}},
        ],
    }


@pytest.mark.parametrize("paint", [
    lambda page, cache: inject_uids_cached(page),
    lambda page, cache: inject_uids_cached(page, cache=cache),
    lambda page, cache: cache.inject(page),
    lambda page, cache: batch_inject([page], cache=cache)[0],
])
def test_each_visitor_gets_their_own_page(paint):
    cache = CompileCache()
    paint(_page("alice"), cache)
    tree, slots = paint(_page("bob"), cache)
    for painted in (tree, slots.tree, slots.uids):
        assert "alice" not in json.dumps(painted) and "bob" in json.dumps(painted)
    assert cache.hits == 1 or not cache._data
    assert "alice" not in repr(cache._data) and "bob" not in repr(cache._data)


def test_the_result_is_the_one_of_inject_uids():
    cache = CompileCache()
    for name in ("alice", "bob", "bob"):
        assert cache.inject(_page(name), prefix="p") == inject_uids(_page(name), prefix="p")


def test_another_key_or_prefix_is_another_layout():
    cache = CompileCache()
    pages = [{"tag": "ul", "children": [{"tag": "li", "key": key}]} for key in ("a", "b")]
    for page in pages:
        for prefix in ("p", "q"):
            assert cache.inject(page, prefix=prefix) == inject_uids(page, prefix=prefix)


def test_a_change_to_a_result_stays_out_of_the_next_one():
    cache = CompileCache()
    tree, slots = cache.inject(_tree())
    tree["children"][0]["attrs"]["data-channel-id"] = "changed"
    slots.uids.clear()
    assert cache.inject(_tree()) == inject_uids(_tree())


def test_the_cache_keeps_the_layouts_used_last():
    cache = CompileCache(maxsize=8)
    for n in range(8):
        cache.inject(_tree(n))
    cache.inject(_tree(0))
    cache.inject(_tree(8))
    cache.hits = cache.misses = 0
    cache.inject(_tree(0))
    cache.inject(_tree(1))
    assert (cache.hits, cache.misses) == (1, 1)
