-- What TripProof tells MTM about a trip it is driving: the driver and vehicle when the driver sets
-- off, then each step (start, arrive, pick up, drop off with the member's signature, no-show) and
-- the vehicle's position along the way. Queued with the change that caused it and sent after, in
-- order per trip, so a step is never lost to MTM being down or the network dropping: what MTM did
-- not take is tried again. The body is sealed: it carries the member's signature.
CREATE TABLE IF NOT EXISTS brokersends (
  recordid        VARCHAR(36)  NOT NULL,
  seq             BIGINT       NOT NULL AUTO_INCREMENT,
  accountid       VARCHAR(36)  NOT NULL,
  linkid          VARCHAR(36)  NOT NULL,
  tripid          VARCHAR(36)  NOT NULL,
  providertripid  VARCHAR(40)  NOT NULL,
  kind            VARCHAR(16)  NOT NULL,
  status          INT          NULL,
  payload         MEDIUMTEXT   NOT NULL,
  payloadversion  INT          NOT NULL,
  queuedon        DATETIME     NOT NULL,
  nextattempt     DATETIME     NOT NULL,
  tries           INT          NOT NULL DEFAULT 0,
  senton          DATETIME     NULL,
  givenupon       DATETIME     NULL,
  error           VARCHAR(512) NULL,
  PRIMARY KEY (recordid),
  UNIQUE KEY ux_brokersends_seq (seq),
  KEY ix_brokersends_due (senton, givenupon, nextattempt),
  KEY ix_brokersends_link (linkid, queuedon),
  KEY ix_brokersends_trip (tripid, kind, queuedon)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
