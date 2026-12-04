\set ON_ERROR_STOP on
BEGIN;

-- 100 synthetic schools on top of the restored production rows
INSERT INTO school (name, code, email, phone, county, plan, status, trial_start, trial_end, created_at)
SELECT
  'CapTest School ' || g,
  'CAP' || lpad(g::text, 4, '0'),
  'cap' || g || '@example.invalid',
  '+2547' || lpad((1000000 + g)::text, 8, '0'),
  'Nairobi',
  'standard',
  'active',
  now() - interval '30 days',
  now() + interval '180 days',
  now() - interval '30 days'
FROM generate_series(1, 100) g;

INSERT INTO school_admin (school_id, username, password_hash, role)
SELECT s.id, 'admin' || right(s.code, 4), 'x', 'headteacher'
FROM school s WHERE s.code LIKE 'CAP%';

INSERT INTO teacher (school_id, name, teaching_code, passcode, active, authorised)
SELECT s.id, 'Teacher ' || t.g || '@' || s.code,
       'T' || right(s.code,4) || lpad(t.g::text,3,'0'), lpad((t.g * 137 % 10000)::text, 4, '0'), true, true
FROM school s
CROSS JOIN generate_series(1, 20) t(g)
WHERE s.code LIKE 'CAP%';

INSERT INTO route (school_id, name, description, is_morning, active)
SELECT s.id, s.code || ' Route ' || r.g, 'capacity test route ' || r.g, (r.g % 2 = 1), true
FROM school s
CROSS JOIN generate_series(1, 5) r(g)
WHERE s.code LIKE 'CAP%';

INSERT INTO driver (school_id, name, phone, license_number, password_hash, active, current_latitude, current_longitude, is_tracking, last_location_update, assigned_route_id, created_at)
SELECT s.id, 'Driver ' || d.g || '@' || s.code,
       '+2547' || lpad((2000000 + (s.id::int * 100 + d.g))::text, 8, '0'),
       'DL' || lpad((s.id::int * 100 + d.g)::text, 8, '0'), 'x', true,
       -1.28 - random() * 0.12, 36.75 + random() * 0.35,
       (d.g <= 5), now() - (random() * interval '3 minutes'),
       rt.id, now() - interval '30 days'
FROM school s
CROSS JOIN generate_series(1, 10) d(g)
JOIN LATERAL (SELECT id FROM route WHERE school_id = s.id ORDER BY id OFFSET (d.g - 1) % 5 LIMIT 1) rt ON true
WHERE s.code LIKE 'CAP%';

INSERT INTO parent (school_id, name, phone, password_hash, child_name, child_class, assigned_route_id, active, created_at, phone_verified)
SELECT s.id, 'Parent ' || p.g || '@' || s.code,
       '+2547' || lpad((3000000 + (s.id::int * 1000 + p.g))::text, 8, '0'),
       'x', 'Child ' || p.g, (ARRAY['1','2','3','4','5'])[1 + p.g % 5],
       rt.id, true, now() - interval '30 days', true
FROM school s
CROSS JOIN generate_series(1, 200) p(g)
JOIN LATERAL (SELECT id FROM route WHERE school_id = s.id ORDER BY id OFFSET p.g % 5 LIMIT 1) rt ON true
WHERE s.code LIKE 'CAP%';

INSERT INTO parent_stop (parent_id, stop_type, label, latitude, longitude, updated_at)
SELECT pa.id, 'pickup', 'Stop ' || pa.id, -1.28 - random() * 0.12, 36.75 + random() * 0.35, now()
FROM parent pa WHERE pa.name LIKE 'Parent %';
INSERT INTO parent_stop (parent_id, stop_type, label, latitude, longitude, updated_at)
SELECT pa.id, 'dropoff', 'Drop ' || pa.id, -1.28 - random() * 0.12, 36.75 + random() * 0.35, now()
FROM parent pa WHERE pa.name LIKE 'Parent %';

INSERT INTO duty_assignment (school_id, teacher_id, route_id, duty_date, is_morning, status)
SELECT s.id, te.id, rt.id, (current_date - ((r.g * 7 + dd.g) % 90))::date, (dd.g % 2 = 1), 'completed'
FROM school s
CROSS JOIN generate_series(1, 5) r(g)
CROSS JOIN generate_series(1, 15) dd(g)
JOIN LATERAL (SELECT id FROM route WHERE school_id = s.id ORDER BY id OFFSET r.g - 1 LIMIT 1) rt ON true
JOIN LATERAL (SELECT id FROM teacher WHERE school_id = s.id ORDER BY id
              OFFSET (r.g * 3 + dd.g) % 20 LIMIT 1) te ON true
WHERE s.code LIKE 'CAP%';

-- GPS history: 10 drivers x 100 schools x 5 days x 480 points = 2,400,000 rows
INSERT INTO location_history (driver_id, latitude, longitude, timestamp, speed, device_time, accuracy, vehicle)
SELECT dr.id,
       -1.28 - (i % 100) * 0.001,
        36.75 + (i % 120) * 0.001,
        ts.day_time + make_interval(mins => i),
        10 + (i % 40),
        ts.day_time + make_interval(mins => i),
        5 + (i % 20),
        'KCA' || (100 + dr.id % 900)
FROM driver dr
CROSS JOIN generate_series(1, 480) i
CROSS JOIN LATERAL (SELECT now() - make_interval(days => d.g) - interval '6 hours' AS day_time
                    FROM generate_series(1, 5) d(g)) ts
WHERE dr.name LIKE 'Driver %';

ANALYZE;
COMMIT;

SELECT 'schools' AS metric, count(*) FROM school
UNION ALL SELECT 'teachers', count(*) FROM teacher
UNION ALL SELECT 'routes', count(*) FROM route
UNION ALL SELECT 'drivers', count(*) FROM driver
UNION ALL SELECT 'parents', count(*) FROM parent
UNION ALL SELECT 'gps_rows', count(*) FROM location_history;
