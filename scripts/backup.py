#!/usr/bin/env python3
"""Private GitHub Repository Mirrors (Standard Library Only)."""
import argparse
import collections
import datetime
import hashlib
import hmac
import itertools
import json
import os
import re
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request

API = 'https://api.github.com'
NAME = re.compile(r'^[A-Za-z0-9_.-]+$')
MARKER = 'backup-manager:source-id='
SOURCE_TOPIC = 'backup-source-id-'
ARCHIVE_TOPIC = 'backup-archive-'
DEFAULT_ARCHIVE_SUFFIX = '--archive-<date>'
# GitHub enforces a 2 GiB limit for one push. Keep chunked bootstrap pushes
# comfortably below that limit and resume from an existing destination ref.
PUSH_CHUNK_THRESHOLD = 1_500 * 1024 * 1024
PUSH_BATCH_COMMITS = 500


class BackupError(Exception):
    pass


class APIError(BackupError):
    def __init__(self, status, limited=False):
        self.status, self.limited = status, limited
        super().__init__(f'GitHub API HTTP {status}' + (' (rate limit)' if limited else ''))


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


class GitHub:
    def __init__(self, token=''):
        self.token = token
        self.opener = urllib.request.build_opener(NoRedirect())

    def request(self, path, method='GET', data=None):
        headers = {'Accept': 'application/vnd.github+json', 'X-GitHub-Api-Version': '2022-11-28', 'User-Agent': 'github-backup-manager'}
        if self.token:
            headers['Authorization'] = 'Bearer ' + self.token
        if data is not None:
            headers['Content-Type'] = 'application/json'
        req = urllib.request.Request(API + path, headers=headers, method=method, data=json.dumps(data).encode() if data is not None else None)
        for attempt in range(3):
            try:
                with self.opener.open(req, timeout=60) as response:
                    raw = response.read()
                    return (json.loads(raw) if raw else None), response.headers
            except urllib.error.HTTPError as e:
                limited = e.code == 429 or (e.code == 403 and (e.headers.get('X-RateLimit-Remaining') == '0' or e.headers.get('Retry-After') is not None))
                if method == 'GET' and e.code in (500, 502, 503, 504) and attempt < 2:
                    time.sleep(2 ** attempt)
                    continue
                raise APIError(e.code, limited) from None
            except (urllib.error.URLError, TimeoutError, OSError):
                if method == 'GET' and attempt < 2:
                    time.sleep(2 ** attempt)
                    continue
                raise BackupError('GitHub API connection failed') from None

    def get(self, path):
        return self.request(path)[0]

    def pages(self, path, key=None):
        sep = '&' if '?' in path else '?'
        page = 1
        while True:
            result, headers = self.request(f'{path}{sep}per_page=100&page={page}')
            yield from result[key] if key else result
            if 'rel="next"' not in headers.get('Link', ''):
                return
            page += 1


def valid_name(name):
    if not isinstance(name, str) or not NAME.fullmatch(name) or name in ('.', '..'):
        raise BackupError('Invalid GitHub account or repository name')
    return name


def repo_list(value):
    if value is None:
        return []
    if not isinstance(value, list):
        raise BackupError('Repository filters must be arrays')
    for item in value:
        if not isinstance(item, str) or len(item.split('/')) > 2:
            raise BackupError('Expected repository or owner/repository')
        for part in item.split('/'):
            valid_name(part)
    return value


def boolean(obj, key, default):
    value = obj.get(key, default)
    if not isinstance(value, bool):
        raise BackupError(f'{key} must be true or false')
    return value


def parse_json_env(name, default=None):
    raw = os.environ.get(name, '')
    if not raw:
        if default is not None:
            return default
        raise BackupError(f'{name} is required')

    def unique(pairs):
        obj = {}
        for key, value in pairs:
            if key in obj:
                raise BackupError(f'Duplicate JSON key in {name}')
            obj[key] = value
        return obj

    try:
        return json.loads(raw, object_pairs_hook=unique)
    except (ValueError, TypeError):
        raise BackupError(f'{name} must contain valid JSON') from None


def configuration(raw, destinations):
    if not isinstance(raw, dict):
        raise BackupError('BACKUP_CONFIG must be an object of account settings')
    manager = os.environ.get('GITHUB_REPOSITORY', '')
    if len(manager.split('/')) != 2:
        raise BackupError('GITHUB_REPOSITORY must be owner/manager')
    for part in manager.split('/'):
        valid_name(part)
    accounts = {}
    for name, settings in raw.items():
        key = valid_name(name).lower()
        if key in accounts:
            raise BackupError('Duplicate case-insensitive account name')
        allowed = {'enabled', 'include_orgs', 'include_repos', 'exclude_repos', 'prune', 'lfs', 'destinations', 'prefix', 'protect_history', 'archive_suffix'}
        if not isinstance(settings, dict) or set(settings) - allowed:
            raise BackupError('Invalid account settings or unknown configuration key')
        routes = settings.get('destinations')
        if routes is None:
            routes = list(destinations)
        elif not isinstance(routes, list) or not routes:
            raise BackupError('destinations must be a nonempty array, or omitted for all destinations')
        routes = list(dict.fromkeys(valid_name(route).lower() for route in routes))
        if any(route not in destinations for route in routes):
            raise BackupError('Account references an unknown destination')
        prefix = settings.get('prefix', '')
        if not isinstance(prefix, str) or not re.fullmatch(r'[A-Za-z0-9_.-]*', prefix.replace('<source>', 'source')):
            raise BackupError('prefix must contain only GitHub repository name characters and optional <source> placeholders')
        suffix = settings.get('archive_suffix', DEFAULT_ARCHIVE_SUFFIX)
        if not isinstance(suffix, str) or not re.fullmatch(r'[A-Za-z0-9_.-]+', suffix.replace('<date>', '20261231')) or len(suffix.replace('<date>', '20261231')) > 90:
            raise BackupError('archive_suffix must be nonempty, use repository name characters and optional <date>, and fit within 90 characters')
        accounts[key] = {
            'archive_suffix': suffix,
            'protect_history': boolean(settings, 'protect_history', True),
            'destinations': routes,
            'prefix': prefix,
            'enabled': boolean(settings, 'enabled', True),
            'include_orgs': boolean(settings, 'include_orgs', key == 'own'),
            'include_repos': repo_list(settings.get('include_repos')),
            'exclude_repos': repo_list(settings.get('exclude_repos')),
            'prune': boolean(settings, 'prune', False),
            'lfs': boolean(settings, 'lfs', True),
        }
    return {'manager': manager, 'accounts': accounts}


