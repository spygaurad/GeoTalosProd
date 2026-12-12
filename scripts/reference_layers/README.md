# Public reference layers

Global, read-only layers shown in the map's "Reference layers" panel. They are the same for
every organization. Tiles come from one route,
`GET /api/v1/reference-layers/{name}/tiles/{z}/{x}/{y}.pbf` (`app/api/v1/endpoints/reference_layers.py`),
and `GET /api/v1/reference-layers` lists what is available: id, name, title, description, attribution, licence,
source URL, kind, format, geometry type, zoom range, bounds, vector layers with their fields, and the tile URL.

Every layer, of either kind, is a row in `reference.layers`. That row is what the list returns, what the
map panels read (geometry type, attribute fields, licence, source, attribution) and what a map saves a
reference to (`map_layers.reference_layer_id`, source type `reference_layer`), so a reference layer on a
map is a normal layer: a card in the left panel, style and attribute panels on the right, saved and
restored with the map. Ramsar is a row with kind `postgis`; uploaded files are kind `pmtiles`.

Two ways to serve a layer:

| Kind | Where it lives | Served by | Use for |
|---|---|---|---|
| Small | PostGIS table in the `reference` schema (GiST index) | Martin, live. Only the names in `REFERENCE_LAYERS` are ever forwarded to it, so the private annotation sources on the same Martin stay unreachable | Ramsar |
| Large | Tippecanoe `.pmtiles` file in the MinIO `reference-tiles` bucket, one row in `reference.layers` | The API itself, reading the file with range requests. Adding or hiding a layer needs no restart | everything else |

## Publish large layers (PMTiles)

Build the files with `build_pmtiles.sh` (below) or take ready-made ones, then publish them. Either:

```bash
# Local files, from the repo root (no login needed; runs inside the api container)
docker compose exec api python scripts/reference_layers/ingest_pmtiles.py          # every data/reference-tiles/*.pmtiles
docker compose exec api python scripts/reference_layers/ingest_pmtiles.py data/reference-tiles/mrds.pmtiles
```

or over HTTP as a platform admin (`Authorization: Bearer <token>`):

| Call | What it does |
|---|---|
| `POST /reference-layers/uploads` `{name,title,filename,file_size,attribution?,license?,source_url?}` | Starts a multipart upload; returns `layer_id`, `part_size`, `total_parts` |
| `PUT /reference-layers/uploads/{layer_id}/parts/{n}` (raw bytes, `part_size` each, 1-based) | Uploads one part |
| `POST /reference-layers/uploads/{layer_id}/complete` | Assembles the file, checks it is a vector PMTiles v3 file, publishes the layer. A bad file is rejected (422) and never listed |
| `DELETE /reference-layers/uploads/{layer_id}` | Aborts an upload |
| `POST /reference-layers/register` `{name,title,s3_key,...}` | Publishes a `.pmtiles` object already in the bucket |
| `GET /reference-layers/admin` | Every layer, including hidden and failed ones |
| `PATCH /reference-layers/{name}` `{title?,description?,attribution?,license?,source_url?,is_active?}` | Edit labels, or hide/show a layer. Files are never deleted |

Vector files (MVT) and raster files (png, jpeg, webp, avif) are both accepted. For vector files the
geometry type and the attribute fields (name and type) are read from the file's metadata; Tippecanoe
writes them. Title, description and attribution default to the file's own metadata. Layer names are
`[a-z0-9_]`, 2-63 characters, unique.

Who may call the HTTP endpoints: admins of the organization whose id is in
`REFERENCE_LAYERS_ADMIN_ORG_ID` (`.env`). While it is empty only `ENVIRONMENT=development` allows any
org admin; every other environment refuses. The result is visible to every tenant, so keep it to one
platform organization. Find yours with `select id, name from organizations`.

`upload_pmtiles.sh` only copies files into the bucket with `mc`; publish them afterwards with `POST /register`.

## Layers and sources

