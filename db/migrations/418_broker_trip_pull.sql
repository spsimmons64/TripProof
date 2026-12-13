-- The pull from MTM: every trip MTM lists for the provider, read the first time a connection tests
-- Connected and every night after, so a trip assigned before the webhook was linked, or a post that
-- never arrived, is not missed. When it last ran and what it found, for the admin's MTM Link card.
ALTER TABLE brokerlinks ADD COLUMN IF NOT EXISTS lastpullon DATETIME NULL AFTER lasteventon;
ALTER TABLE brokerlinks ADD COLUMN IF NOT EXISTS lastpullresult VARCHAR(255) NULL AFTER lastpullon;
