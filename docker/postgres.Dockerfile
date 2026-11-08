# Postgres 17 with PostGIS (maps) and pgvector (the recommender's vectors), the same versions used locally.
# The official image already has the PostgreSQL apt repository, which ships pgvector.
FROM postgis/postgis:17-3.5
RUN apt-get update \
    && apt-get install -y --no-install-recommends postgresql-17-pgvector \
    && rm -rf /var/lib/apt/lists/*