| Name | Layer | Kind | Source (download) |
|---|---|---|---|
| `ramsar` | Ramsar Sites | PostGIS | [RSIS WFS shapefile export](https://rsis.ramsar.org/geoserver/wfs?request=GetFeature&service=wfs&version=1.0.0&typename=ramsar_sdi%3Afeatures_published&outputformat=SHAPE-ZIP), licence [CC BY 4.0](https://www.ramsar.org/licence-information) |
| `raisg_protected_areas` | Amazon protected areas | PMTiles | [RAISG](https://www.raisg.org/en/maps/), [ArcGIS REST](https://geo.socioambiental.org/webadaptor2/rest/services/raisg/) |
| `raisg_mining` | Amazon mining (RAISG) | PMTiles | [RAISG](https://www.raisg.org/en/maps/), [ArcGIS REST](https://geo.socioambiental.org/webadaptor2/rest/services/raisg/) |
| `gfw_mining` | Mining concessions | PMTiles | [GFW dataset](https://data-api.globalforestwatch.org/dataset/gfw_mining_concessions), [public 2025 ZIP](https://gfw2-data.s3.amazonaws.com/concessions/2025/final_layers/public/gfw_global_mining_concessions_v2025_public.zip), CC BY 4.0 |
| `gfw_logging` | Logging concessions | PMTiles | [WRI Resource Watch](https://api.resourcewatch.org/v1/dataset/62c3d70c-d218-458f-8342-ee6a2b0ba434), [Carto table](https://wri-01.carto.com/tables/gfw_logging) |
| `hydrorivers` | HydroRIVERS (South America) | PMTiles | [HydroSHEDS](https://www.hydrosheds.org/products/hydrorivers), [shapefile ZIP](https://data.hydrosheds.org/file/HydroRIVERS/HydroRIVERS_v10_sa_shp.zip) |
| `mrds` | USGS mineral deposits | PMTiles | [USGS MRDS](https://www.usgs.gov/publications/mineral-resources-data-system-mrds), [mrds-trim.zip](https://mrdata.usgs.gov/mrds/mrds-trim.zip), public domain |
| `cofopri` | Peru native communities | PMTiles | [GEOCATMIN](https://geocatmin.ingemmet.gob.pe/), [COFOPRI-MINAGRI layer](https://geocatmin.ingemmet.gob.pe/arcgis/rest/services/SERV_OTRAS_FUENTES/MapServer/45) |

The full list with checksums and licence notes is in `SOURCES.md` and `dataset/README.md` of the
project workspace. Check each publisher's terms before sharing the tiles. Every layer's
attribution is stored in its tileset metadata and shown on the map.

## Load a small layer (Ramsar, PostGIS)

Either over HTTP (replaces the whole table in one transaction, so a failed load keeps the old data):

```bash
curl -X PUT -H "Authorization: Bearer <token>" -H "Content-Type: application/geo+json" \
     --data-binary @ramsar.geojson http://localhost:8000/api/v1/reference-layers/ramsar/data
```

The body is a GeoJSON FeatureCollection of Polygon/MultiPolygon features. Properties are read as
`ramsarid, officialna, iso3, country_en, area_off` (the full WFS names `official_name`, `country`, `area_official`
also work). Invalid rings are repaired in PostGIS. Not yet tried against the live RSIS GeoJSON export.

Or from the RSIS shapefile zip with GDAL:

```bash
docker compose up -d app-db app-db-migrate          # migration 074 creates reference.ramsar
scripts/reference_layers/load_ramsar.sh /path/to/ramsar_sites_global.zip
```

Reads `features_publishedPolygon.shp` (ISO-8859-1), repairs the 103 invalid rings, keeps
`ramsarid, officialna, iso3, country_en, area_off`, and fills `geom` plus a simplified `geom_s`
(about 1 km) that is used at zoom 6 and below. Safe to rerun. Expect 7,458 rows and 1,652 sites.
Martin serves it live through `reference.ramsar_mvt()`. Martin caches tiles by URL, so the API adds `?v=` (the
layer's `updated_at`) to every Martin request; loading Ramsar bumps it, and `load_ramsar.sh` does the same.

## Build the large layers (PMTiles)

```bash
SRC=/path/to/downloads WORK=/path/to/scratch \
  scripts/reference_layers/build_pmtiles.sh              # all seven, or name some
```

`build_pmtiles.sh` converts each source with GDAL (invalid geometry repaired, only the display
fields kept), then tiles it with Tippecanoe 2.79 (250 KB tile cap, zoom 0 to 12, density-based
thinning at low zoom). `TILE_ONLY=1` reuses the cleaned GeoJSONL and only re-tiles. The `.pmtiles`
files are written to `data/reference-tiles/` (git-ignored). Needs Docker; large layers take
minutes each and a few GB of scratch space.

## Add a layer

* Large layer: build it (`build_pmtiles.sh`, one more `build_<name>` function) and publish it as above. No code change.
* Small layer: write a SQL function like `reference.ramsar_mvt`, add it under `functions:` in `infra/docker/martin/config.yaml`, and add its name to `REFERENCE_LAYERS`.

## Notes

* The `db-bootstrap` compose service runs on every `docker compose up`, before migrations, and gives
  `app_user` `CREATE` on the database and the `reference` schema that migration 074 needs. No manual
  GRANT is needed.
* The migration only creates the empty table and function; the data comes from the load script.
