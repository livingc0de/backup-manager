# GitHub Backup Manager

**Automatic, private GitHub repository backups from any number of sources to any number of destinations.**

Run a single GitHub Actions workflow or execute the manager locally to mirror repositories from your personal account, organizations you own, and external GitHub accounts. New repositories are discovered automatically, and every backup is private, even if its source is public.

[Quick Start](#quick-start) · [Configuration](#configuration) · [Authentication](docs/authentication.md) · [Operations & Recovery](docs/operations.md) · [Local Execution](docs/operations.md#local-execution)

## Features

- **Automatic discovery:** back up entire accounts and owned organizations, or select individual repositories.
- **Multiple destinations:** send each source to one or more personal accounts or organizations.
- **Flexible naming:** preserve repository names or add fixed or dynamic prefixes.
- **Private by design:** mirrors are private, with Actions disabled before any code is pushed.
- **Git history and LFS:** preserve branches, tags and reachable commits, with optional Git Large File Storage support.
- **Destructive change protection:** automatically preserve a verified, read-only copy of the active backup before a history rewrite, tag replacement or destructive pruning.
- **Efficient automation:** checks every 15 minutes on a lightweight runner, with one full backup job only when needed. Manual runs, dry runs and independent destination failure handling are supported.
- **Repository metadata:** preserve descriptions, homepage URLs, topics and default branches.

## Quick Start

Follow these steps for either execution method. GitHub Actions provides automated checks every 15 minutes, while local execution runs the same manager from your computer or server.

### 1. Set Up Your Manager

Create or fork a GitHub repository containing the project files. A separate repository in your personal account is recommended. For local execution, you can clone your copy when following the [Local Execution Guide](docs/operations.md#local-execution).

### 2. Prepare Your Backup Destinations

Choose the personal accounts or organizations that should receive the backups. A dedicated backup organization is recommended. Individual mirror repositories are created automatically.

Follow [Destination Preparation](docs/operations.md#destination-preparation) to prepare repository creation permissions and prevent backup workflows from running.

### 3. Create Access Tokens

Use [Authentication & PAT Setup](docs/authentication.md#1-create-your-personal-access-tokens) to choose and create your tokens. The [Token Requirements and Permissions](docs/authentication.md#token-requirements-and-permissions) table covers public and private sources, single and multiple organizations, and destinations.

### 4. Configure Your Backups

Prepare the three JSON values below. Replace example owner names and PAT placeholders with your own.

| Variable | What to Configure |
| --- | --- |
| `BACKUP_CONFIG` | [Source accounts, repository selection and routing](#backup_config) |
| `BACKUP_SOURCES` | [Optional source token map](docs/authentication.md#backup_sources-optional) |
| `BACKUP_DESTINATIONS` | [Required destination token map](docs/authentication.md#backup_destinations-required) |

For a complete minimal example, see [Basic Configuration](#basic-configuration). Keep credentials out of Git and public repository variables.

### 5. Run Your First Backup

Choose either execution method:

| Method | When to Use | Instructions |
| --- | --- | --- |
| GitHub Actions | Automated backups without running your own machine | [Run With GitHub Actions](docs/operations.md#first-run-with-github-actions) |
| Local Execution | Manual backups, local diagnostics or your own scheduler | [Run Locally](docs/operations.md#local-execution) |

Start with a dry run, review the results, then run the actual backup. Follow the [Verification Checklist](docs/operations.md#verify-your-backups) after the first successful run. For GitHub Actions, you can optionally enable [email notifications](docs/operations.md#3-configure-notifications-optional) for protection events and backup failures.

## Configuration

All three configuration values accept JSON objects, whether stored as GitHub Actions secrets or exported as local environment variables. Only `BACKUP_CONFIG` contains nested account settings.

| Variable | Required | Purpose |
| --- | --- | --- |
| `BACKUP_CONFIG` | Yes | Which sources to back up, and how |
| `BACKUP_SOURCES` | No | Source owner names mapped directly to optional PATs |
| `BACKUP_DESTINATIONS` | Yes | Destination owner names mapped directly to PATs |

### Basic Configuration

The following example backs up your own public and private repositories, eligible owned organizations and another user's public repositories to one backup organization, preserving the original repository names.

**BACKUP_CONFIG**

```json
{
  "own": {},
  "external-public-user": {}
}
```

**BACKUP_SOURCES**

```json
{
  "own": "YOUR_SOURCE_PAT"
}
```

**BACKUP_DESTINATIONS**

```json
{
  "my-backup-org": "YOUR_DESTINATION_PAT"
}
```

This example uses a classic source PAT for automatic organization discovery and private access across owners. The external user needs no source PAT. See the [Authentication Guide](docs/authentication.md) for all token requirements and credential mapping rules.

### BACKUP_CONFIG

Each key is a source owner login or the reserved key `own`. An empty settings object uses all defaults. For example, `"own": {}` selects your own account and enables owned-organization discovery, subject to available credentials.

Here is a more detailed example. Assume `BACKUP_DESTINATIONS` contains `my-backup-org` and `my-backup-user`, and `BACKUP_SOURCES` contains tokens for `own` and `example-org`.

```json
{
  "own": {
    "enabled": true,
    "include_orgs": true,
    "include_repos": [],
    "exclude_repos": ["scratch", "some-org/experimental"],
    "destinations": ["my-backup-org"],
    "prefix": "",
    "prune": false,
    "lfs": true,
    "protect_history": true,
    "archive_suffix": "--archive-<date>"
  },
  "example-user": {
    "prefix": "<source>--",
    "destinations": ["my-backup-org", "my-backup-user"]
  },
  "example-org": {
    "include_repos": ["app", "website"],
    "prefix": "archive-"
  },
  "excluded-org": {
    "enabled": false
  }
}
```

In this example, your own account goes to the first destination, the external user goes to both with owner-prefixed names, and the explicitly configured organization sends only two repositories to all destinations. The disabled organization is excluded entirely.

Every individual setting is optional:

| Setting | Default | Description |
| --- | --- | --- |
| `enabled` | `true` | Include this source account. Set to false to skip it. |
| `include_orgs` | `true` for `own`, otherwise `false` | Discover organizations where the source user has an active owner/admin membership. |
| `include_repos` | `[]` | Empty means all accessible repositories. Otherwise, include only listed repositories. |
| `exclude_repos` | `[]` | Exclude listed repositories, even if explicitly included. |
| `destinations` | All configured destinations | Nonempty list of destination logins. Omit to send to every destination. |
| `prefix` | `""` | Fixed or dynamic repository name prefix. |
| `prune` | `false` | Remove destination branches/tags deleted at source, after archiving when history protection is enabled. |
| `protect_history` | `true` | Preserve a verified copy of the active backup before destructive ref changes. |
| `archive_suffix` | `"--archive-<date>"` | Suffix for archive repository names. `<date>` expands to the current UTC date in YYYYMMDD format. |
| `lfs` | `true` | Copy Git LFS objects when Git refs change. |

#### Account Identity and Organization Discovery

The reserved key `own` identifies the authenticated user of its source PAT if provided. Without one, a personal-hosted manager uses its repository owner. An organization-hosted manager uses the unique user identified by the destination PATs. If that identity is ambiguous, configure the source username explicitly or provide an `own` source token.

Matching destination credentials may support identity and membership discovery for `own`, but never private-source reads. Organization discovery requires access to the user's active owner/admin memberships. For explicitly named users, the discovery token must identify that user. See [Token Requirements and Permissions](docs/authentication.md#token-requirements-and-permissions).

Inherited organizations receive their parent's settings. **Explicit account entries replace inherited settings and credentials**, including filters, destinations and prefix. A disabled organization entry prevents its automatic inclusion.

#### Repository Selection

Filters accept either a bare repository name (`app`) or a qualified name (`example-org/app`). Bare names apply across the source and its inherited organizations. Qualified names apply only to the named owner. Matching is case-insensitive.

#### Destination Routing

Omit `destinations` to send every selected repository to all configured destination owners. Set a nonempty array to restrict the source to particular destinations. Referenced destination keys must exist in `BACKUP_DESTINATIONS`.

#### Naming and Prefixes

The `prefix` string is placed directly before the original repository name. Include any desired separator in the string itself. The case-sensitive placeholder `<source>` expands to the actual repository owner, including inherited organizations, not the reserved key `own`.

For source `example-org/app`:

| Prefix | Result |
| --- | --- |
| Omitted or `""` | `app` |
| `"archive-"` | `archive-app` |
| `"<source>-"` | `example-org-app` |
| `"<source>--"` | `example-org--app` |
| `"backup-<source>_"` | `backup-example-org_app` |

GitHub repository names can contain letters, numbers, underscores, hyphens and periods. The complete name must be at most 100 characters.

Naming collisions are checked independently for each destination. Existing active backups are matched by source ID, even after a source repository is renamed, and the active backup is renamed when the new destination name is available. If multiple sources need the same destination name, the configured prefix is tried first; unresolved routes use `<source>--` and then `<source>--<source-id>` when necessary. Unrelated or archived repositories are never overwritten, and archives are never renamed. Changing a configured prefix can rename the verified active backup to its new planned name; changing a destination route leaves the old mirror in place.

#### History Protection and Archive Naming

History protection is enabled by default for every source. When a branch history is rewritten, an existing tag changes, or pruning would delete refs, the manager first copies the current backup into a separate private, read-only archive. Only after verifying that copy does it update the original backup repository. Ordinary commits, including commits that delete files, do not require archives.

Customize the suffix per source using `archive_suffix`. It is appended to the full destination repository name, after any configured prefix. For example, with `prefix: "<source>--"` and the default suffix, a backup named `example-org--app` might produce `example-org--app--archive-20261231`.

The suffix may contain GitHub repository name characters and the case-sensitive `<date>` placeholder. Use a nonempty suffix of at most 90 characters after date expansion. A numeric suffix such as `-2` is added if the name is already occupied. Long base names are shortened to fit GitHub's 100-character limit. Existing archives are never overwritten.

Set `protect_history: false` only if you intentionally want unprotected mirror updates. The settings follow the normal source inheritance rules. See [History Protection and Recovery Copies](docs/operations.md#history-protection-and-recovery-copies) for detection, verification, retries and recovery.

## Safety and Retention

| Protection | Behavior |
| --- | --- |
| Private backups | New mirrors are private. Existing public, archived, disabled or unrelated targets are never adopted or overwritten; an occupied preferred name uses the deterministic fallback or fails safely if no valid name remains. |
| Workflow isolation | Actions are disabled in repository settings before pushing. Original workflow files are preserved. |
| Ownership checks | A reserved source-ID topic identifies the original repository. Legacy description markers are migrated only after ownership is verified. |
| Recursion prevention | Marked mirrors are not rediscovered. Identical source/target and manager-overwrite routes are skipped. |
| History protection | Verified archive copies precede destructive updates by default. Archives are excluded from future synchronization. |
| Retention | No repository is deleted automatically. With pruning off, deleted source branches and tags remain. |
| Log privacy | Private manager Actions runs show repository names and safe diagnostics automatically. Public, internal or unverified manager runs hide names. PATs stay masked. [Logging and Privacy](docs/operations.md#logging-and-privacy). |

Configured destination organizations are excluded from inherited organization discovery. If a mixed-use destination organization contains original repositories, explicitly configure it as a source to back them up elsewhere.

**Destructive updates preserve the previous backup first when history protection is enabled.** Archives are read-only GitHub repositories, not immutable off-platform storage. A user with sufficient privileges can still unarchive or delete them.

## What Is Backed Up?

| Included | Not included |
| --- | --- |
| Git branches, tags and reachable commit history | Issues and pull request metadata |
| Source files, including workflow definitions | Release attachments, wikis and packages |
| Git LFS objects (when enabled and refs change) | Repository settings, secrets and deployment environments |
| Default branch selection, description, homepage and topics | Separate submodule repositories (configure those as sources) |

Repository metadata is synchronized even if Git refs have not changed. GitHub allows up to 20 topics. Active backups reserve one topic for their source ID, while archives reserve two for their identity. See [Repository Metadata and Identity](docs/operations.md#repository-metadata-and-identity).

If LFS is enabled after creating a mirror with unchanged Git refs, backfill its LFS objects manually before relying on that backup.

GitHub may disable scheduled workflows in public repositories after 60 days without activity. GitHub-to-GitHub mirrors also share platform-level risk. Consider independent, immutable backups for disaster recovery.

## Documentation

- [Authentication & PAT Setup](docs/authentication.md): token creation, the permissions table, credential maps and secure storage.
- [Operations & Recovery](docs/operations.md): destination preparation, GitHub Actions and [local execution](docs/operations.md#local-execution), diagnostics, and restoration.

## Development

Requires Python 3 and Git, plus Git LFS when enabled. No third-party Python dependencies. The separate Manager Tests workflow runs on relevant code, test and workflow changes, not on every scheduled backup.

```sh
python3 -m unittest discover -s tests -v
```

Licensed under the [MIT License](LICENSE).