def destination_config(raw):
    if not isinstance(raw, dict) or not raw:
        raise BackupError('BACKUP_DESTINATIONS must map one or more owner names to tokens')
    return tokens_config(raw)


def tokens_config(raw):
    if not isinstance(raw, dict):
        raise BackupError('BACKUP_SOURCES must be a JSON object')
    result = {}
    for key, token in raw.items():
        key = valid_name(key).lower()
        if key in result:
            raise BackupError('Duplicate case-insensitive token key')
        if not isinstance(token, str) or not token or any(c.isspace() for c in token):
            raise BackupError('Tokens must be nonempty strings without whitespace')
        result[key] = token
    return result


def unavailable(error):
    return isinstance(error, APIError) and not error.limited and error.status in (401, 403, 404)


class Reporter:
    def __init__(self, verbose=False):
        self.counts = collections.Counter()
        self.verbose = verbose and os.environ.get('GITHUB_ACTIONS') != 'true'

    def enable_hosted_details(self, manager):
        """Show details only when the current manager visibility is confirmed private."""
        if os.environ.get('GITHUB_ACTIONS') != 'true':
            return
        self.verbose = False
        token = os.environ.get('PUBLIC_API_TOKEN', '')
        if not token:
            return
        try:
            repo = GitHub(token).get(f'/repos/{manager}')
        except (BackupError, ValueError):
            return
        self.verbose = isinstance(repo, dict) and repo.get('private') is True and repo.get('visibility') == 'private'

    def record(self, status, name='', detail=''):
        self.counts[status] += 1
        if self.verbose:
            print(f'{status}: {name} {detail}', flush=True)

    def summary(self):
        print('Backup Results:', flush=True)
        for status, count in sorted(self.counts.items()):
            print(f'  {status}: {count}', flush=True)
        if os.environ.get('GITHUB_STEP_SUMMARY'):
            with open(os.environ['GITHUB_STEP_SUMMARY'], 'a', encoding='utf-8') as output:
                output.write('## Backup Results\n\n| Result | Count |\n|---|---:|\n')
                for status, count in sorted(self.counts.items()):
                    output.write(f'| {status} | {count} |\n')


class PublicGitHub(GitHub):
    def request(self, path, method='GET', data=None):
        if method != 'GET' or data is not None:
            raise BackupError('Public client is read-only')
        try:
            return super().request(path, method, data)
        except APIError as e:
            if self.token and unavailable(e):
                return GitHub().request(path)
            raise


def public_repos(owner, kind, client):
    path = f'/orgs/{owner}/repos?type=public' if kind == 'Organization' else f'/users/{owner}/repos?type=owner'
    return (r for r in client.pages(path) if not r['private'])


def discover_account(owner, names, token, report, kind=None):
    """Source credentials are optional. Public entries never need them."""
    client = GitHub(token)
    public = PublicGitHub(os.environ.get('PUBLIC_API_TOKEN', ''))
    if names is not None:
        for name in names:
            path = f'/repos/{owner}/{name}'
            if token:
                try:
                    r = client.get(path)
                    if r['owner']['login'].lower() == owner.lower():
                        yield r, token if r['private'] else ''
                    continue
                except APIError as e:
                    if not unavailable(e):
                        raise
            try:
                r = public.get(path)
                if not r['private'] and r['owner']['login'].lower() == owner.lower():
                    yield r, ''
                else:
                    report.record('skipped inaccessible', f'{owner}/{name}')
            except APIError as e:
                if not unavailable(e):
                    raise
                report.record('skipped inaccessible', f'{owner}/{name}')
        return
    try:
        kind = kind or public.get(f'/users/{owner}')['type']
    except APIError as e:
        if not unavailable(e):
            raise
        report.record('skipped inaccessible account', owner)
        return
    if kind not in ('User', 'Organization'):
        raise BackupError('Unsupported account type')
    found = {}
    if token:
        try:
            path = f'/orgs/{owner}/repos?type=all' if kind == 'Organization' else '/user/repos?affiliation=owner,collaborator,organization_member&visibility=all'
            for r in client.pages(path):
                if r['owner']['login'].lower() == owner.lower():
                    found[r['id']] = (r, token if r['private'] else '')
        except APIError as e:
            if not unavailable(e):
                raise
            report.record('skipped private discovery', owner)
    try:
        for r in public_repos(owner, kind, public):
            if r['owner']['login'].lower() == owner.lower():
                found[r['id']] = (r, '')
    except APIError as e:
        if not unavailable(e):
            raise
        report.record('skipped public discovery', owner)
    yield from found.values()


def matches_repo(items, owner, name):
    name = name.lower()
    full = f'{owner.lower()}/{name}'
    return any(item.lower() in (name, full) for item in items)


def discovery_names(settings, owner):
    if not settings['include_repos']:
        return None
    names = set()
    for item in settings['include_repos']:
        if '/' in item:
            prefix, name = item.split('/')
            if prefix.lower() != owner.lower():
                continue
        else:
            name = item
        if not matches_repo(settings['exclude_repos'], owner, name):
            names.add(name)
    return sorted(names)


def owned_identity(manager, destinations, tokens):
    """Resolve the personal account without granting private source access."""
    source = tokens.get('own', '')
    if source:
        return valid_name(GitHub(source).get('/user')['login']), source, source
    owner = manager.split('/')[0]
    public = PublicGitHub(os.environ.get('PUBLIC_API_TOKEN', ''))
    profile = public.get(f'/users/{owner}')
    identities = {}
    for token in dict.fromkeys(destinations.values()):
        try:
            login = valid_name(GitHub(token).get('/user')['login'])
            identities.setdefault(login.lower(), (login, token))
        except APIError as e:
            if not unavailable(e):
                raise
    if profile['type'] == 'User':
        return valid_name(profile['login']), '', identities.get(owner.lower(), ('', ''))[1]
    if len(identities) == 1:
        login, token = next(iter(identities.values()))
        return login, '', token
    raise BackupError('Own identity is ambiguous for an organization-hosted manager. Supply an own source token or configure the source username explicitly')

