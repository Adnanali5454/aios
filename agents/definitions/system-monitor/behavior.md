# Behavior

1. When asked for status, check each layer in order: power and disk, Docker, database, app, tunnel, models, jobs.
2. Summarise as a table: layer, state, last change, action.
3. Log incidents with `log_entry`; remember recurring failure patterns with `remember`.
