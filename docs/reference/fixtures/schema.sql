CREATE TABLE events (
    id INTEGER PRIMARY KEY, visit_id INTEGER, detected_at TEXT, captured_at TEXT,
    face_found INTEGER DEFAULT 0, quality TEXT, match_person_id INTEGER,
    match_name TEXT, match_category TEXT, match_sim REAL, other_sim REAL,
    embedding BLOB, capture_path TEXT, photo_path TEXT,
    tg_status TEXT DEFAULT 'pending', tg_attempts INTEGER DEFAULT 0,
    tg_message_id INTEGER, tg_chat_id INTEGER, tg_sent_at TEXT,
    enroll_status TEXT, enrolled_person_id INTEGER, attempt INTEGER DEFAULT 1,
    tg_last_try TEXT, suggest_person_id INTEGER, suggest_name TEXT, suggest_sim REAL,
    stranger_id INTEGER, stranger_hits INTEGER, confirm_status TEXT);
CREATE TABLE faces (
    id INTEGER PRIMARY KEY, person_id INTEGER NOT NULL, embedding BLOB NOT NULL,
    quality REAL, event_id INTEGER, created_at TEXT);
CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE persons (
    id INTEGER PRIMARY KEY, name TEXT NOT NULL COLLATE NOCASE,
    category TEXT NOT NULL, created_at TEXT, updated_at TEXT);
CREATE TABLE strangers (
    id INTEGER PRIMARY KEY, embedding BLOB NOT NULL, quality TEXT,
    first_seen TEXT, last_seen TEXT, hits INTEGER DEFAULT 1,
    event_id INTEGER, person_id INTEGER, last_notified TEXT);