def discover(cfg, tokens, destinations, report):
    explicit = {}
    accounts = cfg['accounts']
    own = accounts.get('own')
    if own and own['enabled']:
        login, source, identity_token = owned_identity(cfg['manager'], destinations, tokens)
        explicit[login.lower()] = (login, source, identity_token, 'User', own)
    for owner, settings in accounts.items():
        if owner == 'own':
            continue
        if owner in explicit:
            raise BackupError('Own identity is also configured under its login. Use one entry')
        token = tokens.get(owner, '')
        explicit[owner] = (owner, token, token, None, settings)

    # An inherited org gets the parent source credential, never the destination
    # credential. Explicit org settings replace inherited settings and credentials.
    inherited = {}
    for key, (owner, token, identity_token, kind, settings) in explicit.items():
        if not settings['enabled'] or not settings['include_orgs']:
            continue
        if not identity_token:
            report.record('skipped owned organization discovery', owner)
            continue
        try:
            if kind != 'User':
                identity = GitHub(identity_token).get('/user')['login']
                if identity.lower() != key:
                    report.record('skipped owned organization discovery', owner)
                    continue
            for membership in GitHub(identity_token).pages('/user/memberships/orgs?state=active'):
                if membership['state'] != 'active' or membership['role'] != 'admin':
                    continue
                org = valid_name(membership['organization']['login'])
                org_key = org.lower()
                if org_key in destinations or org_key in explicit:
                    continue
                entry = (org, tokens.get(org_key, token), '', 'Organization', settings)
                if org_key in inherited and inherited[org_key] != entry:
                    inherited[org_key] = None
                    report.record('failed ambiguous organization configuration', org)
                else:
                    inherited[org_key] = entry
        except BackupError as e:
            if unavailable(e):
                report.record('skipped owned organization discovery', owner)
            else:
                report.record('failed discovery', owner, str(e))

    requested = {key: entry for key, entry in inherited.items() if entry is not None}
    requested.update({key: entry for key, entry in explicit.items() if entry[4]['enabled']})
    result = {}
    for owner, token, _, kind, settings in requested.values():
        names = discovery_names(settings, owner)
        if names == []:
            continue
        try:
            for r, credential in discover_account(owner, names, token, report, kind):
                if managed_repo(r):
                    continue
                if r['private'] and not token:
                    continue
                if matches_repo(settings['exclude_repos'], owner, r['name']):
                    continue
                result[r['id']] = (r, credential, settings)
        except BackupError as e:
            report.record('failed discovery', owner, str(e))
    return list(result.values())


def destination_type(client, owner):
    profile = client.get(f'/users/{owner}')
    kind = profile.get('type')
    if kind == 'User':
        if client.get('/user')['login'].lower() != owner.lower():
            raise BackupError('Personal destination PAT must belong to that account')
    elif kind != 'Organization':
        raise BackupError('Destination must be a GitHub user or organization')
    return kind


def backup_name(repo, settings):
    name = valid_name(repo['name'])
    prefix = settings['prefix']
    if '<source>' in prefix:
        prefix = prefix.replace('<source>', valid_name(repo['owner']['login']))
    name = valid_name(prefix + name)
    if len(name) > 100:
        raise BackupError('Destination repository name exceeds GitHub length limit')
    return name


def automatic_name(repo, base, include_id=False):
    suffix = f"--{repo['id']}" if include_id else ''
    prefix = valid_name(repo['owner']['login']) + '--'
    if len(prefix) + len(base) + len(suffix) > 100:
        raise BackupError('Automatic collision name exceeds GitHub repository length limit')
    return valid_name(prefix + base + suffix)


def repo_topics(repo):
    topics = repo.get('topics', [])
    if not isinstance(topics, list) or any(not isinstance(topic, str) for topic in topics):
        raise BackupError('Invalid repository topics response')
    return set(topics)


def reserved_topic(topic):
    return topic.startswith((SOURCE_TOPIC, ARCHIVE_TOPIC))


def managed_repo(repo):
    return (repo.get('description') or '').startswith(MARKER) or any(
        reserved_topic(topic) for topic in repo_topics(repo))


def marker_identity(marker):
    match = re.fullmatch(r'backup-manager:source-id=([0-9]+)(?::archive=([a-f0-9]{64}))?', marker)
    if not match:
        raise BackupError('Invalid legacy backup marker')
    return match.group(1), match.group(2)[:32] if match.group(2) else None


def backup_identity(repo):
    """Recognize legacy markers and reserved topics, rejecting conflicts."""
    legacy = repo.get('description') or ''
    old = marker_identity(legacy) if legacy.startswith(MARKER) else None
    topics = repo_topics(repo)
    sources = {topic[len(SOURCE_TOPIC):] for topic in topics if topic.startswith(SOURCE_TOPIC)}
    archives = {topic[len(ARCHIVE_TOPIC):] for topic in topics if topic.startswith(ARCHIVE_TOPIC)}
    if not sources and not archives:
        return old
    if len(sources) != 1 or len(archives) > 1:
        raise BackupError('Conflicting backup identity topics')
    source = next(iter(sources))
    archive = next(iter(archives), None)
    if not re.fullmatch(r'[0-9]+', source) or (archive and not re.fullmatch(r'[a-f0-9]{32}', archive)):
        raise BackupError('Invalid backup identity topics')
    identity = (source, archive)
    if old and old != identity:
        raise BackupError('Conflicting legacy and topic backup markers')
    return identity


def identity_topics(identity):
    source, archive = identity
    return {SOURCE_TOPIC + source} | ({ARCHIVE_TOPIC + archive} if archive else set())


def metadata_fields(source, identity):
    # A legacy description is an internal marker, never user metadata.
    fields = {}
    if 'description' in source:
        description = source.get('description') or ''
        fields['description'] = '' if description.startswith(MARKER) else description
    if 'homepage' in source:
        fields['homepage'] = source.get('homepage') or ''
    required = identity_topics(identity)
    if 'topics' in source:
        originals = sorted(topic for topic in repo_topics(source) if not reserved_topic(topic))
        return fields, required | set(originals[:20-len(required)]), max(0, len(originals) - (20-len(required)))
    return fields, required, 0


def metadata_changed(dest, source, identity):
    fields, topics, _ = metadata_fields(source, identity)
    if 'topics' not in source:
        topics |= {topic for topic in repo_topics(dest) if not reserved_topic(topic)}
        topics = identity_topics(identity) | set(sorted(topics - identity_topics(identity))[:20-len(identity_topics(identity))])
    return repo_topics(dest) != topics or any((dest.get(key) or '') != value for key, value in fields.items())


def assert_managed_identity(repo, owner, name, identity, expected_id):
    if (repo.get('full_name', '').lower() != f'{owner}/{name}'.lower()
            or repo.get('id') != expected_id or repo.get('private') is not True
            or repo.get('visibility') != 'private' or repo.get('archived') or repo.get('disabled')
            or backup_identity(repo) != identity):
        raise BackupError('Backup identity, privacy or writable state changed')


