-- A second address a webhook also answers at, e.g. the old one while a broker moves to a new one.
ALTER TABLE brokerlinks ADD COLUMN IF NOT EXISTS hookalias VARCHAR(48) NULL AFTER hookkey;
CREATE UNIQUE INDEX IF NOT EXISTS ux_brokerlinks_hookalias ON brokerlinks (hookalias);
