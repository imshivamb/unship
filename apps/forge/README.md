# Unship for Jira, Confluence and Rovo

A Forge app on top of the [Unship](../../README.md) evidence engine. Your code stays in your
own CI: the app receives evidence and results, never source files.

## Try it without a repository

1. Install the app in Jira, and then in Confluence for the obituary pages.
2. Open any Jira project, choose **Unship** in the project navigation, and select
   **Load demo data**. You need to administer the project.
3. Select an unused route, read why it exists, and propose its retirement.
4. Approve it. Then either **Simulate a production call** to see it restored, or **Delete for
   good** to get its obituary.

The demo is a real run of the CLI on the Shelf example API, recorded by `demo/record.py`. Its
traffic comes from a load generator. The app labels everything made from it as demo data.

## Connect a repository

1. In GitHub, create a fine-grained token for the repository with **Contents: read and write**.
2. On the Unship page, select **Connect a repository** and enter the name and the token.
3. Add the two values it shows as the Actions secrets `UNSHIP_FORGE_URL` and
   `UNSHIP_FORGE_SECRET`.
4. Add a workflow that runs `unship scan --report forge`, and one that answers the
   `unship-retire`, `unship-merge` and `unship-restore` events. In the repository settings,
   allow Actions to create pull requests.
5. To restore code at the first call, start your application with the same two values and
   `UNSHIP_REPOSITORY`.

## Connect an agent over MCP

1. A site admin turns the tools on: admin.atlassian.com, Apps, Sites, your site, Connected
   apps, Unship, Tools.
2. Add the server to your agent, for example Claude Code:

   ```sh
   claude mcp add --transport http unship https://mcp.atlassian.com/forge/8327703c-f7d8-4a39-9b12-29bfb3ceb451
   ```

3. Sign in to Atlassian. The agent sees only what you may see.

## How it works

| Module | Job |
| --- | --- |
| `webtrigger` `src/intake.ts` | Takes signed evidence and events. Each repository has its own secret |
| `sql` `src/db.ts` | Scans, items, retirements and their events |
| `src/lifecycle.ts` | Moves a retirement between its states; keeps Jira and Confluence in step |
| `jira:projectPage`, `jira:issuePanel` `static/` | The Unship page and the panel on each retirement issue |
| `trigger` `src/triggers.ts` | Moving the issue to In Progress approves the retirement |
| `rovo:mcp`, `rovo:agent`, `action` `src/tools.ts` | The six tools, for outside agents and Rovo chat |
| `src/origin.ts` | Origin stories from git, Jira, the Teamwork Graph and Confluence |

## Develop

```sh
npm install
npm run typecheck
npm run build
forge deploy
```