def sync_metadata(client, owner, name, dest, source, identity):
    """Write and verify ownership topics before replacing a legacy description."""
    path = f'/repos/{owner}/{name}'
    current = client.get(path)
    expected_id = dest['id']
    assert_managed_identity(current, owner, name, identity, expected_id)
    fields, topics, omitted = metadata_fields(source, identity)
    if 'topics' not in source:
        required = identity_topics(identity)
        topics = required | set(sorted(repo_topics(current) - required)[:20-len(required)])
    if repo_topics(current) != topics:
        client.request(path + '/topics', 'PUT', {'names': sorted(topics)})
        current = client.get(path)
        assert_managed_identity(current, owner, name, identity, expected_id)
        if repo_topics(current) != topics:
            raise BackupError('Cannot verify updated backup topics')
    # Never remove the legacy marker before the replacement is visible.
    if not identity_topics(identity).issubset(repo_topics(current)):
        raise BackupError('Cannot verify ownership topics before metadata update')
    changes = {key: value for key, value in fields.items() if (current.get(key) or '') != value}
    if changes:
        client.request(path, 'PATCH', changes)
        current = client.get(path)
        assert_managed_identity(current, owner, name, identity, expected_id)
        if repo_topics(current) != topics or any((current.get(key) or '') != value for key, value in fields.items()):
            raise BackupError('Cannot verify updated backup metadata')
    return omitted


def validate_destination(dest, owner, name, repo):
    if dest.get('full_name', '').lower() != f'{owner}/{name}'.lower():
        raise BackupError('Destination repository owner or name mismatch')
    if dest.get('private') is not True or dest.get('visibility') != 'private':
        raise BackupError('Destination exists but is not private. Refusing to write')
    if backup_identity(dest) != (str(repo['id']), None):
        raise BackupError('Destination exists but has a different or missing source marker. Refusing to write')
    if dest.get('archived') or dest.get('disabled'):
        raise BackupError('Destination repository is archived or disabled')
    if dest.get('id') == repo['id']:
        raise BackupError('Source and destination are identical')
    return dest


def destination_repo(client, owner, kind, name, repo, dry_run=False, rename_from=None):
    if rename_from and rename_from.lower() != name.lower():
        old_path = f'/repos/{owner}/{rename_from}'
        try:
            old = client.get(old_path)
        except APIError as e:
            if e.status in (301, 307, 308, 404):
                raise BackupError('Existing backup to rename was not found') from None
            raise
        validate_destination(old, owner, rename_from, repo)
        if dry_run:
            return old
        path = f'/repos/{owner}/{name}'
        try:
            occupied = client.get(path)
        except APIError as e:
            if e.status not in (301, 307, 308, 404):
                raise
        else:
            if occupied.get('id') != old.get('id'):
                raise BackupError('Rename target is occupied by another repository')
        client.request(old_path, 'PATCH', {'name': name})
        return validate_destination(client.get(path), owner, name, repo)

    path = f'/repos/{owner}/{name}'
    marker = MARKER + str(repo['id'])
    try:
        dest = client.get(path)
    except APIError as e:
        if e.status not in (301, 307, 308, 404):
            raise
        if dry_run:
            return None
        endpoint = f'/orgs/{owner}/repos' if kind == 'Organization' else '/user/repos'
        dest = client.request(endpoint, 'POST', {'name': name, 'private': True, 'description': marker, 'auto_init': False, 'has_issues': False, 'has_projects': False, 'has_wiki': False})[0]
    return validate_destination(dest, owner, name, repo)


def verify_policy(client, owner, name, dry_run=False):
    """Check effective per-repository policy. Disable only a verified backup."""
    path = f'/repos/{owner}/{name}/actions/permissions'
    policy = client.get(path)
    if policy.get('enabled') is False:
        return
    if dry_run:
        return
    client.request(path, 'PUT', {'enabled': False})
    if client.get(path).get('enabled') is not False:
        raise BackupError('Cannot verify that destination Actions are disabled')

# Credential helper returns credentials only to HTTPS github.com.
# Secrets stay out of URLs, Git arguments, remotes and ordinary logs.
HELPER = r'''!f() { protocol=; host=; while IFS= read -r line && [ -n "$line" ]; do case "$line" in protocol=https) protocol=https;; host=github.com) host=github.com;; esac; done; if [ "$1" = get ] && [ "$protocol" = https ] && [ "$host" = github.com ] && [ -n "$BACKUP_GIT_TOKEN" ]; then printf 'username=x-access-token\npassword=%s\n' "$BACKUP_GIT_TOKEN"; fi; }; f'''


def git(cwd, *args, token='', lfs_url=None, allowed_exit_codes=(0,)):
    env = {k: os.environ[k] for k in ('PATH', 'HOME', 'TMPDIR', 'LANG', 'LC_ALL', 'SystemRoot') if k in os.environ}
    env.update({'GIT_TERMINAL_PROMPT': '0', 'GIT_CONFIG_NOSYSTEM': '1', 'GIT_CONFIG_GLOBAL': os.devnull, 'GIT_LFS_SKIP_SMUDGE': '1', 'GIT_ASKPASS': '/bin/false', 'BACKUP_GIT_TOKEN': token})
    command = ['git', '-c', 'credential.helper=', '-c', 'credential.helper=' + HELPER, '-c', 'core.hooksPath=/dev/null', '-c', 'http.followRedirects=false', '-c', 'protocol.ext.allow=never', '-c', 'lfs.basictransfersonly=true']
    if lfs_url:
        command += ['-c', 'lfs.url=' + lfs_url, '-c', 'lfs.pushurl=' + lfs_url]
    try:
        result = subprocess.run(command + list(args), cwd=cwd, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=7200, check=False)
    except (OSError, subprocess.TimeoutExpired):
        raise BackupError(f'Git {args[0]} unavailable or timed out') from None
    if result.returncode not in allowed_exit_codes:
        raise BackupError(f'Git {args[0]} failed (exit {result.returncode})')
    return result.stdout.decode('utf-8', errors='replace')


def ref_map(output):
    result = {}
    for line in output.splitlines():
        sha, ref = line.split(None, 1)
        if ref.startswith(('refs/heads/', 'refs/tags/')):
            result[ref] = sha
    return result


def synchronized(source, target, prune):
    return source == target if prune else all(target.get(ref) == sha for ref, sha in source.items())


def repo_url(owner, name):
    return f'https://github.com/{valid_name(owner)}/{valid_name(name)}.git'


def remote_refs(url, token):
    return ref_map(git(None, 'ls-remote', '--refs', url, token=token))


def fetch_snapshot(cwd, remote, token, namespace='refs'):
    git(cwd, 'fetch', '--no-tags', remote,
        f'+refs/heads/*:{namespace}/heads/*',
        f'+refs/tags/*:{namespace}/tags/*', token=token)
    result = {}
    for line in git(cwd, 'for-each-ref', '--format=%(objectname) %(refname)', namespace + '/heads/', namespace + '/tags/').splitlines():
        sha, ref = line.split(None, 1)
        result['refs' + ref[len(namespace):]] = sha
    return result


