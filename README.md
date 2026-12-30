<div align="center">
  <a href="https://strandsagents.com">
    <picture>
      <source media="(prefers-color-scheme: dark)" srcset="https://strandsagents.com/latest/assets/wordmark-github-dark.svg">
      <img src="https://strandsagents.com/latest/assets/wordmark-github-light.svg" alt="Strands" width="320">
    </picture>
  </a>
</div>

# Strands Agents - Shared Workflows & Tools

[![License](https://img.shields.io/badge/License-Apache%202.0-blue.svg)](LICENSE)

This repository contains common GitHub workflows, actions, and shared tooling used across the [Strands Agents](https://strandsagents.com) organization.

## Overview

This repo serves as a central location for:

- **GitHub Actions & Workflows**: Reusable CI/CD workflows for building, testing, and releasing Strands Agents projects
- **Shared Tooling**: Common scripts and utilities used across multiple repositories

## Actions

| Action | Description |
|--------|-------------|
| [`issue-labeler`](issue-labeler/) | Classify issues using an LLM and apply labels from a configurable allowlist |
| [`authorization-check`](authorization-check/) | Check user authorization for workflow triggers |
| [`strands-command`](strands-command/) | Run a Strands agent in GitHub Actions |
| [`strands-factory/action`](strands-factory/action/) | Run a Strands Factory agent from a workflow, authenticated with the job's GitHub OIDC token |

## Tools

| Tool | Description |
|------|-------------|
| [`strands-factory`](strands-factory/) | Reference architecture for a software factory on Strands Agents: an autonomous maintainer agent you deploy to your own AWS account |
| [`cdk-evals`](cdk-evals/) | CDK infrastructure for the Strands Evals dashboard and evaluation pipeline |

## Deploy and run this factory

This fork runs one Strands Factory deployment: a maintainer agent for a single repository, in one AWS account and Region. This section covers that deployment as it is today. For a general deployment guide and every option, see [strands-factory/docs/deploy.md](strands-factory/docs/deploy.md).

> [!IMPORTANT]
> This repository is public. Account IDs, ARNs, tokens and the profile live in a local `deploy/` folder next to this checkout, never in git. Commands below use `<placeholders>` for them.

### What is deployed

| Piece | Value |
|---|---|
| Profile | `deploy/<name>.json`: `name` is `<name>`, `environment` is `dev`, Region `us-west-2`. Stack names look like `<Name>-Data-dev`. |
| Managed repository | One, set in `identity.managed_repositories`. The agent can write only there. |
| Agent's GitHub account | A separate bot account, a write collaborator on the repository. It uses classic tokens (`public_repo`, plus `notifications` for the agent token) because fine-grained tokens can't write as a collaborator on a user-owned repository. |
| Stacks deployed | Data, Backend, Sandbox, AgentRuntime, RuntimeIam, Ingress (GitHub mention poller), Scheduler, Monitoring, Dashboard (portal, API, Cognito) |
| Stacks not deployed | Slack, Audit (`audit_enabled=false`), Cost, Workflows (`workflows_enabled` is off) |
| Model access | Bedrock in the deployment's Region. The sandbox has no Bedrock access (`sandbox_bedrock_grants=false`). |
| Sign-in | Cognito with MFA, self sign-up off. Each user is bound to a row in the people table. |

### The local folders

```
ai-factory/
├── factory/                  this repo (code). Edit, test and commit here.
└── deploy/                   not in git
    ├── <name>.json           the profile (identity + account, Region, config secret ARN)
    ├── .venv/                deploy environment: CDK app dependencies and the strands-factory wheel
    ├── workspace/            the materialized deploy workspace. Every cdk command runs from workspace/infra.
    ├── cdk-context-flags.txt the -c flags every round-3 deploy needs (see below)
    ├── put-github-secrets.py writes the bot tokens into the config secret
    ├── teardown.sh           deletes every stack of the deployment, after you type "delete"
    └── dist/                 the client CLI wheel for the team
```

`deploy/workspace` is a copy of `strands-factory/` that `strands-factory-package materialize` wrote from the profile. Its `infra/cdk.json` holds the profile's coordinates and the portal identity, and `infra/cdk.context.json` caches VPC lookups. **Code never deploys from the checkout**: copy changes into the workspace first (step 3 below).

### Prerequisites

- An AWS CLI profile for the account. Every command below assumes `export AWS_PROFILE=<profile> AWS_REGION=us-west-2`.
- `uv`, Node.js 22 (Vite 8 needs 20.19 or later; CDK runs as `npx aws-cdk@2`, or `cdk` from `deploy/.venv/bin`), and Docker only if you redeploy the Sandbox stack's image.
- `deploy/.venv` activated, or `PATH="$PWD/../deploy/.venv/bin:$PATH"`. Without it, the CDK app's `python3 app.py` can't import its dependencies.
- The account has X-Ray Transaction Search turned on (the AgentRuntime stack needs it) and is bootstrapped for CDK.

### Ship a change

1. **Test in the checkout.** From `factory/strands-factory`:

   ```bash
   uv run --no-sync ruff check . && uv run --no-sync pytest
   (cd dashboard/web-next && npm test && npm run typecheck)
   python build.py web       # needed if you changed the portal; the package tests check it
   ```

2. **Commit and push** to `main` (or merge a branch). Merging never deploys anything.

3. **Copy the code into the workspace.** This copies tracked files whose content changed and leaves the workspace's own `infra/cdk.json` alone:

   ```bash
   cd factory/strands-factory
   git ls-files | grep -vx 'infra/cdk.json' \
     | rsync -a --checksum --itemize-changes --files-from=- ./ ../../deploy/workspace/
   ```

   Read the list it prints. Anything under `infra/cdk.json` in the checkout (new CDK feature flags) has to be merged into the workspace's copy by hand.

4. **Rebuild what changed**, from `deploy/workspace`:

   | You changed | Rebuild |
   |---|---|
   | `harness/` (agent code, skills) | `python infra/scripts/build_agent_bundle.py --out infra/build/agent --from-lock` |
   | `dashboard/web-next/` (portal) | `cd dashboard/web-next && npm ci && npm run build` |
   | The poller or stuck-run Lambda | `infra/scripts/build-poller-package.sh --local infra/build/poller` |
   | `dashboard/api/`, `infra/stacks/` | nothing; CDK packages them at deploy time |

   `infra/build/poller` must exist even if you didn't change it: without it the app doesn't define the Ingress and Monitoring stacks.

5. **Diff, then deploy** only the stacks the change touches, one at a time, in this order:

   ```bash
   cd deploy/workspace/infra
   C=$(cat ../../cdk-context-flags.txt)        # zsh: expand it below as ${=C}; bash: $C
   cdk diff   <Name>-Dashboard-dev --exclusively ${=C}
   cdk deploy <Name>-Dashboard-dev --exclusively --require-approval never ${=C}
   ```

   Order: Data → Sandbox → Backend → AgentRuntime → RuntimeIam → Ingress, Scheduler, Monitoring → Dashboard. A new table or bucket rule goes in Data before anything that uses it. A new sandbox image goes before the agent runtime that relies on it.

   Read every diff. Stop if it shows a resource being **replaced or destroyed** that you didn't expect, or the Dashboard's `ReadApiFn` losing its `InvokeAgentRuntime` or Memory permissions. That last one means the context flags were missing.

6. **Check it.** The runtime is `READY` (`aws bedrock-agentcore-control get-agent-runtime --agent-runtime-id <runtime-id>`), the portal loads, and an anonymous `curl <ApiURL>/api/<route>` returns `401` with `www-authenticate: Bearer`.

Never run two deploys of the same deployment at once; that corrupts CloudFormation state.

### The context flags

These values are CDK context, not stored in `cdk.json`. Every RuntimeIam, Ingress, Scheduler, Monitoring and Dashboard deploy (and diff) needs them. `deploy/cdk-context-flags.txt` holds them on one line:

```
-c runtime_arn=<AgentRuntimeArn> -c memory_id=<MemoryId>
-c sandbox_runtime_arn=<sandbox runtime ARN> -c sandbox_capacity_provider_id=<id>
-c sandbox_ttl_schedule_group=<name>-dev-sandbox-ttl -c sandbox_ttl_role_arn=<role ARN>
-c exec_role_name=<name>-dev-agent-runtime-exec
```

The values come from the first deploy's outputs: `workspace/provision-exports.sh` (sandbox IDs), `workspace/agent-runtime.out` (runtime ARN and execution role), and the Backend stack's `MemoryId` output. If the agent runtime is ever recreated, its ARN changes; update the file.

**Without `runtime_arn` and `memory_id`, a Dashboard deploy quietly removes the portal chat's permissions.** Chat then returns 503 and transcripts stop loading.

### Change the profile

The profile is read only when a workspace is materialized. After you edit it (for example, to add a managed repository), either:

- materialize a fresh workspace: rebuild the wheels (`uv build --all-packages --wheel -o dist` in the checkout), install them into `deploy/.venv`, run `strands-factory-package materialize --profile deploy/<name>.json --directory deploy/workspace-new`, copy the old `infra/cdk.context.json`, `provision-exports.sh` and `agent-runtime.out` across, and switch to it; or
- change the matching keys in `workspace/infra/cdk.json` by hand. Identity values appear there more than once. For example, `managed_repositories` is both `portal_identity.managedRepositories` (the portal and benchmarks) and `STRANDLY_ALLOWED_OWNERS` inside the `profile_defaults` JSON string (the agent runtime and every factory Lambda).

Then deploy AgentRuntime, Ingress, Scheduler, Monitoring and Dashboard, the stacks whose functions read those values. Check each diff shows only the environment change.

### Secrets

The config secret (`<name>/dev/config`) holds the integration credentials. The Backend stack keeps its own keys current and never removes keys you add.

| Key | Purpose |
|---|---|
| `STRANDLY_GITHUB_TOKEN` | The bot's token for `use_github` and the mention poller |
| `STRANDLY_SANDBOX_GIT_TOKEN` | A second, narrower bot token for `git push` from the sandbox |
| `STRANDLY_GITHUB_THROTTLE_LIMIT` | GitHub writes per rolling 24 hours (default 50; this deployment uses 100) |

To rotate the tokens, put them in `~/.config/strands-factory/agent-token` and `sandbox-token`, then run `python deploy/put-github-secrets.py <config-secret-arn>`. It keeps every other key and never prints the tokens. No deploy is needed; start a new session to be sure a run uses the new tokens. Never pass a token as `-c`: CDK writes context into the template in plain text.

### People and access

Who may do what is data in the people table, not code. Edits apply within about five minutes; no deploy is needed. Run these from `factory/strands-factory` with its `.venv`, because the wheel in `deploy/.venv` may be older than the checkout:

```bash
export AWS_REGION=us-west-2 STRANDLY_PEOPLE_TABLE=<name>-dev-people
uv run strands-factory people list
uv run strands-factory people --dashboard-stack <Name>-Dashboard-dev add <id> \
  --name "Full Name" --role maintainer --github <github-login> --cognito <email>
uv run strands-factory people set-admin <github-login>     # portal admin; unset-admin to remove
```

- **Portal, CLI, ACP and MCP:** a Cognito user (`aws cognito-idp admin-create-user --user-pool-id <CognitoUserPoolId> --username <email>`) bound to an enabled people row with `--cognito`. They set up a TOTP app at first sign-in.
- **GitHub `@mention`:** the author needs an enabled people row with their `--github` login. The poller checks every five minutes.
- **Portal admin** (`portal_admin`): allowed to create, archive and restore benchmarks. Everyone signed in can view them.
- **Where the agent writes:** only `identity.managed_repositories`.

### Use it

- **Portal:** the Dashboard stack's `PortalURL` output. Its pages: Today, Strandly (sessions and chat with the agent), Issues, PRs (with a merge button for approved PRs), Schedules, and Benchmarks. Issues, PRs and Today use your own GitHub token, kept only in the browser (Settings → GitHub token). What you do there, such as comments, reviews and merges, is posted as you, not as the bot. Merging needs Contents read and write on that token.
- **Client CLI:** build it once with `uv run strands-factory cli build --profile ../../deploy/<name>.json --out ../../deploy/dist`, install it with `uv tool install --force deploy/dist/<command>_client-*.whl`, then run `<command> login` and `<command> chat`. The same CLI serves ACP (`<command> acp`) and MCP (`<command> mcp`).
- **GitHub:** mention the bot (`@<bot-login>`) in an issue or PR of the managed repository. It answers in the thread, and can plan, implement and open a PR. A maintainer approves every merge; `main` has branch protection.
- **Benchmarks** (Portal → Benchmarks): an admin picks merged PRs that fix a linked issue and change tests. The agent runtime captures each one in the sandbox: it clones the repository, splits the test changes from the fix, and runs the tests three times on the base, with the tests, and with the fix. A version is **ready** when some tests fail without the fix and pass with it, the fix breaks no test that passed before, and at most 10% of tests are flaky. Artifacts go to the session bucket under `benchmarks/<task>/v<n>/`. An archived version can be restored for 29 days; after 30 days its artifacts are deleted. See [Benchmarks](strands-factory/docs/using-strands-factory.md#benchmarks). Running benchmarks against models (`/api/benchmark-runs`) is not built yet.

### Watch and fix

- **Alarms** go to the `alarm_email` from the profile (Monitoring stack). Logs are in CloudWatch under the agent runtime and the `<Name>-*` Lambdas. See [strands-factory/docs/operations.md](strands-factory/docs/operations.md).
- **A mention gets no reply:** check `STRANDLY_GITHUB_TOKEN`, that the author has an enabled people row, and the poller's logs (`unauthorized mention author`). If you sign in to GitHub as the bot account in a browser, GitHub marks its notifications read before the poller sees them.
- **Portal chat returns 503 after a Dashboard deploy:** it was deployed without `runtime_arn` and `memory_id`. Redeploy it with the context flags.
- **Runs fail on storage or Memory while the runtime is READY:** RuntimeIam is missing a grant, or it was deployed with a different `exec_role_name`.
- **Tests fail with `ProfileNotFound`** only for an older checkout: `tests/conftest.py` now drops `AWS_PROFILE` when it swaps `$HOME`.

### Costs and teardown

A deployment costs money even when idle: the VPC's NAT gateway runs all the time, and sandbox instances bill while sessions are alive. Check Cost Explorer for the real numbers. To remove everything, run `deploy/teardown.sh`. It lists the stacks and deletes them, newest round first, only after you type `delete`. It keeps the CDK bootstrap stack and any budget, and prints whatever is retained by design, such as the KMS key and session bucket. Deleting the stacks destroys the deployment's data.

## Working on this fork

This repo is a fork of [strands-agents/devtools](https://github.com/strands-agents/devtools). It has two remotes:

| Remote | Points to | Used for |
|---|---|---|
| `origin` | `yaakovtayeb/devtools` (this fork) | Pushing your own work |
| `upstream` | `strands-agents/devtools` (original) | Getting updates only. Its push URL is set to `DISABLE`. |

To check them, run `git remote -v`.

### Get updates from the original project

```bash
git switch main
git fetch upstream
git merge upstream/main
git push
```

Or click **Sync fork** on the fork's GitHub page, then run `git pull`. If a merge conflicts, it's where your changes and upstream's touch the same lines. Fix those files, then `git add` and `git commit`.

### Push your own work

Make each improvement on its own branch:

```bash
git switch -c my-change
# ...edit...
git add -A
git commit -m "Describe the change"
git push -u origin my-change     # -u only the first time; later just: git push
```

When it's ready, merge it into `main` and push:

```bash
git switch main
git merge my-change
git push
```

To offer a change to the original project, open a PR from your branch with `gh pr create --repo strands-agents/devtools`.

> [!WARNING]
> This fork is public. Never commit tokens, `.env` files or account-specific deploy config. Run `git status` before every commit.

## Documentation

For more information about Strands Agents, visit our [documentation](https://strandsagents.com/latest/documentation/docs/).

## Security

See [CONTRIBUTING](CONTRIBUTING.md#security-issue-notifications) for more information.

## License

This project is licensed under the Apache-2.0 License - see the [LICENSE](LICENSE) file for details.
