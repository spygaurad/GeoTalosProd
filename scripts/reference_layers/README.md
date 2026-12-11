# Public reference layers

Global, read-only layers shown in the map's "Reference layers" panel. They are the same for
every organization and are served by Martin through one allowlisted route,
`GET /api/v1/reference-layers/{name}/tiles/{z}/{x}/{y}.pbf` (`app/api/v1/endpoints/reference_layers.py`).
Only the layers in `catalog_seed.yaml` are reachable, so the private annotation sources on the
same Martin cannot be.

Two ways to serve a layer:

| Kind | Where it lives | Use for | Scripts |
|---|---|---|---|
| Small | PostGIS table in the `reference` schema (with a GiST index), served live by a Martin function source | Ramsar | `load_ramsar.sh` |
| Large | Tippecanoe PMTiles file in the MinIO `reference-tiles` bucket, read by Martin over S3 | everything else | `build.sh`, `upload_pmtiles.sh` |

## The manifest

`catalog_seed.yaml` has one entry per layer: where the data came from (publisher, URL, version,
fetch date, SHA-256 of every file, licence, commercial use), what the API tells the UI, the default
map style and the build settings. The API and the recipes both read it.
`source_inventory.yaml` records candidate sources that are not built yet.

## Layers and sources

| Martin id | Layer | Kind | Source (download) |
|---|---|---|---|
| `ramsar` | Ramsar Sites | PostGIS | [RSIS WFS shapefile export](https://rsis.ramsar.org/geoserver/wfs?request=GetFeature&service=wfs&version=1.0.0&typename=ramsar_sdi%3Afeatures_published&outputformat=SHAPE-ZIP), licence [CC BY 4.0](https://www.ramsar.org/licence-information) |
| `raisg_protected_areas` | Amazon protected areas | PMTiles | [RAISG](https://www.raisg.org/en/maps/), [ArcGIS REST](https://geo.socioambiental.org/webadaptor2/rest/services/raisg/) |
| `raisg_mining` | Amazon mining (RAISG) | PMTiles | [RAISG](https://www.raisg.org/en/maps/), [ArcGIS REST](https://geo.socioambiental.org/webadaptor2/rest/services/raisg/) |
| `gfw_mining` | Mining concessions | PMTiles | [GFW dataset](https://data-api.globalforestwatch.org/dataset/gfw_mining_concessions), [public 2025 ZIP](https://gfw2-data.s3.amazonaws.com/concessions/2025/final_layers/public/gfw_global_mining_concessions_v2025_public.zip), CC BY 4.0 |
| `gfw_logging` | Logging concessions | PMTiles | [WRI Resource Watch](https://api.resourcewatch.org/v1/dataset/62c3d70c-d218-458f-8342-ee6a2b0ba434), [Carto table](https://wri-01.carto.com/tables/gfw_logging) |
| `hydrorivers` | HydroRIVERS (South America) | PMTiles | [HydroSHEDS](https://www.hydrosheds.org/products/hydrorivers), [shapefile ZIP](https://data.hydrosheds.org/file/HydroRIVERS/HydroRIVERS_v10_sa_shp.zip) |
| `mrds` | USGS mineral deposits | PMTiles | [USGS MRDS](https://www.usgs.gov/publications/mineral-resources-data-system-mrds), [mrds-trim.zip](https://mrdata.usgs.gov/mrds/mrds-trim.zip), public domain |
| `cofopri` | Peru native communities | PMTiles | [GEOCATMIN](https://geocatmin.ingemmet.gob.pe/), [COFOPRI-MINAGRI layer](https://geocatmin.ingemmet.gob.pe/arcgis/rest/services/SERV_OTRAS_FUENTES/MapServer/45) |
| `osm_roads` | OpenStreetMap roads | PMTiles | [Geofabrik](https://download.geofabrik.de/south-america.html) shapefile packages, nine countries, ODbL |
| `gadm` | Administrative boundaries | PMTiles | [GADM 4.1](https://gadm.org/download_world.html) world GeoPackage (`gadm/gadm_410-gpkg.zip`), academic and non commercial use only |
| `population`, `population_density` | Population | PMTiles | [Kontur Population](https://data.humdata.org/organization/kontur) per country, release 2023-11-01 (`kontur_population/kontur_population_<ISO2>_20231101.gpkg.gz`), CC BY 4.0 |
| `species`, `species_density` | Threatened species records | PMTiles | [GBIF](https://www.gbif.org) occurrence search API, IUCN CR and EN since 2000, snapshot in `gbif_threatened/` (new one: `SNAPSHOT=1 build.sh species`); each record keeps its licence |

Checksums and licences are in `catalog_seed.yaml`. Check each publisher's terms before sharing
the tiles. Every layer's attribution is stored in its tileset metadata and shown on the map.

## Rebuild a small layer (Ramsar, PostGIS)

```bash
docker compose up -d app-db app-db-migrate          # migration 074 creates reference.ramsar
scripts/reference_layers/load_ramsar.sh /path/to/ramsar_sites_global.zip
```

Reads `features_publishedPolygon.shp` (ISO-8859-1), repairs the 103 invalid rings, keeps
`ramsarid, officialna, iso3, country_en, area_off`, and fills `geom` plus a simplified `geom_s`
(about 1 km) that is used at zoom 6 and below. Safe to rerun. Expect 7,458 rows and 1,652 sites.
Martin serves it live through `reference.ramsar_mvt()`.

## Rebuild the layers (recipes)

```bash
SRC=/path/to/downloads WORK=/path/to/scratch OUT=data/reference-tiles \
  scripts/reference_layers/build.sh                  # all 12, or name some
scripts/reference_layers/upload_pmtiles.sh           # data/reference-tiles/*.pmtiles -> MinIO
docker compose restart martin
```

Each `recipes/<name>.py` checks the source files against the pinned SHA-256, cleans them with
ogr2ogr (invalid geometry repaired, listed fields kept), tiles them with Tippecanoe 2.79.0 and
writes `<name>.pmtiles`, the heatmap `<name>_density.pmtiles` if the layer has one, and
`<name>.json` with counts, sizes, checksums and licence. They run in the image of `Dockerfile`,
built on first use. `TILE_ONLY=1` reuses the cleaned GeoJSONL. Ramsar is served from PostGIS, so
its recipe stops after cleaning and `load_ramsar.sh` loads the data.

A missing source file is downloaded when the manifest has a `download` URL (GADM, HydroRIVERS,
MRDS, Kontur), and its checksum is verified. The pinned version of the others cannot be
downloaded again, so the saved snapshot must be placed in `SRC`: keep a backup of it.

Compare two builds (feature counts equal, sizes within 2%):

```bash
python3 scripts/reference_layers/pmtiles_stats.py old/*.pmtiles > old.json
python3 scripts/reference_layers/pmtiles_stats.py new/*.pmtiles > new.json
python3 scripts/reference_layers/pmtiles_stats.py --compare old.json new.json
```

Upload every file named in `infra/docker/martin/config.yaml` before restarting Martin: if one
of them is missing from the bucket, Martin stops at startup and no tiles are served at all.

## Add a layer

1. Add its entry to `catalog_seed.yaml` and a `recipes/<name>.py`, or write a SQL function for a small one.
2. Build and upload it and add it under `pmtiles: sources:` (or `functions:`) in `infra/docker/martin/config.yaml`.

The API reads its layer names from the manifest. A layer that is in the manifest but not served is skipped in the list and returns 404 for tiles. A source in the Martin config whose file is missing stops Martin, so add the config line only together with the file.

## Notes

* Martin reads the bucket as the read-only MinIO user `martin-tiles` (policy `reference-tiles-read`,
  created by `minio-setup`); it never gets the root credentials. Its password is `MARTIN_TILES_PASSWORD`.
* Migration 074 creates the `reference` schema as `app_user`, which needs `CREATE` on the database.
  The init script grants it for new databases. An existing database needs it once:
  `GRANT CREATE ON DATABASE geoplat TO app_user;`
* The migration only creates the empty table and function; the data comes from the load script.
