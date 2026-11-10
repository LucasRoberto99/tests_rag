-- Schéma de la base de connaissances.
-- Exécuté automatiquement par docker-compose au premier démarrage,
-- ou à la main : psql $DATABASE_URL -f ingestion/schema.sql

CREATE EXTENSION IF NOT EXISTS vector;

CREATE TABLE IF NOT EXISTS regles (
    id        text PRIMARY KEY,          -- numéro de la règle, ex. "42.5"
    section   text NOT NULL,             -- section de premier niveau, ex. "42"
    titre     text,                      -- titre de la règle (peut être vide)
    chemin    text NOT NULL,             -- "42 Frais de mission › 42.5 Repas"
    client    text,                      -- NULL = règle générale, sinon client concerné
    texte     text NOT NULL,             -- texte intégral de la règle
    renvois   text[] NOT NULL DEFAULT '{}',  -- ids des règles citées ("cf. 12.3")
    page      int,                       -- page du PDF où commence la règle
    ordre     int NOT NULL,              -- position dans le document (pour lister dans l'ordre)
    embedding vector(768),               -- doit correspondre à EMBED_DIM

    -- Colonne calculée pour la recherche plein texte (dictionnaire français :
    -- gère les accents, pluriels, conjugaisons -> "repas", "remboursé" ~ "rembourser")
    tsv tsvector GENERATED ALWAYS AS (to_tsvector('french', chemin || ' ' || texte)) STORED
);

-- HNSW : index de plus proches voisins approximatifs. Rend la recherche vectorielle
-- rapide même sur des millions de lignes (ici c'est surtout pédagogique).
-- vector_cosine_ops -> on utilisera l'opérateur <=> (distance cosinus).
CREATE INDEX IF NOT EXISTS regles_embedding_idx
    ON regles USING hnsw (embedding vector_cosine_ops);

-- GIN : index inversé pour la recherche plein texte (mot -> lignes).
CREATE INDEX IF NOT EXISTS regles_tsv_idx ON regles USING gin (tsv);

CREATE INDEX IF NOT EXISTS regles_section_idx ON regles (section);
CREATE INDEX IF NOT EXISTS regles_client_idx ON regles (client);
