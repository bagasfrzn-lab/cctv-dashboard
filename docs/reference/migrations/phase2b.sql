-- Phase 2B migration (idempotent). Applied by Hermes on dell after backing up gallery.sqlite.
CREATE TABLE IF NOT EXISTS event_actions (
  id INTEGER PRIMARY KEY,
  event_id INTEGER,
  actor TEXT NOT NULL,
  action TEXT NOT NULL,
  person_id INTEGER,
  person_name TEXT,
  category TEXT,
  face_id INTEGER,
  detail TEXT,
  created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_event_actions_event ON event_actions(event_id, created_at);
CREATE INDEX IF NOT EXISTS idx_event_actions_person ON event_actions(person_id, created_at);
