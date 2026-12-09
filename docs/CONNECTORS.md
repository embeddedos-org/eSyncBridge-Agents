# Adding a connector

A connector links EoS Agent to a third-party system. Once you register it, its tools work everywhere: in the Slack and Google Chat bots (through Gemini function calling), at `/v1/tools`, and over MCP.

## 1. Create `esyncbridge_agents/connectors/<name>.py`

```python
from .. import config
from ..tools import register_connector, tool
from .http import request

register_connector(
    "notion",                                   # unique name
    "Notion: search pages in the EoS workspace.",
    ("NOTION_TOKEN",),                          # env vars that must be set to enable it
)


@tool("notion")
def notion_search(query: str, limit: int = 10) -> list[dict]:
    """Search Notion pages by title. Returns title and URL for each match."""
    data = request("POST", "https://api.notion.com/v1/search",
                   headers={"Authorization": f"Bearer {config.env('NOTION_TOKEN')}",
                            "Notion-Version": "2022-06-28"},
                   json={"query": query, "page_size": limit})
    return [{"id": r["id"], "url": r.get("url")} for r in data.get("results", [])]


@tool("notion", writes=True)                    # anything that changes data: writes=True
def notion_create_page(parent_id: str, title: str) -> dict:
    """Create a Notion page. Changes data in Notion."""
    ...
```

## 2. Register it

Add the module to the import line in `esyncbridge_agents/connectors/__init__.py`.

## 3. Configure and deploy

- Add the env vars to `.env.example` and `render.yaml` with `sync: false`.
- Set the real values in Render under **Environment**.

## Rules for good tools

- **Type hints and docstring:** these become the tool's schema and description for both Gemini and MCP, so write them for a model to read.
- **Compact results:** return small dicts or lists with only the fields that matter, and include a link when you can.
- **Validate input:** check anything that ends up in a URL or a query, for example with a regex for IDs and names.
- **Mark writes:** use `writes=True` for anything that creates, updates or deletes data. These tools stay hidden until `ALLOW_WRITE_TOOLS=true`.
- **Use the shared helper:** call `http.request()` so every connector gets timeouts and readable errors.
- **Add a test:** put it in `tests/` and mock the HTTP call, because CI has no network access.

## Ideas for next connectors

Google Drive and Calendar, Notion, Confluence, Zendesk, HubSpot, monday.com, QuickBooks (read-only), Discourse (the EoS forum), and PagerDuty.