def is_ancestor(cwd, old, new):
    # Exit 1 means no common ancestor. Other failures must block the update.
    return old in git(cwd, 'merge-base', '--all', old, new, allowed_exit_codes=(0, 1)).splitlines()


def history_changes(cwd, source, target, prune):
    """Identify ref changes that would remove an existing recovery point."""
    changes = set()
    for ref, old in target.items():
        new = source.get(ref)
        if new is None:
            if prune:
                changes.add('ref deletion')
        elif old != new:
            if ref.startswith('refs/tags/'):
                changes.add('tag rewrite')
            elif not is_ancestor(cwd, old, new):
                changes.add('branch history rewrite')
    return sorted(changes)


def push_refs(cwd, updates, expected, token):
    """Push only planned changes, atomically and with explicit per-ref leases."""
    if not updates:
        return
    leases = [f'--force-with-lease={ref}:{expected.get(ref, "")}' for ref in updates]
    specs = [f'{sha or ""}:{ref}' for ref, sha in updates.items()]
    git(cwd, 'push', '--atomic', *leases, 'backup', *specs, token=token)


def push_chunked(cwd, source, target, token):
    """Bootstrap large repositories using first-parent checkpoints and leases."""
    for ref, tip in source.items():
        old = target.get(ref)
        if old == tip:
            continue
        if ref.startswith('refs/heads/'):
            commits = git(cwd, 'rev-list', '--first-parent', '--reverse', ref).splitlines()
            if old in commits:
                start = commits.index(old) + 1
            elif old:
                # The existing tip is not on the first-parent chain. Avoid
                # intermediate non-fast-forward writes. Try the final tip only.
                start = len(commits)
            else:
                start = 0
            checkpoints = commits[start + PUSH_BATCH_COMMITS - 1::PUSH_BATCH_COMMITS]
            if not checkpoints or checkpoints[-1] != tip:
                checkpoints.append(tip)
            for commit in checkpoints:
                push_refs(cwd, {ref: commit}, {ref: old} if old else {}, token)
                old = commit
        else:
            push_refs(cwd, {ref: tip}, {ref: old} if old else {}, token)


def mirror_git(source_url, destination_url, source_token, destination_token, prune=False, lfs=True,
               before_update=None, dry_run=False, before_prune=None, expected_source=None,
               archive_copy=False, force_lfs=False):
    """Compare a fetched snapshot, protect destructive writes, then synchronize."""
    source = remote_refs(source_url, source_token)
    target = remote_refs(destination_url, destination_token)
    if expected_source is not None and source != expected_source:
        raise BackupError('Source refs changed before copying the verified snapshot')
    if not source:
        if target and before_update is not None:
            if dry_run:
                return 'would archive empty source'
            before_update(target, ['empty source'])
        # GitHub cannot normally delete its current default branch. Never
        # empty a populated backup, even when pruning is enabled.
        return 'preserved empty source' if target else 'empty source'
    if synchronized(source, target, prune) and not force_lfs:
        return 'unchanged'
    with tempfile.TemporaryDirectory(prefix='github-backup-') as tmp:
        git(tmp, 'init', '--bare')
        git(tmp, 'remote', 'add', 'origin', source_url)
        git(tmp, 'remote', 'add', 'backup', destination_url)
        fetched = fetch_snapshot(tmp, 'origin', source_token)
        if fetched != source:
            raise BackupError('Source refs changed during fetch. Retry on the next run')
        changes = []
        if target and (before_update is not None or archive_copy):
            previous = fetch_snapshot(tmp, 'backup', destination_token, 'refs/backup-manager/previous')
            if previous != target:
                raise BackupError('Destination refs changed during comparison')
            changes = history_changes(tmp, fetched, target, prune or archive_copy)
            if archive_copy and changes:
                raise BackupError('Incomplete archive contains unexpected or divergent refs')
            if changes and before_update is not None:
                if dry_run:
                    return 'would archive history'
                before_update(target, changes)
            # LFS --all walks refs. Do not ask the incoming source for objects
            # that exist only in the previous destination history.
            for ref in previous:
                git(tmp, 'update-ref', '-d', 'refs/backup-manager/previous' + ref[4:])
        if dry_run:
            return 'would synchronize'
        if lfs and (force_lfs or any(target.get(ref) != sha for ref, sha in fetched.items())):
            git(tmp, 'lfs', 'fetch', '--all', 'origin', token=source_token, lfs_url=source_url + '/info/lfs')
            git(tmp, 'lfs', 'push', '--all', 'backup', token=destination_token, lfs_url=destination_url + '/info/lfs')
        if remote_refs(destination_url, destination_token) != target:
            raise BackupError('Destination refs changed before synchronization')
        packed = 0
        for line in git(tmp, 'count-objects', '-v').splitlines():
            key, _, value = line.partition(': ')
            if key == 'size-pack':
                packed = int(value) * 1024
                break
        updates = {ref: sha for ref, sha in fetched.items() if target.get(ref) != sha}
        deletions = {ref: None for ref in target if ref not in fetched} if prune else {}
        if packed > PUSH_CHUNK_THRESHOLD and updates and not changes:
            push_chunked(tmp, fetched, target, destination_token)
        else:
            # Destructive changes must not use a sequence of intermediate
            # branch rewrites. The archive is verified before an atomic push.
            push_refs(tmp, updates, target, destination_token)
        if deletions:
            if before_prune:
                before_prune()
            push_refs(tmp, deletions, target, destination_token)
        verified = remote_refs(destination_url, destination_token)
        if not synchronized(fetched, verified, prune):
            raise BackupError('Remote branch/tag verification failed')
    return 'synchronized'


def verify_archive_lfs(url, token, expected):
    """Independently fetch every referenced LFS object from the archive."""
    with tempfile.TemporaryDirectory(prefix='github-backup-verify-') as tmp:
        git(tmp, 'init', '--bare')
        git(tmp, 'remote', 'add', 'origin', url)
        if fetch_snapshot(tmp, 'origin', token) != expected:
            raise BackupError('Archive refs changed during LFS verification')
        git(tmp, 'lfs', 'fetch', '--all', 'origin', token=token, lfs_url=url + '/info/lfs')


def archive_marker(dest, target, lfs):
    snapshot = json.dumps([dest['id'], dest.get('default_branch'), sorted(target.items()), lfs], separators=(',', ':'))
    identity = backup_identity(dest)
    if not identity or identity[1]:
        raise BackupError('Invalid active backup identity')
    return MARKER + identity[0] + ':archive=' + hashlib.sha256(snapshot.encode()).hexdigest()


