BEGIN;

CREATE EXTENSION IF NOT EXISTS pg_trgm WITH SCHEMA public;

CREATE TABLE app_user (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    username text UNIQUE CHECK (char_length(username) BETWEEN 1 AND 40 AND username ~ '[^[:space:]]'),
    password_hash text CHECK (password_hash ~ '[^[:space:]]'),
    nickname text NOT NULL CHECK (char_length(nickname) BETWEEN 1 AND 80 AND nickname ~ '[^[:space:]]'),
    registered_at timestamptz DEFAULT CURRENT_TIMESTAMP,
    douban_user_id text UNIQUE CHECK (douban_user_id ~ '[^[:space:]]'),
    CONSTRAINT account_origin CHECK (
        (douban_user_id IS NULL AND username IS NOT NULL
            AND password_hash IS NOT NULL AND registered_at IS NOT NULL)
        OR
        (douban_user_id IS NOT NULL AND username IS NULL
            AND password_hash IS NULL AND registered_at IS NULL)
    )
);

CREATE TABLE movie (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    douban_id text NOT NULL UNIQUE CHECK (douban_id ~ '[^[:space:]]'),
    title text NOT NULL CHECK (title ~ '[^[:space:]]'),
    release_year integer NOT NULL CHECK (release_year BETWEEN 1000 AND 9999),
    synopsis text NOT NULL CHECK (synopsis ~ '[^[:space:]]'),
    douban_score numeric(3,1) NOT NULL CHECK (douban_score BETWEEN 0 AND 10),
    douban_rating_count bigint NOT NULL CHECK (douban_rating_count >= 0),
    source_url text NOT NULL CHECK (source_url ~ '[^[:space:]]'),
    collected_at timestamptz NOT NULL
);

CREATE TABLE director (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    name text NOT NULL UNIQUE CHECK (name ~ '[^[:space:]]')
);

CREATE TABLE movie_director (
    movie_id bigint NOT NULL REFERENCES movie ON DELETE CASCADE,
    director_id bigint NOT NULL REFERENCES director ON DELETE CASCADE,
    position integer NOT NULL CHECK (position >= 1),
    PRIMARY KEY (movie_id, director_id),
    UNIQUE (movie_id, position)
);

CREATE TABLE tag (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    name text NOT NULL UNIQUE CHECK (name ~ '[^[:space:]]')
);

CREATE TABLE movie_tag (
    movie_id bigint NOT NULL REFERENCES movie ON DELETE CASCADE,
    tag_id bigint NOT NULL REFERENCES tag ON DELETE CASCADE,
    PRIMARY KEY (movie_id, tag_id)
);

CREATE TABLE watch_mark (
    user_id bigint NOT NULL REFERENCES app_user ON DELETE CASCADE,
    movie_id bigint NOT NULL REFERENCES movie ON DELETE CASCADE,
    status text NOT NULL CHECK (status IN ('wish', 'watching', 'watched')),
    updated_at timestamptz NOT NULL DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (user_id, movie_id)
);

CREATE TABLE rating (
    user_id bigint NOT NULL REFERENCES app_user ON DELETE CASCADE,
    movie_id bigint NOT NULL REFERENCES movie ON DELETE CASCADE,
    stars smallint NOT NULL CHECK (stars BETWEEN 1 AND 5),
    created_at timestamptz NOT NULL DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (user_id, movie_id)
);

CREATE TABLE short_review (
    user_id bigint NOT NULL REFERENCES app_user ON DELETE CASCADE,
    movie_id bigint NOT NULL REFERENCES movie ON DELETE CASCADE,
    body text NOT NULL CHECK (char_length(body) BETWEEN 1 AND 1000 AND body ~ '[^[:space:]]'),
    created_at timestamptz NOT NULL DEFAULT CURRENT_TIMESTAMP,
    douban_comment_id text UNIQUE CHECK (douban_comment_id ~ '[^[:space:]]'),
    source_url text CHECK (source_url ~ '[^[:space:]]'),
    PRIMARY KEY (user_id, movie_id),
    CHECK ((douban_comment_id IS NULL) = (source_url IS NULL))
);

CREATE TABLE review_like (
    user_id bigint NOT NULL REFERENCES app_user ON DELETE CASCADE,
    reviewer_id bigint NOT NULL,
    movie_id bigint NOT NULL,
    created_at timestamptz NOT NULL DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (reviewer_id, movie_id, user_id),
    FOREIGN KEY (reviewer_id, movie_id) REFERENCES short_review (user_id, movie_id) ON DELETE CASCADE,
    CHECK (user_id <> reviewer_id)
);

CREATE TABLE movie_list (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    owner_id bigint NOT NULL REFERENCES app_user ON DELETE CASCADE,
    name text NOT NULL CHECK (char_length(name) BETWEEN 1 AND 100 AND name ~ '[^[:space:]]'),
    description text NOT NULL DEFAULT '' CHECK (char_length(description) <= 1000),
    created_at timestamptz NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE list_item (
    list_id bigint NOT NULL REFERENCES movie_list ON DELETE CASCADE,
    movie_id bigint NOT NULL REFERENCES movie ON DELETE CASCADE,
    note text NOT NULL DEFAULT '' CHECK (char_length(note) <= 1000),
    added_at timestamptz NOT NULL DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (list_id, movie_id)
);

CREATE TABLE user_follow (
    follower_id bigint NOT NULL REFERENCES app_user ON DELETE CASCADE,
    followed_id bigint NOT NULL REFERENCES app_user ON DELETE CASCADE,
    created_at timestamptz NOT NULL DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (follower_id, followed_id),
    CHECK (follower_id <> followed_id)
);

CREATE INDEX movie_title_trgm_idx ON movie USING gin (title public.gin_trgm_ops);
CREATE INDEX movie_tag_by_tag_idx ON movie_tag (tag_id, movie_id);
CREATE INDEX rating_by_movie_idx ON rating (movie_id);
CREATE INDEX review_by_movie_time_idx ON short_review (movie_id, created_at DESC);
CREATE INDEX list_by_owner_time_idx ON movie_list (owner_id, created_at DESC);
CREATE INDEX follow_by_followed_idx ON user_follow (followed_id, follower_id);

CREATE VIEW movie_stats AS
SELECT m.id AS movie_id,
       avg(r.stars) AS avg_stars,
       count(r.stars) AS rating_count,
       count(*) FILTER (WHERE r.stars = 1) AS star_1,
       count(*) FILTER (WHERE r.stars = 2) AS star_2,
       count(*) FILTER (WHERE r.stars = 3) AS star_3,
       count(*) FILTER (WHERE r.stars = 4) AS star_4,
       count(*) FILTER (WHERE r.stars = 5) AS star_5
FROM movie AS m
LEFT JOIN rating AS r ON r.movie_id = m.id
GROUP BY m.id;

CREATE VIEW activity AS
SELECT user_id, movie_id, r.stars, s.body,
       greatest(r.created_at, s.created_at) AS published_at
FROM rating AS r
FULL JOIN short_review AS s USING (user_id, movie_id);

COMMIT;
