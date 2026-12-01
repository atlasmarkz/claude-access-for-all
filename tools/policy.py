#!/usr/bin/env python3
"""Compare public Anthropic policy pages and report official service status."""

import argparse
from concurrent.futures import ThreadPoolExecutor
import hashlib
from html.parser import HTMLParser
import json
import os
from pathlib import Path
import re
import tempfile
from urllib.error import URLError
from urllib.request import HTTPRedirectHandler, Request, build_opener


POLICIES = {
    'Usage Policy': ('https://www.anthropic.com/legal/aup', 'Usage Policy'),
    'Supported Regions': ('https://www.anthropic.com/legal/supported-regions', 'Supported Regions Policy'),
}
STATUS_URL = 'https://status.claude.com/api/v2/summary.json'
APPEALS_URL = 'https://support.claude.com/en/articles/8241253-safeguards-warnings-and-appeals'
MAX_RESPONSE = 4 * 1024 * 1024


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class PolicyText(HTMLParser):
    def __init__(self):
        super().__init__()
        self.in_main = False
        self.ignored = None
        self.parts = []

    def handle_starttag(self, tag, attrs):
        if tag == 'main':
            self.in_main = True
        if tag in ('script', 'style', 'noscript', 'svg') and self.ignored is None:
            self.ignored = tag

    def handle_endtag(self, tag):
        if tag == self.ignored:
            self.ignored = None
        if tag == 'main':
            self.in_main = False

    def handle_data(self, data):
        if self.in_main and self.ignored is None:
            self.parts.append(data)


def fetch(url):
    request = Request(url, headers={'User-Agent': 'claude-access policy check'})
    with build_opener(NoRedirect()).open(request, timeout=8) as response:
        data = response.read(MAX_RESPONSE + 1)
    if len(data) > MAX_RESPONSE:
        raise ValueError('Response too large')
    return data


def fingerprint(body, title):
    parser = PolicyText()
    parser.feed(body.decode('utf-8'))
    text = ' '.join(' '.join(parser.parts).split())
    if title not in text or len(text) < 500:
        raise ValueError('Policy text unavailable')
    date = re.search(r'\bEffective\s+([A-Z][a-z]+ \d{1,2}, \d{4})\b', text)
    return hashlib.sha256(text.encode()).hexdigest(), date[1] if date else None


def checked(name, url, title):
    try:
        body = fetch(url)
        if title:
            return name, fingerprint(body, title)
        data = json.loads(body)
        description = data['status']['description']
        if not isinstance(description, str):
            raise ValueError('Unexpected status description')
        return name, ' '.join(description.split())
    except (OSError, URLError, ValueError, KeyError, TypeError):
        return name, None


def save_snapshot(path, data):
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    fd, pending = tempfile.mkstemp(dir=path.parent)
    try:
        with os.fdopen(fd, 'w') as file:
            json.dump(data, file)
        os.replace(pending, path)
    finally:
        Path(pending).unlink(missing_ok=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--issue', choices=('outage', 'login', 'suspended', 'region'),
                        help='Show guidance for the symptom you observed')
    args = parser.parse_args()
    path = Path.home() / 'Library' / 'Caches' / 'claude-access' / 'official-policy-v1.json'
    try:
        previous = json.loads(path.read_text())
        if not isinstance(previous, dict):
            raise ValueError('Invalid snapshot')
    except FileNotFoundError:
        previous = {}
    except (OSError, ValueError):
        print('Local snapshot could not be read. Comparison starts from a new baseline.')
        previous = {}

    jobs = [(name, *source) for name, source in POLICIES.items()]
    jobs.append(('Service status', STATUS_URL, None))
    with ThreadPoolExecutor(max_workers=len(jobs)) as pool:
        results = dict(pool.map(lambda job: checked(*job), jobs))

    print('CLAUDE ACCESS  /  OFFICIAL POLICY AND STATUS\n')
    current = dict(previous)
    for name, (url, _) in POLICIES.items():
        result = results[name]
        if result is None:
            print(f'{name}: unavailable; previous snapshot retained.')
        else:
            digest, date = result
            state = 'baseline saved' if name not in previous else (
                'unchanged' if previous[name] == digest else 'page text changed; review the source')
            print(f'{name}: {state}' + (f' (effective {date})' if date else ''))
            current[name] = digest
        print(f'  {url}')

    cache_failed = False
    if current != previous:
        try:
            save_snapshot(path, current)
        except OSError:
            print('Could not save the local snapshot; future comparisons may be unavailable.')
            cache_failed = True

    print(f'Service status: {results["Service status"] or "unavailable"}')
    print('  https://status.claude.com/')
    guidance = {
        'outage': 'Check the official incident timeline for the affected product.',
        'login': 'Check the service status and the sign-in method for your original account. Contact support if it persists.',
        'suspended': 'Review the notice and follow the official appeal instructions if you believe the decision was incorrect.',
        'region': 'Check whether Anthropic supports your actual country or region in the policy above.',
    }
    if args.issue:
        print('\n' + guidance[args.issue])
        if args.issue == 'suspended':
            print(f'  {APPEALS_URL}')
        if args.issue == 'login':
            print('  https://support.claude.com/')
    print('\nPublic sources only. A change alert calls for review; it does not diagnose an account.')
    return int(cache_failed or any(value is None for value in results.values()))


if __name__ == '__main__':
    raise SystemExit(main())
