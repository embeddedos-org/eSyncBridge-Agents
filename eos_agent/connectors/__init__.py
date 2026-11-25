"""Third-party connectors. Importing this package registers every connector and its tools.

To add one: create <name>.py here, call register_connector(...), decorate functions with
@tool("<name>"), then add the import below. See docs/CONNECTORS.md.
"""
from . import github, jira, salesforce  # noqa: F401
