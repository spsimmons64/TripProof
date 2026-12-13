-- Visits to the public site (tripproofonline.com), for the admin's Website Visitors page: where
-- people came from (Facebook, LinkedIn, an email campaign, a search, directly), which page they
-- looked at, and whether they pressed Sign Up. No IP address and nothing that names a person: a
-- visitor is a random id the browser keeps, so a returning browser counts once.
CREATE TABLE IF NOT EXISTS sitevisits (
  recordid      VARCHAR(36)  NOT NULL,
  visitorid     VARCHAR(36)  NOT NULL,
  kind          VARCHAR(8)   NOT NULL DEFAULT 'visit',
  page          VARCHAR(120) NOT NULL,
  source        VARCHAR(16)  NOT NULL,
  campaign      VARCHAR(80)  NULL,
  referrerhost  VARCHAR(120) NULL,
  visitedon     DATETIME     NOT NULL,
  PRIMARY KEY (recordid),
  KEY ix_sitevisits_when (visitedon, kind),
  CONSTRAINT ck_sitevisits_kind CHECK (kind IN ('visit', 'signup')),
  CONSTRAINT ck_sitevisits_source CHECK (source IN ('facebook', 'linkedin', 'email', 'search', 'direct', 'other'))
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
