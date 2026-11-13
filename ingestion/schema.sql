-- Schéma de la base de connaissances (version 3 : un article = une ligne).
-- Exécuté automatiquement par docker-compose au premier démarrage (volume vide),
-- ou à la main : psql $DATABASE_URL -f ingestion/schema.sql
--
-- ⚠ Si une base créée avec l'ancien schéma (tables regles / fragments) existe,
--   recréer le volume : docker compose down -v && docker compose up -d

CREATE EXTENSION IF NOT EXISTS vector;

-- Sommaire : une ligne par section de premier niveau ("13", "42").
CREATE TABLE IF NOT EXISTS sections (
    numero    text PRIMARY KEY,          -- "36"
    titre     text NOT NULL,             -- "Règles applicables aux missions Hermès"
    client    text,                      -- NULL = section générale, sinon client concerné
    ordre     int NOT NULL               -- position dans le document
);

-- Une ligne par article codé ("CLI-HER-003"), ou par bloc sans code ("42.1",
-- "44") : c'est l'unité de recherche ET l'unité renvoyée au LLM.
CREATE TABLE IF NOT EXISTS articles (
    code          text PRIMARY KEY,          -- "CLI-HER-003", ou numéro du bloc ("42.5")
    section       text NOT NULL REFERENCES sections(numero),
    chemin        text NOT NULL,             -- "36 Règles applicables aux missions Hermès › CLI-HER-003 Repas client"
    titre         text NOT NULL,             -- "Repas client"
    client        text,                      -- NULL = règle générale (y compris CLI-AUTH-*), sinon client
    texte         text NOT NULL,             -- texte de l'article, sans titre ni préfixe
    texte_indexe  text NOT NULL,             -- "[chemin]\ntexte" : ce qui est embeddé ET indexé en plein texte
    page          int,                       -- page du PDF où commence l'article
    ordre         int NOT NULL UNIQUE,       -- position dans le document
    -- Codes cités dans le texte ("FIN-HIE-007"), blocs ("42.5") et sections
    -- entières, préfixées pour les distinguer des codes ("section 13").
    renvois       text[] NOT NULL DEFAULT '{}',

    embedding         vector(768),           -- doit correspondre à EMBED_DIM
    version_chunking  text NOT NULL DEFAULT '3',  -- 3 = article (2 = section + fragments)
    modele_embedding  text,

    -- Plein texte (dictionnaire français) sur le MÊME texte que l'embedding.
    tsv tsvector GENERATED ALWAYS AS (to_tsvector('french', texte_indexe)) STORED
);

CREATE INDEX IF NOT EXISTS articles_tsv_idx ON articles USING gin (tsv);
CREATE INDEX IF NOT EXISTS articles_section_idx ON articles (section);
CREATE INDEX IF NOT EXISTS articles_client_idx ON articles (client);

-- Pas d'index HNSW / IVFFlat sur embedding : choix assumé. Avec ~380 vecteurs,
-- la recherche exacte (parcours complet) est instantanée et sans perte de rappel.
-- À reconsidérer au-delà de quelques dizaines de milliers d'articles.
