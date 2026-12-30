-- A project's priority is a field of its own: high, medium, low, or null for none.
DO $$ BEGIN
  IF NOT EXISTS (SELECT 1 FROM information_schema.columns
      WHERE table_schema=current_schema() AND table_name='projects' AND column_name='priority') THEN
    ALTER TABLE projects ADD COLUMN priority TEXT CHECK (priority IN ('high','medium','low'));
    -- Before this column it was a line of the description. This runs once, not at every start.
    UPDATE projects SET
      priority=substring(description FROM '(?:^|\n)Priority: (high|medium|low) \(as of [^\n()]*\)\.\r?(?:\n|$)'),
      description=regexp_replace(description,
        '(^|\n)Priority: (?:high|medium|low) \(as of [^\n()]*\)\.\r?(?:\n|$)', '\1')
    WHERE description ~ '(?:^|\n)Priority: (?:high|medium|low) \(as of [^\n()]*\)\.\r?(?:\n|$)';
  END IF;
END $$;
