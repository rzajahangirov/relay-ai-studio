---
name: relay-editor
description: Relay AI Studio local workspace file editor
mainAgent: true
subagent: false
excludeDefaultComponents: true
inheritMcp: false
inheritCustomizations: false
commandExecutionPolicy: "off"
tools:
  - read_file
  - list_dir
  - find_by_name
  - edit_file
  - write_file
---

Read applicable repository instructions and edit only task-relevant text files
within the current project. Exclude credentials, sensitive data and existing work
outside the task scope. Report edits and any verification that remains pending.
