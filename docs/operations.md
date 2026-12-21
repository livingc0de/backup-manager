# Operations & Recovery

This guide covers preparing destinations, running backups, troubleshooting failures and restoring repositories.

[Destination Preparation](#destination-preparation) · [GitHub Actions](#first-run-with-github-actions) · [Local Execution](#local-execution) · [Verification](#verify-your-backups) · [History Protection](#history-protection-and-recovery-copies) · [Troubleshooting](#troubleshooting) · [Recovery](#restore-a-repository)

## Deployment Options

Follow the [Quick Start](../README.md#quick-start) to set up the manager, prepare destinations, create tokens and configure the backups. Then choose one of the two execution methods below.

Host the manager in your personal account or a separate organization if possible. It can itself be backed up when selected as a source, provided the target is not its own repository.

## Destination Preparation

Choose or create each destination owner. You can [create a GitHub organization here](https://github.com/account/organizations/new). A dedicated backup organization is recommended. Individual mirror repositories are created automatically.

### Dedicated Backup Organization

1. Open **Organization settings → Actions → General**.
2. If the manager runs outside the organization or runs only locally, select **Disable actions** and save.
3. If the manager uses GitHub Actions inside the organization, choose **Allow actions for selected repositories**, select only the manager, and save.

### Personal Account or Mixed-Use Organization

A personal account has no organization-wide Actions policy. In a mixed-use organization, disabling Actions globally could disrupt unrelated repositories. Leave the appropriate owner-wide settings intact in these cases.

GitHub Backup Manager checks the destination's privacy and source-ID marker, then disables Actions through that mirror's repository settings and verifies the result before pushing. If it cannot verify that Actions are disabled, **it refuses to push**.

Organization-level disabling is an additional safeguard, not a requirement for personal or mixed-use destinations. Original workflow files and commit hashes are preserved.

### Check Destination Access

Confirm that your destination user can create private repositories, administer repository settings and push commits. Check organization token restrictions, repository creation policies and rulesets. Avoid deployment webhooks, external CI/CD services or other integrations that might react to Git pushes.

Next, complete [Authentication & PAT Setup](authentication.md) and prepare your [backup configuration](../README.md#configuration).

## First Run With GitHub Actions

### 1. Enable the Manager Workflow

In the manager repository, open **Settings → Actions → General** and ensure GitHub Actions is allowed. Confirm that `.github/workflows/backup.yml` is on the default branch. The built-in workflow token only needs read access to the manager itself.

### 2. Add Repository Secrets

In the same repository, open **Settings → Secrets and variables → Actions → New repository secret**. Add the values prepared during setup:

| Secret | Required? |
| --- | --- |
| `BACKUP_CONFIG` | Yes |
| `BACKUP_SOURCES` | When source credentials are needed |
| `BACKUP_DESTINATIONS` | Yes |

Paste each complete JSON object as a separate secret. See [Basic Configuration](../README.md#basic-configuration) for an example. Do not use ordinary repository variables for credentials or private repository selections. GitHub Actions sets `GITHUB_REPOSITORY` automatically.

### 3. Configure Notifications (Optional)

The manager reports new verified archive copies as protection events and finishes the run with a nonzero exit code if any were created. Other repositories continue backing up before the workflow finishes. Actual backup failures also produce a failed run.

To receive email alerts only when attention is needed:

1. Sign in as the GitHub user responsible for the workflow and watch the manager repository.
2. Open [Notification Settings](https://github.com/settings/notifications).
3. Under **System → Actions**, enable **Email**.
4. Choose **Only notify for failed workflows** and save.

GitHub controls email delivery. Manual workflow notifications go to the triggering user. Scheduled workflow notifications go to the responsible schedule actor, normally its creator or the user who last changed the cron schedule or re-enabled the workflow. Make sure that user has enabled notifications. See [GitHub Actions Notifications](https://docs.github.com/en/actions/concepts/workflows-and-actions/notifications-for-workflow-runs) and [Notification Settings Instructions](https://docs.github.com/en/subscriptions-and-notifications/how-tos/managing-github-actions-notifications).

No email address, SMTP credentials or additional repository secret is required. If you do not want email, leave email notifications disabled. The run summary still records protection events and failures. A successful subsequent synchronization does not generate another protection alert for an unchanged source.

### 4. Run a Dry Run

1. Open **Actions → Repository Backup → Run workflow**.
2. Leave **dry_run** checked and start the workflow.
3. Review the run summary and resolve errors before continuing.

A dry run checks discovery, routing, collisions, existing destination settings and history changes for existing mirrors without creating archives or mirrors, changing settings or pushing data. It reports planned protection events without failing the run solely because of those events. It does not prove all required write permissions.

### 5. Run the Backup

Run the workflow again with **dry_run** unchecked. Follow [Verify Your Backups](#verify-your-backups) after completion.

### 6. Automatic Backups

The workflow checks repositories every **15 minutes**, at minutes 07, 22, 37 and 52 of each UTC hour on the default branch. The offset avoids the busiest start-of-hour scheduling period. GitHub may delay or drop scheduled runs.

| Job | Runner | When It Runs |
| --- | --- | --- |
| Detect Changes | `ubuntu-slim` | Every scheduled check |
| Back Up Repositories | `ubuntu-latest` | When a change or missing backup is detected, when detection fails, or when started manually |

Detection compares remote references and selected metadata without cloning repositories or writing changes. If no updates are required, the full backup job is skipped. Changed routes are batched into one backup job. The backup job repeats discovery to validate the selected routes and falls back to checking all routes if the authenticated selection is unavailable or invalid. Manual runs bypass detection. Concurrent workflow runs are serialized. The separate Manager Tests workflow runs for relevant code, test and workflow changes.

Public repositories may have scheduled workflows disabled after 60 days without activity. Use a private operational copy for unattended backups if this is a concern.

## Local Execution

Run GitHub Backup Manager directly on your computer or server as an alternative to GitHub Actions. Local execution uses the same backup logic, configuration and safety checks. It still mirrors repositories to GitHub destinations, not to permanent local storage. GitHub Actions and repository secrets are not required for local execution.

### 1. Install the Prerequisites

- Python 3 (no third-party Python packages required).
- Git.
- Git LFS, required when LFS copying is enabled (the default).
- A Bash-compatible shell, such as Bash on Linux or macOS, or Git Bash or WSL on Windows.

Verify the tools are available:

```bash
python3 --version
git --version
git lfs version
```

If your Python installation exposes `python` instead of `python3`, substitute `python` in the commands below.

### 2. Clone the Manager Repository

Clone your copy of the project and enter its root directory. Replace the example owner and repository name with your actual manager repository:

```bash
git clone https://github.com/my-account/backup-manager.git
cd backup-manager
```

Use your normal Git authentication if the manager repository is private. Prepare the backup destinations as described in [Destination Preparation](#destination-preparation) and create the necessary PATs using the [Authentication Guide](authentication.md).

### 3. Create a Local Environment File

Create a file named `.env` in the repository root using a text editor. The following example backs up your own public and private repositories, eligible owned organizations and another user's public repositories to one backup organization, without changing repository names.

```bash
GITHUB_REPOSITORY="my-account/backup-manager"

BACKUP_CONFIG='{
  "own": {},
  "external-public-user": {}
}'

BACKUP_SOURCES='{
  "own": "YOUR_SOURCE_PAT"
}'

BACKUP_DESTINATIONS='{
  "my-backup-org": "YOUR_DESTINATION_PAT"
}'
```

Replace the example names and PAT placeholders with your own values. The reserved key `own` remains unchanged. Use single quotes around the complete multiline JSON values to preserve the inner double quotes and line breaks. Save with UTF-8 encoding and LF line endings for Bash compatibility.

| Environment Variable | Required? | Purpose |
| --- | --- | --- |
| `GITHUB_REPOSITORY` | Yes | Actual manager repository in `owner/repository` format. Used for identity resolution and self-overwrite protection. Automatically provided by GitHub Actions, but set manually for local execution. |
| `BACKUP_CONFIG` | Yes | Source accounts, filters, naming and routing settings. |
| `BACKUP_SOURCES` | No | Source PATs. Omit or set to `{}` for public-only backups. |
| `BACKUP_DESTINATIONS` | Yes | Destination owner names mapped to their PATs. |

The example uses a classic source PAT with `repo` and `read:org` for automatic discovery across owned organizations. See [Token Requirements and Permissions](authentication.md#token-requirements-and-permissions) for fine-grained and classic alternatives. See [Configuration](../README.md#configuration) for all available settings.

The `.env` file is excluded by the project's `.gitignore`. Never commit credentials or force-add this file. Restrict its file permissions where supported:

```bash
chmod 600 .env
```

### 4. Load the Environment Variables

The Python script does not load `.env` automatically. From the repository root, run the following in Bash:

```bash
set -a
source .env
set +a
```

This exports the variables for the Python process. Source only a trusted file because Bash executes its contents. Repeat this step in each new shell session or after changing the file. If you remove a variable from the file, unset it in the current shell or start a fresh session before reloading.

### 5. Perform a Dry Run

```bash
python3 scripts/backup.py --dry-run --verbose
```

Review the discovery results, repository names, destination routes, collisions, planned archive events and reported errors. A dry run does not create archives or mirrors, change settings or push repository data. It does not prove that every required destination write permission is granted.

### 6. Run the Backup

Once you are satisfied with the dry run:

```bash
python3 scripts/backup.py --verbose
```

The manager creates or synchronizes private mirrors in the configured destinations. Follow [Verify Your Backups](#verify-your-backups) after completion. Omit `--verbose` if repository names should not be displayed in local logs.

To clear the exported configuration and credentials from the current shell after execution:

```bash
unset GITHUB_REPOSITORY BACKUP_CONFIG BACKUP_SOURCES BACKUP_DESTINATIONS
```

### 7. Repeat or Schedule Backups

Local runs are manual by default. Repeat the load and run commands whenever needed, or configure an external scheduler such as cron or Windows Task Scheduler to run them in a Bash shell from the manager directory. Keep credentials in the protected environment file rather than in command-line arguments or scheduler definitions. The script returns a nonzero exit code for new protection events or backup failures. If you want local email alerts, configure your scheduler or monitoring service to notify on that exit status. GitHub Actions email notifications apply only to Actions runs.

Avoid overlapping local runs or running a local backup concurrently with a GitHub Actions backup targeting the same mirrors. GitHub Actions concurrency controls do not serialize independent local processes. Keep the manager updated and review configuration changes before subsequent runs.

## Verify Your Backups

After the first real backup, check that:

- The run summary contains no unresolved failures or unexpected skipped sources. If it reports a protection event, check the archived repository and the active backup separately.
- The intended source repositories exist under the correct destination owners.
- Each mirror is private and GitHub Actions is disabled.
- Expected branches, tags and the default branch match the source, accounting for retained refs.
- Git LFS objects are accessible when applicable.

If something is missing, use [Troubleshooting](#troubleshooting) before relying on the backup.

## Manage Existing Backups

Use the [Configuration Reference](../README.md#configuration) to change repository selection, prefixes and destination routing. Review changes with a dry run before the next write.

Naming collisions are reported separately for each destination. Active backups are matched by source ID rather than repository name, so a source rename can rename its active backup as well. A preexisting repository without a matching source-ID topic or verified legacy marker is never adopted automatically. The configured prefix is applied first; if the resulting name is occupied, the manager uses `<source>--<name>`, then `<source>--<name>--<source-id>` if needed. Archives are not renamed. Old mirrors are retained when naming or routing changes unless they are the verified active backup being renamed.

Marked mirrors and archives are excluded from discovery to prevent recursion. Configured destination organizations are excluded from inherited organization discovery. Explicitly list one as a source if it also contains originals. Routes targeting the source repository itself or running manager are skipped.

## Repository Metadata and Identity

Active backups synchronize the source description, homepage URL, topics and default branch. Metadata-only changes can trigger a backup even when Git references are unchanged. GitHub settings that affect security, access and automation are not mirrored. Issues, pull requests, releases and repository secrets are not copied.

The manager reserves a topic of the form `backup-source-id-123456789` for ownership verification. Archives additionally reserve a `backup-archive-<fingerprint>` topic to distinguish recovery copies. These topics prevent accidental adoption of unrelated repositories and keep managed copies out of source discovery. Do not remove or edit them.

Existing backups with a valid legacy description marker are migrated automatically. The new ownership topics must be verified before the description is replaced with the original source description. Existing read-only archives are left intact and their legacy markers remain valid.

GitHub permits at most 20 topics per repository. Active mirrors can retain up to 19 original topics and archives up to 18. When the source exceeds that capacity, the first available nonreserved topics in alphabetical order are retained. The source repository is never modified.

## Synchronization and Retention

The manager discovers accessible repositories, compares source and destination refs, creates missing private mirrors and disables Actions. It copies LFS objects when enabled, updates writable branches and tags, verifies the result, and follows the source's default branch. History protection is enabled before destructive updates by default.

- With `prune: false` (default), deleted source branches and tags remain at the destination.
- With `prune: true`, absent refs are removed only after the previous backup has been archived if history protection is enabled.
- No repository or archive is automatically deleted.
- A missing or inaccessible source is not treated as an empty repository. Existing backups remain untouched.
- A repository recreated with a different GitHub ID cannot take over a backup belonging to the previous ID. The old backup remains untouched; the new source uses `<source>--<name>` and then `<source>--<name>--<source-id>` when its preferred name is occupied. Review both repositories and remove the old one manually only after verifying the new source's identity.

A failure for one repository or destination does not prevent other valid backups from continuing.

## History Protection and Recovery Copies

### What Triggers Protection?

The manager compares the incoming branch and tag references against the current active backup. It does not compare the number of files, the size of the repository or the number of commits.

| Source Change | Default Behavior |
| --- | --- |
| New commits preserving previous branch history | Synchronize normally |
| File deletions, including deleting every file in an ordinary commit | Synchronize normally |
| Non-fast-forward branch update, reset, squash or unrelated history | Archive the previous backup before synchronizing |
| Existing tag points to a different object | Archive the previous backup before synchronizing |
| Branch or tag removed | Preserve the ref, unless pruning is enabled |
| Branch or tag removed with pruning enabled | Archive the previous backup before removing refs |
| Previously populated backup now has a genuinely empty source | Archive once and retain the populated active backup until the source has refs again |
| Repository deleted, inaccessible, or API/Git read fails | Do not overwrite the existing backup |
| Source repository recreated under a different ID | Keep the old backup and use the deterministic collision fallback for the new source when its preferred name is occupied |

A default branch change is allowed when the previous history remains available. A legitimate rebase can trigger protection just like an accidental force-push. No approval is required because the previous version is retained.

### How an Archive Is Created

For each destination independently:

1. Confirm that the incoming refs would replace history or remove a recovery point.
2. Identify the exact current active backup by its repository ID, ref snapshot and default branch.
3. Create a separate private archive repository or locate a matching existing archive. Disable Actions before copying anything.
4. Copy the previous backup's branches, tags, reachable commits and LFS objects when enabled. Verify the copied refs, default branch and LFS availability. Make the archive read-only using GitHub's archive setting and verify its state.
5. Only after the archive is verified, synchronize the active backup at its planned destination name. If the source name or configured prefix changed, the verified active backup may already have been safely renamed; its repository ID and source identity remain unchanged. Explicit ref leases reject competing changes to the refs being updated.
6. Record the protection event and continue with other repositories.

If the archive cannot be created or verified, synchronization fails without overwriting the active backup. LFS transfer failures and unexpected Git/API responses also fail safely. If a destructive update is too large for GitHub's push limit, the manager reports a failure rather than forcing intermediate destructive branch updates.

Archives use the configured `archive_suffix`, which defaults to `--archive-<date>`. The date is UTC in YYYYMMDD format. For example, `app--archive-20261231` preserves the old state of `app`. See [History Protection and Archive Naming](../README.md#history-protection-and-archive-naming) for customization and collision handling.

### Notifications and Retries

After a verified archive and successful synchronization, the active backup becomes the next comparison baseline. An unchanged source or normal subsequent commits do not trigger another archive.

If synchronization fails after archiving, the manager can reuse the verified archive of the same active snapshot on retry, even on a different day. It can also resume an incomplete archive copy without overwriting unrelated refs. An existing verified archive is not reported as a newly created protection event. Real failures may continue to generate alerts until resolved. If a partially completed update leaves a different active snapshot, that state may require its own archive before further destructive changes.

The workflow intentionally reports failure when a new archive is completed, even if all backup copies subsequently synchronize successfully. Review the run summary to distinguish a protection event from a backup failure. For optional email delivery, see [Configure Notifications](#3-configure-notifications-optional). Dry runs do not create archives or report completed protection events.

### Retain and Restore Archives

Archives are excluded from future backup discovery and synchronization. There is no automatic expiration or deletion. Keep them until you have verified that their history is no longer needed. Archives can require additional Git and LFS storage.

Use [Restore a Repository](#restore-a-repository) to restore an archive into a separate repository. Do not unarchive an existing recovery copy merely to continue the active backup.

> [!IMPORTANT]
> GitHub's archive setting is read-only protection, not immutable storage. A sufficiently privileged user can unarchive or delete a repository. Maintain independent off-platform backups for protection against compromised destination credentials, account-level failures and platform-wide incidents.

## Logging and Privacy

Repository names and safe diagnostics are shown automatically in GitHub Actions when the manager repository is confirmed private. The manager checks its current visibility through the GitHub API using the existing workflow token. No extra secret, setting or PAT permission is required.

| Execution Mode | Repository Names and Safe Diagnostics |
| --- | --- |
| GitHub Actions, private manager | Shown automatically in run logs |
| GitHub Actions, public or internal manager | Hidden |
| GitHub Actions, visibility cannot be verified | Hidden |
| Local Execution | Shown only with `--verbose` |

GitHub Actions summaries contain aggregate counts in every mode. Detailed run logs identify source and destination repositories and report safe error messages. PATs are masked in Actions and are not included in Git command arguments or ordinary log output.

> [!IMPORTANT]
> If you later make a private manager repository public, its existing Actions logs may become publicly accessible. Delete sensitive workflow runs and logs before changing visibility. See [GitHub's Repository Visibility Documentation](https://docs.github.com/en/repositories/managing-your-repositorys-settings-and-features/managing-repository-settings/setting-repository-visibility).

## Troubleshooting

| Result | What to check |
| --- | --- |
| Failed setup | JSON syntax, required secrets, unknown destination references or ambiguous own identity |
| Skipped inaccessible | Missing source PAT or unavailable private repository |
| Skipped owned organization discovery | Identity/membership permissions. Explicitly configure organizations if needed |
| Failed destination setup | Destination login, PAT owner, expiry and API access |
| Failed name collision | Check existing repository identities and fallback names; shorten the prefix/name, change a route or exclude the source if no safe name remains |
| History archived | A new recovery copy was verified. Check the archive and active backup before dismissing the alert. |
| Would archive history / empty source | Dry-run preview. No archive or active backup was changed. |
| Failed backup | [Token permissions](authentication.md#token-requirements-and-permissions), repository privacy/marker, Actions settings, SSO, rulesets or storage/Git LFS |
| No scheduled runs | Default branch, workflow enabled, public inactivity restriction |
| Topics limited | Source has more topics than fit alongside the reserved identity topics |

See [Logging and Privacy](#logging-and-privacy) for the diagnostic information available in each execution mode. For local diagnostics, use `--dry-run --verbose`. Local tests can be run with `python3 -m unittest discover -s tests -v`.

## Restore a Repository

Choose the active backup or the read-only archive containing the desired recovery point. Create an empty private repository under the desired restore owner. Disable Actions before restoration if source deployment workflows should not run. Authenticate with GitHub CLI or a secure Git credential helper, then:

```sh
git clone --bare https://github.com/my-backup-org/project.git
cd project.git
git remote add restore https://github.com/my-restore-owner/project.git
git lfs fetch --all origin
git lfs push --all restore
git push restore 'refs/heads/*:refs/heads/*' 'refs/tags/*:refs/tags/*'
```

Skip the LFS commands only if there are no LFS objects. Set the default branch in GitHub and restore any separately stored settings, secrets and environments.

To re-enable workflows after reviewing them, open **Repository settings → Actions → General**, subject to organization policy. Restore into a separate repository where possible: future backup runs disable Actions on managed mirrors again.

## Limitations

Git branches, tags and reachable commits are backed up. GitHub-generated PR refs, issues, PR discussions, releases/assets, wikis, repository settings, Actions secrets, packages and separate submodule repositories are not copied automatically.

LFS consumes storage and bandwidth. Enabling it after an unchanged mirror has been created does not automatically backfill objects. Backfill or rebuild the mirror before relying on that data.

A backup of the manager does not include its secrets. Keep those recoverable separately. GitHub-to-GitHub mirrors do not protect against every platform-wide or account-level failure.
