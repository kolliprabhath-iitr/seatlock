CREATE TABLE IF NOT EXISTS events (
    id        SERIAL PRIMARY KEY,
    name      TEXT NOT NULL,
    starts_at TIMESTAMPTZ
);

CREATE TABLE IF NOT EXISTS seats (
    id       SERIAL PRIMARY KEY,
    event_id INT NOT NULL REFERENCES events(id),
    label    TEXT NOT NULL,
    status   TEXT NOT NULL DEFAULT 'available',
    UNIQUE (event_id, label)
);

CREATE TABLE IF NOT EXISTS bookings (
    id         SERIAL PRIMARY KEY,
    seat_id    INT NOT NULL REFERENCES seats(id),
    user_id    TEXT NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS bookings_v2 (
    id         SERIAL PRIMARY KEY,
    seat_id    INT NOT NULL UNIQUE REFERENCES seats(id),
    user_id    TEXT NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS bookings_v3 (
    id         SERIAL PRIMARY KEY,
    seat_id    INT NOT NULL UNIQUE REFERENCES seats(id),
    user_id    TEXT NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);