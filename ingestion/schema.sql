-- Schéma de la base de connaissances.
-- Exécuté automatiquement par docker-compose au premier démarrage,
-- ou à la main : psql $DATABASE_URL -f ingestion/schema.sql

CREATE EXTENSION IF NOT EXISTS vector;

-- Source de vérité : une ligne par règle du document, texte complet.
-- Pas d'embedding ici : la recherche vectorielle passe par les fragments.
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

    -- Recherche plein texte sur la règle complète (dictionnaire français)
    tsv tsvector GENERATED ALWAYS AS (to_tsvector('french', chemin || ' ' || texte)) STORED
);

CREATE INDEX IF NOT EXISTS regles_tsv_idx ON regles USING gin (tsv);
CREATE INDEX IF NOT EXISTS regles_section_idx ON regles (section);
CREATE INDEX IF NOT EXISTS regles_client_idx ON regles (client);

-- Fragments : morceaux de règles utilisés pour la recherche vectorielle.
-- Chaque règle courte a un seul fragment ; les longues sont sous-découpées.
CREATE TABLE IF NOT EXISTS fragments (
    id                  text PRIMARY KEY,       -- "10#1", "10#2", ou "3" si fragment unique
    regle_id            text NOT NULL REFERENCES regles(id) ON DELETE CASCADE,
    ordre               int NOT NULL,           -- position du fragment dans la règle
    texte               text NOT NULL,          -- texte du fragment (préfixé du chemin)
    embedding           vector(768),            -- doit correspondre à EMBED_DIM
    version_chunking    text NOT NULL DEFAULT '1',
    modele_embedding    text,

    tsv tsvector GENERATED ALWAYS AS (to_tsvector('french', texte)) STORED
);

CREATE INDEX IF NOT EXISTS fragments_regle_idx ON fragments (regle_id);
CREATE INDEX IF NOT EXISTS fragments_tsv_idx ON fragments USING gin (tsv);
