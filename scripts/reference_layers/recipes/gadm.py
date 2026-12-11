"""GADM boundaries: the world layer dissolved to states (level 1) and provinces or
municipalities (level 2) of the Amazon countries, kept as boundary lines (an outline
drawn from polygons would also stroke the edges where each tile clips them)."""

from common import SRC, WORK, main, ogr, run


def clean(name: str, build: dict) -> None:
    c = build["clean"]
    # Unzipped first: reading a 2.7 GB GeoPackage through /vsizip is very slow.
    gpkg = WORK / "gadm_410.gpkg"
    if not gpkg.exists():
        run("unzip", "-o", "-q", SRC / build["inputs"][0]["file"], "-d", WORK)
    countries = ",".join(f"'{x}'" for x in c["countries"])
    for level in c["levels"]:
        names = "NAME_1 AS name_1, ENGTYPE_1 AS type" if level == 1 else "NAME_1 AS name_1, NAME_2 AS name_2, ENGTYPE_2 AS type"
        ogr(WORK / name / f"level{level}.geojsonl", str(gpkg), "-dialect", "SQLite", "-sql",
            f"SELECT {level} AS level, GID_0 AS country, {names}, ST_Boundary(ST_Union(geom)) AS geometry "
            f"FROM gadm_410 WHERE GID_0 IN ({countries}) GROUP BY GID_{level}",
            "-nln", name, "-nlt", "MULTILINESTRING", "-lco", "COORDINATE_PRECISION=6")


if __name__ == "__main__":
    main("gadm", cleaner=clean)
