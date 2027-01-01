-- Synthetic fixture data (fake names only, zero embeddings). Load after schema.sql.
INSERT INTO persons(id,name,category,created_at,updated_at) VALUES
 (1,'Alice','keluarga','2026-12-30 08:00:00','2026-12-30 08:00:00'),
 (2,'Bob','teman','2026-12-30 09:00:00','2026-12-30 09:00:00');

INSERT INTO faces(id,person_id,embedding,quality,event_id,created_at) VALUES
 (1,1,zeroblob(2048),0.9134,1,'2026-12-31 09:00:10'),
 (2,1,zeroblob(2048),0.7000,3,'2026-12-31 12:05:00'),
 (3,2,zeroblob(2048),'{"score": 0.8000}',1,'2026-12-31 09:00:10');

-- event 1: known Alice, sent
INSERT INTO events(id,visit_id,detected_at,captured_at,face_found,quality,match_person_id,match_name,match_category,match_sim,embedding,
 capture_path,photo_path,tg_status,tg_message_id,tg_chat_id,tg_sent_at,attempt)
VALUES (1,9001,'2026-12-31 09:00:02','2026-12-31 09:00:02',1,
 '{"score": 0.91, "px_h": 80.0, "frontal": 0.90, "sharp": 1.0, "conf": 0.82, "usable": true}',
 1,'Alice','keluarga',0.6100,zeroblob(2048),
 '/data/captures/2026-12-31/090002_v9001_p1_full.jpg','/data/captures/2026-12-31/090002_v9001_p1_face.jpg',
 'sent',101,1001,'2026-12-31 09:00:05',1);

-- event 2: unknown, sent
INSERT INTO events(id,visit_id,detected_at,captured_at,face_found,quality,embedding,
 capture_path,photo_path,tg_status,stranger_id,stranger_hits,tg_message_id,tg_chat_id,tg_sent_at,attempt)
VALUES (2,9002,'2026-12-31 09:05:00','2026-12-31 09:05:00',1,
 '{"score": 0.72, "px_h": 60.0, "frontal": 0.8, "sharp": 0.9, "conf": 0.75, "usable": true}',
 zeroblob(2048),'/data/captures/2026-12-31/090500_v9002_p1_full.jpg','/data/captures/2026-12-31/090500_v9002_p1_face.jpg',
 'sent',1,1,102,1001,'2026-12-31 09:05:03',1);

-- event 3: suggestion Alice, suppressed
INSERT INTO events(id,visit_id,detected_at,captured_at,face_found,quality,suggest_person_id,suggest_name,suggest_sim,embedding,
 capture_path,photo_path,tg_status,stranger_id,stranger_hits,attempt)
VALUES (3,9003,'2026-12-31 12:05:00','2026-12-31 12:05:00',1,
 '{"score": 0.65, "px_h": 50.0, "frontal": 0.85, "sharp": 0.8, "conf": 0.7, "usable": true}',
 1,'Alice',0.4700,zeroblob(2048),'/data/captures/2026-12-31/120500_v9003_p1_full.jpg','/data/captures/2026-12-31/120500_v9003_p1_face.jpg',
 'suppressed',1,2,1);

-- event 4: unknown, suppressed
INSERT INTO events(id,visit_id,detected_at,captured_at,face_found,quality,embedding,tg_status,stranger_id,stranger_hits,attempt)
VALUES (4,9004,'2026-12-31 12:10:00','2026-12-31 12:10:00',1,
 '{"score": 0.55, "px_h": 45.0, "frontal": 0.7, "sharp": 0.6, "conf": 0.65, "usable": true}',
 zeroblob(2048),'suppressed',1,2,1);

INSERT INTO strangers(id,embedding,quality,first_seen,last_seen,hits,event_id,person_id,last_notified) VALUES
 (1,zeroblob(2048),'{"score": 0.72}', '2026-12-31 09:05:00','2026-12-31 12:10:00',2,2,NULL,'2026-12-31 09:05:03');

INSERT INTO meta(key,value) VALUES ('schema_version','1');
