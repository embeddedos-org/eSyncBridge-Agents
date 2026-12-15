# Using your own private GitHub App with the eSyncBridge action

The default `GITHUB_TOKEN` can read only the repository the workflow runs in. To report on several
repositories, or on a whole organization, register a GitHub App **in your own organization**. Keep it
private and installed only where you choose.

eSyncBridge never provides, holds or shares an app or its key. Each organization owns its own.

## 1. Register the app (organization owner)

1. Go to **Organization settings → Developer settings → GitHub Apps → New GitHub App**.
2. Fill in the basic fields:
   - **Name:** for example `acme-esyncbridge-reader`.
   - **Homepage URL:** your internal docs page.
   - **Webhook:** untick **Active**. The action polls; it needs no webhook endpoint.
3. Set **Repository permissions** to read-only:
   - Metadata: read (always required)
   - Contents: read (releases and tags)
   - Issues: read
   - Pull requests: read
   - Actions: read (workflow runs)
4. Under **Where can this app be installed?**, choose **Only on this account**.
5. Create the app, then **Generate a private key**. A `.pem` file downloads.
6. Install the app on your organization, selecting only the repositories to report on.

## 2. Store the credentials

In the repository (or organization) that runs the report workflow, add:
- the variable `ESB_APP_CLIENT_ID`, set to the app's **Client ID** (not secret);
- the secret `ESB_APP_PRIVATE_KEY`, set to the full contents of the `.pem` file.

Then delete the downloaded `.pem` from your machine.

Never put the key in a workflow file, a state file, an artifact or a repository.

## 3. Mint a short-lived token in the workflow

```yaml
name: eSyncBridge org report
on:
  schedule: [{ cron: "23 6 * * 1" }]
  workflow_dispatch:
permissions:
  contents: read
jobs:
  report:
    runs-on: ubuntu-latest
    steps:
      - id: app
        uses: actions/create-github-app-token@v3  # pin to a commit SHA in production
        with:
          client-id: ${{ vars.ESB_APP_CLIENT_ID }}
          private-key: ${{ secrets.ESB_APP_PRIVATE_KEY }}
          owner: ${{ github.repository_owner }}
          permission-issues: read
          permission-pull-requests: read
          permission-actions: read
          permission-contents: read
      - uses: embeddedos-org/esyncbridge-action@v0.1.0
        with:
          token: ${{ steps.app.outputs.token }}
          repositories: |
            acme/api
            acme/web
            acme/infra
      - uses: actions/upload-artifact@v7
        with: { name: esyncbridge-org-report, path: esyncbridge-output/ }
```

Installation tokens expire after one hour and carry only the permissions requested above.

To give the token to only part of the installation, list the repositories in the `repositories:` input of
`create-github-app-token`.

## 4. Rotate and revoke

- **Rotate:** generate a new private key, update the secret, then delete the old key in the app settings.
- **Revoke:** uninstall the app from the organization, or suspend it. Any minted tokens stop working.
- **Uninstall:**
  1. Remove the workflow.
  2. Delete the secret and variable.
  3. Delete the app.
  4. Delete the state file and any artifacts you kept.
