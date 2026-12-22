"""Local, private job application tracker (python -m apptracker).

Personal data (application folders, CV copies, saved JDs) lives in a data
folder outside the repo; the index and settings live in the platformdirs user
data dir. Nothing here is ever written to site/data/ or state/.

Modules:
- storage:   application folders, application.json, file copies, trash
- index:     SQLite FTS5 search index, rebuilt/synced from the folders
- settings:  JSON settings in the user data dir
- attention: pure logic (Needs attention, posting closed, repost hints,
             marks import planning, CSV rows, .ics text)
- cvtext:    CV text extraction for the search index (no JD-CV keyword match)
"""
