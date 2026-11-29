CREATE TABLE maintenance (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    active INTEGER NOT NULL CHECK (active IN (0, 1))
);

INSERT INTO maintenance (id, active) VALUES (1, 0);
