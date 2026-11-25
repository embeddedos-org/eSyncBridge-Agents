# Jira bot — planned

- In Jira, create an **Automation rule** or **webhook** (for example, on issue created or on a comment mentioning the bot) that POSTs to a web service here.
- `app.py` reads the issue, calls `core.ai.ask()` (to summarize, triage or draft a reply), then writes back with the Jira REST API using an API token (`JIRA_EMAIL`, `JIRA_API_TOKEN`, `JIRA_BASE_URL`).
- Deploy it on Render as a web service.
