// Only the disposable recipe supplies this context. Ordinary CI skips this test.
import 'dart:convert';
import 'dart:io';

import 'package:flutter_test/flutter_test.dart';
import 'package:mailburrow/archive_api.dart';
import 'package:mailburrow/archive_trust.dart';
import 'package:mailburrow/bichon_api.dart';
import 'package:mailburrow/certificate_import.dart';

import 'bichon_fault_checks.dart';

void main() {
  final contextPath = Platform.environment['MAILBURROW_DISPOSABLE_CONTEXT'];
  test(
    'Bichon disposable baseline exercises the real adapter over HTTPS',
    () async {
      final contextFile = File(contextPath!);
      final context =
          jsonDecode(await contextFile.readAsString()) as Map<String, dynamic>;
      final server = Uri.parse(context['server'] as String);
      // This test can never be pointed at a remote/customer archive.
      expect(server.scheme, 'https');
      expect(server.host, '127.0.0.1');
      expect(
        server.hasQuery || server.hasFragment || server.userInfo.isNotEmpty,
        isFalse,
      );
      expect(server.path, isEmpty);
      final directory = contextFile.parent;
      final cert = File(context['ca_file'] as String);
      final receipt = File(context['receipt'] as String);
      expect(cert.parent.path, directory.path);
      expect(receipt.parent.path, directory.path);
      expect(await receipt.exists(), isFalse);
      final imported = readCertificateFile(await cert.readAsBytes());
      expect(imported, isA<CertificateAccepted>());
      final trust = ArchiveTrust((imported as CertificateAccepted).details.der);
      final token = context['reader_token'] as String;
      final own = context['own_account'] as String;
      final other = context['other_account'] as String;
      expect(own, isNot(other));

      final untrusted = BichonApi(server, token);
      try {
        await expectLater(
          untrusted.accounts(),
          throwsA(isA<HandshakeException>()),
        );
      } finally {
        untrusted.close();
      }
      final refused = BichonApi(
        server,
        'fictional-invalid-token',
        trust: trust,
      );
      try {
        await expectLater(
          refused.accounts(),
          throwsA(
            isA<ArchiveFailure>().having(
              (e) => e.status,
              'status',
              anyOf(401, 403),
            ),
          ),
        );
      } finally {
        refused.close();
      }
      final revoked = BichonApi(
        server,
        context['revoked_reader_token'] as String,
        trust: trust,
      );
      try {
        await expectLater(
          revoked.accounts(),
          throwsA(
            isA<ArchiveFailure>().having(
              (error) => error.status,
              'status',
              anyOf(401, 403),
            ),
          ),
        );
      } finally {
        revoked.close();
      }
      final api = BichonApi(server, token, trust: trust);
      final output = Directory('${directory.path}/downloads');
      await output.create();
      try {
        final accounts = await api.accounts();
        expect(accounts.map((account) => account.id).toList(), [own]);
        final folders = await api.folders(own);
        expect(folders, isNotEmpty);
        expect(folders.map((folder) => folder.path), contains('INBOX/Family'));
        final first = await api.emails(own, '', 1);
        final second = await api.emails(own, '', 2);
        expect(first.totalItems, 40);
        expect(first.totalPages, 2);
        expect(first.items.length, 25);
        expect(second.items.length, 15);
        final messages = [...first.items, ...second.items];
        expect(messages.map((message) => message.id).toSet().length, 40);
        expect(
          messages.every((message) => message.id.startsWith('$own:')),
          isTrue,
        );
        final found = await api.emails(own, 'clockwork', 1);
        expect(found.totalItems, 1);
        expect(found.items.length, 1);
        final body = await api.message(found.items.single.id);
        expect(
          '${body.textBody} ${body.htmlBody}'.toLowerCase(),
          contains('clockwork'),
        );
        final folder = await api.emails(own, '', 1, folder: 'INBOX/Family');
        expect(folder.items, isNotEmpty);
        final allIds = messages.map((message) => message.id).toSet();
        expect(
          folder.items.every((message) => allIds.contains(message.id)),
          isTrue,
        );

        var downloaded = false;
        late String sampledMessage, sampledAttachment;
        late int sampledSize;
        for (final summary in messages.where(
          (message) => message.hasAttachments,
        )) {
          final message = await api.message(summary.id);
          for (final attachment in message.attachments) {
            if (attachment.size <= 2) continue;
            final destination = File('${output.path}/attachment.bin');
            await api.downloadAttachment(
              summary.id,
              attachment.id,
              destination,
            );
            expect(await destination.length(), attachment.size);
            expect(attachment.size, greaterThan(0));
            await destination.delete();
            sampledMessage = summary.id;
            sampledAttachment = attachment.id;
            sampledSize = attachment.size;
            downloaded = true;
            break;
          }
          if (downloaded) break;
        }
        expect(downloaded, isTrue);
        final leak = await api.emails(own, 'wholesale', 1);
        expect(leak.totalItems, 0);
        expect(leak.items, isEmpty);
        await expectLater(
          api.folders(other),
          throwsA(
            isA<ArchiveFailure>().having(
              (e) => e.status,
              'status',
              anyOf(403, 404),
            ),
          ),
        );
        await expectLater(
          api.message(context['other_message'] as String),
          throwsA(
            isA<ArchiveFailure>().having(
              (e) => e.status,
              'status',
              anyOf(403, 404),
            ),
          ),
        );

        await checkBichonTransportFaults(
          server: server,
          trust: trust,
          own: own,
          messageId: sampledMessage,
          attachmentId: sampledAttachment,
          attachmentSize: sampledSize,
          directory: output,
        );

        // Written only after every assertion; skipped/failed tests have no receipt.
        await receipt.writeAsString(
          jsonEncode({
            'schema_version': 3,
            'revoked_reader_refused': true,
            'fault_checks': bichonFaultChecks,
            'checks': [
              'accounts',
              'folders',
              'paging',
              'search',
              'message',
              'attachment',
              'authentication',
              'account_isolation',
              'tls_verification',
            ],
          }),
        );
      } finally {
        api.close();
        await output.delete(recursive: true);
      }
    },
    skip: contextPath == null
        ? 'Run tools/compatibility/bichon_recipe.py --run for an isolated fictional server.'
        : false,
  );
}
