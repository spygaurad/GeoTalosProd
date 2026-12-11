# Image the reference layer recipes run in: GDAL 3.9.2 and Tippecanoe 2.79.0.
#   docker build -t geotalos/reference-recipes scripts/reference_layers
FROM ghcr.io/osgeo/gdal:ubuntu-small-3.9.2 AS tippecanoe
RUN apt-get update && apt-get install -y --no-install-recommends build-essential git ca-certificates libsqlite3-dev zlib1g-dev \
 && git clone --depth 1 --branch 2.79.0 https://github.com/felt/tippecanoe.git /src \
 && make -C /src -j"$(nproc)" && make -C /src install

FROM ghcr.io/osgeo/gdal:ubuntu-small-3.9.2
RUN apt-get update && apt-get install -y --no-install-recommends python3-yaml libsqlite3-0 unzip && rm -rf /var/lib/apt/lists/*
COPY --from=tippecanoe /usr/local/bin/tippecanoe /usr/local/bin/
