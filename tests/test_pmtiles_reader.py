"""PMTiles v3 reader: header, directories (flat and leaf), tile ids, error cases."""

import pytest

from app.services import pmtiles_reader as pm
from tests.pmtiles_builder import build_pmtiles


def _archive(blob: bytes, key: str) -> pm.PMTilesArchive:
    pm.forget(key)
    return pm.PMTilesArchive(key, lambda off, ln: blob[off : off + ln])


def test_tile_ids_follow_the_spec():
    # Values from the PMTiles v3 spec / reference implementation.
    assert pm.zxy_to_tileid(0, 0, 0) == 0
    assert pm.zxy_to_tileid(1, 0, 0) == 1
    assert pm.zxy_to_tileid(1, 0, 1) == 2
    assert pm.zxy_to_tileid(1, 1, 1) == 3
    assert pm.zxy_to_tileid(1, 1, 0) == 4
    assert pm.zxy_to_tileid(2, 0, 0) == 5


def test_tile_id_rejects_out_of_range():
    with pytest.raises(pm.PMTilesError):
        pm.zxy_to_tileid(2, 4, 0)


@pytest.mark.parametrize("use_leaf", [False, True])
def test_reads_tiles_and_missing_tiles(use_leaf):
    tiles = {(0, 0, 0): b"world", (1, 0, 0): b"nw", (3, 5, 2): b"deep"}
    arch = _archive(build_pmtiles(tiles, use_leaf=use_leaf, metadata={"name": "T", "attribution": "A"}), f"k{use_leaf}")

    for zxy, data in tiles.items():
        stored = arch.get_tile(*zxy)
        import gzip

        assert gzip.decompress(stored) == data
    assert arch.get_tile(1, 1, 1) is None  # in the zoom range, not in the file
    assert arch.get_tile(5, 0, 0) is None  # beyond max zoom
    assert arch.metadata() == {"name": "T", "attribution": "A"}
    h = arch.header
    assert (h.min_zoom, h.max_zoom, h.tile_type, h.tile_compression) == (0, 3, 1, 2)
    assert h.bounds if False else (h.min_lon, h.max_lat) == (-180.0, 85.0)


def test_uncompressed_tiles_are_returned_as_stored():
    arch = _archive(build_pmtiles({(0, 0, 0): b"raw"}, tile_compression=1), "plain")
    assert arch.get_tile(0, 0, 0) == b"raw"


def test_rejects_non_pmtiles_and_old_versions():
    with pytest.raises(pm.PMTilesError):
        pm.parse_header(b"x" * 200)
    blob = bytearray(build_pmtiles({(0, 0, 0): b"a"}))
    blob[7] = 2
    with pytest.raises(pm.PMTilesError):
        pm.parse_header(bytes(blob))
