# Google Chat bot (Google Workspace) — planned

- Create a Chat app in Google Cloud Console → Google Chat API → Configuration, using an **HTTP endpoint**.
- Write `app.py` here as a small web service (Flask/FastAPI) that receives Chat events, turns the message into `[("user", text)]`, calls `core.ai.ask()` and returns `{"text": reply}`.
- Deploy it on Render as a **web** service (Chat needs a public HTTPS URL) or on Cloud Run, and put the URL in the Chat API configuration.
- Publish it to your Workspace domain under **Visibility** so everyone at embeddedos.org can add it.