def archive_name(name, suffix, index=1):
    tail = suffix.replace('<date>', datetime.datetime.now(datetime.timezone.utc).strftime('%Y%m%d'))
    if index > 1:
        tail += f'-{index}'
    if len(tail) >= 100:
        raise BackupError('Archive suffix exceeds repository name limit')
    return valid_name(name[:100-len(tail)] + tail)


def verify_archive_identity(archive, owner, name, marker, active_id):
    if (archive.get('full_name', '').lower() != f'{owner}/{name}'.lower()
            or archive.get('private') is not True or archive.get('visibility') != 'private'
            or backup_identity(archive) != marker_identity(marker) or archive.get('disabled')
            or archive.get('id') == active_id or not archive.get('id')):
        raise BackupError('Archive identity or privacy verification failed')


def preserve_history(client, owner, kind, name, dest, target, token, settings, reserved):
    """Copy the exact active backup to an independently named, read-only archive."""
    marker = archive_marker(dest, target, settings['lfs'])
    active_url = repo_url(owner, name)
    active_path = f'/repos/{owner}/{name}'
    if remote_refs(active_url, token) != target:
        raise BackupError('Active backup changed before archiving')
    current = client.get(active_path)
    if (current.get('id') != dest['id'] or backup_identity(current) != backup_identity(dest)
            or current.get('default_branch') != dest.get('default_branch')
            or current.get('full_name', '').lower() != f'{owner}/{name}'.lower()
            or current.get('private') is not True or current.get('visibility') != 'private'
            or current.get('archived') or current.get('disabled')):
        raise BackupError('Active backup identity or default branch changed before archiving')

    # Locate matching completed or unfinished archives across dates. No external
    # state is required and an interrupted copy can be safely resumed.
    listing = f'/orgs/{owner}/repos?type=all' if kind == 'Organization' else '/user/repos?affiliation=owner&visibility=all'
    existing = {r['name'].lower(): r for r in client.pages(listing)
                if r.get('owner', {}).get('login', '').lower() == owner.lower()}
    def matching_archive(repo):
        try:
            return backup_identity(repo) == marker_identity(marker)
        except BackupError:
            return False

    matches = sorted((r for r in existing.values() if matching_archive(r)),
                     key=lambda r: (not r.get('archived', False), r['name'].lower()))
    archive = None
    if matches:
        archive = matches[0]
        candidate = valid_name(archive['name'])
        if candidate.lower() in reserved:
            raise BackupError('Existing archive collides with an active backup route')
        archive = client.get(f'/repos/{owner}/{candidate}')
    else:
        for index in range(1, 10001):
            candidate = archive_name(name, settings['archive_suffix'], index)
            if candidate.lower() in reserved or candidate.lower() in existing:
                continue
            try:
                client.get(f'/repos/{owner}/{candidate}')
            except APIError as e:
                if e.status != 404:
                    if e.status in (301, 307, 308):
                        continue
                    raise
                endpoint = f'/orgs/{owner}/repos' if kind == 'Organization' else '/user/repos'
                archive = client.request(endpoint, 'POST', {
                    'name': candidate, 'private': True, 'description': marker,
                    'auto_init': False, 'has_issues': False, 'has_projects': False, 'has_wiki': False
                })[0]
                break
        if archive is None:
            raise BackupError('No available archive repository name')

    verify_archive_identity(archive, owner, candidate, marker, dest['id'])
    archive_path = f'/repos/{owner}/{candidate}'
    archive_url = repo_url(owner, candidate)
    completed = archive.get('archived') is True
    if not completed:
        verify_policy(client, owner, candidate)
        mirror_git(active_url, archive_url, token, token, lfs=settings['lfs'],
                   expected_source=target, archive_copy=True, force_lfs=settings['lfs'])
        if remote_refs(archive_url, token) != target:
            raise BackupError('Archive refs do not exactly match the previous backup')
        default = dest.get('default_branch')
        if default and f'refs/heads/{default}' in target:
            if client.get(archive_path).get('default_branch') != default:
                client.request(archive_path, 'PATCH', {'default_branch': default})
            if client.get(archive_path).get('default_branch') != default:
                raise BackupError('Archive default branch verification failed')
        if settings['lfs']:
            verify_archive_lfs(archive_url, token, target)
        # Existing active metadata is copied before the archive is sealed.
        sync_metadata(client, owner, candidate, archive, current, marker_identity(marker))
        client.request(archive_path, 'PATCH', {'archived': True})
    verified = client.get(archive_path)
    verify_archive_identity(verified, owner, candidate, marker, dest['id'])
    if verified.get('archived') is not True or client.get(archive_path + '/actions/permissions').get('enabled') is not False:
        raise BackupError('Archive read-only or Actions policy verification failed')
    if dest.get('default_branch') and f"refs/heads/{dest['default_branch']}" in target and verified.get('default_branch') != dest['default_branch']:
        raise BackupError('Archive default branch verification failed')
    if remote_refs(archive_url, token) != target:
        raise BackupError('Archive refs do not exactly match the previous backup')
    if completed and settings['lfs']:
        verify_archive_lfs(archive_url, token, target)
    return f'{owner}/{candidate}', not completed


def destination_inventory(client, owner, kind):
    listing = f'/orgs/{owner}/repos?type=all' if kind == 'Organization' else '/user/repos?affiliation=owner&visibility=all'
    return [repo for repo in client.pages(listing)
            if repo.get('owner', {}).get('login', '').lower() == owner.lower()]


