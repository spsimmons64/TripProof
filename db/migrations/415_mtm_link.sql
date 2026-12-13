-- MTM Link: a company's own credentials for each MTM state line, and every event MTM posts.
--
-- MTM issues one set of credentials per provider per state, so a link belongs to one state line
-- (companycontracts row). The client secret and the webhook secret are sealed (crypto.seal_json);
-- so is every event, which carries the member's name, DOB, Medicaid number and phone.
CREATE TABLE IF NOT EXISTS brokerlinks (
  recordid        VARCHAR(36)  NOT NULL,
  accountid       VARCHAR(36)  NOT NULL,
  contractid      VARCHAR(36)  NOT NULL,
  broker          VARCHAR(16)  NOT NULL DEFAULT 'MTM',
  clientid        VARCHAR(128) NULL,
  clientsecret    TEXT         NULL,
  secretversion   INT          NULL,
  scope           VARCHAR(255) NULL,
  idpurl          VARCHAR(255) NOT NULL,
  apiurl          VARCHAR(255) NOT NULL,
  hookkey         VARCHAR(48)  NOT NULL,
  hooksecret      TEXT         NOT NULL,
  hookversion     INT          NOT NULL,
  active          TINYINT(1)   NOT NULL DEFAULT 1,
  testedon        DATETIME     NULL,
  testresult      VARCHAR(255) NULL,
  lasteventon     DATETIME     NULL,
  added           DATETIME     NOT NULL,
  addedby         VARCHAR(36)  NULL,
  updated         DATETIME     NULL,
  updatedby       VARCHAR(36)  NULL,
  PRIMARY KEY (recordid),
  UNIQUE KEY ux_brokerlinks_contract (contractid),
  UNIQUE KEY ux_brokerlinks_hook (hookkey),
  KEY ix_brokerlinks_account (accountid)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS brokerevents (
  recordid        VARCHAR(36)  NOT NULL,
  accountid       VARCHAR(36)  NOT NULL,
  linkid          VARCHAR(36)  NOT NULL,
  eventtypeid     INT          NULL,
  providertripid  VARCHAR(40)  NULL,
  payload         MEDIUMTEXT   NOT NULL,
  payloadversion  INT          NOT NULL,
  received        DATETIME     NOT NULL,
  processedon     DATETIME     NULL,
  outcome         VARCHAR(24)  NULL,
  tripid          VARCHAR(36)  NULL,
  error           VARCHAR(512) NULL,
  PRIMARY KEY (recordid),
  KEY ix_brokerevents_link (linkid, received),
  KEY ix_brokerevents_trip (accountid, providertripid)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- MTM's lastEdited on the version of the trip we hold: a resent or out-of-order post older than
-- this is ignored.
ALTER TABLE trips ADD COLUMN IF NOT EXISTS brokeredited DATETIME NULL;
