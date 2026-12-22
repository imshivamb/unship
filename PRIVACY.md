# Privacy policy: Unship for Jira and Confluence

Last updated: December 22, 2026

Unship is a Forge app. It runs on Atlassian's platform and stores its data in Forge storage, in your
Atlassian site's environment. It has no servers of its own.

## What the app stores

- **Evidence that your CI sends:** names and locations of routes, functions, flags, dependencies and
  images, usage counts, and the commit, pull request, Jira issue keys and git author name that
  introduced each item.
- **Retirements and their history:** the state of each retirement, the proof results, and the
  Atlassian account ID of the person who approved each step.
- **Connection settings:** for each connected repository, its name, its Jira project, a signing secret
  and a GitHub token. These are kept in Forge's encrypted secret storage.

The app never receives or stores source code.

## Where data goes

- **GitHub:** the app calls `api.github.com` with the token you give it, only to start your
  repository's Unship workflow. It sends the repository name and the name of the item to act on.
- **Jira and Confluence:** the app creates issues, comments and pages on your site.
- **Rovo and MCP clients:** agents that you or your admin connect receive tool answers. Every call
  runs as the signed-in person, with their Jira permissions.

The app sends no data to the developer and uses no analytics.

## Deleting data

Uninstall the app to delete its data. Forge deletes an app's stored data after uninstall, under
Atlassian's retention rules. Revoke the GitHub token in GitHub to end the
app's access to your repository.

## Contact

Open an issue at https://github.com/imshivamb/unship/issues.
