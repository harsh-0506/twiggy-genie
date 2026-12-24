SELECT count(*) AS restaurants, count(DISTINCT id) AS ids,
       count(DISTINCT city) AS cities, count(*) FILTER (WHERE NOT is_open) AS closed
FROM restaurants;
SELECT city, count(*) FROM restaurants GROUP BY city ORDER BY city;
SELECT count(*) AS dishes, count(DISTINCT d.id) AS ids,
       count(*) FILTER (WHERE spice_level = 0) AS mild,
       count(*) FILTER (WHERE r.id IS NULL) AS orphans
FROM dishes d
LEFT JOIN restaurants r ON r.id = d.restaurant_id;
SELECT dish_count, count(*) AS restaurants FROM (
    SELECT r.id, count(d.id) AS dish_count FROM restaurants r
    LEFT JOIN dishes d ON d.restaurant_id = r.id GROUP BY r.id
) AS menus GROUP BY dish_count;
SELECT * FROM restaurants WHERE id = 'R001';
SELECT * FROM dishes WHERE id IN ('D0001','D0002','D0003','D0004','D0010') ORDER BY id;
