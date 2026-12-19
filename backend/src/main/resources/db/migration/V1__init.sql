CREATE TABLE users (
    id              BIGSERIAL PRIMARY KEY,
    email           VARCHAR(255) UNIQUE NOT NULL,
    password_hash   VARCHAR(255) NOT NULL,
    name            VARCHAR(100),
    created_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at      TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE marketplaces (
    id      SMALLSERIAL PRIMARY KEY,
    code    VARCHAR(32) UNIQUE NOT NULL,
    name    VARCHAR(100) NOT NULL
);

INSERT INTO marketplaces (code, name) VALUES
    ('wb', 'Wildberries'),
    ('ozon', 'Ozon'),
    ('yamarket', 'Яндекс.Маркет');

CREATE TABLE categories (
    id              BIGSERIAL PRIMARY KEY,
    marketplace_id  SMALLINT NOT NULL REFERENCES marketplaces(id),
    external_id     VARCHAR(64),
    name            VARCHAR(255) NOT NULL,
    parent_id       BIGINT REFERENCES categories(id),
    created_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (marketplace_id, external_id)
);

CREATE INDEX idx_categories_parent ON categories(parent_id);

CREATE TABLE requests (
    id              BIGSERIAL PRIMARY KEY,
    user_id         BIGINT REFERENCES users(id) ON DELETE SET NULL,
    title           VARCHAR(500) NOT NULL,
    description     TEXT,
    keywords        TEXT[],
    category_id     BIGINT REFERENCES categories(id),
    base_price      NUMERIC(12,2),
    status          VARCHAR(32) NOT NULL DEFAULT 'pending',
    error_message   TEXT,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    finished_at     TIMESTAMPTZ
);

CREATE INDEX idx_requests_user ON requests(user_id);
CREATE INDEX idx_requests_status ON requests(status);
CREATE INDEX idx_requests_created ON requests(created_at DESC);

CREATE TABLE products (
    id              BIGSERIAL PRIMARY KEY,
    marketplace_id  SMALLINT NOT NULL REFERENCES marketplaces(id),
    external_id     VARCHAR(64) NOT NULL,
    request_id      BIGINT REFERENCES requests(id) ON DELETE CASCADE,
    title           VARCHAR(500) NOT NULL,
    brand           VARCHAR(255),
    category_id     BIGINT REFERENCES categories(id),
    description     TEXT,
    url             TEXT,
    first_seen_at   TIMESTAMPTZ NOT NULL DEFAULT now(),
    last_seen_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (marketplace_id, external_id)
);

CREATE INDEX idx_products_request ON products(request_id);
CREATE INDEX idx_products_category ON products(category_id);
CREATE INDEX idx_products_brand ON products(brand);

CREATE TABLE product_snapshots (
    id                  BIGSERIAL PRIMARY KEY,
    product_id          BIGINT NOT NULL REFERENCES products(id) ON DELETE CASCADE,
    price               NUMERIC(12,2),
    discount_percent    NUMERIC(5,2),
    rating              NUMERIC(3,2),
    reviews_count       INTEGER,
    questions_count     INTEGER,
    stock_qty           INTEGER,
    rank_in_search      INTEGER,
    sales_proxy         NUMERIC(12,2),
    parsed_at           TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX idx_snapshots_product_time ON product_snapshots(product_id, parsed_at DESC);
CREATE INDEX idx_snapshots_parsed_at ON product_snapshots(parsed_at DESC);

CREATE TABLE product_features (
    id                      BIGSERIAL PRIMARY KEY,
    product_id              BIGINT NOT NULL REFERENCES products(id) ON DELETE CASCADE,
    snapshot_id             BIGINT REFERENCES product_snapshots(id) ON DELETE SET NULL,
    request_id              BIGINT REFERENCES requests(id) ON DELETE CASCADE,
    price                   NUMERIC(12,2),
    avg_price_in_category   NUMERIC(12,2),
    min_price_in_category   NUMERIC(12,2),
    max_price_in_category   NUMERIC(12,2),
    competitors_count       INTEGER,
    avg_rating_in_category  NUMERIC(3,2),
    avg_reviews_in_category NUMERIC(12,2),
    title_length            INTEGER,
    description_length      INTEGER,
    keywords_count          INTEGER,
    month                   SMALLINT,
    day_of_week             SMALLINT,
    is_holiday              BOOLEAN DEFAULT FALSE,
    lag_7d_sales            NUMERIC(12,2),
    lag_30d_sales           NUMERIC(12,2),

    target_sales_proxy      NUMERIC(12,2),
    created_at              TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX idx_features_product ON product_features(product_id);
CREATE INDEX idx_features_request ON product_features(request_id);

CREATE TABLE ml_models (
    id              BIGSERIAL PRIMARY KEY,
    name            VARCHAR(100) NOT NULL,          -- 'demand_xgb_v1'
    task            VARCHAR(32) NOT NULL,           -- 'demand' | 'price'
    algorithm       VARCHAR(64) NOT NULL,           -- 'xgboost', 'lightgbm'
    version         VARCHAR(32) NOT NULL,
    metrics         JSONB,                          -- {'mae': 12.3, 'r2': 0.81}
    params          JSONB,                          -- гиперпараметры
    artifact_path   TEXT NOT NULL,                  -- путь к файлу модели
    is_active       BOOLEAN NOT NULL DEFAULT FALSE,
    trained_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (name, version)
);

CREATE INDEX idx_models_task_active ON ml_models(task, is_active);

CREATE TABLE predictions (
    id                  BIGSERIAL PRIMARY KEY,
    request_id          BIGINT NOT NULL REFERENCES requests(id) ON DELETE CASCADE,
    demand_model_id     BIGINT REFERENCES ml_models(id),
    price_model_id      BIGINT REFERENCES ml_models(id),

    demand_value        NUMERIC(12,2),              -- прогноз спроса
    demand_low          NUMERIC(12,2),              -- нижняя граница (интервал)
    demand_high         NUMERIC(12,2),              -- верхняя граница
    demand_level        VARCHAR(16),                -- 'low' | 'medium' | 'high'

    recommended_price   NUMERIC(12,2),
    expected_revenue    NUMERIC(14,2),
    expected_profit     NUMERIC(14,2),

    competitors_summary JSONB,                      -- топ-конкуренты, средние цены
    created_at          TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX idx_predictions_request ON predictions(request_id);
CREATE INDEX idx_predictions_created ON predictions(created_at DESC);

CREATE TABLE parser_runs (
    id              BIGSERIAL PRIMARY KEY,
    marketplace_id  SMALLINT NOT NULL REFERENCES marketplaces(id),
    request_id      BIGINT REFERENCES requests(id) ON DELETE SET NULL,
    status          VARCHAR(32) NOT NULL,           -- 'running' | 'success' | 'failed'
    items_parsed    INTEGER DEFAULT 0,
    error_message   TEXT,
    started_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    finished_at     TIMESTAMPTZ
);

CREATE INDEX idx_parser_runs_status ON parser_runs(status);
CREATE INDEX idx_parser_runs_request ON parser_runs(request_id);