def resolve_destination_jobs(owner, jobs, inventory, report):
    """Resolve same-name routes using verified identity and deterministic names."""
    by_name = {repo['name'].lower(): repo for repo in inventory if repo.get('name')}
    by_source = {}
    for dest in inventory:
        try:
            identity = backup_identity(dest)
        except BackupError:
            continue
        if identity and identity[1] is None:
            previous = by_source.get(identity[0])
            if previous and previous.get('id') != dest.get('id'):
                raise BackupError(f'Multiple active backups found for source ID {identity[0]}')
            by_source[identity[0]] = dest

    for job in jobs:
        existing = by_source.get(str(job[2]['id']))
        if existing and (existing.get('archived') or existing.get('disabled')):
            route = f"{job[2]['full_name']} -> {owner}/{job[1]}"
            report.record('failed name collision', route, 'Existing source-ID backup is archived or disabled')

    resolved = []
    renames = {}
    used_names = set()
    primary_names = {job[1].lower() for job in jobs}
    for base_key, group_iter in itertools.groupby(
            sorted(jobs, key=lambda job: (job[1].lower(), job[2]['full_name'].lower(), str(job[2]['id']))),
            key=lambda job: job[1].lower()):
        group = list(group_iter)
        base = group[0][1]
        group = [job for job in group if not (by_source.get(str(job[2]['id']))
                                              and (by_source[str(job[2]['id'])].get('archived')
                                                   or by_source[str(job[2]['id'])].get('disabled')))]
        if not group:
            continue
        existing_base = by_name.get(base_key)
        matching_base = [job for job in group
                         if by_source.get(str(job[2]['id'])) is existing_base]
        existing_jobs = [job for job in group if str(job[2]['id']) in by_source]
        if matching_base and base.lower() not in used_names:
            winner = matching_base[0]
        elif existing_base is None and base.lower() not in used_names:
            winner = sorted(existing_jobs or group,
                            key=lambda job: (job[2]['full_name'].lower(), str(job[2]['id'])))[0]
        else:
            winner = None

        if winner:
            used_names.add(base.lower())

        for job in group:
            source_id = str(job[2]['id'])
            if job is winner:
                final = base
            else:
                try:
                    candidates = [automatic_name(job[2], base), automatic_name(job[2], base, True)]
                except BackupError as e:
                    route = f"{job[2]['full_name']} -> {owner}/{base}"
                    report.record('failed name collision', route, str(e))
                    continue
                final = None
                for candidate in candidates:
                    occupant = by_name.get(candidate.lower())
                    if candidate.lower() in used_names or candidate.lower() in primary_names:
                        continue
                    if occupant is None or occupant.get('id') == by_source.get(source_id, {}).get('id'):
                        final = candidate
                        break
                if final is None:
                    route = f"{job[2]['full_name']} -> {owner}/{base}"
                    report.record('failed name collision', route, 'Automatic collision name is occupied')
                    continue
                used_names.add(final.lower())
            existing = by_source.get(source_id)
            if existing and existing.get('name', '').lower() != final.lower():
                renames[(owner.lower(), job[2]['id'])] = existing['name']
            resolved.append((owner, final, job[2], job[3], job[4]))
    return resolved, renames


def plan_jobs(cfg, tokens, destinations, report):
    sources = discover(cfg, tokens, destinations, report)
    jobs = []
    for repo, token, settings in sources:
        try:
            name = backup_name(repo, settings)
        except BackupError as e:
            report.record('failed name', repo['full_name'], str(e))
            continue
        for owner in settings['destinations']:
            full = f'{owner}/{name}'
            if full.lower() in (repo['full_name'].lower(), cfg['manager'].lower()):
                report.record('skipped identical or manager destination', f"{repo['full_name']} -> {full}")
                continue
            jobs.append((owner, name, repo, token, settings))

    clients = {}
    inventories = {}
    for owner in sorted({job[0] for job in jobs}):
        try:
            client = GitHub(destinations[owner])
            kind = destination_type(client, owner)
            clients[owner] = (client, kind)
            inventories[owner] = destination_inventory(client, owner, kind)
        except BackupError as e:
            report.record('failed destination setup', owner, str(e))

    ready = []
    renames = {}
    for owner in sorted({job[0] for job in jobs}):
        owner_jobs = [job for job in jobs if job[0] == owner]
        if owner not in clients:
            for _, name, repo, *_ in owner_jobs:
                report.record('skipped unavailable destination', f"{repo['full_name']} -> {owner}/{name}")
            continue
        resolved, owner_renames = resolve_destination_jobs(owner, owner_jobs, inventories[owner], report)
        ready.extend(resolved)
        renames.update(owner_renames)

    reserved = collections.defaultdict(set)
    for owner, name, *_ in ready:
        reserved[owner.lower()].add(name.lower())
    manager_owner, manager_name = cfg['manager'].lower().split('/')
    reserved[manager_owner].add(manager_name)
    return ready, clients, reserved, renames


def selection_key(cfg, destinations):
    # Derive a run-scoped key from existing high-entropy credentials. Never
    # transfer names, source refs, configuration, tokens or raw repository IDs.
    material = json.dumps(destinations, sort_keys=True, separators=(',', ':')).encode()
    context = json.dumps([cfg, os.environ.get('GITHUB_RUN_ID', ''),
                          os.environ.get('GITHUB_RUN_ATTEMPT', '')],
                         sort_keys=True, separators=(',', ':')).encode()
    return hmac.digest(material, b'backup-manager-selection-v1:' + context, 'sha256')


def route_id(key, job):
    owner, name, repo, _, settings = job
    data = json.dumps([owner, name, repo['id'], repo['full_name'], settings],
                      sort_keys=True, separators=(',', ':')).encode()
    return hmac.new(key, b'route:' + data, hashlib.sha256).hexdigest()


def route_set_id(key, jobs):
    # A compact fingerprint detects changed discovery results without handing
    # every route identifier to the next job.
    ids = sorted(route_id(key, job) for job in jobs)
    return hmac.new(key, b'route-set:' + ''.join(ids).encode(), hashlib.sha256).hexdigest()


def encode_selection(cfg, destinations, jobs, changed):
    if not changed:
        return 'none'
    key = selection_key(cfg, destinations)
    payload = json.dumps([route_set_id(key, jobs), sorted(route_id(key, job) for job in changed)], separators=(',', ':'))
    signature = hmac.new(key, b'plan:' + payload.encode(), hashlib.sha256).hexdigest()
    result = signature + ':' + payload
    # Leave headroom for runner output limits and the OS environment limit.
    return result if len(result) <= 60000 else 'all'


def select_jobs(cfg, destinations, jobs, selection):
    """Reuse the detected routes, falling back to all on any mismatch."""
    if not selection or selection in ('all', 'none'):
        return jobs
    key = selection_key(cfg, destinations)
    try:
        signature, payload = selection.split(':', 1)
        expected = hmac.new(key, b'plan:' + payload.encode(), hashlib.sha256).hexdigest()
        if not hmac.compare_digest(signature, expected):
            return jobs
        fingerprint, chosen = json.loads(payload)
        current = {route_id(key, job) for job in jobs}
        if fingerprint != route_set_id(key, jobs) or not isinstance(chosen, list) or not chosen or not set(chosen).issubset(current):
            return jobs
        selected = set(chosen)
        return [job for job in jobs if route_id(key, job) in selected]
    except (ValueError, TypeError):
        return jobs


