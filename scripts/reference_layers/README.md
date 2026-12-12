# Public reference layers

Global, read-only layers shown in the map's "Reference layers" panel. They are the same for
every organization and only the platform organization changes them. Nothing about a layer is in
code: every layer is a row in `reference.layers` with its descriptor (geometry, attributes, heatmap
weights), default style and source (`reference.sources`: publisher, version, licence, commercial use).

| Route | What it returns |
|---|---|
| `GET /api/v1/reference-layers` | Every published layer: id, name, title, zoom range, bounds, tile URL, `geometry`, `attributes`, `default_weight`, `count_max`, `style` (the default style), `density_tile_url` (heatmap points, when built), `source` |
| `GET /api/v1/reference-layers/{name}/tiles/{z}/{x}/{y}.pbf` | Tiles, publicly cacheable |
| `GET /api/v1/reference-layers/sources` | Every source with its licence and commercial-use verdict |
| `GET/PUT/DELETE /api/v1/projects/{project_id}/reference-layers[/{name}]` | The layers a project uses, each with the project's `style_override` and `filter` |

A reference layer on a map is a normal map layer (`map_layers.reference_layer_id`, source type
`reference_layer`). Styles resolve as `map_layers.style_override`, then
`project_layers.style_override`, then the layer's `default_style`, all in the browser, so two
projects can draw the same layer differently while the tiles stay shared.

Two ways to serve a layer:

| Kind | Where it lives | Served by | Use for |
|---|---|---|---|
| `postgis` | Table in the `reference` schema (GiST index) | Martin, live. Only Martin function sources in the `reference` schema (`infra/docker/martin/config.yaml`) are ever forwarded, so the private annotation sources on the same Martin stay unreachable | Ramsar |
| `pmtiles` | Tippecanoe `.pmtiles` file in the MinIO `reference-tiles` bucket | The API, reading the file with range requests. No Martin change or restart | everything else |

A heatmap point tileset (`<name>_density`) is a row of its own whose `density_of` points at the
layer it draws; it is served but never listed.

## The manifest and the seed

`catalog_seed.yaml` has one entry per layer: where the data came from (publisher, URL, version,
fetch date, SHA-256 of every file, licence, commercial use), the descriptor, the default map style
and the build settings. The recipes build from it, and the seed loads its catalog fields into the
registry:

```bash
docker compose exec api python -m app.services.reference_catalog     # or POST /reference-layers/admin/seed
```

The seed upserts one source per layer and replaces each existing row's descriptor, default style,
labels and source; the file, status and visibility stay as they are. A PMTiles layer that has no
row yet is registered from `<name>.pmtiles` at the bucket root. Files it cannot find are listed in
`missing_files`, not an error. After the seed, edit rows with `PATCH /reference-layers/{name}` and
`PATCH /reference-layers/admin/sources/{key}`; rerunning the seed puts the manifest values back.

