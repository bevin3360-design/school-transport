-- Capacity benchmark: app-shaped queries against the 100-school scratch database.
-- Reports p50/p95 server execution time per shape (100 iterations each, warm cache).
\set ON_ERROR_STOP on

DO $$
DECLARE
  ids int[];
  t float;
  st timestamptz;
  agg float[];
  n int := 100;
  sid int;
  rid int;
  did int;
  pid int;
  lat numeric;
  tst timestamptz;
BEGIN
  SELECT array_agg(id) INTO ids FROM (
    SELECT s.id FROM school s WHERE s.code LIKE 'CAP%' ORDER BY random() LIMIT 100) x;

  -- 1. admin login lookup (username + school)
  agg := '{}';
  FOR i IN 1..n LOOP
    sid := ids[i];
    st := clock_timestamp();
    SELECT id INTO rid FROM school_admin WHERE school_id = sid AND username = 'admin' || right((SELECT code FROM school WHERE id = sid), 4);
    agg := array_append(agg, extract(epoch from (clock_timestamp() - st)) * 1000);
  END LOOP;
  RAISE NOTICE 'admin_login p50=%ms p95=%ms', (SELECT percentile_cont(0.5) WITHIN GROUP (ORDER BY v) FROM unnest(agg) v), (SELECT percentile_cont(0.95) WITHIN GROUP (ORDER BY v) FROM unnest(agg) v);

  -- 2. dashboard: active drivers of a school with route join
  agg := '{}';
  FOR i IN 1..n LOOP
    sid := ids[i];
    st := clock_timestamp();
    SELECT count(*) INTO rid FROM driver d LEFT JOIN route r ON r.id = d.assigned_route_id
      WHERE d.school_id = sid AND d.active AND d.is_tracking;
    agg := array_append(agg, extract(epoch from (clock_timestamp() - st)) * 1000);
  END LOOP;
  RAISE NOTICE 'dashboard_drivers p50=%ms p95=%ms', (SELECT percentile_cont(0.5) WITHIN GROUP (ORDER BY v) FROM unnest(agg) v), (SELECT percentile_cont(0.95) WITHIN GROUP (ORDER BY v) FROM unnest(agg) v);

  -- 3. GPS freshness: newest history row per driver of a school (reads location_history)
  agg := '{}';
  FOR i IN 1..n LOOP
    sid := ids[i];
    st := clock_timestamp();
    SELECT max(timestamp) INTO tst FROM location_history lh
      JOIN driver d ON d.id = lh.driver_id WHERE d.school_id = sid;
    agg := array_append(agg, extract(epoch from (clock_timestamp() - st)) * 1000);
  END LOOP;
  RAISE NOTICE 'gps_freshness_max p50=%ms p95=%ms', (SELECT percentile_cont(0.5) WITHIN GROUP (ORDER BY v) FROM unnest(agg) v), (SELECT percentile_cont(0.95) WITHIN GROUP (ORDER BY v) FROM unnest(agg) v);

  -- 4. parent tracking: last 60 GPS points for one driver, ordered desc
  agg := '{}';
  SELECT d.id INTO did FROM driver d JOIN school s ON s.id = d.school_id WHERE s.code LIKE 'CAP%' ORDER BY random() LIMIT 1;
  FOR i IN 1..n LOOP
    st := clock_timestamp();
    SELECT count(*) INTO rid FROM (SELECT id FROM location_history WHERE driver_id = did
      ORDER BY timestamp DESC LIMIT 60) x;
    agg := array_append(agg, extract(epoch from (clock_timestamp() - st)) * 1000);
  END LOOP;
  RAISE NOTICE 'parent_tracking_60pts p50=%ms p95=%ms', (SELECT percentile_cont(0.5) WITHIN GROUP (ORDER BY v) FROM unnest(agg) v), (SELECT percentile_cont(0.95) WITHIN GROUP (ORDER BY v) FROM unnest(agg) v);

  -- 5. roster: duty assignments for a school in a 90-day window
  agg := '{}';
  FOR i IN 1..n LOOP
    sid := ids[i];
    st := clock_timestamp();
    SELECT count(*) INTO rid FROM duty_assignment WHERE school_id = sid
      AND duty_date >= current_date - 90 AND duty_date <= current_date;
    agg := array_append(agg, extract(epoch from (clock_timestamp() - st)) * 1000);
  END LOOP;
  RAISE NOTICE 'roster_90d p50=%ms p95=%ms', (SELECT percentile_cont(0.5) WITHIN GROUP (ORDER BY v) FROM unnest(agg) v), (SELECT percentile_cont(0.95) WITHIN GROUP (ORDER BY v) FROM unnest(agg) v);

  -- 6. parents of a route (alert fan-out read)
  agg := '{}';
  SELECT r.id INTO rid FROM route r JOIN school s ON s.id = r.school_id WHERE s.code LIKE 'CAP%' ORDER BY random() LIMIT 1;
  FOR i IN 1..n LOOP
    st := clock_timestamp();
    SELECT count(*) INTO pid FROM parent WHERE assigned_route_id = rid AND active;
    agg := array_append(agg, extract(epoch from (clock_timestamp() - st)) * 1000);
  END LOOP;
  RAISE NOTICE 'route_parents_fanout p50=%ms p95=%ms', (SELECT percentile_cont(0.5) WITHIN GROUP (ORDER BY v) FROM unnest(agg) v), (SELECT percentile_cont(0.95) WITHIN GROUP (ORDER BY v) FROM unnest(agg) v);

  -- 7. GPS write path: 100 single inserts (driver update endpoint shape)
  agg := '{}';
  lat := -1.30;
  FOR i IN 1..n LOOP
    st := clock_timestamp();
    INSERT INTO location_history (driver_id, latitude, longitude, timestamp, speed, device_time, accuracy, vehicle)
    VALUES (did, lat + i * 0.0001, 36.80 + i * 0.0001, now(), 25, now(), 8, 'KCB100A');
    agg := array_append(agg, extract(epoch from (clock_timestamp() - st)) * 1000);
  END LOOP;
  RAISE NOTICE 'gps_insert p50=%ms p95=%ms', (SELECT percentile_cont(0.5) WITHIN GROUP (ORDER BY v) FROM unnest(agg) v), (SELECT percentile_cont(0.95) WITHIN GROUP (ORDER BY v) FROM unnest(agg) v);
END $$;
