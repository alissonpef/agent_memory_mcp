-- memkeep schema v2: lookup by native id (Claude Code resumed sessions copy messages with the same
-- uuid into a new file; PRD 3.1.2 step 3 deduplicates them across files). Additive only.
CREATE INDEX ix_messages_native ON messages(native_id, agent);
