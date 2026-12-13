"""Local Mail-Archiver database upgrade rehearsal on disposable fictional data."""
from __future__ import annotations

from pathlib import Path
import re
import sys

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from compatibility import mail_archiver_recipe as recipe, upgrade_control

TARGET = '2611.3'
require = recipe.require


class Baseline(recipe.AdapterSandbox):
    def create(self, role, network, environment, mounts, command=()):
        if role == 'app':
            # Reuse only the generated launch parameters, never inspected Docker environment.
            self.launch = (network, dict(environment), tuple(mounts), command)
        super().create(role, network, environment, mounts, command)


def inventory(server):
    # PostgreSQL hashes the selected fields in deterministic row order. No mail leaves the database.
    tables = {
        'ArchivedEmails': ('Id,MailAccountId,MessageId,Subject,Body,HtmlBody,From,To,Cc,Bcc,SentDate,ReceivedDate,IsOutgoing,HasAttachments,FolderName,IsLocked', 60),
        'EmailAttachments': ('Id,ArchivedEmailId,FileName,ContentType,Size,AttachmentContentId', 9),
        'AttachmentContents': ('Id,Hash,Content,Size', len(recipe.fixtures.data()['contents'])),
        'ApiKeys': ('Id,UserId,Name,KeyHash,ExpiresAt,RevokedAt', 4),
        'UserMailAccounts': ('UserId,MailAccountId', 2),
    }
    values = {}
    for table, (columns, count) in tables.items():
        fields = ','.join('"' + name + '"' for name in columns.split(','))
        digest = server.sql(f"""SELECT encode(sha256(convert_to(jsonb_agg(to_jsonb(t) ORDER BY t."{columns.split(',')[0]}")::text,'UTF8')),'hex')
            FROM (SELECT {fields} FROM mail_archiver."{table}") t HAVING count(*)={count};""").strip()
        require(re.fullmatch(rb'[0-9a-f]{64}', digest), 'inventory_refused')
        values[table] = digest
    return values


def run(flutter):
    settings = recipe.preflight.config()
    selected = recipe.version_settings(settings, TARGET)
    docker = recipe.Docker()

    def fingerprint():
        return recipe.contracts.digest({'inputs': recipe.execution_inputs(settings, TARGET),
                                        'control': recipe.contracts.byte_digest(Path(upgrade_control.__file__).read_bytes()),
                                        'upgrade': recipe.contracts.byte_digest(Path(__file__).read_bytes())})

    inputs = fingerprint()
    for profile in (settings, selected):
        recipe.prepare_images(docker, profile)
    old = Baseline(docker, settings)
    new = recipe.AdapterSandbox(docker, selected)
    try:
        old.start()
        context = recipe.seed(old, recipe.fixtures.data())
        original = inventory(old)
        require(recipe.check_adapter(old, context, flutter) == recipe.phase_receipt(settings), 'baseline_failed')
        upgrade_control.stop_app(old, recipe.preflight.LABEL, settings['app'])
        require(inventory(old) == original and fingerprint() == inputs, 'baseline_changed')
        # The original sandbox owns the database and transport until both checks finish.
        new.ids.update(database=old.ids['database'], transport=old.ids['transport'])
        new.create('app', *old.launch)
        new.wait(lambda: recipe.Api(new).raw('GET', '/api/v1/accounts', context['reader_token'])[0] == 200)
        require(new.sql("""SELECT count(*) FROM mail_archiver."Users"
                           WHERE "Username" IN ('fixture-reader','fixture-other-reader') AND "SecurityStamp" IS NOT NULL;""").strip() == b'2',
                'migration_unverified')
        require(inventory(new) == original, 'migration_changed_archive')
        require(recipe.check_adapter(new, dict(context, server_version=TARGET), flutter)
                == recipe.phase_receipt(selected), 'candidate_failed')
        require(inventory(new) == original and fingerprint() == inputs, 'candidate_changed')
    finally:
        try:
            new.cleanup()
        finally:
            old.cleanup()
    return {'schema_version': 1, 'scope': 'local_mail_archiver_upgrade', 'status': 'sampled_upgrade_passed',
            'versions': [settings['version'], TARGET], 'inputs_digest': inputs, 'preserved_messages': 60,
            'preserved_attachments': 9, 'cleanup': 'completed', 'compatibility': 'untested'}


def main(argv=None):
    return upgrade_control.execute(run, __doc__, '2611.2', TARGET, argv)


if __name__ == '__main__':
    raise SystemExit(main())
