-- A broker's API settings, set by TripProof on the broker's API tab (admin Brokers): which
-- environment, where its identity server and API are, and whether companies are offered it.
-- One row per shared broker that has an API built (brokerapi.ADAPTERS); companies enter only their
-- own credentials.
CREATE TABLE IF NOT EXISTS brokerapis (
  payerid      VARCHAR(36)  NOT NULL,
  environment  VARCHAR(12)  NOT NULL DEFAULT 'uat',
  idpurl       VARCHAR(255) NOT NULL,
  apiurl       VARCHAR(255) NOT NULL,
  offered      TINYINT(1)   NOT NULL DEFAULT 1,
  updated      DATETIME     NULL,
  updatedby    VARCHAR(36)  NULL,
  PRIMARY KEY (payerid)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

INSERT IGNORE INTO brokerapis (payerid, environment, idpurl, apiurl, offered, updated)
SELECT recordid, 'uat', 'https://idp.mtmlink-uatmain.net/connect/token', 'https://api.mtmlink-uatmain.net/', 1,
       UTC_TIMESTAMP()
FROM payers WHERE code = 'MTM' AND accountid IS NULL;
