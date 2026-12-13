-- Bases. A company runs from one or more bases: the main one, and a sub-base for each region it
-- dispatches separately (MTMTEST: FL, GA and VA). Each base covers states; a trip is the base's
-- that covers the state it is picked up in, and a trip picked up anywhere no base covers is the
-- main base's, so no trip is ever nobody's.
--
-- Drivers and vehicles belong to a base (none = the main base). A staff login given bases sees
-- only their trips, drivers and vehicles; one given none sees everything, as before, so a
-- company with one base changes nothing.
CREATE TABLE IF NOT EXISTS bases (
  recordid    VARCHAR(36)  NOT NULL,
  accountid   VARCHAR(36)  NOT NULL,
  name        VARCHAR(80)  NOT NULL,
  address1    VARCHAR(120) NULL,
  address2    VARCHAR(120) NULL,
  city        VARCHAR(80)  NULL,
  state       CHAR(2)      NULL,
  zip         VARCHAR(10)  NULL,
  -- Where the base's map opens, worked out from the address when it is saved.
  latitude    DECIMAL(9,6) NULL,
  longitude   DECIMAL(9,6) NULL,
  ismain      TINYINT(1)   NOT NULL DEFAULT 0,
  added       DATETIME     NOT NULL,
  addedby     VARCHAR(36)  NULL,
  updated     DATETIME     NULL,
  updatedby   VARCHAR(36)  NULL,
  PRIMARY KEY (recordid),
  KEY ix_bases_account (accountid)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- A state is covered by one base at most.
CREATE TABLE IF NOT EXISTS basestates (
  accountid  VARCHAR(36) NOT NULL,
  state      CHAR(2)     NOT NULL,
  baseid     VARCHAR(36) NOT NULL,
  PRIMARY KEY (accountid, state),
  KEY ix_basestates_base (baseid)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- The bases a staff login dispatches.
CREATE TABLE IF NOT EXISTS userbases (
  userid     VARCHAR(36) NOT NULL,
  baseid     VARCHAR(36) NOT NULL,
  accountid  VARCHAR(36) NOT NULL,
  PRIMARY KEY (userid, baseid),
  KEY ix_userbases_account (accountid)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

ALTER TABLE drivers  ADD COLUMN IF NOT EXISTS baseid VARCHAR(36) NULL;
ALTER TABLE vehicles ADD COLUMN IF NOT EXISTS baseid VARCHAR(36) NULL;

-- The state a leg is picked up in, read from its address by the database itself, so every way a
-- trip arrives (booked, MTM, a facility's request, an import) carries it. The last "ST 12345" in
-- the address, as tripcheck.pickup_state reads it.
ALTER TABLE triplegs ADD COLUMN IF NOT EXISTS pickupstate CHAR(2) AS (
  IF(UPPER(pickupplace) REGEXP '\\b[A-Z]{2}\\s+[0-9]{5}(-[0-9]{4})?\\b',
     REGEXP_REPLACE(UPPER(pickupplace), '^.*\\b([A-Z]{2})\\s+[0-9]{5}(-[0-9]{4})?\\b.*$', '\\1'), NULL)
) STORED;

-- Every company starts with its main base: its own address and home state.
INSERT INTO bases (recordid, accountid, name, address1, address2, city, state, zip, latitude, longitude, ismain, added)
SELECT UUID(), a.recordid, CONCAT(UPPER(a.state), ' BASE'), a.address1, a.address2, a.city, a.state, a.zip,
       a.latitude, a.longitude, 1, UTC_TIMESTAMP()
FROM accounts a
WHERE NOT EXISTS (SELECT 1 FROM bases b WHERE b.accountid = a.recordid);

INSERT IGNORE INTO basestates (accountid, state, baseid)
SELECT b.accountid, b.state, b.recordid FROM bases b WHERE b.ismain = 1 AND b.state IS NOT NULL;
