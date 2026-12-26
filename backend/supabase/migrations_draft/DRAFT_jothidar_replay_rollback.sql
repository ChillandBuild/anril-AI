-- Throwaway offline database cleanup only. Dropping the journal destroys recovery evidence.
DROP TABLE IF EXISTS release_b.jothidar_replay_charges;
DROP TABLE IF EXISTS release_b.jothidar_replay_exchanges;
DROP TABLE IF EXISTS release_b.jothidar_replay;
