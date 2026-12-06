"""Deterministic fictional SQL fixtures for the owned Mail-Archiver sandbox."""
import base64
import hashlib
import json
import re

from . import mail_archiver_preflight as preflight
import export_demo_eml


def data():
    archive = json.loads((export_demo_eml.DEMO / 'archive.json').read_bytes())
    accounts = [{'id': row['id'], 'name': row['name'], 'address': row['emailAddress'], 'last_sync': row['lastSync']} for row in archive['accounts'][:2]]
    preflight.require([row['id'] for row in accounts] == [1, 2], 'fixture_source_refused')
    messages, attachments, contents = [], [], {}
    for row in sorted(archive['messages'], key=lambda value: value['id']):
        if row['accountId'] not in (1, 2): continue
        messages.append({'id': row['id'], 'account_id': row['accountId'], 'message_id': f"<demo-{row['id']}@mailburrow.example>",
                         'subject': row.get('subject') or '', 'body': row.get('textBody') or '', 'html': row.get('htmlBody') or '',
                         'sender': row['from'], 'recipient': row['to'], 'folder': row['folderName'], 'outgoing': row['isOutgoing'],
                         # The server model requires dates; the demo's one absent date is an explicit epoch fixture.
                         'sent': row.get('sentDate') or '1970-01-01T00:00:00Z',
                         'received': row.get('receivedDate') or '1970-01-01T00:00:00Z', 'has_attachments': row['hasAttachments']})
        for attachment in row['attachments']:
            name = archive['attachmentFiles'][str(attachment['id'])]
            path = export_demo_eml.DEMO / 'attachments' / name
            preflight.require(path.resolve().parent == (export_demo_eml.DEMO / 'attachments').resolve() and not path.is_symlink(), 'fixture_source_refused')
            raw = path.read_bytes()
            preflight.require(len(raw) == attachment['size'], 'fixture_source_refused')
            digest = hashlib.sha256(raw).hexdigest()
            if digest not in contents:
                contents[digest] = {'id': len(contents) + 1, 'hash': digest, 'content': base64.b64encode(raw).decode(), 'size': len(raw)}
            attachments.append({'id': attachment['id'], 'message_id': row['id'], 'file_name': attachment['fileName'],
                                'content_type': attachment['contentType'], 'size': len(raw), 'content_id': contents[digest]['id']})
    preflight.require(len(messages) == 60 and [sum(m['account_id'] == account for m in messages) for account in (1, 2)] == [40, 20] and len(attachments) == 9, 'fixture_source_refused')
    result = {'accounts': accounts, 'messages': messages, 'attachments': attachments, 'contents': list(contents.values())}
    preflight.require(len(json.dumps(result).encode()) <= preflight.metadata.MAX_BYTES // 2, 'fixture_capacity')
    return result


def seed_sql(value, credentials, *, version='2611.2'):
    preflight.require(version in ('2611.2', '2611.3'), 'fixture_version_refused')
    preflight.require(preflight.contracts.digest(value) == preflight.contracts.digest(data()) and set(credentials) == {'reader', 'other', 'revoked'}, 'fixture_source_refused')
    preflight.require(len(set(credentials.values())) == 3 and all(isinstance(token, str) and re.fullmatch('[A-Za-z0-9_-]{11,100}', token) for token in credentials.values()), 'fixture_credentials_refused')
    payload = {**value, 'readers': [{'name': 'fixture-reader', 'account_id': 1}, {'name': 'fixture-other-reader', 'account_id': 2}],
               'keys': [{'owner': 'fixture-other-reader' if role == 'other' else 'fixture-reader', 'name': 'fixture-' + role,
                         'prefix': token[:11], 'hash': hashlib.sha256(token.encode()).hexdigest()} for role, token in sorted(credentials.items())]}
    encoded = base64.b64encode(json.dumps(payload, ensure_ascii=True).encode()).decode()
    preflight.require(len(encoded) <= preflight.metadata.MAX_BYTES, 'fixture_capacity')
    # Base64 is data, not SQL syntax. Only this bounded alphabet is interpolated.
    preflight.require(re.fullmatch('[A-Za-z0-9+/=]+', encoded) is not None, 'fixture_source_refused')
    return '''BEGIN;
DO $guard$ BEGIN
 IF EXISTS (SELECT 1 FROM mail_archiver."MailAccounts") OR EXISTS (SELECT 1 FROM mail_archiver."ArchivedEmails")
 OR EXISTS (SELECT 1 FROM mail_archiver."EmailAttachments") OR EXISTS (SELECT 1 FROM mail_archiver."AttachmentContents")
 OR EXISTS (SELECT 1 FROM mail_archiver."UserMailAccounts") OR EXISTS (SELECT 1 FROM mail_archiver."ApiKeys")
 OR EXISTS (SELECT 1 FROM mail_archiver."Users" WHERE "Username" IN ('fixture-reader','fixture-other-reader'))
 THEN RAISE EXCEPTION 'fixture_target_not_empty'; END IF;
END $guard$;
CREATE TEMP TABLE fixture_payload (value jsonb) ON COMMIT DROP;
INSERT INTO fixture_payload SELECT convert_from(decode(''' + "'" + encoded + "','base64'),'UTF8')::jsonb;\n" + '''
INSERT INTO mail_archiver."MailAccounts" ("Id","Name","EmailAddress","UseSSL","LastSync","IsEnabled","ExcludedFolders","Provider")
 SELECT id,name,address,TRUE,last_sync::timestamptz,FALSE,'','IMPORT'
 FROM jsonb_to_recordset((SELECT value->'accounts' FROM fixture_payload)) AS x(id int,name text,address text,last_sync text);
INSERT INTO mail_archiver."ArchivedEmails" ("Id","MailAccountId","MessageId","Subject","Body","HtmlBody","From","To","Cc","Bcc","SentDate","ReceivedDate","IsOutgoing","HasAttachments","FolderName","IsLocked")
 SELECT id,account_id,message_id,subject,body,html,sender,recipient,'','',sent::timestamptz,received::timestamptz,outgoing,has_attachments,folder,FALSE
 FROM jsonb_to_recordset((SELECT value->'messages' FROM fixture_payload)) AS x(id int,account_id int,message_id text,subject text,body text,html text,sender text,recipient text,sent text,received text,outgoing boolean,has_attachments boolean,folder text);
INSERT INTO mail_archiver."AttachmentContents" ("Id","Hash","Content","Size","CreatedAt")
 SELECT id,hash,decode(content,'base64'),size,NOW()
 FROM jsonb_to_recordset((SELECT value->'contents' FROM fixture_payload)) AS x(id int,hash text,content text,size bigint);
INSERT INTO mail_archiver."EmailAttachments" ("Id","ArchivedEmailId","FileName","ContentType","Size","AttachmentContentId")
 SELECT id,message_id,file_name,content_type,size,content_id
 FROM jsonb_to_recordset((SELECT value->'attachments' FROM fixture_payload)) AS x(id int,message_id int,file_name text,content_type text,size bigint,content_id int);
INSERT INTO mail_archiver."Users" ("Username","Email","IsAdmin","IsSelfManager","IsActive","CreatedAt","IsTwoFactorEnabled","RequiresApproval"''' + (',"SecurityStamp"' if version == '2611.3' else '') + ''')
 SELECT name,name || '@fixtures.example',FALSE,FALSE,TRUE,NOW(),FALSE,FALSE''' + (",replace(gen_random_uuid()::text,'-','')" if version == '2611.3' else '') + '''
 FROM jsonb_to_recordset((SELECT value->'readers' FROM fixture_payload)) AS x(name text,account_id int);
INSERT INTO mail_archiver."UserMailAccounts" ("UserId","MailAccountId")
 SELECT u."Id",x.account_id FROM jsonb_to_recordset((SELECT value->'readers' FROM fixture_payload)) AS x(name text,account_id int)
 JOIN mail_archiver."Users" u ON u."Username"=x.name;
INSERT INTO mail_archiver."ApiKeys" ("UserId","Name","KeyPrefix","KeyHash","CreatedAt","ExpiresAt")
 SELECT u."Id",x.name,x.prefix,x.hash,NOW(),NOW()+INTERVAL '1 hour'
 FROM jsonb_to_recordset((SELECT value->'keys' FROM fixture_payload)) AS x(owner text,name text,prefix text,hash text)
 JOIN mail_archiver."Users" u ON u."Username"=x.owner;
COMMIT;
SELECT json_build_object('accounts',(SELECT COUNT(*) FROM mail_archiver."MailAccounts"),
 'messages',(SELECT COUNT(*) FROM mail_archiver."ArchivedEmails"),'attachments',(SELECT COUNT(*) FROM mail_archiver."EmailAttachments"),
 'memberships',(SELECT COUNT(*) FROM mail_archiver."UserMailAccounts"),'keys',(SELECT COUNT(*) FROM mail_archiver."ApiKeys"));
'''


def sample(value, account):
    ids = {m['id'] for m in value['messages'] if m['account_id'] == account}
    attachment = next(a for a in value['attachments'] if a['message_id'] in ids)
    content = next(c for c in value['contents'] if c['id'] == attachment['content_id'])
    return attachment, content
