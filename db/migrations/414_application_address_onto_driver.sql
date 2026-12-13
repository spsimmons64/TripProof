-- Drivers who applied before step 1 copied the address and emergency contact onto the driver record
-- get them from their application, where the record is still empty.
UPDATE drivers d
JOIN driverapplications ap ON ap.driverid = d.recordid
SET d.address1 = COALESCE(d.address1, NULLIF(JSON_UNQUOTE(JSON_EXTRACT(ap.data, '$.steps."1".address1')), '')),
    d.address2 = COALESCE(d.address2, NULLIF(JSON_UNQUOTE(JSON_EXTRACT(ap.data, '$.steps."1".apt')), '')),
    d.city = COALESCE(d.city, NULLIF(JSON_UNQUOTE(JSON_EXTRACT(ap.data, '$.steps."1".city')), '')),
    d.state = COALESCE(d.state, NULLIF(JSON_UNQUOTE(JSON_EXTRACT(ap.data, '$.steps."1".state')), '')),
    d.zip = COALESCE(d.zip, NULLIF(JSON_UNQUOTE(JSON_EXTRACT(ap.data, '$.steps."1".zip')), '')),
    d.emergencyname = COALESCE(d.emergencyname, NULLIF(JSON_UNQUOTE(JSON_EXTRACT(ap.data, '$.steps."1".emergencyname')), '')),
    d.emergencyphone = COALESCE(d.emergencyphone, NULLIF(JSON_UNQUOTE(JSON_EXTRACT(ap.data, '$.steps."1".emergencyphone')), ''))
WHERE ap.data IS NOT NULL AND JSON_EXTRACT(ap.data, '$.steps."1"') IS NOT NULL
  AND JSON_UNQUOTE(JSON_EXTRACT(ap.data, '$.steps."1".address1')) <> 'null';
