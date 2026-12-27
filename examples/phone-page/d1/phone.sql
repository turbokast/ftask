-- The mailbox of functions/api/phone/[token].js, in the D1 database bound as PAIR (wrangler.toml).
-- phone: the address a phone's browser was given, until the board that made the code has fetched it; half an hour at most.
-- phone_rate: how often one network has left an address in this hour (who = a hash of its address and the hour; gone after the hour).
CREATE TABLE IF NOT EXISTS phone (token TEXT PRIMARY KEY, body TEXT NOT NULL, until INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS phone_rate (who TEXT PRIMARY KEY, n INTEGER NOT NULL, until INTEGER NOT NULL);
CREATE INDEX IF NOT EXISTS phone_until ON phone (until);
CREATE INDEX IF NOT EXISTS phone_rate_until ON phone_rate (until);
