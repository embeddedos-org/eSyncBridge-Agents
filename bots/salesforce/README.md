# Salesforce bot — planned

Pick one approach:
- **Slack + Salesforce data:** extend the Slack bot to look up Salesforce records through the REST API (`simple-salesforce`) using a Connected App and its OAuth credentials.
- **Inside Salesforce:** an Apex callout or Flow that calls a small web service here (`app.py` → `core.ai.ask()`), deployed on Render as a web service.

Store `SF_CLIENT_ID`, `SF_CLIENT_SECRET`, `SF_USERNAME` and the rest as environment variables only.