`source_inventory.yaml` records candidate sources that are not built yet.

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
| `osm_roads` | OpenStreetMap roads | PMTiles | [Geofabrik](https://download.geofabrik.de/south-america.html) shapefile packages, nine countries, ODbL |
| `gadm` | Administrative boundaries | PMTiles | [GADM 4.1](https://gadm.org/download_world.html) world GeoPackage (`gadm/gadm_410-gpkg.zip`), academic and non commercial use only |
| `population`, `population_density` | Population | PMTiles | [Kontur Population](https://data.humdata.org/organization/kontur) per country, release 2023-11-01 (`kontur_population/kontur_population_<ISO2>_20231101.gpkg.gz`), CC BY 4.0 |
| `species`, `species_density` | Threatened species records | PMTiles | [GBIF](https://www.gbif.org) occurrence search API, IUCN CR and EN since 2000, snapshot in `gbif_threatened/` (new one: `SNAPSHOT=1 build.sh species`); each record keeps its licence |

Checksums, licences and the commercial-use verdict are in `catalog_seed.yaml` (and, after the seed,
in `reference.sources`). Every layer's attribution is shown on the map.

## Build the layers (recipes)

```bash
SRC=/path/to/downloads WORK=/path/to/scratch OUT=data/reference-tiles \
  scripts/reference_layers/build.sh                  # all 12, or name some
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

## Publish PMTiles layers

Upload and register the built files, then seed their catalog fields:

```bash
docker compose exec api python scripts/reference_layers/ingest_pmtiles.py          # every data/reference-tiles/*.pmtiles
docker compose exec api python scripts/reference_layers/ingest_pmtiles.py data/reference-tiles/mrds.pmtiles
docker compose exec api python -m app.services.reference_catalog
```

Or over HTTP as a platform admin (`Authorization: Bearer <token>`):

| Call | What it does |
|---|---|
| `POST /reference-layers/uploads` `{name,title,filename,file_size,attribution?,license?,source_url?}` | Starts a multipart upload; returns `layer_id`, `part_size`, `total_parts` |
| `PUT /reference-layers/uploads/{layer_id}/parts/{n}` (raw bytes, `part_size` each, 1-based) | Uploads one part |
| `POST /reference-layers/uploads/{layer_id}/complete` | Assembles the file, checks it is a PMTiles v3 file, publishes the layer. A bad file is rejected (422) and never listed |
| `DELETE /reference-layers/uploads/{layer_id}` | Aborts an upload |
| `POST /reference-layers/register` `{name,title,s3_key,...}` | Publishes a `.pmtiles` object already in the bucket |
| `GET /reference-layers/admin` | Every layer, including hidden, failed and heatmap rows |
| `PATCH /reference-layers/{name}` `{title?,description?,attribution?,license?,source_url?,is_active?,descriptor?,default_style?,source_key?}` | Edit labels, descriptor, default style or source, or hide/show a layer. Files are never deleted |
| `POST /reference-layers/admin/sources`, `PATCH /reference-layers/admin/sources/{key}` | Add or edit a source |
| `POST /reference-layers/admin/seed` | Load `catalog_seed.yaml` (see above) |

Vector files (MVT) and raster files (png, jpeg, webp, avif) are both accepted. For vector files the
geometry type and the attribute fields (name and type) are read from the file's metadata; Tippecanoe
writes them. Layer names are `[a-z0-9_]`, 2-63 characters, unique.

Who may call these: admins of the platform organization, `PLATFORM_ORG_ID` in `.env` (the old name
`REFERENCE_LAYERS_ADMIN_ORG_ID` is still read when it is unset). While both are empty only
`ENVIRONMENT=development` allows any org admin; every other environment refuses. Find the id with
`select id, name from organizations`.

`upload_pmtiles.sh` only copies files to the bucket root with `mc`; the seed (or `POST /register`)
publishes them from there.

## Load a small layer (Ramsar, PostGIS)

Either over HTTP (replaces the whole table in one transaction, so a failed load keeps the old data):

```bash
curl -X PUT -H "Authorization: Bearer <token>" -H "Content-Type: application/geo+json" \
     --data-binary @ramsar.geojson http://localhost:8000/api/v1/reference-layers/ramsar/data
```

The body is a GeoJSON FeatureCollection of Polygon/MultiPolygon features. Properties are read as
`ramsarid, officialna, iso3, country_en, area_off` (the full WFS names `official_name`, `country`, `area_official`
also work). Invalid rings are repaired in PostGIS.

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

## Add a layer

* PMTiles layer: add its entry to `catalog_seed.yaml` and a `recipes/<name>.py`, build it, publish it
  and run the seed. No code change, no restart.
* PostGIS layer: write a SQL function like `reference.ramsar_mvt`, add it under `functions:` (schema
  `reference`) in `infra/docker/martin/config.yaml`, insert its registry row with kind `postgis`
  (as migration 079 does for Ramsar) and run the seed.

## Notes

* The `db-bootstrap` compose service runs on every `docker compose up`, before migrations, and gives
  `app_user` `CREATE` on the database and the `reference` schema that migration 074 needs. No manual
  GRANT is needed.
* The migrations only create the empty tables and functions; the data comes from the load scripts
  and the seed.
