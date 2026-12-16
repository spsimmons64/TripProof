-- The demo company: a made-up NEMT operator rebuilt on request (Reset Demo) for showing TripProof.
-- Nothing leaves it - no texts, no screening orders, and its people use example.com addresses
-- that mail is never sent to - and it is left out of the admin's customer figures.
ALTER TABLE accounts ADD COLUMN IF NOT EXISTS demo TINYINT(1) NOT NULL DEFAULT 0 AFTER platform;
-- Where a Reset Demo stands: building, ready or failed (and why), and when it was last built.
ALTER TABLE accounts ADD COLUMN IF NOT EXISTS demostate VARCHAR(16) NULL AFTER demo;
ALTER TABLE accounts ADD COLUMN IF NOT EXISTS demoerror VARCHAR(512) NULL AFTER demostate;
ALTER TABLE accounts ADD COLUMN IF NOT EXISTS demobuilton DATETIME NULL AFTER demoerror;
