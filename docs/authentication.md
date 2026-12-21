# Authentication & PAT Setup

GitHub Backup Manager uses personal access tokens (PATs) to access private source repositories, discover owned organizations and write backups to GitHub. Source tokens are optional for public repositories. Destination tokens are required because every backup is private.

Fine-grained PATs limit repository access to a single resource owner (a personal account or organization). Classic PATs can cover multiple owners accessible to the issuing user, but grant broader permissions.

## 1. Create Your Personal Access Tokens

Sign in to GitHub as the user with the required repository access and open the appropriate token creation page:

- [Create a Fine-Grained PAT](https://github.com/settings/personal-access-tokens/new)
- [Create a Classic PAT](https://github.com/settings/tokens/new)

Choose a descriptive name and expiration date. For a fine-grained PAT, select the appropriate **Resource owner** and choose **All repositories** to include newly created repositories automatically. You can restrict a source token to selected repositories if you do not need automatic coverage of new repositories. Destination tokens should cover all repositories, including future mirrors.

### Token Requirements and Permissions

Use the table to choose the tokens and permissions you need. For fine-grained PATs, the permissions listed are under **Repository permissions**. For classic PATs, select the listed scopes. Rows with the same purpose, repository visibility and owner coverage are alternative token setups. Choose one, not both.

| Purpose | Repository Visibility | Owner Coverage | Recommended PAT | Permissions |
| --- | --- | --- | --- | --- |
| Source | Public only | Any explicitly configured owners | None | None |
| Source | Public only | Automatically discovered owned organizations | Classic | `read:org` |
| Source | Public and private | Personal account only | Fine-grained | Contents: Read-only |
| Source | Public and private | Single organization | Fine-grained | Contents: Read-only |
| Source | Public and private | Multiple owners (personal account and/or organizations) | Fine-grained\* | Contents: Read-only |
| Source | Public and private | Multiple owners (personal account and/or organizations) | Classic | `repo`<br>`read:org` for automatic organization discovery |
| Destination | Private | Single personal account or organization | Fine-grained | Administration: Read and write<br>Contents: Read and write<br>Workflows: Read and write |
| Destination | Private | Multiple owners (personal account and/or organizations) | Fine-grained\* | Administration: Read and write<br>Contents: Read and write<br>Workflows: Read and write |
| Destination | Private | Multiple owners (personal account and/or organizations) | Classic | `repo`<br>`workflow` |
| Source and Destination | Public and private | Same user's accessible owners, including owned-organization discovery | Classic | `repo`<br>`read:org`<br>`workflow` |

\* **Fine-grained vs. classic for multiple owners:** Fine-grained PATs require a separate token for each resource owner, not each repository. Alternatively, a single classic PAT can cover multiple owners if its issuing user has the necessary access and each organization permits it. A personal destination must belong to the issuing user.

- **Prefer fine-grained PATs** for least-privilege access. Metadata read permission is included automatically.
- **Use a classic PAT** for convenient private access across your account and owned organizations. The `repo` scope includes write capability, even though source tokens are used only for reads. Do not grant `delete_repo` or `admin:org` for normal backups.
- **Keep source and destination credentials separate** where possible. If you reuse a token, it must have all the required permissions.
- **Discovery is separate from repository access.** A fine-grained PAT can query the authenticated user's organization memberships without additional Members permissions, but its private repository access remains limited to its selected resource owner. Automatic discovery works with either token type. With fine-grained PATs, supply organization-specific tokens in `BACKUP_SOURCES` to enable private repository access without explicitly listing those organizations in `BACKUP_CONFIG`. A matching destination PAT may also support discovery for `own` without a source PAT, but does not grant private source access. For discovery with public-only source access, use a discovery credential without private repository access, or omit the source PAT and use the matching destination credential for discovery.

Click **Generate token** and copy the value immediately.

For organization access, ensure the issuing user has the required access and the organization permits the token type. If approval is required for a fine-grained PAT, an organization owner must approve it under **Organization settings → Personal access tokens → Pending requests**. For a classic PAT, complete **Configure SSO → Authorize** for each SAML SSO organization where required.

A personal destination PAT must belong to that user. An organization destination PAT must belong to a user allowed to create private repositories, administer settings and push commits. The same destination permissions allow the manager to create, verify and archive recovery copies, rename a verified active backup when its source name or configured prefix changes, synchronize repository descriptions and homepage URLs, and manage the reserved ownership topics. No additional PAT scope is required. The scheduled detection job uses the same credentials for read-only checks, so no additional token or secret is needed. See [Destination Preparation](operations.md#destination-preparation) for repository and organization policies.

## 2. Configure Your Environment Variables

Both token maps are JSON objects with owner names as keys and PAT strings as values. Use actual GitHub logins, not repository names or aliases, except for the reserved source key `own`.

### BACKUP_SOURCES (Optional)

Map each source owner that needs a PAT to its token. The reserved key `own` identifies the authenticated user of its source PAT.

#### Automatic Organization Discovery With Fine-Grained PATs

To back up your personal account and owned organizations using read-only credentials, create a fine-grained source PAT for your personal account and one for each organization, with **Contents: Read-only**.

Set `BACKUP_CONFIG` to:

```json
{
  "own": {}
}
```

Set `BACKUP_SOURCES` to:

```json
{
  "own": "PERSONAL_FINE_GRAINED_PAT",
  "example-org-a": "ORG_A_FINE_GRAINED_PAT",
  "example-org-b": "ORG_B_FINE_GRAINED_PAT"
}
```

The default `include_orgs: true` for `own` enables automatic discovery. You do not need to list the organizations separately in `BACKUP_CONFIG`.

For each discovered organization, the manager:

- Uses the organization-specific PAT from `BACKUP_SOURCES` if one is configured.
- Otherwise inherits the parent source PAT. A personal fine-grained PAT cannot access private repositories belonging to other owners, so those organizations are backed up with public-only access until an appropriate token is added.
- Inherits the parent configuration, including repository filters, naming and destination routing.

New eligible organizations are discovered automatically, but each needs its own fine-grained PAT for private repository access. New repositories within an authorized owner are included automatically when its token covers all repositories, subject to your filters.

#### Classic PAT Alternative

Keep the same `BACKUP_CONFIG` and use just `{"own": "CLASSIC_SOURCE_PAT"}` as `BACKUP_SOURCES`. With `repo` and `read:org`, the single token can cover the personal account and all eligible owned organizations to which it has access. An organization-specific token still takes precedence if supplied.

#### Explicit Sources and Public-Only Access

Organizations explicitly listed in `BACKUP_CONFIG` replace inherited settings and require their own token entry for private access. You can repeat an authorized classic PAT under multiple keys. Set `include_orgs: false` on `own` if you want to disable automatic organization discovery, for example when backing up only your personal account or a fixed set of explicitly listed owners.

Omit a source token for public-only access to an explicitly configured owner. If all sources are public and explicitly configured, omit `BACKUP_SOURCES` entirely or set it to `{}`. Destination tokens are never silently reused to read private sources.

### BACKUP_DESTINATIONS (Required)

```json
{
  "my-backup-org": "YOUR_DESTINATION_PAT"
}
```

Add one entry per destination owner. You can repeat an authorized classic PAT for multiple destinations or use separate fine-grained PATs. Use the same destination owner names in any `destinations` routing settings.

Configure `BACKUP_CONFIG` to select the source accounts, repositories and routing rules. See [Basic Configuration](../README.md#basic-configuration) for a complete example and the [Configuration Reference](../README.md#configuration) for all settings.

## 3. Store Your Configuration

Choose your execution method:

| Execution Method | Where to Store Configuration |
| --- | --- |
| GitHub Actions | In the manager repository, open **Settings → Secrets and variables → Actions → New repository secret**. Add each JSON value as a separate repository secret. See [Add Repository Secrets](operations.md#2-add-repository-secrets). |
| Local Execution | In a protected `.env` file in the manager directory. See [Local Execution](operations.md#local-execution) for the complete multiline example and loading instructions. |

Store `BACKUP_CONFIG`, `BACKUP_DESTINATIONS` and, when needed, `BACKUP_SOURCES`. Do not use ordinary public repository variables for credentials or private repository selections. Follow the selected execution guide to perform your first dry run and backup.

## 4. Credential Maintenance

Never commit PATs. Choose suitable expiration dates, rotate expired or revoked tokens in your secrets or local environment file, and revoke unused credentials. Protect the manager's default branch and review workflow changes. Keeping the same destination owner names preserves existing mirrors when you rotate credentials.

If private repositories are missing, check token scope, resource owner, expiry, organization approval and SSO. Start with a dry run after changing credentials.

References: [GitHub PAT Documentation](https://docs.github.com/en/authentication/keeping-your-account-and-data-secure/managing-your-personal-access-tokens) · [Fine-Grained REST Permissions](https://docs.github.com/en/rest/authentication/permissions-required-for-fine-grained-personal-access-tokens) · [Organization Membership API](https://docs.github.com/en/rest/orgs/members#list-organization-memberships-for-the-authenticated-user) · [Actions Permissions API](https://docs.github.com/en/rest/actions/permissions).
