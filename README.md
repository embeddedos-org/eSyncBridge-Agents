# EoS Bots

All EoS bots live in one repo: Slack, Google Workspace (Google Chat), Salesforce and Jira. They share one AI core, so the model, the prompts and the API key are set up in one place.

```
core/            shared Gemini client: ask(turns, system_prompt)
bots/
  slack-gemini/  Slack bot (live): @mentions and DMs, Socket Mode
  google-chat/   Google Workspace Chat app (planned)
  salesforce/    Salesforce bot (planned)
  jira/          Jira bot (planned)
render.yaml      one Render service per bot
```

## How a bot works

Each bot is a thin adapter: it receives a message from its platform, converts it into `[(role, text), ...]`, calls `core.ai.ask()` and posts the reply back. To add a new platform, create `bots/<name>/` with an `app.py` and a `requirements.txt` that includes `-r ../../core/requirements.txt`, then add it to `render.yaml`.

- **Slack** connects outbound through Socket Mode, so it runs as a Render **worker**.
- **Google Chat, Salesforce and Jira** call your bot through webhooks, so those run as Render **web** services with a public URL.

## Secrets

Keep every token in environment variables (Render → Environment). Never commit them. `.env` is gitignored.

## Run the Slack bot locally

```bash
pip install -r bots/slack-gemini/requirements.txt
cp bots/slack-gemini/.env.example .env   # fill in values
export $(cat .env | xargs) && python bots/slack-gemini/app.py
```
