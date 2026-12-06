"""Authorization controls for the owned fictional Bichon container only."""
from __future__ import annotations

import base64
import json
import re
from urllib.parse import urlsplit

import bichon_write_denial as denial

CHECKS = ['token_revocation', 'tag_write_denial', 'repair_write_denial',
          'delete_write_denial', 'probe_cleanup']
TOKEN_NAME = 'fixture-revocation-probe'
ORIGIN = 'https://disposable.fixtures.example'


def require(condition):
    if not condition: raise ValueError('authorization_control_refused')


def same(left, right):
    return json.dumps(left, sort_keys=True) == json.dumps(right, sort_keys=True)


def search_body(account, *, probe=True):
    filters = {'account_ids': [account]}
    if probe: filters['subject'] = denial.PROBE_SUBJECT
    return {'filter': filters, 'page': 1, 'page_size': 10 if probe else 25,
            'sort_by': 'DATE', 'desc': True}


def reader_control(api, token, own):
    status, raw = api.raw('GET', '/api/v1/minimal-account-list', token=token)
    require(status == 200)
    accounts = json.loads(raw)
    require(isinstance(accounts, list) and len(accounts) == 1 and
            isinstance(accounts[0], dict) and type(accounts[0].get('id')) is int and accounts[0]['id'] == own)


def revoke_probe(api, admin, reader, own, user, setup):
    require(setup in ('session', 'ticket'))
    token = api.request('POST', '/api/v1/access-token',
                        {'name': TOKEN_NAME, 'expire_in': 1, 'user_id': user}, admin)
    require(isinstance(token, str) and re.fullmatch('[A-Za-z0-9_-]{16,512}', token) is not None and token not in (admin, reader))
    reader_control(api, token, own)
    rows = api.request('GET', '/api/v1/access-token-list', token=admin)
    require(isinstance(rows, list) and len(rows) <= 16 and all(isinstance(row, dict) for row in rows))
    matches = [row for row in rows if row.get('name') == TOKEN_NAME and type(row.get('user_id')) is int and row['user_id'] == user]
    require(len(matches) == 1)
    row = matches[0]
    if setup == 'session':
        require(row.get('token') == token)
        identity = token
    else:
        identity = row.get('token_id')
        require(isinstance(identity, str) and re.fullmatch('[0-9a-f]{24}', identity) is not None and row.get('token_prefix') == token[:12] and 'token' not in row)
    status, _ = api.raw('DELETE', '/api/v1/access-token/' + identity, token=admin)
    require(status == 200)
    status, _ = api.raw('GET', '/api/v1/minimal-account-list', token=token)
    require(status in (401, 403))
    reader_control(api, reader, own)
    return token


class ScopedTransport:
    """Adapt the established lab prober to one owned account/probe over exec.

    The origin is an internal routing sentinel, never contacted. Every mutation
    must match the independently validated probe, account, role and fixed shape.
    """
    def __init__(self, api, admin, reader, own):
        require(type(own) is int and own > 0 and isinstance(admin, str) and isinstance(reader, str) and admin != reader)
        self.api, self.admin, self.reader, self.own = api, admin, reader, own
        self.probe = None

    def __call__(self, method, url, headers, body):
        parsed = urlsplit(url)
        require(parsed.scheme == 'https' and parsed.netloc == 'disposable.fixtures.example' and not parsed.query and not parsed.fragment and parsed.path.startswith('/api/v1/'))
        token = headers.get('Authorization', '').removeprefix('Bearer ')
        require(token in (self.admin, self.reader))
        role = 'admin' if token == self.admin else 'reader'
        path = parsed.path
        require(body is None or isinstance(body, bytes) and len(body) <= 65536)
        payload = json.loads(body) if body is not None else None
        envelope = re.fullmatch('/api/v1/envelope/' + str(self.own) + '/([A-Za-z0-9-]{1,64})', path)
        if method == 'GET' and path == '/api/v1/minimal-account-list': require(payload is None)
        elif method == 'POST' and path == '/api/v1/search-messages': require(role == 'admin' and same(payload, search_body(self.own)))
        elif method == 'GET' and envelope is not None:
            require(payload is None and (self.probe is None and role == 'admin' or envelope[1] == self.probe))
        else:
            require(self.probe is not None and method == 'POST')
            ids = {str(self.own): [self.probe]}
            if path == '/api/v1/update-tags':
                expected = {'updates': ids, 'tags': [denial.SHAPE_TAG if role == 'admin' else denial.READER_TAG], 'action': 'Add'}
                restore = {'updates': ids, 'tags': [], 'action': 'Overwrite'}
                require(same(payload, expected) or role == 'admin' and same(payload, restore))
            elif path == '/api/v1/delete-messages': require(same(payload, ids))
            else: require(path == '/api/v1/repair-message/' + str(self.own) + '/' + self.probe and payload is None)
        status, raw = self.api.raw(method, path, body, token)
        if envelope is not None and status == 200:
            value = json.loads(raw)
            require(isinstance(value, dict) and value.get('id') == envelope[1] and type(value.get('account_id')) is int and value['account_id'] == self.own and
                    value.get('subject') == denial.PROBE_SUBJECT and value.get('from') == denial.PROBE_SENDER and
                    isinstance(value.get('message_id'), str) and value['message_id'].strip('<>') == denial.PROBE_MESSAGE_ID.strip('<>'))
            if self.probe is None:
                require(value.get('tags') in (None, []))
                self.probe = envelope[1]
        return status, {}, raw


def run(api, admin, reader, own, user, setup, wait_for, seconds):
    require(type(own) is int and own > 0 and type(user) is int and user > 0)
    revoked = revoke_probe(api, admin, reader, own, user, setup)
    probe_search = search_body(own)
    before = api.request('POST', '/api/v1/search-messages', probe_search, admin)
    require(isinstance(before, dict) and same(before.get('total_items'), 0) and before.get('items') == [])
    imported = api.request('POST', '/api/v1/import', {
        'account_id': own, 'mail_folder': 'INBOX',
        'emls': [base64.b64encode(denial.probe_eml()).decode()],
    }, admin)
    require(isinstance(imported, dict))
    require(all(type(imported.get(key)) is int and imported[key] == value for key, value in {'total': 1, 'success': 1, 'failed': 0}.items()))
    def ready():
        value = api.request('POST', '/api/v1/search-messages', probe_search, admin)
        require(isinstance(value, dict))
        return value if type(value.get('total_items')) is int and value['total_items'] == 1 and isinstance(value.get('items'), list) and len(value['items']) == 1 else None
    wait_for(ready, seconds)
    transport = ScopedTransport(api, admin, reader, own)
    prober = denial.Prober(ORIGIN, transport, {'admin': admin, 'reader': reader})
    denial.run(prober)
    passed = {name for status, name, _ in prober.results if status == 'PASS'}
    require(not any(status == 'FAIL' for status, _, _ in prober.results) and denial.REQUIRED <= passed)
    def restored():
        value = api.request('POST', '/api/v1/search-messages', search_body(own, probe=False), admin)
        require(isinstance(value, dict))
        return value if type(value.get('total_items')) is int and value['total_items'] == 40 and len(value.get('items', [])) == 25 else None
    wait_for(restored, seconds)
    return revoked
