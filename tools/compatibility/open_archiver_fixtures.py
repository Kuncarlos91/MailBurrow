"""Fictional direct-seeded Open Archiver records; no ingestion/extraction claim."""
import base64
from datetime import datetime
from email.utils import parseaddr
import hashlib
import json
import uuid

import export_demo_eml
from . import mail_archiver_fixtures as demo, open_archiver_preflight as preflight


def identifier(kind, number):
    return str(uuid.uuid5(uuid.NAMESPACE_URL, f'https://mailburrow.example/fixture/oa/{kind}/{number}'))


def data():
    source = demo.data()
    archive = json.loads((export_demo_eml.DEMO / 'archive.json').read_bytes())
    originals = {row['id']: row for row in archive['messages']}
    sources = [{**row, 'id': identifier('source', row['id'])} for row in source['accounts']]
    messages, files, documents = [], [], []
    for row in source['messages']:
        raw = export_demo_eml.build_eml({**originals[row['id']], 'attachments': []}, {})
        name, address = parseaddr(row['sender'])
        _, recipient = parseaddr(row['recipient'])
        account = source['accounts'][row['account_id'] - 1]
        item = {**row, 'id': identifier('message', row['id']), 'source': identifier('source', row['account_id']),
                'user_email': account['address'], 'sender_name': name, 'sender_email': address,
                'recipients': {'to': [{'name': '', 'address': recipient}], 'cc': [], 'bcc': []},
                'storage_path': f"fixture/messages/{identifier('message', row['id'])}.eml",
                'hash': hashlib.sha256(raw).hexdigest(), 'size': len(raw)}
        messages.append(item)
        files.append({'path': item['storage_path'], 'content': base64.b64encode(raw).decode()})
        documents.append({'id': item['id'], 'ingestionSourceId': item['source'], 'userEmail': account['address'],
                          'from': address, 'fromName': name, 'to': [recipient], 'cc': [], 'bcc': [],
                          'subject': row['subject'], 'body': row['body'], 'attachments': [],
                          'timestamp': int(datetime.fromisoformat(row['sent'].replace('Z', '+00:00')).timestamp() * 1000),
                          'hasAttachments': row['has_attachments']})
    attachments = []
    for row in source['attachments']:
        message = next(m for m in messages if m['id'] == identifier('message', row['message_id']))
        content = next(c for c in source['contents'] if c['id'] == row['content_id'])
        item = {**row, 'id': identifier('attachment', row['id']), 'message': message['id'], 'source': message['source'],
                'hash': content['hash'], 'path': f"fixture/attachments/{identifier('attachment', row['id'])}.bin"}
        attachments.append(item)
        files.append({'path': item['path'], 'content': content['content']})
    value = {'sources': sources, 'messages': messages, 'attachments': attachments, 'files': files, 'documents': documents}
    preflight.require(len(json.dumps(value).encode()) <= preflight.metadata.MAX_BYTES, 'open_archiver_fixture_capacity')
    return value


def sample(value, account):
    source = identifier('source', account)
    attachment = next(a for a in value['attachments'] if a['source'] == source)
    file = next(f for f in value['files'] if f['path'] == attachment['path'])
    return attachment, file