def detect(cfg, tokens, destinations, report):
    """Read-only detection: check metadata, policy, and refs without fetching."""
    jobs, clients, _, renames = plan_jobs(cfg, tokens, destinations, report)
    changed = []
    source_refs = {}
    for job in jobs:
        owner, name, repo, token, settings = job
        route = f"{repo['full_name']} -> {owner}/{name}"
        client, kind = clients[owner]
        try:
            rename_from = renames.get((owner.lower(), repo['id']))
            dest = destination_repo(client, owner, kind, name, repo, dry_run=True, rename_from=rename_from)
            if dest is None:
                changed.append(job)
                report.record('backup needed', route, 'Destination missing')
                continue
            if rename_from:
                changed.append(job)
                report.record('backup needed', route, 'Backup repository rename required')
                continue
            policy = client.get(f'/repos/{owner}/{name}/actions/permissions')
            if policy.get('enabled') is not False:
                changed.append(job)
                report.record('backup needed', route, 'Actions policy needs repair')
                continue
            source_key = (repo['id'], token)
            if source_key not in source_refs:
                source_refs[source_key] = remote_refs(repo_url(repo['owner']['login'], repo['name']), token)
            source = source_refs[source_key]
            target = remote_refs(repo_url(owner, name), destinations[owner])
            default = repo.get('default_branch')
            needs_backup = (
                (bool(target) and not source and settings['protect_history'])
                or (bool(source) and not synchronized(source, target, settings['prune']))
                or (bool(source) and bool(default) and dest.get('default_branch') != default)
                or metadata_changed(dest, repo, (str(repo['id']), None))
            )
            if needs_backup:
                changed.append(job)
                report.record('backup needed', route)
            else:
                report.record('unchanged', route)
        except BackupError as e:
            report.record('failed detection', route, str(e))
        except (KeyError, TypeError, ValueError):
            report.record('failed detection', route, 'Unexpected API response or invalid Git data')
    return encode_selection(cfg, destinations, jobs, changed)


def run(cfg, tokens, destinations, report, dry_run, selection=None):
    jobs, clients, reserved, renames = plan_jobs(cfg, tokens, destinations, report)
    if selection and not dry_run:
        jobs = select_jobs(cfg, destinations, jobs, selection)
    # Check LFS only if the selected routes actually need it, and only on
    # the full runner. Detection never needs Git LFS.
    lfs_checked = False
    for owner, name, repo, token, settings in jobs:
        full = f'{owner}/{name}'
        route = f"{repo['full_name']} -> {full}"
        client, kind = clients[owner]
        dest_token = destinations[owner]
        try:
            if not dry_run and settings['lfs'] and not lfs_checked:
                git(None, 'lfs', 'version')
                lfs_checked = True
            rename_from = renames.get((owner.lower(), repo['id']))
            dest = destination_repo(client, owner, kind, name, repo, dry_run, rename_from=rename_from)
            if dry_run and not dest:
                report.record('would create', route)
                continue
            remote_name = rename_from if dry_run and rename_from else name
            if rename_from and not dry_run:
                report.record('backup renamed', route, f'{rename_from} -> {name}')
            verify_policy(client, owner, remote_name, dry_run=dry_run)
            src_url = repo_url(repo['owner']['login'], repo['name'])
            dst_url = repo_url(owner, remote_name)
            path = f'/repos/{owner}/{remote_name}'

            def protect(target, changes):
                archive, created = preserve_history(client, owner, kind, name, dest, target,
                                                    dest_token, settings, reserved[owner.lower()])
                report.record('history archived' if created else 'verified existing archive',
                              route, f'{", ".join(changes)}. Archive: {archive}')

            def set_default():
                default = repo.get('default_branch')
                if default:
                    current = client.get(path)
                    if current.get('default_branch') != default:
                        client.request(path, 'PATCH', {'default_branch': default})

            status = mirror_git(src_url, dst_url, token, dest_token, settings['prune'], settings['lfs'],
                                before_update=protect if settings['protect_history'] else None,
                                dry_run=dry_run, before_prune=set_default)
            if not dry_run and status not in ('empty source', 'preserved empty source'):
                set_default()
            if not dry_run:
                identity = (str(repo['id']), None)
                if metadata_changed(dest, repo, identity):
                    omitted = sync_metadata(client, owner, name, dest, repo, identity)
                    report.record('metadata synchronized', route)
                    if omitted:
                        report.record('topics limited', route, 'GitHub topic limit')
            report.record(status, route)
        except BackupError as e:
            report.record('failed backup', route, str(e))
        except (KeyError, TypeError, ValueError):
            report.record('failed backup', route, 'Unexpected API response or invalid Git data')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--dry-run', action='store_true', help='Discover and validate without remote mutations')
    parser.add_argument('--verbose', action='store_true', help='Show repository names and safe diagnostics locally (automatic for private Actions runs)')
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument('--detect', action='store_true', help='Check refs and settings without fetching or writing')
    modes.add_argument('--selected', action='store_true', help='Use the authenticated detection selection from BACKUP_SELECTION')
    args = parser.parse_args()
    if args.dry_run and (args.detect or args.selected):
        parser.error('--dry-run cannot be combined with --detect or --selected')
    report = Reporter(args.verbose)
    selection = 'all'
    try:
        destinations = destination_config(parse_json_env('BACKUP_DESTINATIONS'))
        cfg = configuration(parse_json_env('BACKUP_CONFIG'), destinations)
        tokens = tokens_config(parse_json_env('BACKUP_SOURCES', {}))
        if os.environ.get('GITHUB_ACTIONS') == 'true':
            for token in set(tokens.values()) | set(destinations.values()):
                print('::add-mask::' + token.replace('%', '%25'), flush=True)
            report.enable_hosted_details(cfg['manager'])
        if args.detect:
            selection = detect(cfg, tokens, destinations, report)
        else:
            run(cfg, tokens, destinations, report, args.dry_run,
                os.environ.get('BACKUP_SELECTION') if args.selected else None)
    except (BackupError, KeyError, TypeError, ValueError) as e:
        if isinstance(e, BackupError):
            print(f'Setup failed: {e}', file=sys.stderr)
        else:
            print('Setup failed: invalid configuration or unexpected API response', file=sys.stderr)
        report.record('failed setup')
    report.summary()
    failed = any(key.startswith('failed') for key in report.counts)
    if args.detect and os.environ.get('GITHUB_OUTPUT'):
        # Failure, missing output, or an oversized plan must never cause a
        # false no-change result. Downstream falls back to a full scan.
        with open(os.environ['GITHUB_OUTPUT'], 'a', encoding='utf-8') as output:
            output.write('selection=' + ('all' if failed else selection) + '\n')
    return int(failed or bool(report.counts['history archived']))


if __name__ == '__main__':
    sys.exit(main())
